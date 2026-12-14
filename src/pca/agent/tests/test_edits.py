"""Span edits → unified diff. Every refusal here is one the container never has to pay for."""

from __future__ import annotations

import pytest

from pca.agent.edits import build_patch, parse_edits
from pca.agent.loop import nodeid_from_junit
from pca.agent.tests.conftest import FIXED_LINE
from pca.context.spans import build_context, index


def ctx_for(repo, baseline, budget=1024):
    f = baseline.failures[0]
    return build_context(index(repo), nodeid=nodeid_from_junit(f.test, repo), traceback=f.text, budget=budget)


def span_id(ctx, name):
    return next(i for i, c in enumerate(ctx.chosen, 1) if c.span.name == name)


FIXED_TOTAL = 'def total(items):\n    """Sum of item prices."""\n' + FIXED_LINE


# -- parsing ---------------------------------------------------------------------------------

def test_parse_accepts_the_shapes_small_models_produce():
    answer = (
        "Sure! Here is the fix.\n\nEDIT 3\n```python\nx = 1\n```\n\n"
        "### EDIT [04]\n```\ny = 2\n```\n"
        "EDIT 5:\n\n```py\nz = 3\n```"
    )
    assert parse_edits(answer) == [(3, "x = 1"), (4, "y = 2"), (5, "z = 3")]


def test_parse_finds_nothing_in_prose():
    assert parse_edits("The bug is the - 1 in total(). Remove it.") == []


# -- building ---------------------------------------------------------------------------------

def test_junit_name_maps_to_a_nodeid(repo):
    assert nodeid_from_junit("tests.test_calc::test_total", repo) == "tests/test_calc.py::test_total"
    assert nodeid_from_junit("tests.test_calc.TestX::test_y", repo) == "tests/test_calc.py::TestX::test_y"
    assert nodeid_from_junit("nowhere::test", repo) == ""


def test_a_span_rewrite_becomes_a_diff_git_applies(repo, baseline, apply_check):
    ctx = ctx_for(repo, baseline)
    n = span_id(ctx, "total")
    pr = build_patch(repo, ctx.chosen, [(n, FIXED_TOTAL)])
    assert pr.ok and pr.files == ["pkg/calc.py"]
    after = apply_check(repo, pr.patch, "pkg/calc.py")
    assert FIXED_LINE in after and "- 1" not in after
    assert "def describe(items):" in after  # nothing else disturbed


def test_a_dedented_method_is_reindented(tmp_path, apply_check):
    src = "class A:\n    def f(self):\n        return 1\n"
    (tmp_path / "a.py").write_text(src)
    tb = "a.py:3: AssertionError"
    ctx = build_context(index(str(tmp_path)), traceback=tb)
    n = next(i for i, c in enumerate(ctx.chosen, 1) if c.span.name == "A.f")
    pr = build_patch(str(tmp_path), ctx.chosen, [(n, "def f(self):\n    return 2")])
    assert pr.ok, pr.detail
    assert apply_check(str(tmp_path), pr.patch, "a.py") == "class A:\n    def f(self):\n        return 2\n"


def test_refusals_say_exactly_why(repo, baseline):
    ctx = ctx_for(repo, baseline)
    n = span_id(ctx, "total")
    t = span_id(ctx, "test_total")
    cases = {
        "no EDIT blocks": [],
        "there is no span": [(99, "x = 1")],
        "test file": [(t, "def test_total():\n    pass")],
        "does not parse": [(n, "def total(items:\n    return")],
        "change nothing": [(n, ctx.chosen[n - 1].span.text)],
    }
    for why, edits in cases.items():
        pr = build_patch(repo, ctx.chosen, edits)
        assert not pr.ok and why in pr.detail, (why, pr.detail)


def test_a_file_changed_since_reading_is_refused(repo, baseline):
    ctx = ctx_for(repo, baseline)
    n = span_id(ctx, "total")
    with open(f"{repo}/pkg/calc.py", "a") as fh:
        fh.write("\n# edited by the user meanwhile\n")
    with open(f"{repo}/pkg/calc.py") as fh:
        text = fh.read()
    with open(f"{repo}/pkg/calc.py", "w") as fh:
        fh.write(text.replace("Sum of item prices", "Sum of the prices"))
    pr = build_patch(repo, ctx.chosen, [(n, FIXED_TOTAL)])
    assert not pr.ok and "changed since it was read" in pr.detail


def test_windowed_spans_cannot_be_rewritten(repo, baseline):
    big = "def total(items):\n" + "".join(f"    x{i} = {i}\n" for i in range(120)) + "    return sum(i.price for i in items) - 1\n"
    with open(f"{repo}/pkg/calc.py") as fh:
        src = fh.read()
    with open(f"{repo}/pkg/calc.py", "w") as fh:
        fh.write(src.replace('def total(items):\n    """Sum of item prices."""\n    return sum(i.price for i in items) - 1\n', big))
    tb = f"pkg/calc.py:{2 + 9 + 120}: AssertionError"  # the raising line, after the padding
    # At 56 tokens the window (52) fits and the part (60) does not: the one span left windowed.
    ctx = build_context(index(repo), traceback=tb, budget=56)
    w = next(i for i, c in enumerate(ctx.chosen, 1) if c.truncated)
    pr = build_patch(repo, ctx.chosen, [(w, "def total(items):\n    return 0")])
    assert not pr.ok and "windowed" in pr.detail


def test_a_fence_inside_the_code_does_not_end_the_block():
    # The M0 gate's real failure: humanize's intcomma docstring carries a ```pycon example.
    code = 'def f():\n    """Example.\n\n        ```pycon\n        >>> f()\n        1\n        ```\n    """\n    return 1'
    answer = f"EDIT 1\n```python\n{code}\n```\n\nThat should do it."
    assert parse_edits(answer) == [(1, code)]


def test_a_longer_fence_needs_an_equally_long_close():
    answer = "EDIT 2\n````python\nx = '```'\n```\ny = 2\n````\n"
    assert parse_edits(answer) == [(2, "x = '```'\n```\ny = 2")]


def test_two_edits_each_get_their_own_block():
    answer = "EDIT 1\n```python\na = 1\n```\nEDIT 2\n```python\nb = 2\n```"
    assert parse_edits(answer) == [(1, "a = 1"), (2, "b = 2")]


def test_a_folded_docstring_is_restored_in_the_patch(tmp_path, apply_check):
    from pca.context.spans import ELIDED
    src = 'def f(x):\n    """Doc.\n\n    a\n    b\n    c\n    d\n    """\n    return x - 1\n'
    (tmp_path / "m.py").write_text(src)
    ctx = build_context(index(str(tmp_path)), traceback="m.py:9: AssertionError")
    n = next(i for i, c in enumerate(ctx.chosen, 1) if c.span.name == "f")
    assert ctx.chosen[n - 1].elided
    pr = build_patch(str(tmp_path), ctx.chosen, [(n, f"def f(x):\n    {ELIDED}\n    return x + 1")])
    assert pr.ok, pr.detail
    assert apply_check(str(tmp_path), pr.patch, "m.py") == src.replace("x - 1", "x + 1")


def test_a_rewrite_that_drops_the_folded_docstring_gets_it_back(tmp_path):
    src = 'def f(x):\n    """Doc.\n\n    a\n    b\n    c\n    d\n    """\n    return x - 1\n'
    (tmp_path / "m.py").write_text(src)
    ctx = build_context(index(str(tmp_path)), traceback="m.py:9: AssertionError")
    n = next(i for i, c in enumerate(ctx.chosen, 1) if c.span.name == "f")
    pr = build_patch(str(tmp_path), ctx.chosen, [(n, "def f(x):\n    return x + 1")])
    assert pr.ok and pr.after["m.py"] == src.replace("x - 1", "x + 1")
    # Still refused when there is no function to put it back into: the name now defines a class.
    pr = build_patch(str(tmp_path), ctx.chosen, [(n, "class f:\n    x = 1")])
    assert not pr.ok and "Keep that line exactly" in pr.detail


def test_the_same_edit_sent_twice_applies_once_and_two_different_ones_are_refused(tmp_path):
    src = "def f(x):\n    return x - 1\n"
    (tmp_path / "m.py").write_text(src)
    ctx = build_context(index(str(tmp_path)), traceback="m.py:2: AssertionError")
    n = next(i for i, c in enumerate(ctx.chosen, 1) if c.span.name == "f")
    fixed = "def f(x):\n    return x + 1"
    pr = build_patch(str(tmp_path), ctx.chosen, [(n, fixed), (n, fixed + "\n")])
    assert pr.ok and pr.after["m.py"] == "def f(x):\n    return x + 1\n"
    pr = build_patch(str(tmp_path), ctx.chosen, [(n, fixed), (n, "def f(x):\n    return x * 1")])
    assert not pr.ok and f"EDIT {n} appears twice with different code" in pr.detail


# -- overlay, cumulative diffs, line endings, retargeting (results/11) ---------------------------

def test_edits_on_an_overlay_give_a_cumulative_diff_against_the_original(repo, baseline, apply_check):
    import hashlib
    from pathlib import Path
    original = Path(repo, "pkg/calc.py").read_text()
    overlay = {"pkg/calc.py": original.replace("items) - 1", "items) - 0")}
    f = baseline.failures[0]
    ctx = build_context(index(repo, overlay), nodeid=nodeid_from_junit(f.test, repo), traceback=f.text)
    n = span_id(ctx, "total")
    assert "items) - 0" in ctx.chosen[n - 1].text  # the model is shown the overlay
    pr = build_patch(repo, ctx.chosen, [(n, FIXED_TOTAL)], overlay=overlay)
    assert pr.ok, pr.detail
    assert "-    return sum(i.price for i in items) - 1" in pr.patch and "- 0" not in pr.patch
    assert pr.preimages["pkg/calc.py"] == hashlib.sha256(Path(repo, "pkg/calc.py").read_bytes()).hexdigest()
    assert FIXED_LINE in apply_check(repo, pr.patch, "pkg/calc.py")
    assert FIXED_LINE in pr.after["pkg/calc.py"]


def test_an_edit_that_undoes_every_change_is_refused(repo, baseline):
    from pathlib import Path
    original = Path(repo, "pkg/calc.py").read_text()
    overlay = {"pkg/calc.py": original.replace("items) - 1", "items) - 0")}
    f = baseline.failures[0]
    ctx = build_context(index(repo, overlay), nodeid=nodeid_from_junit(f.test, repo), traceback=f.text)
    n = span_id(ctx, "total")
    back = 'def total(items):\n    """Sum of item prices."""\n    return sum(i.price for i in items) - 1'
    pr = build_patch(repo, ctx.chosen, [(n, back)], overlay=overlay)
    assert not pr.ok and "undo every change" in pr.detail


def test_crlf_files_can_be_edited(tmp_path, apply_check):
    (tmp_path / "w.py").write_bytes(b"def f():\r\n    return 1\r\n\r\n\r\ndef g():\r\n    return 2\r\n")
    ctx = build_context(index(str(tmp_path)), traceback="w.py:2: AssertionError")
    n = next(i for i, c in enumerate(ctx.chosen, 1) if c.span.name == "f")
    pr = build_patch(str(tmp_path), ctx.chosen, [(n, "def f():\n    return 3")])
    assert pr.ok, pr.detail  # was refused as "changed since it was read" before newline=""
    assert pr.after["w.py"].endswith("def g():\r\n    return 2\r\n")


def test_a_right_edit_under_the_wrong_number_is_retargeted_and_said(repo, baseline):
    ctx = ctx_for(repo, baseline)
    n = span_id(ctx, "total")
    wrong = next(i for i, c in enumerate(ctx.chosen, 1) if c.span.name == "<imports>")
    pr = build_patch(repo, ctx.chosen, [(wrong, FIXED_TOTAL)])
    assert pr.ok, pr.detail
    assert pr.retargeted == [f"EDIT {wrong} → {n} (total)"] and pr.spans == [n]


def test_a_matching_label_is_never_retargeted(repo, baseline):
    ctx = ctx_for(repo, baseline)
    n = span_id(ctx, "total")
    pr = build_patch(repo, ctx.chosen, [(n, FIXED_TOTAL)])
    assert pr.ok and pr.retargeted == []


# -- CREATE: fixes that need a new file (results/12) ---------------------------------------------

def test_create_blocks_are_parsed_beside_edit_blocks():
    from pca.agent.edits import parse_creates
    answer = ("EDIT 2\n```python\nx = 1\n```\n\n### CREATE pkg/lists.py\n```python\ndef f():\n    return 1\n```\n"
              "EDIT 3\n```python\ny = 2\n```")
    assert parse_creates(answer) == [("pkg/lists.py", "def f():\n    return 1")]
    assert parse_edits(answer) == [(2, "x = 1"), (3, "y = 2")]  # each block ends at the next header


def test_a_created_file_becomes_a_new_file_diff_git_applies(repo, baseline, apply_check):
    ctx = ctx_for(repo, baseline)
    pr = build_patch(repo, ctx.chosen, [], creates=[("pkg/extra.py", "def extra():\n    return 1")])
    assert pr.ok, pr.detail
    assert pr.files == ["pkg/extra.py"] and pr.preimages == {"pkg/extra.py": None}
    assert apply_check(repo, pr.patch, "pkg/extra.py") == "def extra():\n    return 1\n"


@pytest.mark.parametrize("path,why", [
    ("pkg/calc.py", "already exists"),
    ("tests/test_new.py", "test file"),
    ("../escape.py", "plain path inside the repository"),
    ("pkg/notes.txt", "Python file"),
])
def test_create_refusals_say_why(repo, baseline, path, why):
    ctx = ctx_for(repo, baseline)
    pr = build_patch(repo, ctx.chosen, [], creates=[(path, "x = 1")])
    assert not pr.ok and why in pr.detail, pr.detail


def test_a_created_file_that_does_not_parse_is_refused(repo, baseline):
    pr = build_patch(repo, ctx_for(repo, baseline).chosen, [], creates=[("pkg/bad.py", "def f(:\n")])
    assert not pr.ok and "does not parse" in pr.detail


# -- what the compiler rejects, and deleting a function (results/12) -------------------------------

def test_a_return_outside_any_function_is_caught_on_the_host(tmp_path):
    (tmp_path / "m.py").write_text("def f():\n    return 1\n")
    ctx = build_context(index(str(tmp_path)), traceback="m.py:2: AssertionError")
    n = next(i for i, c in enumerate(ctx.chosen, 1) if c.span.name == "f")
    pr = build_patch(str(tmp_path), ctx.chosen, [(n, "x = 1\nreturn x")])  # grammatical, not compilable
    assert not pr.ok and "'return' outside function" in pr.detail


def test_deleting_a_function_with_a_folded_docstring_is_a_deletion_not_a_refusal(tmp_path):
    src = 'def keep():\n    return 1\n\n\ndef gone(x):\n    """Doc.\n\n    a\n    b\n    c\n    d\n    """\n    return x\n'
    (tmp_path / "m.py").write_text(src)
    ctx = build_context(index(str(tmp_path)), traceback="m.py:13: AssertionError")
    n = next(i for i, c in enumerate(ctx.chosen, 1) if c.span.name == "gone")
    assert ctx.chosen[n - 1].elided
    pr = build_patch(str(tmp_path), ctx.chosen, [(n, "LIMIT = 3")])  # replaced: no def gone, no marker
    assert pr.ok, pr.detail
    assert "def gone" not in pr.after["m.py"] and "Doc." not in pr.after["m.py"] and "LIMIT = 3" in pr.after["m.py"]


# -- the folded-doc refusal names the language's comment form (FX7) ------------------------------

_TS_DOC = "/**\n * Doc.\n *\n * a\n * b\n * c\n */\nexport function f(x: number): number {\n  return x - 1\n}\n"
_RS_DOC = "/// Doc.\n///\n/// a\n/// b\n/// c\n/// d\npub fn f(x: i32) -> i32 {\n    x - 1\n}\n"
_MARKERS = {"package.json": "{}\n", "Cargo.toml": '[package]\nname = "demo"\nversion = "0.1.0"\n'}


@pytest.mark.parametrize(("marker", "path", "src", "rewrite", "module"), [
    ("package.json", "src/m.ts", _TS_DOC, "export function f(x: number): number {\n  return x + 1\n}",
     "pca.lang.typescript_syntax"),
    ("Cargo.toml", "src/lib.rs", _RS_DOC, "pub fn f(x: i32) -> i32 {\n    x + 1\n}", "pca.lang.rust_syntax"),
])
def test_the_folded_doc_refusal_names_the_languages_comment_form(tmp_path, monkeypatch, marker, path, src,
                                                                rewrite, module):
    import importlib

    from pca.context.spans import ELIDED, Chosen, elide
    (tmp_path / marker).write_text(_MARKERS[marker])
    (tmp_path / "src").mkdir()
    (tmp_path / path).write_text(src)
    s = next(s for s in index(str(tmp_path)).spans if s.name == "f")
    folded = elide(s)
    assert folded is not None
    chosen = [Chosen(s, 1, "test", folded, s.start, s.end, 1, elided=True)]
    # Today TypeScript's and Rust's restore_docstring succeed whenever the rewrite still defines the
    # name, so the refusal is reached only when restoring fails: make it fail.
    monkeypatch.setattr(importlib.import_module(module), "restore_docstring", lambda *a, **k: None)
    pr = build_patch(str(tmp_path), chosen, [(1, rewrite)])
    assert not pr.ok
    assert pr.detail == (f"EDIT 1: span [01] showed its doc comment as {ELIDED}. "
                         "Keep that line exactly as it is; PCA restores the doc comment.")


def test_the_python_folded_doc_refusal_is_unchanged(tmp_path):
    from pca.context.spans import ELIDED
    src = 'def f(x):\n    """Doc.\n\n    a\n    b\n    c\n    d\n    """\n    return x - 1\n'
    (tmp_path / "m.py").write_text(src)
    ctx = build_context(index(str(tmp_path)), traceback="m.py:9: AssertionError")
    n = next(i for i, c in enumerate(ctx.chosen, 1) if c.span.name == "f")
    pr = build_patch(str(tmp_path), ctx.chosen, [(n, "class f:\n    x = 1")])
    assert pr.detail == (f"EDIT {n}: span [{n:02d}] showed its docstring as {ELIDED}. "
                         "Keep that line exactly as it is; PCA restores the docstring.")


def test_the_refusal_and_the_prompt_name_the_same_comment_form():
    from types import SimpleNamespace

    from pca.agent import loop
    from pca.agent.edits import doc_word
    for name in ("python", "typescript", "rust"):
        assert doc_word(SimpleNamespace(name=name)) == loop._WORDING[name].doc
    assert doc_word(SimpleNamespace(name="go")) == "docstring"
