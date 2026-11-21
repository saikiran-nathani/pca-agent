"""The loop's control flow, with a scripted model and a fake verifier.

The fake verifier is honest about one thing that matters: it returns the failure pytest really
produced for the fixture until the patch contains the real fix. No model and no container here —
the live run is recorded in results/06-the-loop.md.
"""

from __future__ import annotations

import hashlib
import json
import os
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
        assert selector == SELECTOR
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
    assert "YOUR LAST ANSWER WAS NOT USABLE" in second and "PREVIOUS ATTEMPTS" in second


def test_the_prompt_carries_the_failure_and_the_raising_span(repo, baseline, tmp_path):
    run = str(tmp_path / "run")
    fix(repo, SELECTOR, scripted(FIX_ANSWER), FakeVerifier(baseline), run)
    p = Path(os.path.join(run, "attempt-01", "prompt.txt")).read_text()
    assert "FAILING: tests.test_calc::test_total" in p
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


def test_the_same_failed_patch_twice_stops_the_run(repo, baseline, tmp_path):
    v = FakeVerifier(baseline)
    r = fix(repo, SELECTOR, scripted(WRONG_ANSWER, WRONG_ANSWER, WRONG_ANSWER, FIX_ANSWER), v, str(tmp_path / "run"))
    assert r.status == "no_progress"
    assert [a.status for a in r.attempts] == ["fail", "repeat", "repeat"]
    assert len(v.calls) == 2  # repeats are caught on the host, never re-verified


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
