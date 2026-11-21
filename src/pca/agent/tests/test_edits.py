"""Span edits → unified diff. Every refusal here is one the container never has to pay for."""

from __future__ import annotations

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
    ctx = build_context(index(repo), traceback=tb, budget=200)
    w = next(i for i, c in enumerate(ctx.chosen, 1) if c.truncated)
    pr = build_patch(repo, ctx.chosen, [(w, "def total(items):\n    return 0")])
    assert not pr.ok and "windowed" in pr.detail
