"""H2: runs are isolated, resumable and lifetime-accounted (invariants 1, 5 and 8; review findings A1, A7, A8, and
phase 9's unsaved rerun report). Fakes only: no Docker, no model server."""

from __future__ import annotations

import io
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

import pytest

from pca import cli, rundir
from pca.agent import testfirst, usage
from pca.agent.loop import TERMINAL, describe_regression, fix, recheck_flaky, regressed, regressions
from pca.agent.tests.conftest import FIXED_LINE, SELECTOR
from pca.agent.tests.test_cli import FakeClient
from pca.agent.tests.test_loop import (
    FIX_ANSWER,
    FLAKY,
    FLAKY_ID,
    SUITE,
    FakeVerifier,
    RerunVerifier,
    _nodeid,
    _suite_pair,
    scripted,
)
from pca.agent.tests.test_testfirst import FAIL_NEW, TASK, TEST_ANSWER, TFVerifier, check_report
from pca.model.client import ModelUnavailable
from pca.sandbox.verify import Failure, Report

SRC = Path(__file__).resolve().parents[2]  # src/pca
NOW = "20261212-120000"


@pytest.fixture(autouse=True)
def runs_root(tmp_path, monkeypatch):
    root = tmp_path / "runs"
    monkeypatch.setattr(cli, "RUNS_ROOT", root)
    monkeypatch.setenv("PCA_FEATURES", "")
    return root


def run(argv, deps):
    buf = io.StringIO()
    code = cli.main(argv, deps=deps, out=buf)
    return code, json.loads(buf.getvalue())


def deps(answers, verifier, now=NOW):
    return cli.Deps(make_client=lambda m, u: FakeClient(answers), make_verifier=lambda r: verifier,
                    now=lambda: now)


class Dead:
    base_url = "http://localhost:11434"

    def chat(self, *a, **k):
        raise ModelUnavailable("connection refused")


def state_of(run_dir) -> dict:
    return json.loads(Path(run_dir, "state.json").read_text())


def set_status(run_dir, status: str) -> None:
    st = state_of(run_dir)
    st["status"] = status
    Path(run_dir, "state.json").write_text(json.dumps(st))


TOKEN_KEYS = ("prompt", "completion", "calls")


def counts(d: dict) -> tuple:
    return tuple(d[k] for k in TOKEN_KEYS)


# -- invariant 1: every run has its own folder, reserved atomically before any work (A1) -------------------------

def test_reserve_makes_a_new_folder_every_time_even_with_the_same_stem_and_token(tmp_path):
    a = rundir.reserve(tmp_path / "runs", "calc-x", token=lambda: "aaaaaa")
    b = rundir.reserve(tmp_path / "runs", "calc-x", token=lambda: "aaaaaa")
    assert a.endswith("calc-x-aaaaaa") and b.endswith("calc-x-aaaaaa-2")
    assert os.path.isdir(a) and os.path.isdir(b)
    c = rundir.reserve(tmp_path / "runs", "calc-x")
    assert re.search(r"/calc-x-[0-9a-f]{6}$", c) and os.path.isdir(c)


def test_reserve_states_its_limit(tmp_path, monkeypatch):
    """D7: at most TRIES names are tried, and the error names the stem, the root and how many it tried."""
    monkeypatch.setattr(rundir, "TRIES", 3)
    root = tmp_path / "runs"
    for name in ("x-t", "x-t-2"):
        (root / name).mkdir(parents=True)
    assert rundir.reserve(root, "x", token=lambda: "t") == str(root / "x-t-3")
    with pytest.raises(RuntimeError) as e:
        rundir.reserve(root, "x", token=lambda: "t")
    assert "stem 'x'" in str(e.value) and str(root) in str(e.value) and "tried 3 names" in str(e.value)


def test_a_job_started_inside_another_jobs_start_gets_its_own_folder_and_baseline(repo, baseline):
    """The review's A1 proof, inverted: job 2 runs from inside job 1's model factory (the old window between
    the name check and the folder's creation); each job keeps its own folder and runs its own baseline."""
    other = ["tests/test_calc.py::test_other"]
    v2 = FakeVerifier(Report(status="pass", applied=True, passed=1, total=1, fraction=1.0))
    inner: list = []

    def make_client_1(m, u):
        if not inner:
            inner.append(run(["fix", *other, "--repo", repo, "--json"], deps([FIX_ANSWER], v2)))
        return FakeClient([FIX_ANSWER])

    v1 = FakeVerifier(baseline)
    code1, out1 = run(["fix", *SELECTOR, "--repo", repo, "--json"],
                      cli.Deps(make_client=make_client_1, make_verifier=lambda r: v1, now=lambda: NOW))
    code2, out2 = inner[0]
    assert out1["run_dir"] != out2["run_dir"]
    assert (code1, out1["status"]) == (0, "fixed") and (code2, out2["status"]) == (0, "already_passing")
    assert v1.calls[0] is None and v2.calls[0] is None  # each job ran its own baseline
    assert state_of(out1["run_dir"])["selector"] == SELECTOR and state_of(out2["run_dir"])["selector"] == other


def test_the_folder_is_reserved_before_the_model_or_verifier_is_made(repo, runs_root):
    seen: list[list[str]] = []

    def make_client(m, u):
        seen.append(sorted(p.name for p in runs_root.iterdir()))
        raise ModelUnavailable("connection refused")

    code, out = run(["fix", *SELECTOR, "--repo", repo, "--json"],
                    cli.Deps(make_client=make_client, now=lambda: NOW))
    assert code == 2 and os.path.isdir(out["run_dir"])
    assert seen == [[Path(out["run_dir"]).name]]


def test_a_fresh_loop_refuses_a_folder_that_already_holds_a_run(repo, baseline, tmp_path):
    run_dir = str(tmp_path / "run")
    fix(repo, SELECTOR, scripted(FIX_ANSWER), FakeVerifier(baseline), run_dir, max_attempts=1)
    v = FakeVerifier(baseline)
    with pytest.raises(ValueError, match="already holds a run"):
        fix(repo, SELECTOR, scripted(FIX_ANSWER), v, run_dir, max_attempts=1)
    assert v.calls == []


CHILD = r"""
import io, json, sys, time
from pathlib import Path
from pca import cli
from pca.agent.bridge import report_from_dict
from pca.agent.tests.conftest import SELECTOR
from pca.agent.tests.test_cli import FakeClient
from pca.agent.tests.test_loop import FIX_ANSWER, FakeVerifier

repo, me, other, out, base = sys.argv[1:6]
verifier = FakeVerifier(report_from_dict(json.loads(Path(base).read_text())))

def make_verifier(r):
    # Both processes are past their folder choice before either goes on: the same-second race, forced.
    Path(me).touch()
    deadline = time.monotonic() + 30
    while not Path(other).exists() and time.monotonic() < deadline:
        time.sleep(0.01)
    return verifier

buf = io.StringIO()
code = cli.main(["fix", *SELECTOR, "--repo", repo, "--plan-nodes", "0", "--no-suite-check", "--json"], out=buf,
                deps=cli.Deps(make_client=lambda m, u: FakeClient([FIX_ANSWER]), make_verifier=make_verifier,
                              now=lambda: "20261212-120000"))
d = json.loads(buf.getvalue())
Path(out).write_text(json.dumps({"code": code, "status": d.get("status"), "run_dir": d.get("run_dir"),
                                 "baseline_calls": verifier.calls.count(None)}))
"""


def test_two_processes_started_in_the_same_second_never_share_a_folder(repo, baseline, tmp_path):
    base = tmp_path / "baseline.json"
    base.write_text(json.dumps(baseline.to_dict()))
    env = {**os.environ, "PYTHONPATH": os.pathsep.join(p for p in sys.path if p), "PCA_RUNS": str(tmp_path / "runs"),
           "PCA_FEATURES": "", "PYTHONDONTWRITEBYTECODE": "1"}
    procs = [subprocess.Popen([sys.executable, "-c", CHILD, repo, str(tmp_path / f"m{i}"), str(tmp_path / f"m{1 - i}"),
                               str(tmp_path / f"out{i}.json"), str(base)], env=env,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) for i in (0, 1)]
    for p in procs:
        _, err = p.communicate(timeout=120)
        assert p.returncode == 0, err[-2000:]
    outs = [json.loads((tmp_path / f"out{i}.json").read_text()) for i in (0, 1)]
    assert outs[0]["run_dir"] != outs[1]["run_dir"]
    for o in outs:
        assert (o["code"], o["status"]) == (0, "fixed") and o["baseline_calls"] == 1  # each verifier ran its own
        assert json.loads(Path(o["run_dir"], "baseline.json").read_text())["status"] == "fail"


PRODUCERS = ("cli.py", "engine_cli.py", "board/rivals.py", "board/kill.py", "eval/oracle.py", "eval/commands.py")


def test_every_run_folder_under_runs_root_is_reserved_through_one_helper():
    """Cross-path (invariant 1): no module names a run folder under RUNS_ROOT by hand; every producer reserves it."""
    by_hand = []
    for path in sorted(SRC.rglob("*.py")):
        if "tests" in path.relative_to(SRC).parts:
            continue
        for n, line in enumerate(path.read_text().splitlines(), 1):
            if re.search(r"RUNS_ROOT\s*/", line):
                by_hand.append(f"{path.relative_to(SRC)}:{n}: {line.strip()}")
    assert by_hand == []
    for rel in PRODUCERS:
        assert "rundir.reserve(RUNS_ROOT" in (SRC / rel).read_text(), rel


# -- invariant 5: every persisted state has a next action (A7) ---------------------------------------------------

def test_a_test_first_run_stopped_by_a_model_outage_resumes(repo):
    """The review's A7 proof, inverted."""
    v = TFVerifier(FAIL_NEW)
    code, out = run(["fix", "--task", TASK, "--repo", repo, "--json"],
                    cli.Deps(make_client=lambda m, u: Dead(), make_verifier=lambda r: v, now=lambda: NOW))
    assert code == 2 and out["resume"].endswith(f"--resume {out['run_dir']}")
    assert state_of(out["run_dir"])["status"] == "writing_test"
    code, again = run(["fix", "--resume", out["run_dir"], "--json"], deps([TEST_ANSWER], v))
    assert code == 1 and again["status"] == "awaiting_approval" and again["next"] == f"pca approve {out['run_dir']}"


# Every status a test-first run writes to state.json: write_test's first state, judge_before's verdicts, approve's,
# fix_approved's, and every ending of the loop it runs (loop.TERMINAL, all in testfirst.DONE).
TEST_FIRST_STATES = sorted({"writing_test", "awaiting_approval", "approved", "fixing"} | testfirst.DONE)


def test_the_resume_table_names_every_test_first_state():
    assert TERMINAL <= testfirst.DONE
    assert sorted(testfirst.RESUME) == TEST_FIRST_STATES
    assert set(testfirst.RESUME.values()) == {"write_test", "wait_for_approval", "fix", "report"}


def _awaiting_run(repo) -> tuple[str, TFVerifier, dict]:
    v = TFVerifier(FAIL_NEW)
    code, out = run(["fix", "--task", TASK, "--repo", repo, "--json"], deps([TEST_ANSWER], v))
    assert code == 1 and out["status"] == "awaiting_approval"
    return out["run_dir"], v, out


@pytest.mark.parametrize("status", TEST_FIRST_STATES)
def test_every_test_first_state_resumes_with_its_action(repo, status):
    run_dir, v, _ = _awaiting_run(repo)
    action = testfirst.RESUME[status]
    if action == "fix":
        testfirst.approve(run_dir)
    set_status(run_dir, status)
    code, out = run(["fix", "--resume", run_dir, "--json"],
                    deps([TEST_ANSWER] if action == "write_test" else [FIX_ANSWER], v))
    assert "error" not in out and code in (0, 1)
    expected = {"write_test": "awaiting_approval", "wait_for_approval": "awaiting_approval", "fix": "fixed",
                "report": status}[action]
    assert out["status"] == expected
    if expected == "awaiting_approval":
        assert out["next"] == f"pca approve {run_dir}"


def test_an_unknown_test_first_state_is_a_clear_error(repo):
    run_dir, v, _ = _awaiting_run(repo)
    set_status(run_dir, "half-written")
    code, out = run(["fix", "--resume", run_dir, "--json"], deps([FIX_ANSWER], v))
    assert code == 2 and "half-written" in out["error"] and "pca fix --task" in out["error"]


def _never(*a, **k):
    raise AssertionError("resuming a finished run must not call this")


@pytest.mark.parametrize("status", sorted(testfirst.DONE))
def test_resume_reports_a_finished_test_first_run_itself(repo, monkeypatch, status):
    """D8: a finished run's stored result comes from `resume` itself: no model, no verifier, no fix_approved."""
    run_dir, _, _ = _awaiting_run(repo)
    set_status(run_dir, status)
    Path(run_dir, "final.diff").write_text("--- stored\n")
    monkeypatch.setattr(testfirst, "fix_approved", _never)
    r = testfirst.resume(run_dir, _never, _never)
    assert r == testfirst._result(run_dir, testfirst.load_state(run_dir), "--- stored\n")
    assert (r.status, r.final_patch) == (status, "--- stored\n")


@pytest.mark.parametrize("status", ["running", *sorted(TERMINAL)])
def test_every_plain_loop_state_resumes(repo, baseline, status):
    v = FakeVerifier(baseline)
    argv = ["fix", *SELECTOR, "--repo", repo, "--plan-nodes", "0", "--max-attempts", "2", "--json"]
    code, first = run(argv, deps(["no idea"], v))
    assert first["status"] == "exhausted"
    set_status(first["run_dir"], status)
    code, again = run([*argv, "--resume", first["run_dir"]], deps(["no idea"], v))
    assert "error" not in again and code in (0, 1)
    assert again["status"] == ("exhausted" if status == "running" else status)


@pytest.mark.parametrize("status", ["running", *sorted(testfirst.DONE)])
def test_every_static_only_state_resumes(repo, status):
    v = TFVerifier(FAIL_NEW, checks=[check_report("pass")] * 4)
    argv = ["fix", "--task", "total of the item prices", "--static-only", "--repo", repo, "--json"]
    code, first = run(argv, deps([FIX_ANSWER], v))
    assert first["status"] == "fixed"
    set_status(first["run_dir"], status)
    code, again = run(["fix", "--resume", first["run_dir"], "--json"], deps([FIX_ANSWER], v))
    assert "error" not in again and code in (0, 1)
    assert again["status"] == ("fixed" if status == "running" else status)


# -- invariant 8: usage is lifetime-correct across resumes (A8) --------------------------------------------------

def test_resuming_a_finished_run_reports_the_lifetime_usage(repo, baseline):
    """The review's A8 proof, inverted."""
    v = FakeVerifier(baseline)
    code, first = run(["fix", *SELECTOR, "--repo", repo, "--json"], deps([FIX_ANSWER], v))
    assert code == 0 and counts(first["tokens"]) == counts(first["tokens_lifetime"]) == (100, 20, 1)
    code, again = run(["fix", *SELECTOR, "--repo", repo, "--resume", first["run_dir"], "--json"],
                      deps([FIX_ANSWER], v))
    assert code == 0 and counts(again["tokens"]) == (0, 0, 0)
    assert again["tokens_lifetime"] == first["tokens_lifetime"]
    assert state_of(first["run_dir"])["usage"] == first["tokens_lifetime"]


def test_a_failed_model_call_is_logged_with_unknown_usage(repo, baseline):
    code, out = run(["fix", *SELECTOR, "--repo", repo, "--plan-nodes", "0", "--json"],
                    cli.Deps(make_client=lambda m, u: Dead(), make_verifier=lambda r: FakeVerifier(baseline),
                             now=lambda: NOW))
    assert code == 2
    rows = usage.read(out["run_dir"])
    assert len(rows) == 1 and rows[0]["prompt"] == "unknown" and rows[0]["completion"] == "unknown"
    assert rows[0]["cost_usd"] == "unknown" and "ModelUnavailable" in rows[0]["error"]
    lifetime = out["tokens_lifetime"]
    assert (lifetime["calls"], lifetime["errors"], lifetime["unknown_usage"]) == (0, 1, 1)


def test_the_usage_log_is_append_only_and_counts_unreadable_lines(tmp_path):
    log = usage.UsageLog(str(tmp_path), "m", off_machine=True)
    log.record(prompt=10, completion=5)
    with open(tmp_path / usage.USAGE, "a") as fh:
        fh.write("{not json\n")
    usage.UsageLog(str(tmp_path), "m", off_machine=False).record(prompt=1, completion=1, cost_usd=0.5)
    t = usage.totals(str(tmp_path))
    assert counts(t) == (11, 6, 2) and t["unreadable_lines"] == 1 and t["sent_off_machine"] == 15
    assert t["cost_usd"] == 0.5 and t["unknown_cost"] == 1 and t["logged"]
    assert not usage.totals(str(tmp_path / "none"))["logged"]


def test_totals_keep_partial_counts(tmp_path):
    """D9: prompt and completion are summed independently; a row missing either one is unknown usage."""
    log = usage.UsageLog(str(tmp_path), "m", off_machine=True)
    log.record(prompt=120)
    log.record(prompt=30, completion=5)
    t = usage.totals(str(tmp_path))
    assert (t["prompt"], t["completion"], t["unknown_usage"], t["calls"]) == (150, 5, 1, 2)
    assert t["sent_off_machine"] == 155


def test_an_unknown_cost_is_not_zero(tmp_path):
    """D9: rows with no reported cost are None; no rows at all are 0.0; known costs sum and the rest are counted."""
    unknown, empty, mixed = (tmp_path / n for n in ("unknown", "empty", "mixed"))
    for d in (unknown, empty, mixed):
        d.mkdir()
    log = usage.UsageLog(str(unknown), "m", off_machine=False)
    log.record(prompt=1, completion=1)
    log.record(prompt=2, completion=2)
    t = usage.totals(str(unknown))
    assert t["cost_usd"] is None and t["unknown_cost"] == 2
    (empty / usage.USAGE).write_text("")
    assert usage.totals(str(empty))["cost_usd"] == 0.0 and usage.totals(str(tmp_path / "none"))["cost_usd"] == 0.0
    log = usage.UsageLog(str(mixed), "m", off_machine=False)
    log.record(prompt=1, completion=1, cost_usd=0.25)
    log.record(prompt=1, completion=1)
    t = usage.totals(str(mixed))
    assert (t["cost_usd"], t["unknown_cost"]) == (0.25, 1)


def _unreadable(m: pytest.MonkeyPatch, run_dir: Path) -> None:
    """Opening run_dir's usage.jsonl raises PermissionError (works as root too); every other open is real."""
    real, target = open, str(run_dir / usage.USAGE)

    def guarded(file, *a, **k):
        if isinstance(file, (str, os.PathLike)) and os.fspath(file) == target:
            raise PermissionError(13, "Permission denied", target)
        return real(file, *a, **k)

    m.setattr("builtins.open", guarded)


def test_an_unreadable_usage_log_is_not_an_empty_one(tmp_path, monkeypatch):
    """D10: only a missing log is empty; any other read error is reported, and state.json keeps its usage."""
    usage.UsageLog(str(tmp_path), "m", off_machine=False).record(prompt=10, completion=5)
    state = tmp_path / "state.json"
    state.write_text(json.dumps({"status": "fixed", "usage": {"calls": 1, "prompt": 10, "completion": 5}}))
    before = state.read_bytes()
    with monkeypatch.context() as m:
        _unreadable(m, tmp_path)
        t = usage.totals(str(tmp_path))
        assert t["logged"] is True and t["read_error"].startswith("PermissionError: ") and t["calls"] == 0
        with pytest.raises(PermissionError):
            usage.read(str(tmp_path))
        assert "read_error" in usage.stamp(str(tmp_path))
        assert state.read_bytes() == before
    assert "read_error" not in usage.totals(str(tmp_path)) and usage.stamp(str(tmp_path))["calls"] == 1


def test_a_log_with_invalid_utf8_counts_the_bad_line_as_unreadable(tmp_path):
    """D10: a corrupted line is unreadable like any other bad line; the rest of the log still sums."""
    row = {"at": 0.0, "invocation": "i", "model": "m", "off_machine": False, "prompt": 3, "completion": 2,
           "cost_usd": "unknown", "error": ""}
    line = (json.dumps(row) + "\n").encode()
    (tmp_path / usage.USAGE).write_bytes(line + b"\xff\xfe{bad\n" + line)
    t = usage.totals(str(tmp_path))
    assert (t["calls"], t["unreadable_lines"], t["prompt"]) == (2, 1, 6) and "read_error" not in t


def test_render_says_the_whole_runs_usage_is_unknown_when_its_log_is_unreadable():
    lifetime = {"prompt": 0, "completion": 0, "calls": 0, "errors": 0, "logged": True,
                "read_error": "PermissionError: [Errno 13] Permission denied"}
    d = {"status": "fixed", "detail": "", "attempts": [], "seconds": 1.0, "tokens_sent_off_machine": 0,
         "tier_label": "tier 4", "tokens": {"prompt": 10, "completion": 5, "calls": 1}, "tokens_lifetime": lifetime,
         "run_dir": "/r"}
    text = cli.render("fix", d)
    assert "the whole run: unknown" in text and "PermissionError" in text and "0 model call(s)" not in text


def test_totals_of_10000_rows_is_fast(tmp_path):
    """D11: no incremental totals; the sum is linear in the persisted rows, so 10,000 rows stay under 0.5 s."""
    row = {"at": 0.0, "invocation": "i", "model": "m", "off_machine": True, "prompt": 3, "completion": 2,
           "cost_usd": "unknown", "error": ""}
    (tmp_path / usage.USAGE).write_text((json.dumps(row) + "\n") * 10_000)
    start = time.perf_counter()
    t = usage.totals(str(tmp_path))
    assert time.perf_counter() - start < 0.5
    assert counts(t) == (30_000, 20_000, 10_000) and t["sent_off_machine"] == 50_000
    assert t["cost_usd"] is None and t["unknown_cost"] == 10_000


def _producer_runs(kind, repo, baseline):
    """Each producer's invocations: a first run, then whatever it takes to finish, then a resume of the finished run."""
    if kind in ("plain", "default", "ladder"):
        extra = {"plain": ["--plan-nodes", "0"], "default": [], "ladder": ["--ladder", "second:1b"]}[kind]
        v = FakeVerifier(baseline)
        argv = ["fix", *SELECTOR, "--repo", repo, *extra, "--json"]
        first = run(argv, deps(["no idea", FIX_ANSWER], v))[1]
        return [first, run([*argv, "--resume", first["run_dir"]], deps([FIX_ANSWER], v))[1]]
    if kind == "static-only":
        v = TFVerifier(FAIL_NEW, checks=[check_report("pass")] * 4)
        first = run(["fix", "--task", "total of the item prices", "--static-only", "--repo", repo, "--json"],
                    deps([FIX_ANSWER], v))[1]
        return [first, run(["fix", "--resume", first["run_dir"], "--json"], deps([FIX_ANSWER], v))[1]]
    run_dir, v, first = _awaiting_run(repo)  # test-first: write, approve, fix, then resume the finished run
    testfirst.approve(run_dir)
    fixed = run(["fix", "--resume", run_dir, "--json"], deps([FIX_ANSWER], v))[1]
    return [first, fixed, run(["fix", "--resume", run_dir, "--json"], deps([FIX_ANSWER], v))[1]]


@pytest.mark.parametrize("kind", ["plain", "default", "ladder", "static-only", "test-first"])
def test_every_producer_reports_lifetime_usage_across_resumes(repo, baseline, kind):
    """Cross-path (invariant 8): the lifetime totals are the sum of every invocation's, on every kind of run."""
    outs = _producer_runs(kind, repo, baseline)
    assert outs[-1]["status"] == "fixed" and counts(outs[-1]["tokens"]) == (0, 0, 0)
    summed = tuple(sum(c) for c in zip(*(counts(o["tokens"]) for o in outs), strict=True))
    assert summed[2] >= 1 and counts(outs[-1]["tokens_lifetime"]) == summed
    assert usage.totals(outs[-1]["run_dir"]) == outs[-1]["tokens_lifetime"]
    if kind != "ladder":  # a ladder's own folder holds ladder.json and the rungs' folders, no state.json
        assert state_of(outs[-1]["run_dir"])["usage"] == outs[-1]["tokens_lifetime"]


# -- phase 9: the rerun's own report is kept, and the refusal says what the rerun showed -------------------------

def test_the_rerun_report_is_saved_and_a_test_that_failed_again_is_named(tmp_path):
    base, after = _suite_pair()
    v = RerunVerifier(Report(status="fail", applied=True, failed=1, total=1,
                             failures=[Failure(test=FLAKY, kind="failure", message="", text="")],
                             outcomes={FLAKY: "failed"}))
    saved = str(tmp_path / "suite-rerun.json")
    reg = recheck_flaky(v, "PATCH", base, after, regressions(base, after), _nodeid, save_to=saved)
    assert json.loads(Path(saved).read_text())["status"] == "fail"
    assert reg["rerun"] == {"report": saved, "outcomes": {FLAKY: "failed"}} and regressed(reg)
    assert describe_regression(reg) == f"1 newly failing: {FLAKY}; on its one rerun: 1 failed again: {FLAKY}"


def test_a_rerun_without_an_outcome_for_the_test_says_so(tmp_path):
    base, after = _suite_pair()
    v = RerunVerifier(Report(status="pass", applied=True, passed=1, total=1, outcomes={"t::other": "passed"}))
    saved = str(tmp_path / "suite-rerun.json")
    reg = recheck_flaky(v, "PATCH", base, after, regressions(base, after), _nodeid, save_to=saved)
    assert os.path.exists(saved) and reg["rerun"]["outcomes"] == {FLAKY: "none"}
    assert describe_regression(reg).endswith(f"on its one rerun: 1 gave no outcome: {FLAKY}")
    v = RerunVerifier(Report(status="pass", applied=True, passed=1, total=1, outcomes={FLAKY: "passed"}))
    reg = recheck_flaky(v, "PATCH", base, after, regressions(base, after), lambda n: "")  # no node id: no call
    assert v.calls == [] and describe_regression(reg).endswith(f"on its one rerun: 1 not rerun (no node id): {FLAKY}")


def test_the_loop_keeps_the_rerun_report_in_the_attempt_folder(repo, baseline, tmp_path):
    base, after = _suite_pair()

    class V:
        def __call__(self, patch, selector):
            fixed = bool(patch) and "+" + FIXED_LINE in patch
            if selector == SUITE:
                return after if fixed else base
            if selector == [FLAKY_ID]:
                return Report(status="fail", applied=True, failed=1, total=1, outcomes={FLAKY: "failed"},
                              failures=[Failure(test=FLAKY, kind="failure", message="", text="")])
            return Report(status="pass", applied=True, passed=1, total=1) if fixed else baseline

    run_dir = str(tmp_path / "run")
    r = fix(repo, SELECTOR, scripted(FIX_ANSWER), V(), run_dir, suite=SUITE, max_attempts=1)
    assert r.attempts[0].status == "regressed" and "on its one rerun: 1 failed again" in r.attempts[0].detail
    assert json.loads(Path(run_dir, "attempt-01", "suite-rerun.json").read_text())["outcomes"] == {FLAKY: "failed"}
