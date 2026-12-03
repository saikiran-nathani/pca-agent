"""Check tiers (D3, D12, D33): computed from evidence, counted only when verified, on every surface."""

from __future__ import annotations

import hashlib
import io
import json
import os
from pathlib import Path

import pytest

from pca import cli
from pca.agent.loop import FixResult, fix
from pca.agent.tests.conftest import SELECTOR, baseline, repo  # noqa: F401  (pytest fixtures)
from pca.agent.tests.test_loop import (
    FIX_ANSWER,
    WRONG_ANSWER,
    FakeVerifier,
    fingerprint,
    scripted,
    span_of_total,
)
from pca.board import leaderboard as lb
from pca.eval import store
from pca.lang import tiers
from pca.plan.loopstep import fix_then_plan


def plan_only_fixes(prompt, n):
    """Wrong in the plain loop, right once a plan node focuses it (copied from test_loopstep.py)."""
    return (FIX_ANSWER if "FOCUS:" in prompt else WRONG_ANSWER).format(n=span_of_total(prompt))


def ev(**kw) -> dict:
    """Evidence for one existing test that failed before and passes after; override any key."""
    e = {"status": "fixed", "target": ["t::a"], "target_origin": "existing",
         "before": {"t::a": "fail"}, "after": {"t::a": "pass"}, "static": None, "patch_sha256": "ab" * 32}
    e.update(kw)
    return e


STATIC = {"status": "fixed", "target": [], "target_origin": "existing", "before": {}, "after": {},
          "static": {"passed": True, "ran": ["tsc", "eslint"]}, "patch_sha256": "cd" * 32}
NOTHING = {"status": "fixed", "target": [], "target_origin": "existing", "before": {}, "after": {},
           "static": None, "patch_sha256": ""}


def test_existing_tests_failing_before_and_passing_after_is_tier_1():
    assert tiers.tier_of(ev()) == 1
    assert tiers.checked_by_of(ev()) == "1 existing test(s), failing before and passing after: t::a"


def test_an_approved_new_test_needs_its_fail_before():
    assert tiers.tier_of(ev(target_origin="approved")) == 2
    assert tiers.tier_of(ev(target_origin="approved", before={})) == 4
    assert tiers.tier_of(ev(target_origin="approved", before={"t::a": "pass"})) == 4


def test_static_checks_only_is_tier_3_and_nothing_is_tier_4():
    assert tiers.tier_of(STATIC) == 3
    assert tiers.tier_of({**STATIC, "static": {"passed": True, "ran": []}}) == 4
    assert tiers.tier_of({**STATIC, "static": {"passed": False, "ran": ["tsc"]}}) == 4
    assert tiers.tier_of(NOTHING) == 4
    assert tiers.tier_of({}) == 4
    assert tiers.tier_of(None) == 4
    assert tiers.checked_by_of(STATIC) == "static checks only: tsc, eslint"


def test_a_target_that_does_not_pass_after_is_not_tier_1():
    assert tiers.tier_of(ev(after={"t::a": "fail"})) == 4
    two = ev(target=["t::a", "t::b"], before={"t::a": "fail", "t::b": "fail"},
             after={"t::a": "pass", "t::b": "absent"})
    assert tiers.tier_of(two) == 4
    assert tiers.tier_of(ev(status="exhausted")) == 4


def test_regression_is_not_read_by_the_tier():
    assert tiers.tier_of(ev(regression={"checked": True, "regressed_attempts": [1]})) == 1


def test_counts_tiers_1_3_4():
    recs = [{"status": "fixed", "evidence": ev()}, {"status": "fixed", "evidence": STATIC},
            {"status": "fixed", "evidence": NOTHING}]
    assert tiers.counts(recs) == {"total": 3, "fixed": 2, "unverified": 1}
    assert tiers.counts([]) == {"total": 0, "fixed": 0, "unverified": 0}


def test_labels():
    assert tiers.label(1) == "tier 1 (existing tests)"
    assert tiers.label(2) == "tier 2 (approved new test, failing before and passing after)"
    assert tiers.label(3) == "tier 3 (build, type check and lint only)"
    assert tiers.label(4) == "unverified"


def test_a_verified_legacy_fix_a_failure_and_an_unknown_record_together():
    recs = [{"kind": "model", "item": "a", "status": "fixed"},
            {"kind": "model", "item": "b", "status": "exhausted"},
            {"kind": "manual", "item": "c", "status": "fixed"}]
    assert [tiers.tier_for_record(r) for r in recs] == [1, 4, 4]
    assert tiers.counts(recs) == {"total": 3, "fixed": 1, "unverified": 1}


def test_legacy_board_and_oracle_rows():
    assert tiers.tier_for_record({"kind": "rival", "fixed": True}) == 1
    assert tiers.tier_for_record({"kind": "rival", "fixed": False}) == 4
    assert tiers.tier_for_record({"kind": "oracle", "status": "fixed"}) == 1
    assert tiers.tier_for_record({"kind": "model"}) == 4
    assert tiers.is_counted({"kind": "rival", "fixed": False}) is False


def test_a_store_record_written_by_eval_run_carries_its_tier(tmp_path):
    p = tmp_path / "records.jsonl"
    rec = store.record("model", "i", {"model": "m", "status": "fixed", "attempts": 1}, store=p)
    back = store.load(p)[0]
    for r in (rec, back):
        assert r["tier"] == 1 and r["checked_by"] == tiers.LEGACY_CHECKED_BY
    other = store.record("recall", "i", {"budget": 1}, store=p)
    assert "tier" not in other


def test_the_tier_comes_from_the_evidence_and_regression_is_stored_apart(tmp_path):
    reg = {"checked": True, "regressed_attempts": [1]}
    rec = store.record("model", "i", {"status": "fixed", "tier": 1, "evidence": ev(target_origin="approved"),
                                      "regression": reg}, store=tmp_path / "records.jsonl")
    assert rec["tier"] == 2
    assert rec["checked_by"].startswith("1 approved new test(s)")
    assert rec["regression"] == reg
    assert "regression" not in rec["evidence"]
    assert rec["evidence"]["patch_sha256"] == "ab" * 32


def test_the_report_counts_only_verified_fixes():
    base = {"commit": "c", "code": "abc123def456", "kind": "model", "model": "m", "status": "fixed",
            "attempts": 1, "seconds": 10.0}
    text = store.render([{**base, "ts": "t1", "item": "a"},
                         {**base, "ts": "t2", "item": "b", "evidence": NOTHING}])
    assert "| `m @abc123` | 2 | **1** |" in text
    assert "| `b` | unverified |" in text
    assert "| `a` | **fixed** |" in text


def test_leaderboard_counts_legacy_rows_and_not_unverified_ones():
    base = {"kind": "rival", "model": "qwen2.5-coder:7b", "agent": "pca", "fixed": True, "seconds": 50.0}
    recs = [{**base, "ts": "1", "item": "a"}, {**base, "ts": "2", "item": "b", "evidence": NOTHING}]
    c = lb.cells(recs)[("qwen2.5-coder:7b", "pca")]
    assert c["fixed"] == 1 and c["unverified"] == 1
    assert c["by_item"] == {"a": "fixed", "b": "unverified"}
    assert c["tiers"] == "tier 1 (existing tests): 1; unverified: 1"
    text = lb.render(recs, generated="T", expected_items=2)
    assert "tier 1 (existing tests): 1; unverified: 1" in text
    assert "| `a` | **fixed** |" in text
    assert "| `b` | unverified |" in text


def test_old_leaderboard_records_without_tier_still_count():
    text = lb.render([{"kind": "rival", "ts": "1", "model": "qwen2.5-coder:7b", "agent": "pca", "item": "a",
                       "fixed": True, "seconds": 5.0}], generated="T", expected_items=1)
    assert "| pca · `qwen2.5-coder:7b` | 1/1 |" in text
    assert "tier 1 (existing tests): 1" in text


def test_a_fixed_python_run_is_tier_1(repo, baseline, tmp_path):  # noqa: F811
    r = fix(repo, SELECTOR, scripted(FIX_ANSWER), FakeVerifier(baseline), str(tmp_path / "run"))
    assert r.tier == 1
    assert r.evidence["target"] == [f.test for f in baseline.failures]
    assert set(r.evidence["before"].values()) == {"fail"}
    assert set(r.evidence["after"].values()) == {"pass"}
    assert r.evidence["target_origin"] == "existing"
    assert r.evidence["patch_sha256"] == hashlib.sha256(r.final_patch.encode()).hexdigest()
    assert baseline.failures[0].test in r.checked_by
    assert r.regression == {"checked": False, "regressed_attempts": []}
    assert json.loads(Path(tmp_path, "run", "state.json").read_text())["tier"] == 1


def test_a_resumed_finished_run_keeps_its_tier(repo, baseline, tmp_path):  # noqa: F811
    run = str(tmp_path / "run")
    first = fix(repo, SELECTOR, scripted(FIX_ANSWER), FakeVerifier(baseline), run)
    r = fix(repo, SELECTOR, scripted(), FakeVerifier(baseline), run, resume=True)
    assert r.status == "fixed" and r.tier == 1 and r.checked_by == first.checked_by


def test_an_exhausted_run_is_unverified(repo, baseline, tmp_path):  # noqa: F811
    r = fix(repo, SELECTOR, scripted(WRONG_ANSWER), FakeVerifier(baseline), str(tmp_path / "run"),
            max_attempts=1)
    assert r.status == "exhausted" and r.tier == 4 and r.checked_by == "no check passed"
    assert set(r.evidence["after"].values()) == {"absent"}


def test_a_plan_step_fix_after_an_exhausted_loop_is_tier_1(repo, baseline, tmp_path):  # noqa: F811
    run = str(tmp_path / "run")
    r = fix_then_plan(repo, SELECTOR, plan_only_fixes, FakeVerifier(baseline), run, max_attempts=2)
    buf, buf2 = io.StringIO(), io.StringIO()
    assert cli.main(["status", r.run_dir, "--json"], out=buf) == 0
    assert cli.main(["status", r.run_dir], out=buf2) == 0
    again = fix_then_plan(repo, SELECTOR, lambda p, n: pytest.fail("asked"),
                          lambda patch, sel: pytest.fail("verified"), run, max_attempts=2, resume=True)
    assert r.status == "fixed" and r.run_dir == os.path.join(run, "plan") and r.tier == 1
    assert r.evidence["target"] == [f.test for f in baseline.failures]
    assert set(r.evidence["after"].values()) == {"pass"}
    assert r.evidence["patch_sha256"] == hashlib.sha256(r.final_patch.encode()).hexdigest()
    assert baseline.failures[0].test in r.checked_by
    assert json.loads(Path(r.run_dir, "state.json").read_text())["tier"] == 1
    assert json.loads(buf.getvalue())["run"]["tier"] == 1
    assert "tier 1 (existing tests)" in buf2.getvalue()
    assert again.status == "fixed" and again.tier == 1


def test_fix_result_defaults_to_unverified():
    r = FixResult("exhausted", "/r", [])
    assert r.tier == 4 and r.checked_by == "" and r.evidence == {} and r.regression is None


def _state(tmp_path, name, **extra):
    run = tmp_path / name
    run.mkdir()
    (run / "state.json").write_text(json.dumps(
        {"repo": "/r", "selector": ["t::a"], "status": "fixed", "detail": "", "attempts": [], **extra}))
    return str(run)


def test_pca_status_shows_the_tier(tmp_path):
    run = _state(tmp_path, "run", evidence=ev(), checked_by=tiers.checked_by_of(ev()))
    buf, buf2 = io.StringIO(), io.StringIO()
    assert cli.main(["status", run, "--json"], out=buf) == 0
    assert cli.main(["status", run], out=buf2) == 0
    d = json.loads(buf.getvalue())
    assert d["run"]["tier"] == 1 and d["run"]["tier_label"] == "tier 1 (existing tests)"
    assert "tier 1 (existing tests)" in buf2.getvalue()


def test_status_of_a_legacy_run_folder(tmp_path):
    outs = []
    for name, st in (("one", "pass"), ("two", "fail")):
        run = _state(tmp_path, name, attempts=[{"n": 1, "status": st}])
        buf = io.StringIO()
        assert cli.main(["status", run, "--json"], out=buf) == 0
        outs.append(json.loads(buf.getvalue())["run"])
    assert outs[0]["tier"] == 1
    assert outs[1]["tier"] == 4 and outs[1]["tier_label"] == "unverified"


def test_editing_an_adapter_changes_the_code_hash(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "ROOT", tmp_path)
    monkeypatch.setattr(store, "_CODE", store._CODE)
    files = {"src/pca/lang/python.py": "A = 1", "src/pca/lang/tests/test_x.py": "B = 1",
             "src/pca/check/chain.py": "C = 1", "docker/node.Dockerfile": "FROM node:22",
             "target/m.py": "x = 1"}
    for rel, body in files.items():
        f = tmp_path / rel
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(body)
    fp = fingerprint(str(tmp_path / "target"))
    h = store.code_hash(fresh=True)
    for rel, changes in (("src/pca/lang/python.py", True), ("src/pca/lang/tests/test_x.py", False),
                         ("src/pca/check/chain.py", True), ("docker/node.Dockerfile", True)):
        (tmp_path / rel).write_text(files[rel] + "\n# edited")
        new = store.code_hash(fresh=True)
        assert (new != h) is changes, rel
        h = new
    assert fingerprint(str(tmp_path / "target")) == fp
    assert "lang" in store.RUN_PACKAGES and "check" in store.RUN_PACKAGES
