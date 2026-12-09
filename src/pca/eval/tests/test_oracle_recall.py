"""Recall, the oracle and the store, on hand-built items -- no container, no model."""

from __future__ import annotations

import difflib
import os
import subprocess
import sys
from dataclasses import asdict

import pytest

from pca.agent.loop import fix
from pca.context.spans import ELIDED
from pca.eval import labelled as L
from pca.eval import recall as R
from pca.eval import store as S
from pca.eval.oracle import CANNOT_SEE, Oracle, layer, parse_spans
from pca.sandbox.verify import Report, _parse_junit

DOC = "\n".join(f"    Line {i}." for i in range(8))
CODE = f'''def helper(x):
    return x


def total(items):
    """Sum of prices.

{DOC}
    """
    count = len(items)
    return sum(i for i in items) - 1
'''
FIXED = CODE.replace("sum(i for i in items) - 1", "sum(i for i in items)")
TEST = "from pkg.calc import total\n\n\ndef test_total():\n    assert total([2, 3]) == 5\n"


def unified(path: str, before: str, after: str) -> str:
    return "".join(difflib.unified_diff(before.splitlines(keepends=True), after.splitlines(keepends=True),
                                        f"a/{path}", f"b/{path}"))


def make_item_and_checkout(tmp_path):
    """The hand-built item and its checkout; a plain function so other test modules can build it too."""
    root = tmp_path / "pkg-abc1234"
    (root / "pkg").mkdir(parents=True)
    (root / "tests").mkdir()
    (root / "pkg" / "__init__.py").write_text("")
    (root / "pkg" / "calc.py").write_text(CODE)
    (root / "tests" / "test_calc.py").write_text(TEST)
    xml = tmp_path / "r.xml"
    subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "--tb=short", "--junitxml",
                    str(xml), "tests/test_calc.py::test_total"], cwd=root, capture_output=True, timeout=60,
                   env={**os.environ, "PYTHONPATH": str(root), "PYTHONDONTWRITEBYTECODE": "1"})
    _, failures = _parse_junit(str(xml))
    item = L.Item(id="pkg-abc1234", repo="me/pkg", url="u", licence="MIT", commit="c" * 40, parent="p" * 40,
                  title="Fix total()", src_patch=unified("pkg/calc.py", CODE, FIXED), test_patch="",
                  src_files=["pkg/calc.py"], test_files=["tests/test_calc.py"],
                  selector=["tests/test_calc.py::test_total"], fail_to_pass=["tests.test_calc::test_total"],
                  baseline_failures=[asdict(f) for f in failures])
    return item, root


@pytest.fixture
def item_and_checkout(tmp_path):
    return make_item_and_checkout(tmp_path)


class Verify:
    def __init__(self, failures):
        self.failures = failures

    def __call__(self, patch, selector):
        if patch and "+    return sum(i for i in items)\n" in patch:
            return Report(status="pass", applied=True, passed=1, total=1, fraction=1.0)
        return Report(status="fail", applied=True, failed=1, total=1, failures=self.failures)


# -- recall --------------------------------------------------------------------------------------

def test_recall_sees_the_fix_line_below_a_folded_docstring(item_and_checkout):
    item, root = item_and_checkout
    r = R.score(item, root, 2048)
    assert r.full and r.hunks == 1 and r.missed == []


def test_recall_names_why_a_tiny_budget_misses(item_and_checkout):
    item, root = item_and_checkout
    r = R.score(item, root, 60)
    assert not r.full and r.missed and r.missed[0].split(" — ")[1] in ("dropped for budget", "windowed")


# -- the oracle ------------------------------------------------------------------------------------

def test_the_oracle_fixes_it_through_the_real_loop_and_keeps_the_docstring_folded(item_and_checkout, tmp_path):
    item, root = item_and_checkout
    from pca.sandbox.verify import Failure
    failures = [Failure(**f) for f in item.baseline_failures]
    oracle = Oracle(item, root)
    r = fix(str(root), item.selector, oracle, Verify(failures), str(tmp_path / "run"), budget=2048)
    assert r.status == "fixed" and len(r.attempts) == 1 and oracle.covered == [True]
    answer = (tmp_path / "run" / "attempt-01" / "answer.txt").read_text()
    assert ELIDED in answer and "Line 3." not in answer  # it answered on the folded text, as a model must
    assert "Line 3." not in r.final_patch  # the docstring came back untouched, so it is not in the diff
    assert layer(oracle, r) == ("delivered", "")


def test_the_oracle_says_so_when_it_cannot_see_the_fix_site(item_and_checkout, tmp_path):
    item, root = item_and_checkout
    from pca.sandbox.verify import Failure
    failures = [Failure(**f) for f in item.baseline_failures]
    oracle = Oracle(item, root)
    r = fix(str(root), item.selector, oracle, Verify(failures), str(tmp_path / "run"), budget=60, max_attempts=1)
    assert r.status == "exhausted" and oracle.covered == [False]
    assert (tmp_path / "run" / "attempt-01" / "answer.txt").read_text() == CANNOT_SEE
    assert layer(oracle, r)[0] == "context: fix site not shown"


def test_parse_spans_reads_numbered_spans_and_longer_fences():
    prompt = ("INSTRUCTIONS\nCODE:\n\n[01] a.py:1-2 f  (raised here)\n```python\ndef f():\n    pass\n```\n\n"
              "[02] a.py:4-9 g  (called by f, docstring folded)\n````python\ndef g():\n    \"\"\"```x```\"\"\"\n````\n\n")
    spans = parse_spans(prompt)
    assert [(s.n, s.name, s.start, s.end) for s in spans] == [(1, "f", 1, 2), (2, "g", 4, 9)]
    assert spans[1].folded and "```x```" in spans[1].text


# -- the store -------------------------------------------------------------------------------------

def test_the_report_regenerates_from_the_store_alone(tmp_path, monkeypatch):
    store = tmp_path / "records.jsonl"
    S.record("recall", "a", {"budget": 1024, "hunks": 2, "covered": 1, "full": False, "tokens": 900,
                             "missed": ["x.py:3 — dropped for budget"]}, store)
    S.record("recall", "a", {"budget": 1024, "hunks": 2, "covered": 2, "full": True, "tokens": 950, "missed": []}, store)
    S.record("oracle", "a", {"status": "fixed", "attempts": 1, "layer": "delivered", "detail": ""}, store)
    recs = S.load(store)
    assert len(recs) == 3 and all(r["dataset"] == L.DATASET and r["commit"] for r in recs)
    text = S.render(recs)
    assert "| 1024 | 1 | 1 | 2/2 | 950 |" in text  # the newest record per key wins
    assert "**delivered**: 1" in text


def test_a_fix_that_creates_a_file_needs_no_visibility_and_the_oracle_creates_it(item_and_checkout):
    item, root = item_and_checkout
    new = item.src_patch + unified("pkg/extra.py", "", "def extra():\n    return 1\n").replace(
        "--- a/pkg/extra.py", "--- /dev/null")
    from dataclasses import replace
    item2 = replace(item, src_patch=new)
    assert R.score(item2, root, 2048).full  # nothing to show for a file that does not exist yet
    ctx, _ = R.context_for(item2, root, 2048)
    from pca.agent.edits import build_patch, parse_creates, parse_edits
    from pca.agent.loop import build_prompt
    answer = Oracle(item2, root)(build_prompt(ctx.text, "", []), 1)
    assert "CREATE pkg/extra.py" in answer
    pr = build_patch(str(root), ctx.chosen, parse_edits(answer), creates=parse_creates(answer))
    assert pr.ok, pr.detail
    assert "--- /dev/null\n+++ b/pkg/extra.py" in pr.patch and pr.preimages["pkg/extra.py"] is None


def test_the_oracle_ignores_spans_in_files_the_fix_does_not_touch(item_and_checkout):
    item, root = item_and_checkout
    prompt = ("CODE:\n\n[01] other/module.py:1-2 g  (called by total)\n```python\ndef g():\n    return 0\n```\n\n")
    assert Oracle(item, root)(prompt, 1) == CANNOT_SEE  # no KeyError: it simply cannot see the fix site


def test_an_insertion_in_the_blank_gap_between_two_functions_is_visible_and_delivered(tmp_path):
    # humanize 9627694 inserts at a blank line between two shown functions (results/12).
    root = tmp_path / "gap-0000000"
    (root / "pkg").mkdir(parents=True)
    (root / "tests").mkdir()
    (root / "pkg" / "__init__.py").write_text("")
    before = "def a():\n    return b()\n\n\ndef b():\n    return 1\n"
    after = "def a():\n    return b()\n\n\nLIMIT = 2\n\n\ndef b():\n    return LIMIT\n"
    (root / "pkg" / "m.py").write_text(before)
    (root / "tests" / "test_m.py").write_text("from pkg.m import a\n\n\ndef test_a():\n    assert a() == 2\n")
    tb = "tests/test_m.py:5: in test_a\n    assert a() == 2\nE   AssertionError"
    item = L.Item(id="gap-0000000", repo="me/gap", url="u", licence="MIT", commit="c" * 40, parent="p" * 40,
                  title="t", src_patch=unified("pkg/m.py", before, after), test_patch="", src_files=["pkg/m.py"],
                  test_files=["tests/test_m.py"], selector=["tests/test_m.py::test_a"], fail_to_pass=["x"],
                  baseline_failures=[{"test": "tests.test_m::test_a", "kind": "failure", "message": "AssertionError",
                                      "text": tb}])
    assert R.score(item, root, 2048).full
    ctx, _ = R.context_for(item, root, 2048)
    from pca.agent.edits import build_patch, parse_edits
    from pca.agent.loop import build_prompt
    answer = Oracle(item, root)(build_prompt(ctx.text, "", []), 1)
    pr = build_patch(str(root), ctx.chosen, parse_edits(answer))
    assert pr.ok, (answer, pr.detail)
    new = pr.after["pkg/m.py"]
    assert "LIMIT = 2" in new and "return LIMIT" in new and new.index("LIMIT = 2") < new.index("def b")


def test_eval_run_scores_a_model_on_the_labelled_set_and_records_it(item_and_checkout, tmp_path, monkeypatch):
    import argparse

    from pca import cli
    from pca.eval import commands
    from pca.model.client import Completion
    from pca.sandbox.verify import Failure
    item, root = item_and_checkout
    monkeypatch.setattr(L, "DATA_DIR", tmp_path / "data")
    monkeypatch.setattr(S, "STORE", tmp_path / "store.jsonl")
    monkeypatch.setattr(cli, "RUNS_ROOT", tmp_path / "runs")
    monkeypatch.setenv("PCA_LABELLED_ROOT", str(root.parent))
    L.save(item)

    class Model:  # answers like the oracle: a stand-in for a model that gets it right
        def chat(self, messages, **kw):
            return Completion(text=Oracle(item, root)(messages[0]["content"], 1), stop="stop",
                              prompt_tokens=10, completion_tokens=5)

    failures = [Failure(**f) for f in item.baseline_failures]
    a = argparse.Namespace(model="fake:1", split="dev", attempts=2, budget=2048, answer_tokens=2048, items="")
    d, code = commands.cmd_run(a, lambda m: None, make_client=lambda m: Model(), make_verifier=lambda c: Verify(failures))
    assert code == 0 and d["fixed"] == 1 and d["rows"][0]["scores"] == ["pass:1/1"]
    rec = [r for r in S.load() if r["kind"] == "model"]
    assert len(rec) == 1 and rec[0]["model"] == "fake:1" and rec[0]["status"] == "fixed"
    # Model rows carry the code that produced them, so a later run never hides an earlier one.
    assert f"| `fake:1 [{rec[0]['procedure']}] @{rec[0]['code'][:6]}` | 1 | **1** |" in S.render(S.load())


def test_eval_run_with_the_fallback_records_the_loop_and_the_plan(item_and_checkout, tmp_path, monkeypatch):
    import argparse

    from pca import cli
    from pca.eval import commands
    from pca.model.client import Completion
    from pca.sandbox.verify import Failure
    item, root = item_and_checkout
    monkeypatch.setattr(L, "DATA_DIR", tmp_path / "data")
    monkeypatch.setattr(S, "STORE", tmp_path / "store.jsonl")
    monkeypatch.setattr(cli, "RUNS_ROOT", tmp_path / "runs")
    monkeypatch.setenv("PCA_LABELLED_ROOT", str(root.parent))
    monkeypatch.delenv("PCA_FEATURES", raising=False)  # the fallback is the default (results/16)
    L.save(item)

    class Model:  # no usable answer in the plain loop; the oracle's once a plan node focuses it
        def chat(self, messages, **kw):
            p = messages[0]["content"]
            return Completion(text=Oracle(item, root)(p, 1) if "FOCUS:" in p else "no idea", stop="stop",
                              prompt_tokens=10, completion_tokens=5)

    failures = [Failure(**f) for f in item.baseline_failures]
    a = argparse.Namespace(model="fake:1", split="dev", attempts=2, budget=2048, answer_tokens=2048, items="",
                           plan_nodes=None)
    d, code = commands.cmd_run(a, lambda m: None, make_client=lambda m: Model(), make_verifier=lambda c: Verify(failures))
    row = d["rows"][0]
    assert code == 0 and d["fixed"] == 1 and row["status"] == "fixed"
    f = row["fallback"]
    assert (f["loop_status"], f["loop_attempts"], f["loop_calls"], f["plan_status"]) == ("exhausted", 2, 2, "fixed")
    assert row["scores"][:2] == ["refused:0/0", "refused:0/0"]  # the loop's two attempts come first
    assert row["tokens"]["calls"] == f["loop_calls"] + f["plan_calls"]
    rec = [r for r in S.load() if r["kind"] == "model"]
    assert len(rec) == 1 and rec[0]["features"] == [] and rec[0]["fallback"] == f


def test_eval_run_on_a_ladder_records_each_rung_and_the_model_that_fixed_it(item_and_checkout, tmp_path,
                                                                            monkeypatch):
    """PLAN 5.3: a small model that never answers, then the oracle as the bigger one."""
    import argparse

    from pca import cli
    from pca.eval import commands
    from pca.model.client import Completion
    from pca.sandbox.verify import Failure
    item, root = item_and_checkout
    monkeypatch.setattr(L, "DATA_DIR", tmp_path / "data")
    monkeypatch.setattr(S, "STORE", tmp_path / "store.jsonl")
    monkeypatch.setattr(cli, "RUNS_ROOT", tmp_path / "runs")
    monkeypatch.setenv("PCA_LABELLED_ROOT", str(root.parent))
    monkeypatch.delenv("PCA_FEATURES", raising=False)
    L.save(item)

    class Small:
        def chat(self, messages, **kw):
            return Completion(text="no idea", stop="stop", prompt_tokens=10, completion_tokens=5)

    class Big:
        def chat(self, messages, **kw):
            return Completion(text=Oracle(item, root)(messages[0]["content"], 1), stop="stop",
                              prompt_tokens=10, completion_tokens=5)

    failures = [Failure(**f) for f in item.baseline_failures]
    a = argparse.Namespace(model="fake:small", ladder="fake:big", split="dev", attempts=2, budget=2048,
                           answer_tokens=2048, items="", plan_nodes=None)
    d, code = commands.cmd_run(a, lambda m: None, make_client=lambda m: Small() if m == "fake:small" else Big(),
                               make_verifier=lambda c: Verify(failures))
    row = d["rows"][0]
    assert code == 0 and row["status"] == "fixed" and row["ladder"]["fixed_by"] == "fake:big"
    assert [t["model"] for t in row["ladder"]["tried"]] == ["fake:small", "fake:big"]
    rec = [r for r in S.load() if r["kind"] == "model"]
    assert rec[0]["procedure"] == "ladder[fake:big] loop+plan-3" and rec[0]["ladder"] == row["ladder"]


def test_the_oracle_never_applies_a_docstring_change_it_was_shown_folded(item_and_checkout):
    # A human fix that rewrites the whole folded docstring AND the code: the oracle can only make the
    # code change, keeps the marker, and the patch builder restores the original docstring.
    item, root = item_and_checkout
    from dataclasses import replace
    new_doc = "\n".join(f"    New line {i}." for i in range(8))
    fixed = FIXED.replace('"""Sum of prices.', '"""Total of prices.').replace(DOC, new_doc)
    item2 = replace(item, src_patch=unified("pkg/calc.py", CODE, fixed))
    ctx, _ = R.context_for(item2, root, 2048)
    from pca.agent.edits import build_patch, parse_edits
    from pca.agent.loop import build_prompt
    answer = Oracle(item2, root)(build_prompt(ctx.text, "", []), 1)
    assert ELIDED in answer
    pr = build_patch(str(root), ctx.chosen, parse_edits(answer))
    assert pr.ok, pr.detail
    assert "+    return sum(i for i in items)" in pr.patch and "New line" not in pr.patch


def test_the_oracle_handles_a_deleted_function_with_a_folded_docstring(tmp_path):
    # humanize 0f5d294's shape: one function's tail changes, the next function is deleted outright,
    # and git places the new tail AFTER the deleted function. The oracle must produce valid code.
    root = tmp_path / "del-0000000"
    (root / "pkg").mkdir(parents=True)
    (root / "tests").mkdir()
    (root / "pkg" / "__init__.py").write_text("")
    doc = "\n".join(f"    Line {i}." for i in range(8))
    # q calls carry before the fix, as precisedelta called _carry -- so carry is in the context.
    before = (f'def q(v):\n    if v < 0:\n        return 0\n    return carry(divmod(v, 2))\n\n\n'
              f'def carry(a):\n    """Carry.\n\n{doc}\n    """\n    return a\n\n\ndef last():\n    return 1\n')
    after = ('def q(v):\n    if v < 0:\n        return 0\n    q_, r = divmod(v, 2)\n    return q_, int(r)\n\n\n'
             'def last():\n    return 1\n')
    (root / "pkg" / "m.py").write_text(before)
    (root / "tests" / "test_m.py").write_text("from pkg.m import q\n\n\ndef test_q():\n    assert q(5) == (2, 1)\n")
    tb = "tests/test_m.py:5: in test_q\n    assert q(5) == (2, 1)\nE   AssertionError"
    item = L.Item(id="del-0000000", repo="me/d", url="u", licence="MIT", commit="c" * 40, parent="p" * 40, title="t",
                  src_patch=unified("pkg/m.py", before, after), test_patch="", src_files=["pkg/m.py"],
                  test_files=["tests/test_m.py"], selector=["tests/test_m.py::test_q"], fail_to_pass=["x"],
                  baseline_failures=[{"test": "tests.test_m::test_q", "kind": "failure", "message": "x", "text": tb}])
    ctx, _ = R.context_for(item, root, 4096)
    from pca.agent.edits import build_patch, parse_creates, parse_edits
    from pca.agent.loop import build_prompt
    o = Oracle(item, root)
    answer = o(build_prompt(ctx.text, "", []), 1)
    assert answer != CANNOT_SEE, (o.covered, o.expressible)
    pr = build_patch(str(root), ctx.chosen, parse_edits(answer), creates=parse_creates(answer))
    assert pr.ok, (answer, pr.detail)
    compile(pr.after["pkg/m.py"], "m.py", "exec")  # valid Python, unlike the first oracle's answer
    assert "def carry" not in pr.after["pkg/m.py"] and "return q_, int(r)" in pr.after["pkg/m.py"]


def test_every_record_carries_a_fingerprint_of_the_source_that_made_it(tmp_path):
    rec = S.record("recall", "x", {"budget": 1}, tmp_path / "s.jsonl")
    assert len(rec["code"]) == 12 and rec["code"] == S.code_hash()  # stable for unchanged source


def test_the_code_fingerprint_is_taken_once_per_process(tmp_path, monkeypatch):
    # An edit made on disk while a batch runs must not re-stamp the batch's later records.
    from pca.eval import store as S
    first = S.code_hash()
    monkeypatch.setattr(S, "_CODE", first)  # registered first, so teardown puts `first` back
    monkeypatch.setattr(S, "_hash_run_files", lambda: "edited-on-disk")
    assert S.record("recall", "x", {}, tmp_path / "s.jsonl")["code"] == first
    assert S.code_hash(fresh=True) == "edited-on-disk"


def test_the_held_out_run_is_once_but_resumable(item_and_checkout, tmp_path, monkeypatch):
    """PLAN 5.4 and the 2026-12-01 review: an interruption must not strand the rest of the one run."""
    import argparse
    import shutil
    from dataclasses import replace

    from pca import cli
    from pca.eval import commands
    from pca.model.client import Completion, ModelUnavailable
    from pca.sandbox.verify import Failure
    item, root = item_and_checkout
    second = replace(item, id="pkg-def5678", split="held-out")
    first = replace(item, split="held-out")
    shutil.copytree(root, root.parent / second.id)
    monkeypatch.setattr(L, "DATA_DIR", tmp_path / "data")
    monkeypatch.setattr(S, "STORE", tmp_path / "store" / "records.jsonl")
    monkeypatch.setattr(cli, "RUNS_ROOT", tmp_path / "runs")
    monkeypatch.setenv("PCA_LABELLED_ROOT", str(root.parent))
    monkeypatch.delenv("PCA_FEATURES", raising=False)
    L.save(first)
    L.save(second)
    down = {"on": True}

    class Model:
        def chat(self, messages, **kw):
            if (down["on"] and "pkg-def5678" in str(kw) + str(messages)) or (down["on"] and Model.calls > 0):
                raise ModelUnavailable("server gone")
            Model.calls += 1
            return Completion(text=Oracle(item, root)(messages[0]["content"], 1), stop="stop")
    Model.calls = 0
    failures = [Failure(**f) for f in item.baseline_failures]

    def run(**kw):
        a = argparse.Namespace(model="fake:1", split="held-out", attempts=2, budget=2048, answer_tokens=2048,
                               items="", plan_nodes=None, held_out_once=True, **kw)
        return commands.cmd_run(a, lambda m: None, make_client=lambda m: Model(),
                                make_verifier=lambda c: Verify(failures))

    d, code = run()  # the first item is scored, then the model server goes away
    assert code != 0 and "model unavailable" in d["error"]
    recs = [r for r in S.load() if r["kind"] == "model"]
    assert len(recs) == 1 and recs[0]["held_out_run"]
    down["on"] = False
    d, code = run()  # resumed: only the item not yet scored, under the same run id
    assert code == 0 and [r["item"] for r in d["rows"]] == ["pkg-def5678"]
    recs = [r for r in S.load() if r["kind"] == "model"]
    assert len({r["held_out_run"] for r in recs}) == 1 and len(recs) == 2
    d, code = run()  # complete: never again
    assert code != 0 and "scored already" in d["error"]


def test_the_oracle_reads_a_typescript_item_with_its_own_adapter_and_fence(tmp_path):
    """oracle.py called the docstring helpers with no adapter, so a TypeScript file was parsed as Python:
    a leading string statement became a 'module docstring' and its change optional. And every answer
    was fenced `python`, whatever the item's language."""
    root = tmp_path / "ts-0000000"
    (root / "src").mkdir(parents=True)
    before = '"use strict";\nexport function f(): number {\n  return 1;\n}\n'
    after = '"use client";\nexport function f(): number {\n  return 2;\n}\n'
    (root / "src" / "a.ts").write_text(before)
    item = L.Item(id="ts-0000000", repo="me/ts", url="u", licence="MIT", commit="c" * 40, parent="p" * 40,
                  title="t", src_patch=unified("src/a.ts", before, after), test_patch="", src_files=["src/a.ts"],
                  test_files=[], selector=[], fail_to_pass=[], baseline_failures=[], lang="typescript")
    oracle = Oracle(item, root)
    assert oracle.doc_owner == {"src/a.ts": {}}  # TypeScript has no docstrings
    assert oracle.required == [("src/a.ts", [1, 3], [1, 3])]  # line 1's change is required, not optional
    prompt = "CODE:\n\n[01] src/a.ts:1-4 f  (failing test)\n```ts\n" + before.rstrip("\n") + "\n```\n"
    assert oracle(prompt, 1) == "EDIT 1\n```ts\n" + after.rstrip("\n") + "\n```"


def test_the_oracle_counts_a_rust_attribute_as_required(tmp_path):
    root = tmp_path / "rs-0000000"
    (root / "src").mkdir(parents=True)
    before = "fn f() -> i32 {\n    1\n}\n"
    after = "#[inline]\nfn f() -> i32 {\n    1\n}\n"
    (root / "src" / "a.rs").write_text(before)
    item = L.Item(id="rs-0000000", repo="me/rs", url="u", licence="MIT", commit="c" * 40, parent="p" * 40,
                  title="t", src_patch=unified("src/a.rs", before, after), test_patch="", src_files=["src/a.rs"],
                  test_files=[], selector=[], fail_to_pass=[], baseline_failures=[], lang="rust")
    assert Oracle(item, root).required == [("src/a.rs", [], [0])]
