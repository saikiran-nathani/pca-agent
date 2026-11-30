"""The loop's control flow, with a scripted model and a fake verifier.

The fake verifier is honest about one thing that matters: it returns the failure pytest really
produced for the fixture until the patch contains the real fix. No model and no container here —
the live run is recorded in results/06-the-loop.md.
"""

from __future__ import annotations

import hashlib
import json
import os
from dataclasses import replace as _replace
from pathlib import Path

import pytest

from pca.agent.loop import fix
from pca.agent.tests.conftest import FIXED_LINE, SELECTOR
from pca.sandbox.verify import Report

FIX_ANSWER = 'EDIT {n}\n```python\ndef total(items):\n    """Sum of item prices."""\n' + FIXED_LINE + "```\n"
WRONG_ANSWER = 'EDIT {n}\n```python\ndef total(items):\n    """Sum of item prices."""\n    return sum(i.price for i in items) + 1\n```\n'


def fingerprint(root):
    h = hashlib.sha256()
    for d, _, fs in sorted(os.walk(root)):
        for f in sorted(fs):
            p = os.path.join(d, f)
            h.update(p.encode())
            h.update(Path(p).read_bytes())
    return h.hexdigest()


class FakeVerifier:
    def __init__(self, baseline: Report):
        self.baseline = baseline
        self.calls: list[str | None] = []

    def __call__(self, patch, selector):
        # The selected test, or the whole-suite regression check (any other selector).
        self.calls.append(patch)
        if patch and "+" + FIXED_LINE in patch:
            return Report(status="pass", applied=True, passed=1, total=1, fraction=1.0)
        return self.baseline


def span_of_total(prompt: str) -> int:
    line = next(ln for ln in prompt.splitlines() if ln.startswith("[") and " total  (" in ln)
    return int(line[1:3])


def scripted(*answers):
    """A model that gives the n-th answer on attempt n. '{n}' is filled with total()'s span id."""
    def propose(prompt, n):
        return answers[n - 1].format(n=span_of_total(prompt))
    return propose


def test_fixed_after_a_refused_attempt_and_everything_is_on_disk(repo, baseline, tmp_path):
    before = fingerprint(repo)
    v = FakeVerifier(baseline)
    run = str(tmp_path / "run")
    r = fix(repo, SELECTOR, scripted("I think it is fine.", FIX_ANSWER), v, run)
    assert r.status == "fixed" and len(r.attempts) == 2
    assert r.attempts[0].status == "refused" and "no EDIT blocks" in r.attempts[0].detail
    assert len(v.calls) == 2  # baseline + one real attempt: the refusal cost no container run
    assert "+" + FIXED_LINE in r.final_patch
    for f in ("state.json", "baseline.json", "final.diff", "attempt-01/prompt.txt", "attempt-01/answer.txt",
              "attempt-02/patch.diff", "attempt-02/report.json", "attempt-02/context.json"):
        assert os.path.exists(os.path.join(run, f)), f
    assert json.loads(Path(os.path.join(run, "state.json")).read_text())["status"] == "fixed"
    assert fingerprint(repo) == before, "the loop wrote to the repository"


def test_the_refusal_is_fed_back_into_the_next_prompt(repo, baseline, tmp_path):
    run = str(tmp_path / "run")
    fix(repo, SELECTOR, scripted("no idea", FIX_ANSWER), FakeVerifier(baseline), run)
    second = Path(os.path.join(run, "attempt-02", "prompt.txt")).read_text()
    assert "ABOUT YOUR LAST ANSWER: it was refused: no EDIT blocks" in second and "PREVIOUS ATTEMPTS" in second


def test_the_prompt_carries_the_failure_and_the_raising_span(repo, baseline, tmp_path):
    run = str(tmp_path / "run")
    fix(repo, SELECTOR, scripted(FIX_ANSWER), FakeVerifier(baseline), run)
    p = Path(os.path.join(run, "attempt-01", "prompt.txt")).read_text()
    assert "FAILING: 1 of 1 selected tests" in p
    assert "- tests.test_calc::test_total: AssertionError" in p
    assert "return sum(i.price for i in items) - 1" in p
    assert "def describe" not in p or "called by" in p  # describe is never on the failing path


def test_already_passing_stops_before_asking_the_model(repo, tmp_path):
    passing = Report(status="pass", applied=True, passed=1, total=1, fraction=1.0)
    r = fix(repo, SELECTOR, lambda p, n: pytest.fail("model was asked"), lambda patch, sel: passing, str(tmp_path / "run"))
    assert r.status == "already_passing" and r.attempts == []


def test_no_tests_is_not_a_fixable_failure(repo, tmp_path):
    nothing = Report(status="no_tests", applied=True, detail="the selector matched no tests")
    r = fix(repo, SELECTOR, lambda p, n: pytest.fail("model was asked"), lambda patch, sel: nothing, str(tmp_path / "run"))
    assert r.status == "no_tests"


def test_repeats_are_never_reverified_and_do_not_end_the_run(repo, baseline, tmp_path):
    # The last attempts run hottest and are the likeliest to differ: an early stop on repeats threw
    # exactly those away (results/11). Repeats still cost the attempt and are never re-verified.
    v = FakeVerifier(baseline)
    r = fix(repo, SELECTOR, scripted(WRONG_ANSWER, WRONG_ANSWER, WRONG_ANSWER, FIX_ANSWER), v, str(tmp_path / "run"))
    assert r.status == "fixed"
    assert [a.status for a in r.attempts] == ["fail", "repeat", "repeat", "pass"]
    assert len(v.calls) == 3  # baseline, attempt 1, attempt 4: the repeats never reached the verifier


def test_attempts_are_bounded(repo, baseline, tmp_path):
    r = fix(repo, SELECTOR, scripted(*["nothing useful"] * 3), FakeVerifier(baseline), str(tmp_path / "run"), max_attempts=3)
    assert r.status == "exhausted" and len(r.attempts) == 3


def test_an_interrupted_run_resumes_where_it_stopped(repo, baseline, tmp_path):
    run = str(tmp_path / "run")
    v = FakeVerifier(baseline)

    def dies_on_two(prompt, n):
        if n == 2:
            raise KeyboardInterrupt
        return WRONG_ANSWER.format(n=span_of_total(prompt))

    with pytest.raises(KeyboardInterrupt):
        fix(repo, SELECTOR, dies_on_two, v, run)
    assert json.loads(Path(os.path.join(run, "state.json")).read_text())["status"] == "running"

    r = fix(repo, SELECTOR, scripted(None, FIX_ANSWER), v, run, resume=True)
    assert r.status == "fixed" and [a.n for a in r.attempts] == [1, 2]
    assert v.calls.count(None) == 1  # the baseline was not re-run on resume


def test_resuming_a_finished_run_returns_its_result(repo, baseline, tmp_path):
    run = str(tmp_path / "run")
    fix(repo, SELECTOR, scripted(FIX_ANSWER), FakeVerifier(baseline), run)
    r = fix(repo, SELECTOR, lambda p, n: pytest.fail("model was asked"), lambda *a: pytest.fail("verified"), run, resume=True)
    assert r.status == "fixed" and "+" + FIXED_LINE in r.final_patch


def test_a_failure_that_points_nowhere_is_unseeded(repo, tmp_path):
    foreign = Report(status="fail", applied=True, failed=1, total=1, failures=[])
    r = fix(repo, SELECTOR, lambda p, n: pytest.fail("model was asked"), lambda patch, sel: foreign, str(tmp_path / "run"))
    assert r.status == "unseeded"


def test_a_truncated_answer_is_reported_as_truncated_not_as_a_syntax_error(repo, baseline, tmp_path):
    from pca.model.client import Completion

    def cut_off(prompt, n):
        n_total = span_of_total(prompt)
        return Completion(text=f"EDIT {n_total}\n```python\ndef total(items):\n    return sum(i.pr", stop="length")

    r = fix(repo, SELECTOR, cut_off, FakeVerifier(baseline), str(tmp_path / "run"), max_attempts=1)
    assert r.attempts[0].status == "refused" and "cut off at the output limit" in r.attempts[0].detail


# -- the best patch so far is kept and built on (results/11) -------------------------------------


PARTIAL = 'EDIT {n}\n```python\ndef total(items):\n    """Sum of item prices."""\n    return sum(i.price for i in items) - 0  # partial\n```\n'


class ScoringVerifier:
    """Two selected tests. Baseline 0/2; the partial edit 1/2; '+ 1' 0/2 (and breaks the first); the fix 2/2."""

    def __init__(self, baseline: Report):
        real = baseline.failures[0]
        self.f1 = real
        self.f2 = _replace(real, test="tests.test_calc::test_total_twice")
        self.calls: list[str | None] = []

    def report(self, failures):
        return Report(status="fail", applied=True, passed=2 - len(failures), failed=len(failures),
                      total=2, failures=list(failures))

    def __call__(self, patch, selector):
        self.calls.append(patch)
        if patch and "+" + FIXED_LINE in patch:
            return Report(status="pass", applied=True, passed=2, total=2, fraction=1.0)
        if patch and "- 0  # partial" in patch:
            return self.report([self.f2])
        return self.report([self.f1, self.f2])


def test_a_partial_fix_is_kept_and_the_next_attempt_builds_on_it(repo, baseline, tmp_path):
    before = fingerprint(repo)
    run = str(tmp_path / "run")
    r = fix(repo, SELECTOR, scripted(PARTIAL, FIX_ANSWER), ScoringVerifier(baseline), run)
    assert r.status == "fixed" and r.attempts[0].kept and r.attempts[0].passed == 1
    second = Path(run, "attempt-02", "prompt.txt").read_text()
    assert "PROGRESS: the code below already includes your best patch so far (attempt 1: 1 of 2" in second
    assert "- 0  # partial" in second  # the model sees the improved code, not the original
    # The final diff is cumulative against the ORIGINAL repository: "- 1" gone, the fix in, no "- 0".
    assert "-    return sum(i.price for i in items) - 1" in r.final_patch
    assert "+" + FIXED_LINE in r.final_patch and "- 0" not in r.final_patch
    pre = json.loads(Path(run, "final.json").read_text())["preimages"]["pkg/calc.py"]
    assert pre == hashlib.sha256(Path(repo, "pkg/calc.py").read_bytes()).hexdigest()
    assert fingerprint(repo) == before


def test_a_worse_attempt_is_discarded_and_what_it_broke_is_said(repo, baseline, tmp_path):
    worse = WRONG_ANSWER
    run = str(tmp_path / "run")
    r = fix(repo, SELECTOR, scripted(PARTIAL, worse, FIX_ANSWER), ScoringVerifier(baseline), run)
    assert r.status == "fixed" and [a.kept for a in r.attempts] == [True, False, False]
    third = Path(run, "attempt-03", "prompt.txt").read_text()
    assert "- 0  # partial" in third  # still built on the best, not on the worse attempt
    assert "no better than the best so far (1)" in third
    assert "It broke tests that were passing: tests.test_calc::test_total" in third


def test_every_failing_case_is_listed(repo, baseline, tmp_path):
    run = str(tmp_path / "run")
    fix(repo, SELECTOR, scripted(FIX_ANSWER), ScoringVerifier(baseline), run)
    p = Path(run, "attempt-01", "prompt.txt").read_text()
    assert "FAILING: 2 of 2 selected tests" in p
    assert "- tests.test_calc::test_total: " in p and "- tests.test_calc::test_total_twice: " in p
    assert "FIRST FAILURE IN DETAIL:" in p


def test_an_unfixed_run_still_reports_its_best_partial_patch(repo, baseline, tmp_path):
    run = str(tmp_path / "run")
    r = fix(repo, SELECTOR, scripted(PARTIAL, "no idea"), ScoringVerifier(baseline), run, max_attempts=2)
    assert r.status == "exhausted" and r.best == {"attempt": 1, "passed": 1, "total": 2}
    assert "- 0  # partial" in Path(run, "best.diff").read_text()
    assert json.loads(Path(run, "state.json").read_text())["best"]["attempt"] == 1


def test_resume_restores_the_best_patch(repo, baseline, tmp_path):
    run = str(tmp_path / "run")
    v = ScoringVerifier(baseline)

    def dies_on_two(prompt, n):
        if n == 2:
            raise KeyboardInterrupt
        return PARTIAL.format(n=span_of_total(prompt))

    with pytest.raises(KeyboardInterrupt):
        fix(repo, SELECTOR, dies_on_two, v, run)
    r = fix(repo, SELECTOR, scripted(None, FIX_ANSWER), v, run, resume=True)
    assert r.status == "fixed" and v.calls.count(None) == 1
    assert "- 0  # partial" in Path(run, "attempt-02", "prompt.txt").read_text()


# -- "fixed" means the whole suite (results/11) ------------------------------------------------

REGRESS = 'EDIT {n}\n```python\ndef total(items):\n    """Sum of item prices."""\n    return sum(i.price for i in items)  # regress\n```\n'
SUITE = ["--whole-suite"]


class SuiteVerifier:
    """Selected test: REGRESS and FIX both pass it. Whole suite: REGRESS breaks another test."""

    def __init__(self, baseline: Report, pre_existing: bool = False, suite_status: str = "fail"):
        self.f1 = baseline.failures[0]
        self.other = _replace(self.f1, test="tests.test_other::test_describe", message="AssertionError: broken by the patch")
        self.old = _replace(self.f1, test="tests.test_other::test_already_broken", message="AssertionError: old")
        self.pre_existing = pre_existing
        self.suite_status = suite_status
        self.selectors: list = []

    def __call__(self, patch, selector):
        self.selectors.append(selector)
        fixed_like = patch and ("+" + FIXED_LINE in patch or "# regress" in patch)
        if selector == SUITE:
            old = [self.old] if self.pre_existing else []
            if patch is None:
                return Report(status=self.suite_status, applied=True, passed=5, failed=1 + len(old), total=6 + len(old),
                              failures=[self.f1, *old])
            if "# regress" in patch:
                return Report(status="fail", applied=True, passed=5, failed=1 + len(old), total=6 + len(old),
                              failures=[self.other, *old])
            if fixed_like:
                status = "fail" if old else "pass"
                return Report(status=status, applied=True, passed=6, failed=len(old), total=6 + len(old), failures=old)
        if fixed_like:
            return Report(status="pass", applied=True, passed=1, total=1, fraction=1.0)
        return Report(status="fail", applied=True, failed=1, total=1, failures=[self.f1])


def test_a_patch_that_breaks_another_test_is_regressed_not_fixed(repo, baseline, tmp_path):
    run = str(tmp_path / "run")
    r = fix(repo, SELECTOR, scripted(REGRESS, FIX_ANSWER), SuiteVerifier(baseline), run, suite=SUITE)
    assert [a.status for a in r.attempts] == ["regressed", "pass"] and r.status == "fixed"
    assert "breaks 1 test(s) that passed before: tests.test_other::test_describe" in r.attempts[0].detail
    second = Path(run, "attempt-02", "prompt.txt").read_text()
    assert "broke" in second and "tests.test_other::test_describe" in second
    assert "# regress" not in second  # described in words, never shown: models copy what they see
    assert "# regress" not in r.final_patch


def test_failures_that_existed_before_any_patch_are_not_regressions(repo, baseline, tmp_path):
    r = fix(repo, SELECTOR, scripted(FIX_ANSWER), SuiteVerifier(baseline, pre_existing=True),
            str(tmp_path / "run"), suite=SUITE)
    assert r.status == "fixed"  # test_already_broken fails before and after: not this patch's doing


def test_an_unusable_suite_baseline_turns_the_check_off_and_says_so(repo, baseline, tmp_path):
    run = str(tmp_path / "run")
    logs: list[str] = []
    r = fix(repo, SELECTOR, scripted(FIX_ANSWER), SuiteVerifier(baseline, suite_status="timeout"), run,
            suite=SUITE, log=logs.append)
    assert r.status == "fixed"
    assert any("regression check is OFF" in m for m in logs)
    assert json.loads(Path(run, "state.json").read_text())["suite_check"].startswith("off:")


def test_without_a_suite_only_the_selected_tests_run(repo, baseline, tmp_path):
    v = SuiteVerifier(baseline)
    r = fix(repo, SELECTOR, scripted(REGRESS), v, str(tmp_path / "run"))
    assert r.status == "fixed" and SUITE not in v.selectors  # the old behaviour, when asked for


def test_a_discarded_patch_is_described_but_never_shown(repo, baseline, tmp_path):
    run = str(tmp_path / "run")
    fix(repo, SELECTOR, scripted(PARTIAL, WRONG_ANSWER, FIX_ANSWER), ScoringVerifier(baseline), run)
    third = Path(run, "attempt-03", "prompt.txt").read_text()
    # Measured: shown the failed diff, qwen2.5-coder:32b copied it byte for byte (results/11).
    assert "no better than the best so far" in third and "items) + 1" not in third


def test_a_prompt_too_long_for_the_window_is_retried_with_half_the_context(repo, baseline, tmp_path):
    from pca.model.client import PromptTooLong
    calls = []

    def propose(prompt, n):
        calls.append(len(prompt))
        if len(calls) == 1:
            raise PromptTooLong("need 9000 tokens, window 8192")
        return FIX_ANSWER.format(n=span_of_total(prompt))

    run = tmp_path / "run"
    r = fix(repo, SELECTOR, propose, FakeVerifier(baseline), str(run), budget=2048)
    assert r.status == "fixed" and len(calls) == 2
    assert json.loads((run / "attempt-01" / "context.json").read_text())["budget"] == 1024  # halved


def test_a_prompt_that_never_fits_is_a_refusal_not_the_end_of_the_run(repo, baseline, tmp_path):
    from pca.model.client import PromptTooLong

    def propose(prompt, n):
        if n == 1:
            raise PromptTooLong("far too long")
        return FIX_ANSWER.format(n=span_of_total(prompt))

    r = fix(repo, SELECTOR, propose, FakeVerifier(baseline), str(tmp_path / "run"))
    assert [a.status for a in r.attempts] == ["refused", "pass"] and "window" in r.attempts[0].detail


def test_the_scratch_copy_path_never_reaches_the_prompt():
    # verify() runs each check in a fresh /tmp/pca-verify-<random>/repo; a failure message that quotes a
    # path carried that random name into the prompt, so the same code gave two runs different prompts
    # (humanize 9627694 diverged at attempt 2, results/13).
    from pca.agent.loop import _failure_text
    from pca.sandbox.verify import Failure
    msg = "AssertionError: assert '/tmp/pca-verify-j2uio5nn/repo/src/humanize/locale' is None"
    r = Report(status="fail", applied=True, failed=1, total=1,
               failures=[Failure("t::x", "failure", msg, "tests/t.py:3: in x\n    " + msg)])
    text = _failure_text(r)
    assert "pca-verify" not in text and "'src/humanize/locale' is None" in text
    other = Report(status="fail", applied=True, failed=1, total=1,
                   failures=[Failure("t::x", "failure", msg.replace("j2uio5nn", "5sxjpb70"), "x")])
    assert _failure_text(other).splitlines()[1] == text.splitlines()[1]  # identical across runs
