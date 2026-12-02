"""Tests for the model ladder."""

from __future__ import annotations

import json
import os

import pytest

from pca.agent.loop import Attempt, FixResult
from pca.plan.ladder import fix_on_ladder, rung_dir

RUNGS = ["qwen2.5-coder:1.5b", "qwen2.5-coder:7b"]


def fr(status, attempts=None):
    return FixResult(status=status, run_dir="x", attempts=attempts or [])


def make_clock():
    vals = iter([0, 10, 10, 25, 25, 40, 40, 55])
    return lambda: next(vals)


def run(tmp_path, rungs, results, resume=False):
    calls = []
    it = iter(results)

    def run_one(repo, selector, propose, verifier, d, **kw):
        calls.append({"d": d, "resume": kw["resume"], "propose": propose})
        return next(it)

    out = fix_on_ladder(
        "repo",
        "sel",
        rungs,
        lambda m: f"propose-{m}",
        None,
        str(tmp_path / "run"),
        resume=resume,
        run_one=run_one,
        clock=make_clock(),
    )
    return out, calls


def test_first_rung_fixes(tmp_path):
    out, calls = run(tmp_path, RUNGS, [fr("fixed")])
    assert len(calls) == 1
    assert out.fixed_by == RUNGS[0]
    assert out.tried[0]["status"] == "fixed"
    data = json.loads((tmp_path / "run" / "ladder.json").read_text())
    assert data["tried"] == out.tried


def test_escalates_on_exhausted(tmp_path):
    second = fr("fixed")
    out, calls = run(tmp_path, RUNGS, [fr("exhausted"), second])
    base = str(tmp_path / "run")
    assert [c["d"] for c in calls] == [
        os.path.join(base, "rung-1-qwen2.5-coder_1.5b"),
        os.path.join(base, "rung-2-qwen2.5-coder_7b"),
    ]
    assert [c["propose"] for c in calls] == [
        "propose-qwen2.5-coder:1.5b",
        "propose-qwen2.5-coder:7b",
    ]
    assert out.fixed_by == "qwen2.5-coder:7b"
    assert out.result is second


def test_other_ending_stops(tmp_path):
    out, calls = run(tmp_path, RUNGS, [fr("unseeded")])
    assert len(calls) == 1
    assert out.fixed_by is None
    assert out.status == "unseeded"


def test_all_exhausted(tmp_path):
    third = fr("exhausted")
    out, calls = run(tmp_path, ["a", "b", "c"], [fr("exhausted"), fr("exhausted"), third])
    assert len(calls) == 3
    assert out.status == "exhausted"
    assert out.fixed_by is None
    assert out.result is third


def test_rung_dir():
    assert rung_dir("/r", 2, "qwen2.5-coder:7b") == "/r/rung-2-qwen2.5-coder_7b"
    assert rung_dir("/r", 1, "org/model:1b") == "/r/rung-1-org_model_1b"


def test_validation(tmp_path):
    with pytest.raises(ValueError, match="the ladder needs at least one model"):
        run(tmp_path, [], [])
    with pytest.raises(ValueError, match="model 'a' appears twice on the ladder"):
        run(tmp_path, ["a", "a"], [])


def test_resume(tmp_path):
    os.makedirs(rung_dir(str(tmp_path / "run"), 1, RUNGS[0]))
    _, calls = run(tmp_path, RUNGS, [fr("exhausted"), fr("fixed")], resume=True)
    assert [c["resume"] for c in calls] == [True, False]


def test_no_resume(tmp_path):
    os.makedirs(rung_dir(str(tmp_path / "run"), 1, RUNGS[0]))
    _, calls = run(tmp_path, RUNGS, [fr("exhausted"), fr("fixed")], resume=False)
    assert [c["resume"] for c in calls] == [False, False]


def test_seconds_and_calls(tmp_path):
    atts = [Attempt(n=1, status="fail"), Attempt(n=2, status="fail")]
    out, _ = run(tmp_path, RUNGS, [fr("fixed", atts)])
    assert out.tried[0]["seconds"] == 10.0
    assert out.tried[0]["calls"] == 2


def test_ladder_json(tmp_path):
    out, _ = run(tmp_path, RUNGS, [fr("exhausted"), fr("fixed")])
    data = json.loads((tmp_path / "run" / "ladder.json").read_text())
    assert data["rungs"] == RUNGS
    assert data["tried"] == out.tried
    assert data["status"] == "fixed"
    assert data["fixed_by"] == RUNGS[1]
    assert not (tmp_path / "run" / "ladder.json.tmp").exists()


def test_a_loop_that_ran_out_escalates_whatever_the_plan_after_it_said():
    """The loop spent every attempt, then the plan could not place its nodes: a bigger model's loop
    still has a chance. A loop that could not even locate the failure does not escalate."""
    from pca.plan.ladder import escalates
    assert escalates(FixResult("exhausted", "d", []))
    assert escalates(FixResult("unseeded", "d", [], fallback={"loop_status": "exhausted"}))
    assert not escalates(FixResult("unseeded", "d", []))
    assert not escalates(FixResult("fixed", "d", [], fallback={"loop_status": "exhausted"}))
