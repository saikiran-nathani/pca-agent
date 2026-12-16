"""Promotion: the only writer to the user's repository, so every refusal and every crash path."""

from __future__ import annotations

import hashlib
import io
import json
import os
from pathlib import Path

import pytest

from pca import cli
from pca.agent import promote as P
from pca.agent.bridge import VerifierUnavailable
from pca.agent.edits import _diff
from pca.agent.loop import fix
from pca.agent.tests.conftest import FIXED_LINE, SELECTOR
from pca.agent.tests.test_loop import FIX_ANSWER, FakeVerifier, scripted
from pca.sandbox.verify import Failure, Report

PASS = Report(status="pass", applied=True, passed=1, total=1, fraction=1.0)
FAIL = Report(status="fail", applied=True, failed=1, total=1, detail="still red")


def sha(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def fixed_run(repo, baseline, tmp_path) -> str:
    """A run produced by the real loop, ending in `fixed`."""
    run = str(tmp_path / "run")
    r = fix(repo, SELECTOR, scripted(FIX_ANSWER), FakeVerifier(baseline), run)
    assert r.status == "fixed"
    return run


def receipt_for(patch: str, preimages: dict) -> dict:
    """A receipt (pca.agent.receipt) for a handmade run: one recorded check, the selection `t.py`."""
    return {"receipt": 1, "producer": "loop", "patch_sha256": sha(patch.encode()), "preimages": preimages,
            "base": None, "commit": None, "selector": ["t.py"], "targets": ["t.py"], "suite_args": None,
            "tier": 1, "checks": [{"kind": "tests", "selector": ["t.py"], "targets": ["t.py"], "status": "ran",
                                   "outcome": "pass"}]}


def handmade_run(tmp_path, changes: dict[str, tuple[str | None, str]]) -> tuple[str, str]:
    """A fixed run touching several files, built directly: {rel: (before, after)}; before None: created."""
    repo = tmp_path / "multi"
    repo.mkdir()
    for rel, (before, _) in changes.items():
        if before is None:
            continue  # the patch creates it
        (repo / rel).parent.mkdir(parents=True, exist_ok=True)
        (repo / rel).write_text(before)
    patch = "".join(_diff(rel, b, a) for rel, (b, a) in sorted(changes.items()))
    run = tmp_path / "run_multi"
    run.mkdir()
    (run / "state.json").write_text(json.dumps({"status": "fixed", "repo": str(repo)}))
    (run / "final.diff").write_text(patch)
    # The repository's base at the run's start, as every producer records it (fix F2: a None base is compared too,
    # so a handmade receipt carries the real digest, not the null only an unsupported repository has).
    (run / "final.json").write_text(json.dumps({**receipt_for(
        patch, {rel: None if b is None else sha(b.encode()) for rel, (b, _) in changes.items()}),
        "base": P.base_sha256(str(repo))}))
    return str(repo), str(run)


def journal(run):
    return json.loads(Path(run, "promote.json").read_text())


# -- the happy path ----------------------------------------------------------------------------

def test_promote_writes_the_fix_and_reverifies_the_real_repo(repo, baseline, tmp_path):
    run = fixed_run(repo, baseline, tmp_path)
    seen = []
    r = P.promote(run, verifier=lambda patch, sel: seen.append((patch, sel)) or PASS)
    assert r.status == "verified" and r.files == ["pkg/calc.py"]
    assert FIXED_LINE in Path(repo, "pkg/calc.py").read_text()
    assert seen == [(None, SELECTOR)]  # the REAL repo, unpatched, the run's own selector
    assert journal(run)["state"] == "verified"
    assert "- 1" in Path(run, "backup/pkg/calc.py").read_text()  # the original is kept


def test_promoting_twice_is_a_no_op(repo, baseline, tmp_path):
    run = fixed_run(repo, baseline, tmp_path)
    P.promote(run)
    assert P.promote(run).status == "nothing"


def test_file_mode_is_preserved(tmp_path):
    repo, run = handmade_run(tmp_path, {"tool.py": ("x = 1\n", "x = 2\n")})
    os.chmod(f"{repo}/tool.py", 0o755)
    assert P.promote(run).ok
    assert os.stat(f"{repo}/tool.py").st_mode & 0o777 == 0o755


# -- refusals: nothing may be written ------------------------------------------------------------

def test_a_run_that_did_not_fix_anything_is_refused(repo, baseline, tmp_path):
    run = str(tmp_path / "run")
    fix(repo, SELECTOR, scripted("nope"), FakeVerifier(baseline), run, max_attempts=1)
    r = P.promote(run)
    assert r.status == "refused" and "exhausted" in r.detail


def test_a_file_edited_since_verification_is_refused_untouched(repo, baseline, tmp_path):
    run = fixed_run(repo, baseline, tmp_path)
    p = Path(repo, "pkg/calc.py")
    # An edit FAR from the hunk: git apply would still accept the diff. The pre-image hash does not.
    p.write_text(p.read_text() + "\n# the user's own change\n")
    before = p.read_bytes()
    r = P.promote(run)
    assert r.status == "refused" and "changed since" in r.detail
    assert p.read_bytes() == before and not Path(run, "promote.json").exists()


def test_a_tampered_final_diff_is_refused(repo, baseline, tmp_path):
    run = fixed_run(repo, baseline, tmp_path)
    d = Path(run, "final.diff")
    d.write_text(d.read_text().replace("+" + FIXED_LINE, "+    import os; os.system('x')\n"))
    assert "does not match" in P.promote(run).detail


def test_a_symlinked_target_is_refused(tmp_path):
    repo, run = handmade_run(tmp_path, {"a.py": ("x = 1\n", "x = 2\n")})
    outside = tmp_path / "outside.py"
    outside.write_text("x = 1\n")
    os.unlink(f"{repo}/a.py")
    os.symlink(outside, f"{repo}/a.py")
    r = P.promote(run)
    assert r.status == "refused" and "symlink" in r.detail
    assert outside.read_text() == "x = 1\n"


# -- failure after writing -------------------------------------------------------------------------

def test_a_real_repo_that_fails_after_promotion_is_reverted(repo, baseline, tmp_path):
    run = fixed_run(repo, baseline, tmp_path)
    original = Path(repo, "pkg/calc.py").read_bytes()
    r = P.promote(run, verifier=lambda patch, sel: FAIL)
    assert r.status == "reverted" and "did not pass" in r.detail
    assert Path(repo, "pkg/calc.py").read_bytes() == original
    assert journal(run)["state"] == "reverted"


def test_a_crash_between_two_files_is_recovered(tmp_path, monkeypatch):
    repo, run = handmade_run(tmp_path, {"a.py": ("a = 1\n", "a = 2\n"), "b.py": ("b = 1\n", "b = 2\n")})
    real = P._atomic_write
    calls = []

    def dies_on_second(path, data):
        calls.append(path)
        if len(calls) == 2:
            raise KeyboardInterrupt  # the process dies after a.py, before b.py
        real(path, data)

    monkeypatch.setattr(P, "_atomic_write", dies_on_second)
    with pytest.raises(KeyboardInterrupt):
        P.promote(run)
    monkeypatch.setattr(P, "_atomic_write", real)

    assert Path(repo, "a.py").read_text() == "a = 2\n" and Path(repo, "b.py").read_text() == "b = 1\n"
    assert journal(run)["state"] == "writing"
    assert P.promote(run).status == "refused"  # will not stack a second promotion on a half one
    r = P.recover(run)
    assert r.status == "recovered"
    assert Path(repo, "a.py").read_text() == "a = 1\n" and Path(repo, "b.py").read_text() == "b = 1\n"


def test_no_temp_files_are_left_behind(tmp_path):
    repo, run = handmade_run(tmp_path, {"a.py": ("a = 1\n", "a = 2\n")})
    P.promote(run)
    assert sorted(os.listdir(repo)) == ["a.py"]


# -- revert ------------------------------------------------------------------------------------------

def test_revert_restores_the_originals(repo, baseline, tmp_path):
    run = fixed_run(repo, baseline, tmp_path)
    original = Path(repo, "pkg/calc.py").read_bytes()
    P.promote(run)
    assert P.revert(run).status == "reverted"
    assert Path(repo, "pkg/calc.py").read_bytes() == original


def test_revert_never_overwrites_edits_made_after_promotion(repo, baseline, tmp_path):
    run = fixed_run(repo, baseline, tmp_path)
    P.promote(run)
    p = Path(repo, "pkg/calc.py")
    p.write_text(p.read_text() + "# kept\n")
    r = P.revert(run)
    assert r.status == "refused" and "edited after promotion" in r.detail
    assert p.read_text().endswith("# kept\n")


def test_recover_leaves_a_finished_promotion_alone(repo, baseline, tmp_path):
    run = fixed_run(repo, baseline, tmp_path)
    P.promote(run)
    assert P.recover(run).status == "nothing"
    assert FIXED_LINE in Path(repo, "pkg/calc.py").read_text()


# -- promoting a patch that creates a file (results/12) ------------------------------------------

def created_run(tmp_path) -> tuple[str, str]:
    repo = tmp_path / "cr"
    (repo / "pkg").mkdir(parents=True)
    (repo / "pkg" / "a.py").write_text("a = 1\n")
    patch = _diff("pkg/new.py", None, "def new():\n    return 1\n") + _diff("pkg/a.py", "a = 1\n", "a = 2\n")
    run = tmp_path / "run_cr"
    run.mkdir()
    (run / "state.json").write_text(json.dumps({"status": "fixed", "repo": str(repo)}))
    (run / "final.diff").write_text(patch)
    (run / "final.json").write_text(json.dumps(
        {**receipt_for(patch, {"pkg/new.py": None, "pkg/a.py": sha(b"a = 1\n")}), "base": P.base_sha256(str(repo))}))
    return str(repo), str(run)


def test_promote_creates_the_file_and_revert_deletes_it(tmp_path):
    repo, run = created_run(tmp_path)
    r = P.promote(run)
    assert r.ok and Path(repo, "pkg/new.py").read_text() == "def new():\n    return 1\n"
    assert Path(repo, "pkg/a.py").read_text() == "a = 2\n"
    assert P.revert(run).status == "reverted"
    assert not Path(repo, "pkg/new.py").exists() and Path(repo, "pkg/a.py").read_text() == "a = 1\n"


def test_a_file_that_appeared_since_verification_is_refused(tmp_path):
    repo, run = created_run(tmp_path)
    Path(repo, "pkg/new.py").write_text("# someone else's file\n")
    r = P.promote(run)
    assert r.status == "refused" and "now exists" in r.detail
    assert Path(repo, "pkg/new.py").read_text() == "# someone else's file\n"  # untouched


# -- an exception mid-promotion: never half-written, always recoverable (Codex review, 1.3) --------
#
# The finding: an exception after the writes left unverified files applied while the journal said
# `promoted`, so `recover` reported nothing to recover -- even though `pca promote` tells the user
# to run it. Two modified files and one created file, so every undo path runs.

THREE = {"a.py": ("a = 1\n", "a = 2\n"), "b.py": ("b = 1\n", "b = 2\n"), "new.py": (None, "n = 1\n")}
PROMOTED = {"a.py": b"a = 2\n", "b.py": b"b = 2\n", "new.py": b"n = 1\n"}


def tree(repo) -> dict[str, bytes]:
    """Every file in the repository: what "exactly as before" compares. A stray temp file shows too."""
    root = Path(repo)
    return {str(p.relative_to(root)): p.read_bytes() for p in sorted(root.rglob("*")) if p.is_file()}


def notes(e: pytest.ExceptionInfo) -> str:
    return " ".join(getattr(e.value, "__notes__", []))


def passes(patch, sel):
    return PASS


@pytest.mark.parametrize("failing", ["a.py", "b.py", "new.py"])
def test_an_error_mid_write_leaves_the_repo_exactly_as_before(tmp_path, monkeypatch, failing):
    repo, run = handmade_run(tmp_path, THREE)
    before = tree(repo)
    real = P._atomic_write

    def disk_full(path, data):
        if os.path.basename(path) == failing and data == PROMOTED[failing]:
            raise OSError(28, "No space left on device")  # an error the process survives: not a kill
        real(path, data)

    monkeypatch.setattr(P, "_atomic_write", disk_full)
    with pytest.raises(OSError, match="No space") as e:
        P.promote(run, verifier=passes)
    monkeypatch.setattr(P, "_atomic_write", real)

    assert tree(repo) == before  # what was written is put back before the error leaves promote()
    assert journal(run)["state"] == "reverted" and "as it was" in notes(e)
    assert P.recover(run).status == "nothing" and tree(repo) == before
    assert P.promote(run, verifier=passes).status == "verified"  # with room on the disk, it finishes
    assert tree(repo) == PROMOTED


@pytest.mark.parametrize("error", [VerifierUnavailable("the container exited before its report"),
                                   KeyboardInterrupt()], ids=["verifier-unavailable", "ctrl-c"])
def test_an_exception_in_the_reverify_leaves_recover_a_promotion_to_undo(tmp_path, error):
    repo, run = handmade_run(tmp_path, THREE)
    before = tree(repo)

    def raises(patch, sel):
        raise error

    with pytest.raises(type(error)):
        P.promote(run, verifier=raises)
    assert tree(repo) == PROMOTED  # fully written, never half -- but never verified either,
    assert journal(run)["state"] == "verifying"  # so the journal must not call it finished
    p = P.promote(run, verifier=passes)
    assert p.status == "refused" and "recover" in p.detail  # not "nothing: already promoted"
    r = P.recover(run)
    assert r.status == "recovered" and tree(repo) == before and journal(run)["state"] == "reverted"
    assert P.promote(run, verifier=passes).status == "verified"  # and the run can be promoted again


def test_a_failed_reverify_whose_undo_is_refused_stays_recoverable(tmp_path):
    repo, run = handmade_run(tmp_path, THREE)
    before = tree(repo)

    def fails_while_the_user_saves(patch, sel):
        Path(repo, "b.py").write_text("b = 2  # mine\n")  # saved in an editor while the tests ran
        return FAIL

    r = P.promote(run, verifier=fails_while_the_user_saves)
    assert r.status == "refused" and "edited after promotion" in r.detail
    assert Path(repo, "b.py").read_text() == "b = 2  # mine\n"  # their edit is never overwritten
    assert journal(run)["state"] == "verifying"  # the check FAILED: recording `promoted` was the bug
    assert P.promote(run).status == "refused"
    assert P.recover(run).status == "refused"  # their edit is still in the way...
    Path(repo, "b.py").write_text("b = 2\n")  # ...until they move it
    assert P.recover(run).status == "recovered" and tree(repo) == before


def test_when_putting_the_files_back_fails_too_recover_still_can(tmp_path, monkeypatch):
    repo, run = handmade_run(tmp_path, THREE)
    before = tree(repo)
    real = P._atomic_write
    written = []

    def disk_fills_after_the_first_file(path, data):
        if written:
            raise OSError(28, "No space left on device")
        written.append(path)
        real(path, data)

    monkeypatch.setattr(P, "_atomic_write", disk_fills_after_the_first_file)
    with pytest.raises(OSError, match="No space") as e:
        P.promote(run)
    monkeypatch.setattr(P, "_atomic_write", real)

    assert tree(repo) != before  # a.py is still written: the undo itself hit the full disk
    assert journal(run)["state"] == "reverting" and "recover" in notes(e)  # the journal says so
    assert P.promote(run).status == "refused"
    assert P.recover(run).status == "recovered" and tree(repo) == before


def test_an_interrupted_revert_is_finished_by_recover(tmp_path, monkeypatch):
    repo, run = handmade_run(tmp_path, THREE)
    before = tree(repo)
    assert P.promote(run, verifier=passes).status == "verified"
    real = P._atomic_write
    calls = []

    def dies_on_second(path, data):
        calls.append(path)
        if len(calls) == 2:
            raise KeyboardInterrupt  # killed after a.py is restored, before b.py
        real(path, data)

    monkeypatch.setattr(P, "_atomic_write", dies_on_second)
    with pytest.raises(KeyboardInterrupt):
        P.revert(run)
    monkeypatch.setattr(P, "_atomic_write", real)

    assert Path(repo, "a.py").read_text() == "a = 1\n" and Path(repo, "b.py").read_text() == "b = 2\n"
    assert journal(run)["state"] == "reverting"  # not still `verified`
    assert P.promote(run).status == "refused"  # not "nothing: already verified"
    assert P.recover(run).status == "recovered" and tree(repo) == before


def test_pca_recover_restores_what_a_reverify_that_could_not_run_left(tmp_path):
    """The exact advice `pca promote` prints when the re-verify fails to run, followed."""
    repo, run = handmade_run(tmp_path, THREE)
    before = tree(repo)

    def dies(patch, sel):
        raise VerifierUnavailable("the container exited before its report")

    def cli_run(argv, deps):
        buf = io.StringIO()
        return cli.main(argv, deps=deps, out=buf), json.loads(buf.getvalue())

    code, out = cli_run(["promote", run, "--json"], cli.Deps(make_verifier=lambda r: dies))
    assert code == 2 and f"pca recover {run}" in out["error"]
    code, out = cli_run(["recover", run, "--json"], cli.Deps())
    assert code == 0 and out["status"] == "recovered" and tree(repo) == before


# -- the record of what was checked (2e) ----------------------------------------------------------

def recorded(run, **fields):
    """Add fields to a run's receipt (final.json: tier, base, checks)."""
    path = Path(run, "final.json")
    path.write_text(json.dumps({**json.loads(path.read_text()), **fields}))


def calls_to(answers: dict):
    """A verifier answering by selector, and the list of its calls."""
    calls = []

    def verifier(patch, sel):
        calls.append((patch, list(sel)))
        return answers[tuple(sel)]
    return verifier, calls


SUITE = {"kind": "suite", "selector": [], "baseline_failing": ["t::old"], "baseline_passed": 2,
         "baseline_outcomes": {}, "status": "ran", "outcome": "pass"}
OLD = Failure(test="t::old", kind="failure", message="", text="")


def test_promote_refuses_when_the_base_moved(tmp_path):
    repo, run = handmade_run(tmp_path, THREE)
    recorded(run, base=P.base_sha256(repo))
    Path(repo, "c.py").write_text("c = 1\n")  # a file the diff does not touch
    before = tree(repo)
    r = P.promote(run, verifier=passes)
    assert r.status == "refused" and "moved since the patch was checked" in r.detail and tree(repo) == before
    Path(repo, "c.py").unlink()
    assert P.promote(run, verifier=passes).status == "verified"


def test_promote_reruns_the_selection_and_the_whole_suite_against_its_baseline(tmp_path):
    repo, run = handmade_run(tmp_path, THREE)
    recorded(run, checks=[{"kind": "tests", "selector": ["t.py"], "targets": ["t.py"], "status": "ran",
                           "outcome": "pass"}, SUITE])
    before = tree(repo)
    fewer = Report(status="fail", applied=True, passed=1, failed=1, total=2, failures=[OLD])
    v, calls = calls_to({("t.py",): PASS, (): fewer})
    r = P.promote(run, verifier=v)
    assert r.status == "reverted" and "1 fewer passing (2 before, 1 now)" in r.detail and tree(repo) == before
    assert calls == [(None, ["t.py"]), (None, [])]
    same = Report(status="fail", applied=True, passed=2, failed=1, total=3, failures=[OLD])
    v, calls = calls_to({("t.py",): PASS, (): same})
    assert P.promote(run, verifier=v).status == "verified" and calls == [(None, ["t.py"]), (None, [])]


def test_the_suite_check_compares_identities_when_both_sides_name_them(tmp_path):
    repo, run = handmade_run(tmp_path, THREE)
    suite = {**SUITE, "baseline_failing": [], "baseline_outcomes": {"t::a": "passed", "t::b": "passed"}}
    recorded(run, checks=[suite])
    before = tree(repo)
    skipped = Report(status="pass", applied=True, passed=2, skipped=1, total=3,
                     outcomes={"t::a": "passed", "t::b": "skipped", "t::c": "passed"})
    v, _ = calls_to({(): skipped})
    r = P.promote(run, verifier=v)
    assert r.status == "reverted" and "1 now skipped: t::b" in r.detail and tree(repo) == before


def test_the_suite_check_refuses_a_new_failing_test_absent_from_the_baseline(tmp_path):
    repo, run = handmade_run(tmp_path, THREE)
    suite = {**SUITE, "baseline_failing": [], "baseline_outcomes": {"t::a": "passed"}}
    recorded(run, checks=[suite])
    before = tree(repo)
    new = Failure(test="t::new", kind="failure", message="", text="")
    rep = Report(status="fail", applied=True, passed=1, failed=1, total=2, failures=[new],
                 outcomes={"t::a": "passed", "t::new": "failed"})
    v, _ = calls_to({(): rep})
    r = P.promote(run, verifier=v)
    assert r.status == "reverted" and "1 newly failing: t::new" in r.detail and tree(repo) == before


def test_a_loop_run_with_a_suite_baseline_reruns_the_whole_suite(repo, baseline, tmp_path):
    run = str(tmp_path / "run")
    assert fix(repo, SELECTOR, scripted(FIX_ANSWER), FakeVerifier(baseline), run, suite=[]).status == "fixed"
    v, calls = calls_to({tuple(SELECTOR): PASS, (): Report(status="pass", applied=True, passed=3, total=3)})
    assert P.promote(run, verifier=v).status == "verified"
    assert calls == [(None, SELECTOR), (None, [])]


def test_a_static_record_needs_a_verifier_that_can_run_static_checks(tmp_path):
    repo, run = handmade_run(tmp_path, THREE)
    recorded(run, tier=3, checks=[{"kind": "static", "names": ["ruff"], "status": "ran", "outcome": "pass"}])
    before = tree(repo)
    r = P.promote(run, verifier=passes)  # a plain function: no .check
    assert r.status == "refused" and "static checks only" in r.detail and tree(repo) == before


def test_the_suite_check_reruns_a_newly_failing_test_once_before_reverting(tmp_path):
    """FX10 (SK 2026-12-05): a suite test that fails once and passes on its rerun is flaky, not a regression."""
    repo, run = handmade_run(tmp_path, THREE)
    Path(repo, "tests").mkdir()
    Path(repo, "tests", "test_x.py").write_text("")  # so the identity has a node id to select
    flaky, flaky_id = "tests.test_x::test_flaky", "tests/test_x.py::test_flaky"
    recorded(run, base=P.base_sha256(repo),  # test_x.py is part of the repository the run started from
             checks=[{**SUITE, "baseline_failing": [], "baseline_outcomes": {"t::a": "passed", flaky: "passed"}}])
    rep = Report(status="fail", applied=True, passed=1, failed=1, total=2,
                 failures=[Failure(test=flaky, kind="failure", message="", text="")],
                 outcomes={"t::a": "passed", flaky: "failed"})
    again = Report(status="fail", applied=True, failed=1, total=1, outcomes={flaky: "failed"})
    v, calls = calls_to({(): rep, (flaky_id,): again})
    r = P.promote(run, verifier=v)
    assert r.status == "reverted" and f"1 newly failing: {flaky}" in r.detail
    assert calls == [(None, []), (None, [flaky_id])]
    passed = Report(status="pass", applied=True, passed=1, total=1, outcomes={flaky: "passed"})
    v, calls = calls_to({(): rep, (flaky_id,): passed})
    r = P.promote(run, verifier=v)
    assert r.status == "verified" and f"1 flaky (passed on a rerun): {flaky}" in r.detail
    assert calls == [(None, []), (None, [flaky_id])]
    assert journal(run)["verify"][0]["flaky"] == [flaky]


def test_promote_refuses_a_null_base_on_a_supported_repository(tmp_path):
    """Phase 11 fix F2 (P2): None means "no supported language"; on a repository that has one, the base check
    runs and refuses, instead of being skipped because the recorded base is falsy."""
    repo, run = handmade_run(tmp_path, THREE)
    assert P.base_sha256(repo) is not None
    recorded(run, base=None)
    before = tree(repo)
    r = P.promote(run, verifier=passes)
    assert r.status == "refused" and "moved since the patch was checked" in r.detail and tree(repo) == before
