import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from pca.agent.tests.conftest import FIXED_LINE, SELECTOR
from pca.agent.tests.test_loop import (
    FIX_ANSWER,
    WRONG_ANSWER,
    FakeVerifier,
    fingerprint,
    span_of_total,
)
from pca.plan.journal import Journal
from pca.plan.loopstep import (
    finish_run,
    fix_with_plan,
    make_step,
    overlay_diff,
    snapshot_preimages,
    usable_suite_base,
)

FIX = lambda p, n: FIX_ANSWER.format(n=span_of_total(p))  # noqa: E731
SAME = 'EDIT {n}\n```python\ndef total(items):\n    """Sum of item prices."""\n    return sum(i.price for i in items) - 1\n```\n'


def test_overlay_diff(repo, apply_check):
    text = Path(repo, "pkg/calc.py").read_text()
    new = text.replace("- 1", "- 2")
    d = overlay_diff(repo, {"pkg/calc.py": new, "pkg/new.py": "x = 1\n"})
    assert "--- /dev/null" in d
    assert apply_check(repo, d, "pkg/calc.py") == new
    assert overlay_diff(repo, {"pkg/calc.py": text}) == ""
    assert overlay_diff(repo, {}) == ""


def test_fix_with_plan_fixes(repo, baseline, tmp_path):
    run = str(tmp_path / "run")
    before = fingerprint(repo)
    r = fix_with_plan(repo, SELECTOR, FIX, FakeVerifier(baseline), run)
    assert r.status == "fixed"
    diff = Path(run, "final.diff").read_text()
    assert FIXED_LINE in diff
    import hashlib
    j = json.loads(Path(run, "final.json").read_text())
    assert j["patch_sha256"] == hashlib.sha256(diff.encode()).hexdigest()
    assert "pkg/calc.py" in j["preimages"]
    assert json.loads(Path(run, "state.json").read_text())["status"] == "fixed"
    assert os.path.exists(os.path.join(run, "plan.json")) and os.path.exists(os.path.join(run, "plan.txt"))
    assert fingerprint(repo) == before


def test_no_change_answers_exhaust_at_check(repo, baseline, tmp_path):
    before = fingerprint(repo)
    r = fix_with_plan(repo, SELECTOR, lambda p, n: SAME.format(n=span_of_total(p)), FakeVerifier(baseline),
                      str(tmp_path / "run"))
    assert r.status == "exhausted" and "selected tests do not pass" in r.detail
    assert fingerprint(repo) == before


def test_wrong_answer_exhausts(repo, baseline, tmp_path):
    r = fix_with_plan(repo, SELECTOR, lambda p, n: WRONG_ANSWER.format(n=span_of_total(p)),
                      FakeVerifier(baseline), str(tmp_path / "run"))
    assert r.status == "exhausted"


def test_resume(repo, baseline, tmp_path):
    run = str(tmp_path / "run")
    calls = []

    def dying(p, n):
        calls.append(n)
        if len(calls) == 2:
            raise KeyboardInterrupt
        return SAME.format(n=span_of_total(p))

    with pytest.raises(KeyboardInterrupt):
        fix_with_plan(repo, SELECTOR, dying, FakeVerifier(baseline), run)
    r = fix_with_plan(repo, SELECTOR, FIX, FakeVerifier(baseline), run)
    assert r.status == "fixed"
    done = [nid for e in Journal(os.path.join(run, "plan-journal.jsonl")).events() if e["event"] == "done"
            for nid in e["nodes"]]
    assert len(done) == len(set(done))


def test_already_passing(repo, baseline, tmp_path):
    from pca.sandbox.verify import Report
    ok = Report(status="pass", applied=True, passed=1, total=1, fraction=1.0)
    run = str(tmp_path / "run")
    r = fix_with_plan(repo, SELECTOR, lambda p, n: pytest.fail("asked"), lambda patch, sel: ok, run)
    assert r.status == "already_passing"
    assert not os.path.exists(os.path.join(run, "plan.json"))


def test_make_step_caches_reports(repo, baseline):
    from pca.plan.graph import Node
    from pca.plan.run import StepInput
    v = FakeVerifier(baseline)
    step = make_step(repo, SELECTOR, lambda p, n: SAME.format(n=span_of_total(p)), v)
    nd = Node(id="n01", kind="edit", path="pkg/calc.py", start=1, symbol="total")
    inp = StepInput([nd], {}, 2048, 0)
    step(inp)
    step(inp)
    assert v.calls.count(None) == 1


def test_a_model_outage_stops_the_run_and_a_long_prompt_is_a_step_failure(repo, baseline, tmp_path):
    import pytest

    from pca.model.client import ModelUnavailable, PromptTooLong
    from pca.plan.loopstep import fix_with_plan

    def down(prompt, n):
        raise ModelUnavailable("connection refused")

    with pytest.raises(ModelUnavailable):  # never scored as "exhausted"
        fix_with_plan(repo, SELECTOR, down, FakeVerifier(baseline), str(tmp_path / "r1"))

    def too_long(prompt, n):
        raise PromptTooLong("8,400 tokens")

    r = fix_with_plan(repo, SELECTOR, too_long, FakeVerifier(baseline), str(tmp_path / "r2"))
    assert r.status == "exhausted" and any("does not fit" in a.detail for a in r.attempts)


# -- multi-node v2 (results/14): keep a node's change only when it improves the count ----------------

def test_a_change_that_does_not_improve_the_count_is_discarded_and_the_site_left_as_it_was(repo, baseline, tmp_path):
    # WRONG_ANSWER applies, breaks nothing, fixes nothing: v1 kept it ("kept: 0 passing"); v2 leaves the site unchanged.
    from pca.plan.graph import Node
    from pca.plan.run import StepInput
    v = FakeVerifier(baseline)
    step = make_step(repo, SELECTOR, lambda p, n: WRONG_ANSWER.format(n=span_of_total(p)), v)
    node = Node("n01", "edit", "pkg/calc.py", "total", 10, 12, "test")
    r = step(StepInput([node], {}, 2048, 0))
    assert r.ok and r.files == {} and "left as it was" in r.detail


def test_every_site_gets_its_turn_and_the_check_decides(repo, baseline, tmp_path):
    # With only unhelpful answers no edit node blocks the run any more: the check node is what fails.
    r = fix_with_plan(repo, SELECTOR, lambda p, n: WRONG_ANSWER.format(n=span_of_total(p)), FakeVerifier(baseline),
                      str(tmp_path / "run"))
    assert r.status == "exhausted" and "the selected tests do not pass" in r.detail


def test_the_plan_node_cap_is_passed_through(repo, baseline, tmp_path):
    r = fix_with_plan(repo, SELECTOR, lambda p, n: FIX_ANSWER.format(n=span_of_total(p)), FakeVerifier(baseline),
                      str(tmp_path / "run"), max_nodes=1)
    plan = json.loads(Path(tmp_path, "run", "plan.json").read_text())
    assert r.status == "fixed" and sum(1 for n in plan["nodes"] if n["kind"] == "edit") == 1


def test_cochange_questions_name_files_history_pairs_with_the_plan(tmp_path):
    import subprocess

    from pca.plan.graph import Node, Plan
    from pca.plan.loopstep import cochange_questions
    repo = tmp_path / "r"
    repo.mkdir()

    def git(*a):
        subprocess.run(["git", "-C", str(repo), *a], check=True, capture_output=True)

    git("init", "-q")
    git("config", "user.email", "t@example.com")
    git("config", "user.name", "t")
    (repo / "tests").mkdir()
    for k in range(2):  # a.py and b.py change together twice, and so does a test (never suggested)
        (repo / "a.py").write_text(f"x = {k}\n")
        (repo / "b.py").write_text(f"y = {k}\n")
        (repo / "tests" / "test_a.py").write_text(f"z = {k}\n")
        git("add", "-A")
        git("commit", "-qm", f"c{k}")
    plan = Plan({"kind": "fix"}, [Node("n01", "edit", "a.py", "x", 1, 1, "t"), Node("check", "check", deps=("n01",))])
    qs = cochange_questions(str(repo), plan, db_path=str(tmp_path / "i.sqlite"))
    assert qs == ["a.py usually changes together with b.py (2 commits): should they change too?"]


def _summary(repo, status="finished"):
    text = Path(repo, "pkg/calc.py").read_text()
    return SimpleNamespace(status=status, files={"pkg/calc.py": text.replace("- 1", "- 2")}, done=["n1"], detail="")


def test_a_fixed_run_records_the_start_hashes_as_preimages(repo, baseline, tmp_path):
    import hashlib
    start_hash = hashlib.sha256(Path(repo, "pkg/calc.py").read_bytes()).hexdigest()
    run = str(tmp_path / "run")
    assert fix_with_plan(repo, SELECTOR, FIX, FakeVerifier(baseline), run).status == "fixed"
    assert json.loads(Path(run, "final.json").read_text())["preimages"] == {"pkg/calc.py": start_hash}
    assert json.loads(Path(run, "preimages-start.json").read_text())["pkg/calc.py"] == start_hash


def test_snapshot_is_taken_once_and_read_back_on_resume(repo, tmp_path):
    run = str(tmp_path / "run")
    os.makedirs(run)
    first = snapshot_preimages(repo, run)
    Path(repo, "pkg/calc.py").write_text("changed = 1\n")
    assert snapshot_preimages(repo, run) == first


def test_a_file_edited_during_the_run_is_refused_at_finish(repo, tmp_path):
    run = str(tmp_path / "run")
    os.makedirs(run)
    start = snapshot_preimages(repo, run)
    summary = _summary(repo)
    Path(repo, "pkg/calc.py").write_text("# the user edited this\n")
    status, detail = finish_run(run, repo, SELECTOR, summary, start)
    assert status == "refused" and "pkg/calc.py changed since the run started" in detail
    assert not os.path.exists(os.path.join(run, "final.diff"))
    assert json.loads(Path(run, "state.json").read_text())["status"] == "refused"


def test_finish_run_exhausted_and_fixed(repo, tmp_path):
    run = str(tmp_path / "run")
    os.makedirs(run)
    start = snapshot_preimages(repo, run)
    assert finish_run(run, repo, SELECTOR, _summary(repo, "failed"), start)[0] == "exhausted"
    assert finish_run(run, repo, SELECTOR, _summary(repo), start)[0] == "fixed"
    assert os.path.exists(os.path.join(run, "final.diff"))


def test_an_unusable_suite_baseline_turns_the_suite_check_off(repo, baseline, tmp_path):
    from pca.sandbox.verify import Report
    inner = FakeVerifier(baseline)
    suite = ["--the-suite"]

    def verifier(patch, sel):
        if list(sel) == suite:
            return Report(status="timeout", applied=True)
        return inner(patch, sel)

    run = str(tmp_path / "run")
    r = fix_with_plan(repo, SELECTOR, FIX, verifier, run, suite=suite)
    assert r.status == "fixed"
    assert json.loads(Path(run, "state.json").read_text())["suite_check"] == "off: baseline timeout"
    assert usable_suite_base(Report(status="fail", applied=True)) and not usable_suite_base(Report(status="timeout", applied=True))
