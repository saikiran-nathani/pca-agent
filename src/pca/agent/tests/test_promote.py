"""Promotion: the only writer to the user's repository, so every refusal and every crash path."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path

import pytest

from pca.agent import promote as P
from pca.agent.edits import _diff
from pca.agent.loop import fix
from pca.agent.tests.conftest import FIXED_LINE, SELECTOR
from pca.agent.tests.test_loop import FIX_ANSWER, FakeVerifier, scripted
from pca.sandbox.verify import Report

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


def handmade_run(tmp_path, changes: dict[str, tuple[str, str]]) -> tuple[str, str]:
    """A fixed run touching several files, built directly: {rel: (before, after)}."""
    repo = tmp_path / "multi"
    for rel, (before, _) in changes.items():
        (repo / rel).parent.mkdir(parents=True, exist_ok=True)
        (repo / rel).write_text(before)
    patch = "".join(_diff(rel, b, a) for rel, (b, a) in sorted(changes.items()))
    run = tmp_path / "run_multi"
    run.mkdir()
    (run / "state.json").write_text(json.dumps({"status": "fixed", "repo": str(repo)}))
    (run / "final.diff").write_text(patch)
    (run / "final.json").write_text(json.dumps({
        "patch_sha256": sha(patch.encode()), "selector": ["t.py"],
        "preimages": {rel: sha(b.encode()) for rel, (b, _) in changes.items()}}))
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
    (run / "final.json").write_text(json.dumps({
        "patch_sha256": sha(patch.encode()), "selector": ["t.py"],
        "preimages": {"pkg/new.py": None, "pkg/a.py": sha(b"a = 1\n")}}))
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
