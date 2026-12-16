"""H1 (hardening, 2026-12-13): one verification receipt for every producer; promotion replays it.

Invariant 2: every result carries one receipt (final.json, `"receipt": 1`) naming exactly what ran, and
`pca promote` replays exactly its `ran` checks or refuses. Invariant 3: each target counts only by its own
outcome, in promotion as in the loop and the plan. Fakes only: no docker, no model.
"""

from __future__ import annotations

import io
import json
from argparse import Namespace
from pathlib import Path
from types import SimpleNamespace

import pytest

from pca import cli
from pca import engine_cli as E
from pca.agent import promote as P
from pca.agent import receipt as R
from pca.agent import testfirst
from pca.agent.loop import fix
from pca.agent.tests.conftest import CALC, FIXED_LINE, SELECTOR
from pca.agent.tests.test_cli import FakeClient
from pca.agent.tests.test_engine_cli import RenameModel
from pca.agent.tests.test_loop import FIX_ANSWER, FakeVerifier, scripted
from pca.agent.tests.test_loopstep import FIX, plan_only_fixes
from pca.agent.tests.test_testfirst import (
    FAIL_NEW,
    TASK,
    TFVerifier,
    answers,
    awaiting,
    check_report,
)
from pca.sandbox.verify import Report

PASS = Report(status="pass", applied=True, passed=1, total=1, fraction=1.0)


@pytest.fixture(autouse=True)
def runs_root(tmp_path, monkeypatch):
    root = tmp_path / "runs"
    monkeypatch.setattr(cli, "RUNS_ROOT", root)
    monkeypatch.setenv("PCA_FEATURES", "")
    return root


def run_cli(argv, deps):
    buf = io.StringIO()
    code = cli.main(argv, deps=deps, out=buf)
    return code, json.loads(buf.getvalue())


class Recording:
    """A verifier answering `report` to every call, recording each (patch, selector); `.check` records too."""

    def __init__(self, report, static=None):
        self.report, self.calls, self.static, self.check_calls = report, [], static, []

    def __call__(self, patch, selector, **kw):
        self.calls.append((patch, list(selector)))
        return self.report

    def check(self, patch):
        self.check_calls.append(patch)
        return self.static or check_report("pass")


def skipped_targets(rec: dict) -> Report:
    """A passing run in which every recorded target was skipped and another test passed."""
    outcomes = dict.fromkeys(rec["targets"], "skipped") | {"tests.test_calc::test_other": "passed"}
    return Report(status="pass", applied=True, passed=1, skipped=len(rec["targets"]),
                  total=1 + len(rec["targets"]), fraction=1.0, outcomes=outcomes)


def receipt_of(run_dir: str) -> dict:
    return json.loads(Path(run_dir, "final.json").read_text())


# -- every producer, one rule ------------------------------------------------------------------------

def _loop(repo, baseline, tmp_path, monkeypatch):
    run = str(tmp_path / "run")
    r = fix(repo, SELECTOR, scripted(FIX_ANSWER), FakeVerifier(baseline), run, suite=[])
    assert r.status == "fixed"
    return run


def _plan(repo, baseline, tmp_path, monkeypatch):
    from pca.plan.loopstep import fix_with_plan
    run = str(tmp_path / "run")
    assert fix_with_plan(repo, SELECTOR, FIX, FakeVerifier(baseline), run, suite=[]).status == "fixed"
    return run


def _fallback(repo, baseline, tmp_path, monkeypatch):
    from pca.plan.loopstep import fix_then_plan
    r = fix_then_plan(repo, SELECTOR, plan_only_fixes, FakeVerifier(baseline), str(tmp_path / "run"),
                      max_attempts=2, suite=[])
    assert r.status == "fixed" and r.run_dir.endswith("plan")
    return r.run_dir


def _run_plan(repo, baseline, tmp_path, monkeypatch):
    v = FakeVerifier(baseline)
    out, code = E.cmd_plan(Namespace(selector=SELECTOR, repo=repo, max_nodes=6, traceback_file=None, save=True),
                           SimpleNamespace(make_verifier=lambda r: v, make_client=lambda m, u: None), None)
    assert code == 0
    d = SimpleNamespace(make_verifier=lambda r: v, make_client=lambda m, u: FakeClient([FIX_ANSWER]))
    res, code = E.cmd_run_plan(Namespace(run_dir=out["run_dir"], model="m", url=None, answer_tokens=2048), d,
                               lambda m: None)
    assert code == 0 and res["status"] == "fixed"
    return out["run_dir"]


def _do(repo, baseline, tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr("pca.agent.env.image_for", lambda r: (None, "img"))
    monkeypatch.setattr("pca.eval.pure_bench.docker_suite", lambda r, img: (lambda files: ({"t"}, set())))
    d = SimpleNamespace(make_client=lambda m, u: RenameModel(), make_verifier=None)
    out, code = E.cmd_do(Namespace(requirement="Rename total to grand_total", repo=repo, model="m", run=True),
                         d, None)
    assert code == 0 and out["status"] == "fixed"
    return out["run_dir"]


def _test_first(repo, baseline, tmp_path, monkeypatch):
    run_dir, v = awaiting(repo, tmp_path)
    testfirst.approve(run_dir)
    assert testfirst.fix_approved(run_dir, answers(FIX_ANSWER), v, suite=[]).status == "fixed"
    return run_dir


def _static_only(repo, baseline, tmp_path, monkeypatch):
    v = TFVerifier(FAIL_NEW, checks=[check_report("pass")] * 2)
    run = str(tmp_path / "run")
    assert testfirst.static_only(repo, TASK, answers(FIX_ANSWER), v.check, run).status == "fixed"
    return run


PRODUCERS = {"loop": _loop, "plan": _plan, "fallback": _fallback, "run-plan": _run_plan, "do": _do,
             "test-first": _test_first, "static-only": _static_only}
WITH_TARGETS = ["loop", "plan", "fallback", "run-plan", "test-first"]


@pytest.mark.parametrize("producer", sorted(PRODUCERS))
def test_every_producer_writes_a_receipt_and_promotion_replays_exactly_its_checks(
        producer, repo, baseline, tmp_path, monkeypatch):
    run_dir = PRODUCERS[producer](repo, baseline, tmp_path, monkeypatch)
    rec = R.validate(receipt_of(run_dir))
    assert rec["producer"] == producer and rec["receipt"] == R.VERSION
    assert rec["preimages"] and rec["base"] == P.base_sha256(repo)
    ran = R.ran(rec)
    assert ran and all(c["status"] in ("ran", "unavailable", "waived") for c in rec["checks"])
    v = Recording(PASS)
    r = P.promote(run_dir, verifier=v)
    assert r.status == "verified", r.detail
    assert [s for _, s in v.calls] == [c["selector"] for c in ran if c["kind"] != "static"]
    assert len(v.check_calls) == sum(c["kind"] == "static" for c in ran)
    journal = json.loads(Path(run_dir, "promote.json").read_text())
    assert [e["kind"] for e in journal["verify"]] == [c["kind"] for c in ran]


@pytest.mark.parametrize("producer", WITH_TARGETS)
def test_every_producer_s_promotion_refuses_a_skipped_target(producer, repo, baseline, tmp_path, monkeypatch):
    run_dir = PRODUCERS[producer](repo, baseline, tmp_path, monkeypatch)
    rec = receipt_of(run_dir)
    assert rec["targets"]
    before = Path(repo, "pkg/calc.py").read_text()
    r = P.promote(run_dir, verifier=Recording(skipped_targets(rec)))
    assert r.status == "reverted" and "did not pass" in r.detail
    assert Path(repo, "pkg/calc.py").read_text() == before


# -- the review's findings, inverted ------------------------------------------------------------------

def test_a_saved_plan_records_and_replays_its_whole_suite_check(repo, baseline):  # A2
    run_dir = _run_plan(repo, baseline, None, None)
    rec = receipt_of(run_dir)
    assert [c["kind"] for c in rec["checks"] if c["status"] == "ran"] == ["tests", "suite"]
    v = Recording(PASS)
    assert P.promote(run_dir, verifier=v).status == "verified"
    assert [s for _, s in v.calls] == [SELECTOR, []]


def test_the_suite_arguments_the_run_used_are_the_ones_promotion_replays(repo, baseline):  # A3
    Path(repo, "pyproject.toml").write_text('[tool.pytest.ini_options]\naddopts = "--doctest-modules"\n')
    fake = FakeVerifier(baseline)
    d = cli.Deps(make_client=lambda m, u: FakeClient([FIX_ANSWER]), make_verifier=lambda r: fake, now=lambda: "a3")
    code, out = run_cli(["fix", *SELECTOR, "--repo", repo, "--plan-nodes", "0", "--json"], d)
    assert code == 0 and out["status"] == "fixed" and out["suite_check"] is True
    rec = receipt_of(out["run_dir"])
    assert rec["suite_args"] == ["--doctest-modules"]
    pv = Recording(PASS)
    assert P.promote(out["run_dir"], verifier=pv).status == "verified"
    assert [s for _, s in pv.calls] == [SELECTOR, ["--doctest-modules"]]


def test_promotion_refuses_a_skipped_target_with_the_suite_check_off(repo, baseline):  # A4
    d = cli.Deps(make_client=lambda m, u: FakeClient([FIX_ANSWER]), make_verifier=lambda r: FakeVerifier(baseline),
                 now=lambda: "a4")
    code, out = run_cli(["fix", *SELECTOR, "--repo", repo, "--no-suite-check", "--plan-nodes", "0", "--json"], d)
    assert code == 0 and out["status"] == "fixed" and out["suite_check"] is False
    rec = receipt_of(out["run_dir"])
    assert [c["status"] for c in rec["checks"] if c["kind"] == "suite"] == ["waived"]
    r = P.promote(out["run_dir"], verifier=Recording(skipped_targets(rec)))
    assert r.status == "reverted" and "1 target test(s) did not pass" in r.detail and "(skipped)" in r.detail


def test_a_static_only_result_reports_no_suite_check(repo):  # A5
    v = TFVerifier(FAIL_NEW, checks=[check_report("pass")] * 2)
    d = cli.Deps(make_client=lambda m, u: FakeClient([FIX_ANSWER]), make_verifier=lambda r: v, now=lambda: "a5")
    code, out = run_cli(["fix", "--task", TASK, "--static-only", "--repo", repo, "--json"], d)
    assert code == 0 and out["mode"] == "static-only" and v.calls == []
    assert out["suite_check"] is False


def test_an_unusable_suite_baseline_reports_no_suite_check(repo, baseline):  # A5, the loop's side
    fake = FakeVerifier(baseline)

    def verifier(patch, sel):
        if sel == []:
            return Report(status="timeout", applied=True, detail="slow")
        return fake(patch, sel)
    d = cli.Deps(make_client=lambda m, u: FakeClient([FIX_ANSWER]), make_verifier=lambda r: verifier,
                 now=lambda: "a5b")
    code, out = run_cli(["fix", *SELECTOR, "--repo", repo, "--plan-nodes", "0", "--json"], d)
    assert code == 0 and out["status"] == "fixed" and out["suite_check"] is False
    suite = [c for c in receipt_of(out["run_dir"])["checks"] if c["kind"] == "suite"]
    assert [c["status"] for c in suite] == ["unavailable"] and "timeout" in suite[0]["reason"]


def test_a_saved_plan_whose_target_already_passes_offers_nothing_to_promote(repo, baseline):  # A6
    v = FakeVerifier(baseline)
    out, code = E.cmd_plan(Namespace(selector=SELECTOR, repo=repo, max_nodes=6, traceback_file=None, save=True),
                           SimpleNamespace(make_verifier=lambda r: v, make_client=lambda m, u: None), None)
    assert code == 0
    Path(repo, "pkg/calc.py").write_text(CALC.replace("    return sum(i.price for i in items) - 1\n", FIXED_LINE))
    d = SimpleNamespace(make_verifier=lambda r: lambda p, s: PASS, make_client=lambda m, u: FakeClient([FIX_ANSWER]))
    res, code = E.cmd_run_plan(Namespace(run_dir=out["run_dir"], model="m", url=None, answer_tokens=2048), d,
                               lambda m: None)
    assert code == 0 and res["status"] == "already_passing" and "next" not in res
    assert not Path(out["run_dir"], "final.diff").exists() and not Path(out["run_dir"], "final.json").exists()


def test_a_plan_that_changed_no_file_ends_no_change_without_a_receipt(repo, tmp_path):  # A6, every finish_run
    from pca.plan.loopstep import finish_run
    run = tmp_path / "r"
    run.mkdir()
    summary = SimpleNamespace(status="finished", files={}, done=["n1", "check"], detail="")
    status, detail = finish_run(str(run), repo, SELECTOR, summary, {},
                                receipt=lambda patch: pytest.fail("no receipt for an empty diff"))
    assert status == "no_change" and "nothing to promote" in detail
    assert json.loads((run / "state.json").read_text())["status"] == "no_change"
    assert not (run / "final.json").exists() and not (run / "final.diff").exists()


# -- the receipt itself -------------------------------------------------------------------------------

def test_a_run_saved_before_receipts_is_refused(repo, baseline, tmp_path):
    run = _loop(repo, baseline, tmp_path, None)
    rec = receipt_of(run)
    Path(run, "final.json").write_text(json.dumps(
        {"patch_sha256": rec["patch_sha256"], "preimages": rec["preimages"], "selector": SELECTOR}))
    before = Path(repo, "pkg/calc.py").read_text()
    r = P.promote(run, verifier=Recording(PASS))
    assert r.status == "refused" and "before verification receipts" in r.detail
    assert Path(repo, "pkg/calc.py").read_text() == before


@pytest.mark.parametrize("damage", [
    lambda rec: rec.pop("checks"),
    lambda rec: rec.update(checks=[{"kind": "tests", "selector": SELECTOR, "status": "ran"}]),  # no targets
    lambda rec: rec.update(checks=[{"kind": "tests", "selector": SELECTOR, "targets": [], "status": "maybe"}]),
    lambda rec: rec.update(checks=[{"kind": "suite", "status": "waived", "reason": "off"}]),  # nothing ran
    lambda rec: rec.update(receipt=99),
])
def test_a_receipt_that_cannot_be_replayed_is_refused(damage, repo, baseline, tmp_path):
    run = _loop(repo, baseline, tmp_path, None)
    rec = receipt_of(run)
    damage(rec)
    Path(run, "final.json").write_text(json.dumps(rec))
    v = Recording(PASS)
    r = P.promote(run, verifier=v)
    assert r.status == "refused" and v.calls == []


def test_a_receipt_is_written_once(repo, baseline, tmp_path):
    run = _loop(repo, baseline, tmp_path, None)
    rec = receipt_of(run)
    assert R.write(run, dict(rec)) == rec                                      # the same patch: kept as it is
    with pytest.raises(R.ReceiptError, match="another patch"):
        R.write(run, {**rec, "patch_sha256": "0" * 64})
    assert receipt_of(run) == rec


# -- the design review's findings (2026-12-14) ----------------------------------------------------------

def _check(rec: dict, kind: str) -> dict:
    return next(c for c in rec["checks"] if c["kind"] == kind)


def _only_static(names):
    def mutate(rec):
        rec["checks"] = [{"kind": "static", "names": names, "status": "ran", "outcome": "pass"}]
    return mutate


MALFORMED = {  # D3: one field broken per case, and the field the refusal must name
    "version True": (lambda rec: rec.update(receipt=True), "'receipt'"),
    "version '1'": (lambda rec: rec.update(receipt="1"), "'receipt'"),
    "producer nope": (lambda rec: rec.update(producer="nope"), "'producer'"),
    "base deleted": (lambda rec: rec.pop("base"), "'base'"),
    "base 7": (lambda rec: rec.update(base=7), "'base'"),
    "tests targets [3]": (lambda rec: _check(rec, "tests").update(targets=[3]), "'targets'"),
    "tests targets []": (lambda rec: _check(rec, "tests").update(targets=[]), "'targets'"),
    "tests selector []": (lambda rec: _check(rec, "tests").update(selector=[]), "'selector'"),
    "do, selector ['t.py'], targets []": (
        lambda rec: (rec.update(producer="do"), _check(rec, "tests").update(selector=["t.py"], targets=[])),
        "'targets'"),
    "static names ['']": (_only_static([""]), "'names'"),
    "static names 'lint'": (_only_static("lint"), "'names'"),
    "ran outcome fail": (lambda rec: _check(rec, "tests").update(outcome="fail"), "'outcome'"),
    "suite without baseline_passed": (lambda rec: _check(rec, "suite").pop("baseline_passed"),
                                      "'baseline_passed'"),
}


@pytest.mark.parametrize(("mutate", "field"), list(MALFORMED.values()), ids=list(MALFORMED))
def test_promote_refuses_a_malformed_receipt(mutate, field, repo, baseline, tmp_path):  # D3
    run = _loop(repo, baseline, tmp_path, None)
    rec = receipt_of(run)
    assert [c["kind"] for c in R.ran(rec)] == ["tests", "suite"]
    mutate(rec)
    Path(run, "final.json").write_text(json.dumps(rec))
    before = Path(repo, "pkg/calc.py").read_text()
    v = Recording(PASS)
    r = P.promote(run, verifier=v)
    assert r.status == "refused" and field in r.detail, r.detail
    assert v.calls == [] and Path(repo, "pkg/calc.py").read_text() == before


def test_a_whole_suite_check_with_no_arguments_validates(repo, baseline, tmp_path):  # D3
    rec = receipt_of(_loop(repo, baseline, tmp_path, None))
    suite = _check(rec, "suite")
    assert suite["status"] == "ran" and suite["selector"] == [] and R.validate(rec) is rec
    suite["selector"] = [3]
    with pytest.raises(R.ReceiptError, match="'selector'"):
        R.validate(rec)


def test_only_a_do_receipt_may_record_the_whole_suite_tests_check(repo, baseline, tmp_path):  # D3
    rec = receipt_of(_loop(repo, baseline, tmp_path, None))
    _check(rec, "tests").update(selector=[], targets=[])
    with pytest.raises(R.ReceiptError, match="'selector'"):
        R.validate(rec)                                                    # producer "loop": refused
    rec["producer"] = "do"
    assert R.validate(rec) is rec                                          # pca do's whole-suite form


def test_promote_replays_the_stored_selector(repo, baseline, tmp_path):  # D4
    run = _loop(repo, baseline, tmp_path, None)
    rec = receipt_of(run)
    _check(rec, "tests")["selector"] = ["t.py::a"]
    Path(run, "final.json").write_text(json.dumps(rec))
    v = Recording(PASS)
    with pytest.raises(TypeError):
        P.promote(run, verifier=v, selector=SELECTOR)  # no override: promotion replays what the receipt says
    assert P.promote(run, verifier=v).status == "verified"
    assert v.calls[0] == (None, ["t.py::a"])


def static_report(status: str, **checks: tuple[bool, str]) -> dict:
    """A static-check report in pca.sandbox.check_cli's shape: {name: (ran, status)}."""
    return {"status": status, "detail": "", "checks": [
        {"name": n, "ran": ran, "status": st, "issues": [], "warnings": [], "detail": ""}
        for n, (ran, st) in checks.items()]}


RUFF_PASS_MYPY_FAIL = static_report("fail", ruff=(True, "pass"), mypy=(True, "fail"))


@pytest.mark.parametrize(("names", "report", "status", "says"), [
    (["ruff"], RUFF_PASS_MYPY_FAIL, "verified", "static checks passed in the real repository: ruff"),
    (["ruff", "mypy"], RUFF_PASS_MYPY_FAIL, "reverted", "did not pass: mypy (fail)"),
    (["ruff"], static_report("pass", ruff=(False, "skipped")), "reverted", "did not run: ruff"),
], ids=["an unrecorded failure does not decide", "a recorded failure refuses", "a recorded check that did not run"])
def test_static_replay_judges_only_the_recorded_checks(names, report, status, says, repo, tmp_path):  # D5
    run = _static_only(repo, None, tmp_path, None)
    rec = receipt_of(run)
    _check(rec, "static")["names"] = names
    Path(run, "final.json").write_text(json.dumps(rec))
    v = Recording(PASS, static=report)
    r = P.promote(run, verifier=v)
    assert r.status == status and says in r.detail, r.detail
    assert v.calls == [] and v.check_calls == [None]


def test_a_second_writer_that_saw_no_receipt_cannot_replace_the_first(repo, baseline, tmp_path, monkeypatch):  # D6
    run = _loop(repo, baseline, tmp_path, None)
    first = receipt_of(run)
    with monkeypatch.context() as m:
        m.setattr(R.os.path, "exists", lambda p: False)  # B checked before A published
        with pytest.raises(R.ReceiptError, match="another patch"):
            R.write(run, {**first, "patch_sha256": "0" * 64})
    assert receipt_of(run)["patch_sha256"] == first["patch_sha256"]
    assert not list(Path(run).glob(".final.*.tmp"))


def test_the_same_receipt_written_twice_is_kept_once(repo, baseline, tmp_path, monkeypatch):  # D6
    rec = receipt_of(_loop(repo, baseline, tmp_path, None))
    run = tmp_path / "fresh"
    run.mkdir()
    assert R.write(str(run), rec) == rec
    with monkeypatch.context() as m:
        m.setattr(R.os.path, "exists", lambda p: False)
        assert R.write(str(run), {**rec, "commit": "another"}) == rec  # the same patch: the first one stays
    assert sorted(p.name for p in run.iterdir()) == ["final.json"]
    assert json.loads((run / "final.json").read_text()) == rec


def test_an_unreadable_final_json_is_kept_as_evidence(repo, baseline, tmp_path):  # D6
    rec = receipt_of(_loop(repo, baseline, tmp_path, None))
    run = tmp_path / "fresh"
    run.mkdir()
    (run / "final.json").write_bytes(b"{not json")
    with pytest.raises(R.ReceiptError, match="cannot be read"):
        R.write(str(run), rec)
    assert (run / "final.json").read_bytes() == b"{not json"
    assert sorted(p.name for p in run.iterdir()) == ["final.json"]


def test_a_pre_receipt_record_is_moved_aside_and_the_receipt_published(repo, baseline, tmp_path):  # D6
    rec = receipt_of(_loop(repo, baseline, tmp_path, None))
    run = tmp_path / "fresh"
    run.mkdir()
    old = {"patch_sha256": rec["patch_sha256"], "preimages": rec["preimages"], "selector": SELECTOR}
    (run / "final.json").write_text(json.dumps(old))
    assert R.write(str(run), rec) == rec
    assert json.loads((run / "final.json").read_text()) == rec
    assert json.loads((run / "final.pre-receipt.json").read_text()) == old
    assert sorted(p.name for p in run.iterdir()) == ["final.json", "final.pre-receipt.json"]
