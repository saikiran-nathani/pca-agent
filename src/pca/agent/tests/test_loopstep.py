import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from pca.agent import snapshot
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


def plain_receipt(patch: str) -> dict:
    """The producer's part of a receipt (finish_run's `receipt`): the selection, its one target, no suite."""
    return {"producer": "plan", "targets": SELECTOR, "suite_args": None, "tier": 1,
            "checks": [{"kind": "tests", "selector": SELECTOR, "targets": SELECTOR, "status": "ran",
                        "outcome": "pass"}]}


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
    first = snapshot.take(repo, run)
    Path(repo, "pkg/calc.py").write_text("changed = 1\n")
    assert snapshot.take(repo, run) == first


def test_a_file_edited_during_the_run_is_refused_at_finish(repo, tmp_path):
    run = str(tmp_path / "run")
    os.makedirs(run)
    start = snapshot.take(repo, run)
    summary = _summary(repo)
    Path(repo, "pkg/calc.py").write_text("# the user edited this\n")
    status, detail = finish_run(run, repo, SELECTOR, summary, start, receipt=plain_receipt)
    assert status == "refused" and "pkg/calc.py changed since the run started" in detail
    assert not os.path.exists(os.path.join(run, "final.diff"))
    assert json.loads(Path(run, "state.json").read_text())["status"] == "refused"


def test_finish_run_exhausted_and_fixed(repo, tmp_path):
    run = str(tmp_path / "run")
    os.makedirs(run)
    start = snapshot.take(repo, run)
    assert finish_run(run, repo, SELECTOR, _summary(repo, "failed"), start, receipt=plain_receipt)[0] == "exhausted"
    assert finish_run(run, repo, SELECTOR, _summary(repo), start, receipt=plain_receipt)[0] == "fixed"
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


# -- multi-node-fallback (results/15): the plain loop first, the plan only when the loop is exhausted -------------

def plan_only_fixes(prompt, n):
    """Wrong in the plain loop, right once a plan node focuses it: a model only the fallback can use."""
    return (FIX_ANSWER if "FOCUS:" in prompt else WRONG_ANSWER).format(n=span_of_total(prompt))


def test_an_exhausted_loop_falls_back_to_a_plan_in_a_folder_of_its_own(repo, baseline, tmp_path):
    from pca.plan.loopstep import fix_then_plan
    run, before = str(tmp_path / "run"), fingerprint(repo)
    r = fix_then_plan(repo, SELECTOR, plan_only_fixes, FakeVerifier(baseline), run, max_attempts=2)
    plan = os.path.join(run, "plan")
    assert r.status == "fixed" and r.run_dir == plan and FIXED_LINE in r.final_patch
    assert FIXED_LINE in Path(plan, "final.diff").read_text() and not os.path.exists(os.path.join(run, "final.diff"))
    # The loop's own folder is still the loop's, and says where the run went on.
    st = json.loads(Path(run, "state.json").read_text())
    assert st["status"] == "exhausted" and len(st["attempts"]) == 2
    assert st["fallback"] == {"run_dir": plan, "status": "fixed", "detail": r.fallback["plan_detail"], "max_calls": 12}
    f = r.fallback
    assert (f["loop_status"], f["loop_attempts"], f["loop_calls"]) == ("exhausted", 2, 2)
    assert f["plan_max_calls"] == 2 + 6 * 2 - 2 and f["plan_calls"] == 1 and f["plan_status"] == "fixed"
    assert json.loads(Path(plan, "state.json").read_text())["model_calls"] == {"limit": 12, "spent": 1}
    # One attempt list: the loop's two attempts, then the plan's steps numbered on from them.
    assert [a.n for a in r.attempts] == list(range(1, len(r.attempts) + 1)) and len(r.attempts) > 2
    assert fingerprint(repo) == before


def test_a_loop_that_fixes_it_never_plans(repo, baseline, tmp_path):
    from pca.plan.loopstep import fix_then_plan
    run = str(tmp_path / "run")
    r = fix_then_plan(repo, SELECTOR, FIX, FakeVerifier(baseline), run)
    assert r.status == "fixed" and r.run_dir == run and r.fallback is None and len(r.attempts) == 1
    assert not os.path.exists(os.path.join(run, "plan"))
    assert "fallback" not in json.loads(Path(run, "state.json").read_text())


def test_only_an_exhausted_loop_falls_back(repo, baseline, tmp_path):
    from pca.plan.loopstep import fix_then_plan
    from pca.sandbox.verify import Failure, Report
    ok = Report(status="pass", applied=True, passed=1, total=1, fraction=1.0)
    r = fix_then_plan(repo, SELECTOR, lambda p, n: pytest.fail("asked"), lambda patch, sel: ok, str(tmp_path / "a"))
    assert r.status == "already_passing" and r.fallback is None and not os.path.exists(tmp_path / "a" / "plan")
    # A failure the loop cannot locate in the code: the plan would start from the same failure, so it does not run.
    lost = Report(status="fail", applied=True, failed=1, total=1,
                  failures=[Failure(test="x::y", kind="failure", message="boom", text="E   boom")])
    r = fix_then_plan(repo, SELECTOR, lambda p, n: pytest.fail("asked"), lambda patch, sel: lost, str(tmp_path / "b"))
    assert r.status == "unseeded" and r.fallback is None and not os.path.exists(tmp_path / "b" / "plan")


def test_no_budget_left_means_no_plan(repo, baseline, tmp_path):
    from pca.plan.loopstep import fix_then_plan
    run = str(tmp_path / "run")
    r = fix_then_plan(repo, SELECTOR, lambda p, n: WRONG_ANSWER.format(n=span_of_total(p)), FakeVerifier(baseline),
                      run, max_attempts=2, max_nodes=0)  # 2 + 0 x 2 calls, all spent by the loop
    assert r.status == "exhausted" and r.fallback["plan_status"] == "skipped" and r.fallback["plan_max_calls"] == 0
    assert not os.path.exists(os.path.join(run, "plan"))


def test_the_plan_never_makes_more_model_calls_than_its_budget(repo, baseline, tmp_path):
    asked = []

    def wrong(p, n):
        asked.append(n)
        return WRONG_ANSWER.format(n=span_of_total(p))

    run = str(tmp_path / "run")
    r = fix_with_plan(repo, SELECTOR, wrong, FakeVerifier(baseline), run, max_calls=1)
    assert r.status == "exhausted" and len(asked) == 1
    assert any("attempt budget is spent" in a.detail for a in r.attempts)
    assert json.loads(Path(run, "state.json").read_text())["model_calls"] == {"limit": 1, "spent": 1}
    assert "model_calls" not in json.loads(Path(fix_with_plan(repo, SELECTOR, wrong, FakeVerifier(baseline),
                                                              str(tmp_path / "free")).run_dir, "state.json").read_text())


def test_a_killed_plan_cannot_spend_its_budget_twice(repo, baseline, tmp_path):
    run, answered = str(tmp_path / "run"), []

    def killed_on_the_second_call(p, n):
        if answered:
            raise KeyboardInterrupt  # the second call never gets its answer
        answered.append(n)
        return WRONG_ANSWER.format(n=span_of_total(p))

    with pytest.raises(KeyboardInterrupt):
        fix_with_plan(repo, SELECTOR, killed_on_the_second_call, FakeVerifier(baseline), run, max_calls=2)
    after = []

    def wrong(p, n):
        after.append(n)
        return WRONG_ANSWER.format(n=span_of_total(p))

    r = fix_with_plan(repo, SELECTOR, wrong, FakeVerifier(baseline), run, max_calls=2)
    assert r.status == "exhausted" and len(answered) + len(after) == 2  # 1 before the kill, the 1 left after it


def test_a_resumed_fallback_goes_on_with_the_plan_and_never_reruns_the_loop(repo, baseline, tmp_path):
    from pca.plan.loopstep import fix_then_plan
    run, seen = str(tmp_path / "run"), []

    def dies_in_the_plan(p, n):
        seen.append("plan" if "FOCUS:" in p else "loop")
        if seen[-1] == "plan":
            raise KeyboardInterrupt
        return WRONG_ANSWER.format(n=span_of_total(p))

    with pytest.raises(KeyboardInterrupt):
        fix_then_plan(repo, SELECTOR, dies_in_the_plan, FakeVerifier(baseline), run, max_attempts=2)
    assert seen == ["loop", "loop", "plan"]
    assert json.loads(Path(run, "state.json").read_text())["fallback"]["status"] == "running"
    seen.clear()

    def fixes_in_the_plan(p, n):
        seen.append("plan" if "FOCUS:" in p else "loop")
        return plan_only_fixes(p, n)

    r = fix_then_plan(repo, SELECTOR, fixes_in_the_plan, FakeVerifier(baseline), run, max_attempts=2, resume=True)
    assert r.status == "fixed" and seen == ["plan"] and r.fallback["loop_attempts"] == 2
    assert json.loads(Path(run, "state.json").read_text())["fallback"]["status"] == "fixed"


# -- the fallback across a resume (review of 2026-11-30) ----------------------------------------------------

def test_resuming_a_finished_fallback_returns_its_outcome_and_runs_nothing(repo, baseline, tmp_path):
    from pca.plan.loopstep import fix_then_plan
    from pca.sandbox.verify import Report
    run = str(tmp_path / "run")
    first = fix_then_plan(repo, SELECTOR, plan_only_fixes, FakeVerifier(baseline), run, max_attempts=2)
    assert first.status == "fixed"
    # As after `pca promote`: the tests pass now. A second plan would report already_passing over the fix.
    asked: list = []

    def passing(patch, sel):
        asked.append(sel)
        return Report(status="pass", applied=True, passed=1, total=1, fraction=1.0)

    again = fix_then_plan(repo, SELECTOR, lambda p, n: pytest.fail("asked"), passing, run, max_attempts=2, resume=True)
    assert asked == [] and again.status == "fixed" and again.run_dir == first.run_dir
    assert again.final_patch == first.final_patch and again.detail == first.detail
    assert [a.n for a in again.attempts] == [a.n for a in first.attempts]
    assert json.loads(Path(run, "state.json").read_text())["fallback"]["status"] == "fixed"
    assert json.loads(Path(run, "plan", "state.json").read_text())["status"] == "fixed"


def test_resuming_an_exhausted_fallback_runs_nothing_either(repo, baseline, tmp_path):
    from pca.plan.loopstep import fix_then_plan
    run = str(tmp_path / "run")
    wrong = lambda p, n: WRONG_ANSWER.format(n=span_of_total(p))  # noqa: E731
    first = fix_then_plan(repo, SELECTOR, wrong, FakeVerifier(baseline), run, max_attempts=2)
    assert first.status == "exhausted" and first.fallback["plan_status"] == "exhausted"
    v = FakeVerifier(baseline)
    again = fix_then_plan(repo, SELECTOR, lambda p, n: pytest.fail("asked"), v, run, max_attempts=2, resume=True)
    assert v.calls == [] and again.status == "exhausted" and again.detail == first.detail
    assert again.fallback["plan_calls"] == first.fallback["plan_calls"] > 0


def test_counts_and_the_best_partial_patch_survive_a_resume(repo, baseline, tmp_path):
    from pca.agent.tests.test_loop import PARTIAL, ScoringVerifier
    from pca.plan.loopstep import fix_then_plan
    run, plan_answers = str(tmp_path / "run"), []

    def partial_then_dies(p, n):  # the loop's best is 1 of 2; the plan is killed on its second call
        if "FOCUS:" not in p:
            return PARTIAL.format(n=span_of_total(p))
        if plan_answers:
            raise KeyboardInterrupt
        plan_answers.append(n)
        return WRONG_ANSWER.format(n=span_of_total(p))

    with pytest.raises(KeyboardInterrupt):
        fix_then_plan(repo, SELECTOR, partial_then_dies, ScoringVerifier(baseline), run, max_attempts=2)
    r = fix_then_plan(repo, SELECTOR, lambda p, n: WRONG_ANSWER.format(n=span_of_total(p)), ScoringVerifier(baseline),
                      run, max_attempts=2, resume=True)
    assert r.status == "exhausted" and r.best == {"attempt": 1, "passed": 1, "total": 2}
    spent = json.loads(Path(run, "plan", "plan-calls.json").read_text())["spent"]
    # Calls from the disk, not from this process: the loop's 2, and every plan call before and after the kill.
    assert r.fallback["loop_calls"] == 2 and r.fallback["plan_calls"] == spent > 1


def test_a_call_budget_keeps_the_limit_it_started_with(tmp_path):
    from pca.plan.loopstep import CallBudget
    path = str(tmp_path / "plan-calls.json")
    b = CallBudget(path, 3)
    assert json.loads(Path(path).read_text()) == {"limit": 3, "spent": 0}  # pinned before the first call
    b.spend()
    again = CallBudget(path, 10)  # a resume with other arguments cannot buy a bigger budget
    assert (again.limit, again.spent, again.left()) == (3, 1, 2)


def test_a_resumed_fallback_keeps_the_budget_it_started_with(repo, baseline, tmp_path):
    from pca.plan.loopstep import fix_then_plan
    run = str(tmp_path / "run")

    def dies_in_the_plan(p, n):
        if "FOCUS:" in p:
            raise KeyboardInterrupt
        return WRONG_ANSWER.format(n=span_of_total(p))

    with pytest.raises(KeyboardInterrupt):
        fix_then_plan(repo, SELECTOR, dies_in_the_plan, FakeVerifier(baseline), run, max_attempts=2)
    r = fix_then_plan(repo, SELECTOR, plan_only_fixes, FakeVerifier(baseline), run, max_attempts=8, resume=True)
    assert r.status == "fixed" and r.fallback["plan_max_calls"] == 2 + 6 * 2 - 2  # the run's start, not 8 + 12 - 2


def test_an_empty_suite_argument_list_is_the_whole_suite_not_no_check(repo, baseline, tmp_path):
    """Review (2026-12-01): suite=[] (a project with no addopts to carry) skipped the plan's whole-suite
    baseline, while the loop ran it. The plan must ask for the suite with [] as the loop does."""
    seen = []

    class V(FakeVerifier):
        def __call__(self, patch, selector):
            seen.append(selector)
            return super().__call__(patch, selector)

    fix_with_plan(repo, SELECTOR, FIX, V(baseline), str(tmp_path / "run"), suite=[])
    assert [] in seen  # the whole-suite baseline ran, with no extra arguments


# -- one verification rule (FX3: 1a, 2a, 2c) and the fallback's stored settings -----------------------------------


def _check(repo):
    from pca.plan.graph import Node
    from pca.plan.run import StepInput
    fixed = Path(repo, "pkg/calc.py").read_text().replace("    return sum(i.price for i in items) - 1\n", FIXED_LINE)
    return StepInput([Node(id="check", kind="check")], {"pkg/calc.py": fixed}, 2048, 0)


def test_the_check_says_the_suite_does_not_regress_only_after_a_suite_check(repo, baseline):
    from pca.sandbox.verify import Report
    inp = _check(repo)
    res = make_step(repo, SELECTOR, FIX, FakeVerifier(baseline))(inp)
    assert res.ok and "does not regress" not in res.detail and "no whole-suite check ran" in res.detail
    base = Report(status="pass", applied=True, passed=1, total=1)  # what FakeVerifier's whole suite gives once fixed
    res = make_step(repo, SELECTOR, FIX, FakeVerifier(baseline), suite=[], suite_base=base)(inp)
    assert res.ok and res.detail == "the selected tests pass and the suite does not regress"


def test_the_check_needs_each_target_to_pass(repo, baseline):
    from pca.sandbox.verify import Report
    target = baseline.failures[0].test

    def v(patch, sel):
        if patch and "+" + FIXED_LINE in patch:
            return Report(status="pass", applied=True, skipped=1, total=1, outcomes={target: "skipped"})
        return baseline

    res = make_step(repo, SELECTOR, FIX, v)(_check(repo))
    assert not res.ok and f"did not pass: {target} (skipped)" in res.detail


def test_the_check_counts_skipped_suite_tests_as_a_regression(repo, baseline):
    from pca.sandbox.verify import Report
    base = Report(status="pass", applied=True, passed=3, total=3)

    def v(patch, sel):
        if list(sel) == []:
            return Report(status="pass", applied=True, passed=1, skipped=2, total=3)
        return FakeVerifier(baseline)(patch, sel)

    res = make_step(repo, SELECTOR, FIX, v, suite=[], suite_base=base)(_check(repo))
    assert not res.ok and "2 fewer passing (3 before, 1 now)" in res.detail


def test_the_fallback_docstring_states_the_default_budget():
    from pca.plan.loopstep import FALLBACK_NODES, fix_then_plan
    assert FALLBACK_NODES == 3 and "4 + 3 x 2 = 10" in fix_then_plan.__doc__


def test_a_run_killed_in_the_loop_keeps_its_plan_node_count_on_resume(repo, baseline, tmp_path):
    from pca.plan.loopstep import fix_then_plan
    run = str(tmp_path / "run")

    def dies_on_the_second_attempt(p, n):
        if n == 2:
            raise KeyboardInterrupt
        return WRONG_ANSWER.format(n=span_of_total(p))

    with pytest.raises(KeyboardInterrupt):
        fix_then_plan(repo, SELECTOR, dies_on_the_second_attempt, FakeVerifier(baseline), run, max_attempts=2,
                      max_nodes=3)
    r = fix_then_plan(repo, SELECTOR, plan_only_fixes, FakeVerifier(baseline), run, max_attempts=2, max_nodes=6,
                      resume=True)
    assert r.fallback["plan_max_calls"] == 2 + 3 * 2 - 2  # the run's 3 nodes, not this call's 6 (2 + 12 - 2)
    assert json.loads(Path(run, "plan-settings.json").read_text()) == {"max_nodes": 3, "attempts_per_node": 2}


def test_a_resumed_plan_is_planned_with_the_settings_the_run_started_with(repo, baseline, tmp_path, monkeypatch):
    from pca.plan import loopstep
    run = str(tmp_path / "run")

    def dies_on_the_second_attempt(p, n):
        if n == 2:
            raise KeyboardInterrupt
        return WRONG_ANSWER.format(n=span_of_total(p))

    with pytest.raises(KeyboardInterrupt):
        loopstep.fix_then_plan(repo, SELECTOR, dies_on_the_second_attempt, FakeVerifier(baseline), run,
                               max_attempts=2, max_nodes=3, attempts_per_node=2)
    seen = {}
    real = loopstep.fix_with_plan

    def spy(*a, **kw):
        seen.update(max_nodes=kw["max_nodes"], attempts_per_node=kw["attempts_per_node"])
        return real(*a, **kw)

    monkeypatch.setattr(loopstep, "fix_with_plan", spy)
    loopstep.fix_then_plan(repo, SELECTOR, plan_only_fixes, FakeVerifier(baseline), run, max_attempts=2,
                           max_nodes=6, attempts_per_node=5, resume=True)
    assert seen == {"max_nodes": 3, "attempts_per_node": 2}


# -- FX8: a plan saves exactly the bytes it checked (2e), and leaves the suite baseline promote reruns ------------

LIB = (
    "pub fn f() -> i32 {\n"
    "    1\n"
    "}\n"
    "\n"
    "pub fn g() -> i32 {\n"
    "    10\n"
    "}\n"
    "\n"
    "#[cfg(test)]\n"
    "mod tests {\n"
    "    use super::*;\n"
    "\n"
    "    #[test]\n"
    "    fn t() {\n"
    "        assert_eq!(f(), 1);\n"
    "    }\n"
    "}\n"
)
LIB_FIXED = LIB.replace("    10\n", "    11\n")
LIB_NEW_TEST = "    }\n\n    #[test]\n    fn t2() {\n        assert!(true);\n    }\n}\n"


@pytest.fixture
def rust_repo(tmp_path):
    root = tmp_path / "rust_repo"
    (root / "src").mkdir(parents=True)
    (root / "Cargo.toml").write_text('[package]\nname = "x"\nversion = "0.1.0"\n')
    (root / "src" / "lib.rs").write_text(LIB)
    return str(root)


class RustVerifier:
    """Fails with no patch, passes with any patch; records every patch it was sent."""

    def __init__(self):
        self.calls: list[str | None] = []

    def __call__(self, patch, selector):
        from pca.sandbox.verify import Report
        self.calls.append(patch)
        if patch:
            return Report(status="pass", applied=True, passed=1, total=1, fraction=1.0)
        return Report(status="fail", applied=True, failed=1, total=1)


def _scripted_plan_step(monkeypatch, after):
    """One edit node on src/lib.rs, then the check; every answer becomes `after` as the full text of src/lib.rs."""
    import hashlib

    from pca.agent.edits import PatchResult, _diff
    from pca.plan import loopstep
    from pca.plan.graph import Node, Plan
    ctx = SimpleNamespace(seeded=True, chosen=[], text="", tokens=0, detail="")
    plan = Plan(task={"kind": "fix", "selector": ["t"]},
                nodes=[Node(id="n01", kind="edit", path="src/lib.rs", symbol="g", start=5, end=7),
                       Node(id="check", kind="check", deps=("n01",))])
    monkeypatch.setattr(loopstep, "index", lambda *a, **k: None)
    monkeypatch.setattr(loopstep, "build_context", lambda *a, **k: ctx)
    monkeypatch.setattr(loopstep, "plan_fix", lambda *a, **k: plan)
    monkeypatch.setattr(loopstep, "cochange_questions", lambda *a, **k: [])
    monkeypatch.setattr(loopstep, "build_patch", lambda *a, **k: PatchResult(
        ok=True, patch=_diff("src/lib.rs", LIB, after), files=["src/lib.rs"], spans=[1],
        preimages={"src/lib.rs": hashlib.sha256(LIB.encode()).hexdigest()}, after={"src/lib.rs": after}))


def test_a_plan_saves_the_protected_patch_it_checked(rust_repo, tmp_path, monkeypatch):
    import hashlib

    from pca.agent.edits import _diff
    from pca.check.infile import protect
    from pca.lang import for_path
    new = LIB_FIXED.replace("    }\n}\n", LIB_NEW_TEST)  # fixes g() and adds an in-file test
    want, found = protect(rust_repo, _diff("src/lib.rs", LIB, new), for_path)
    assert found and want == _diff("src/lib.rs", LIB, LIB_FIXED)
    _scripted_plan_step(monkeypatch, new)
    v, run = RustVerifier(), str(tmp_path / "run")
    r = fix_with_plan(rust_repo, ["t"], lambda prompt, n: "answer", v, run)
    assert r.status == "fixed" and r.final_patch == want
    assert Path(run, "final.diff").read_text() == want
    assert json.loads(Path(run, "final.json").read_text())["patch_sha256"] == hashlib.sha256(want.encode()).hexdigest()
    assert {p for p in v.calls if p is not None} == {want}  # the step and the check measured it, never the test edit
    assert Path(rust_repo, "src/lib.rs").read_text() == LIB  # nothing written outside the run folder


def test_a_plan_step_that_only_changes_in_file_tests_is_refused_unverified(rust_repo, monkeypatch):
    from pca.plan.graph import Node
    from pca.plan.run import StepInput
    _scripted_plan_step(monkeypatch, LIB.replace("assert_eq!(f(), 1)", "assert_eq!(f(), 2)"))
    v = RustVerifier()
    step = make_step(rust_repo, ["t"], lambda prompt, n: "answer", v, attempts_per_node=1)
    res = step(StepInput([Node(id="n01", kind="edit", path="src/lib.rs", symbol="g", start=5, end=7)], {}, 2048, 0))
    assert res.ok and res.files == {} and v.calls == [None]
    assert "the patch changed only test code, which is kept as in the repository" in res.detail


def test_a_plan_run_leaves_the_suite_baseline_promote_reruns(repo, baseline, tmp_path):
    from pca.agent import promote as P
    from pca.sandbox.verify import Report
    run = str(tmp_path / "run")
    r = fix_with_plan(repo, SELECTOR, FIX, FakeVerifier(baseline), run, suite=[])
    assert r.status == "fixed"
    assert json.loads(Path(run, "suite-baseline.json").read_text()) == json.loads(json.dumps(baseline.to_dict()))
    calls = []
    passing = Report(status="pass", applied=True, passed=1, total=1, fraction=1.0)

    def real(patch, sel):
        calls.append((patch, list(sel)))
        return passing

    p = P.promote(run, verifier=real)
    assert p.status == "verified" and calls == [(None, SELECTOR), (None, [])]


def test_a_plan_run_reads_back_its_suite_baseline_instead_of_running_it_again(repo, baseline, tmp_path):
    seen = []

    class V(FakeVerifier):
        def __call__(self, patch, selector):
            seen.append((patch, list(selector)))
            return super().__call__(patch, selector)

    run = str(tmp_path / "run")
    os.makedirs(run)
    Path(run, "suite-baseline.json").write_text(json.dumps(baseline.to_dict()))
    assert fix_with_plan(repo, SELECTOR, FIX, V(baseline), run, suite=[]).status == "fixed"
    assert (None, []) not in seen  # the whole-suite baseline the run already has is not measured again


def test_the_check_reruns_a_newly_failing_suite_test_once_before_refusing(repo, baseline):
    """FX10 (SK 2026-12-05): a suite test that fails once and passes on its rerun is flaky, not a regression."""
    from pca.sandbox.verify import Failure, Report
    flaky, flaky_id = "tests.test_calc::test_flaky", "tests/test_calc.py::test_flaky"
    base = Report(status="pass", applied=True, passed=2, total=2, outcomes={"t::ok": "passed", flaky: "passed"})
    full = Report(status="fail", applied=True, passed=1, failed=1, total=2,
                  failures=[Failure(test=flaky, kind="failure", message="", text="")],
                  outcomes={"t::ok": "passed", flaky: "failed"})

    def verifier(rerun: str):
        calls: list = []

        def v(patch, sel):
            calls.append(list(sel))
            if list(sel) == []:
                return full
            if list(sel) == [flaky_id]:
                return Report(status="pass" if rerun == "passed" else "fail", applied=True, total=1,
                              outcomes={flaky: rerun})
            return FakeVerifier(baseline)(patch, sel)
        return v, calls

    v, calls = verifier("passed")
    reports: dict = {}
    res = make_step(repo, SELECTOR, FIX, v, suite=[], suite_base=base, reports=reports)(_check(repo))
    assert res.ok and f"1 flaky (passed on a rerun): {flaky}" in res.detail and "does not regress" in res.detail
    assert reports["flaky"] == [flaky] and calls.count([flaky_id]) == 1
    v, calls = verifier("failed")
    res = make_step(repo, SELECTOR, FIX, v, suite=[], suite_base=base)(_check(repo))
    assert not res.ok and f"1 newly failing: {flaky}" in res.detail and calls.count([flaky_id]) == 1


def test_a_refused_second_finish_keeps_the_first_diff(repo, tmp_path):
    """Phase 11 fix F3 (P4): receipt.write refuses a receipt for a different patch (D6); final.diff must still be
    the diff final.json names, not the refused one."""
    from pca.agent import receipt as R
    run = str(tmp_path / "run")
    os.makedirs(run)
    start = snapshot.take(repo, run)
    assert finish_run(run, repo, SELECTOR, _summary(repo), start, receipt=plain_receipt)[0] == "fixed"
    first = Path(run, "final.diff").read_text()
    text = Path(repo, "pkg/calc.py").read_text()
    other = SimpleNamespace(status="finished", files={"pkg/calc.py": text.replace("- 1", "- 3")}, done=["n1"],
                            detail="")
    with pytest.raises(R.ReceiptError):
        finish_run(run, repo, SELECTOR, other, start, receipt=plain_receipt)
    assert Path(run, "final.diff").read_text() == first
