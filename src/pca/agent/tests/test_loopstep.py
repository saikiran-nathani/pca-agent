import json
import os
from pathlib import Path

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
from pca.plan.loopstep import fix_with_plan, make_step, overlay_diff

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
