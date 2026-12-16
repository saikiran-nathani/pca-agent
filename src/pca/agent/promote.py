"""Promotion — phase 2.4. The only code in PCA that writes to the user's repository.

    promote(run_dir, verifier=...)                 final.diff → the real files, all or nothing
    revert(run_dir)                                put the originals back
    recover(run_dir)                               undo a promotion or a revert that did not finish

**Preconditions, every one checked before the first byte is written:**

* the run's status is `fixed` and `final.json` matches `final.diff` (sha256);
* every touched file still holds **exactly** the bytes the diff was built on — the pre-image
  hashes recorded by `build_patch`. `git apply` alone would not catch an edit elsewhere in the
  file, and then what lands is not what `verify()` measured;
* no touched path is a symlink or resolves outside the repository;
* when the record names the base it was checked on (`base`: the digest of the run's start manifest,
  pca.agent.snapshot, taken before the run's first verifier call), the repository's source files still
  digest to it (`base_sha256`). A change to a file the diff does not touch, made at any time after the run
  started, moved what was checked.

**Stage, journal, then write.** The diff is applied with `git apply` to copies in a temp dir
(never `--unsafe-paths`), so a patch that does not apply fails there, with nothing touched. The
originals are copied into `run_dir/backup/` and `promote.json` is set to `writing` *before* the
first file changes. Each file is written to a sibling temp file, fsynced, and `os.replace`d into
place — atomic per file. Atomic across files is what the journal is for. An error the process
survives (a full disk, a read-only file) is undone *before* it propagates, so every file is as
it was, never half-written. A kill cannot be undone in-process, and Ctrl-C deliberately is not
(`KeyboardInterrupt` is not an `Exception`, and an undo is one more thing to interrupt): the
journal still says `writing`, and `recover()` puts every file back.

**Then the real repository is verified, by the checks the run's receipt says ran and nothing else**
(`final.json`, pca.agent.receipt): the recorded test selection, every recorded target passing by its own
outcome (loop.unverified_targets; tier 2: every approved identity, testfirst.judge_after); the whole suite
with the recorded arguments against the recorded baseline; the static checks by name, every one run and
passing. A record from before receipts is refused (receipt.ACCEPT_LEGACY_RECORDS). If they do not pass — the repository moved somewhere the
diff did not touch, or the environment differs — the promotion is reverted and says why. A diff
that passed in a scratch copy is evidence; the repository passing is the result. Until the check
passes the journal says `verifying`, not `promoted`, so a verifier that raises (Docker went away)
or a Ctrl-C during the tests leaves files that `recover()` undoes — the advice `pca promote`
prints. Recording `promoted` before the check was the bug (docs/codex review.md, priority 1.3):
`recover()` then reported nothing to recover over unverified files.

**The journal's states.** `writing` → `verifying` → `verified`, or `writing` → `promoted` with no
verifier; `reverting` → `reverted` on the way back. `writing`, `verifying` and `reverting` are
UNFINISHED: `promote()` will not stack a promotion on them and `recover()` undoes them.
`promoted`, `verified` and `reverted` are finished, and `recover()` leaves them alone.

`revert()` only restores a file whose current bytes are the promoted ones. If the user has
edited it since, it refuses for every file rather than overwrite their work. It sets `reverting`
before its first restore, so a revert killed halfway is finished by `recover()`, not left
looking like the promotion it half-undid.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import tempfile
from collections.abc import Callable
from dataclasses import dataclass, field

from pca.agent import receipt as R
from pca.agent import snapshot
from pca.lang import UnsupportedLanguage, for_repo
from pca.sandbox.verify import Failure, Report

Verifier = Callable[[str | None, list[str] | None], Report]
Checker = Callable[[str | None], dict]
USABLE_SUITE = ("pass", "fail", "error")  # a whole-suite run that reached a verdict (loop.py's rule)

JOURNAL = "promote.json"

# A journal in one of these states describes a repository that no finished operation left: promote()
# refuses to stack on it, and recover() undoes it.
UNFINISHED = {
    "writing": "an earlier promotion was interrupted while writing",
    "verifying": "an earlier promotion was written but never verified",
    "reverting": "an earlier revert was interrupted",
}


@dataclass
class PromoteResult:
    status: str  # promoted | verified | reverted | refused | recovered | nothing
    detail: str = ""
    files: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return self.status in ("promoted", "verified")


def _sha(path: str) -> str | None:
    if not os.path.exists(path):
        return None
    with open(path, "rb") as fh:
        return hashlib.sha256(fh.read()).hexdigest()


def _sha_bytes(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def _load(path: str) -> dict:
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def _save(path: str, obj: dict) -> None:
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(obj, fh, indent=2)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)


def _atomic_write(path: str, data: bytes) -> None:
    """Sibling temp file, fsync, rename. Same directory, so the rename cannot cross filesystems."""
    mode = os.stat(path).st_mode & 0o7777 if os.path.exists(path) else 0o644
    os.makedirs(os.path.dirname(path), exist_ok=True)  # a created file may live in a new package
    fd, tmp = tempfile.mkstemp(prefix=".pca-", dir=os.path.dirname(path))
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


def base_sha256(repo: str) -> str | None:
    """The digest of the repository's source files now: sha256 over (path, sha256) of every non-ignored file the
    repository's adapter calls source, in os.walk order (pca.agent.snapshot.digest of snapshot.source_hashes,
    the same function that digests a run's start manifest into its receipt's `base`). None when the repository
    has no supported language."""
    return snapshot.digest(snapshot.source_hashes(repo))


def suite_check(report: dict | None, selector: list[str]) -> dict | None:
    """The whole-suite check a run passed, from its suite baseline (a Report as a dict); None if unusable."""
    if not report or report.get("status") not in USABLE_SUITE:
        return None
    return {"kind": "suite", "selector": list(selector),
            "baseline_failing": sorted({f["test"] for f in report.get("failures") or []}),
            "baseline_passed": int(report.get("passed") or 0),
            "baseline_outcomes": dict(report.get("outcomes") or {})}


def _legacy_checks(run_dir: str, state: dict, final: dict) -> list[dict]:
    """The checks a record written before `checks` existed passed (a loop or plan run, an old static-only run)."""
    if "static_only" in state:
        static = (state.get("evidence") or {}).get("static") or {}
        return [{"kind": "static", "names": list(static.get("ran") or [])}]
    checks = [{"kind": "tests", "selector": list(final.get("selector") or [])}]
    try:
        suite = suite_check(_load(os.path.join(run_dir, "suite-baseline.json")), [])
    except (OSError, ValueError):
        suite = None
    return checks + ([suite] if suite else [])


def _suite_worse(report: Report, check: dict, verifier: Verifier | None = None,
                 repo: str = "") -> tuple[str, list[str]]:
    """What got worse against the recorded suite baseline, worded by the loop's rule (2c), "" when nothing;
    and the newly failing tests that passed when `verifier` reran them once in `repo` (flaky, SK 2026-12-05)."""
    # lazy: loop pulls in the bridge, and testfirst imports this module at load
    from pca.agent.loop import describe_regression, recheck_flaky, regressed, regressions
    base = Report(status="pass", applied=True, passed=int(check.get("baseline_passed") or 0),
                  failures=[Failure(test=t, kind="failure", message="", text="")
                            for t in check.get("baseline_failing") or []],
                  outcomes=dict(check.get("baseline_outcomes") or {}))
    reg = regressions(base, report)
    if verifier is not None and repo:
        try:
            lang = for_repo(repo)
        except UnsupportedLanguage:
            lang = None
        if lang is not None:
            reg = recheck_flaky(verifier, None, base, report, reg, lambda n: lang.nodeid(n, repo))
    return (describe_regression(reg) if regressed(reg) else ""), list(reg.get("flaky") or [])


def _rerun(check: dict, verifier: Verifier, checker: Checker | None,
           repo: str = "") -> tuple[bool, str, dict]:
    """(passed, what it showed, what to journal) for one recorded check, run on the real repository."""
    if check["kind"] == "static":
        # Only the checks the receipt names decide (D5): a check it does not name, and the report's overall
        # status, never do. The container still runs its default set (selecting inside pca.sandbox is not here).
        rep = checker(None) if checker is not None else {"status": "error", "checks": []}
        names = [str(n) for n in check.get("names") or []]
        seen = {c.get("name"): c for c in rep.get("checks") or [] if isinstance(c, dict)}
        passed = [n for n in names if seen.get(n, {}).get("ran") and seen[n].get("status") == "pass"]
        not_run = [n for n in names if n not in passed and not seen.get(n, {}).get("ran")]
        failed = [f"{n} ({seen[n].get('status')})" for n in names if n not in passed and n not in not_run]
        ok = bool(names) and not not_run and not failed
        parts = (([f"did not run: {', '.join(not_run)}"] if not_run else [])
                 + ([f"did not pass: {', '.join(failed)}"] if failed else []))
        why = (f"static checks passed in the real repository: {', '.join(passed)}" if ok else
               "the recorded static checks " + ("; ".join(parts) or "name no check")
               + (f" ({rep.get('detail')})" if rep.get("detail") else ""))
        ran = [c.get("name") for c in rep.get("checks") or [] if isinstance(c, dict) and c.get("ran")]
        return ok, why, {"kind": "static", "status": rep.get("status"), "ran": ran, "names": names}
    report = verifier(None, check.get("selector") or [])
    entry = {"kind": check["kind"], "status": report.status, "passed": report.passed, "failed": report.failed}
    if check["kind"] == "suite":
        from pca.agent.loop import describe_flaky  # lazy, as in _suite_worse
        worse, flaky = _suite_worse(report, check, verifier, repo)
        ok = report.status in USABLE_SUITE and not worse
        if flaky:
            entry["flaky"] = flaky
        why = (f"the whole suite does not regress ({report.passed} passed)" if ok else
               f"the whole suite regressed ({report.status}: {worse or report.detail})")
        if ok and flaky:
            why += f"; {describe_flaky(flaky)}"
        return ok, why, entry
    entry["selector"] = list(check.get("selector") or [])
    entry["outcomes"] = dict(report.outcomes)
    if check.get("approved"):
        from pca.agent.testfirst import judge_after  # lazy: testfirst imports this module
        verdict = judge_after(report, list(check["approved"]))
        return verdict.ok, verdict.detail, entry
    # Each recorded target counts only by its own outcome, by the loop's rule (2a, H1): a passing run whose
    # target was skipped or never ran is not a pass.
    from pca.agent.loop import describe_targets, unverified_targets  # lazy, as in _suite_worse
    try:
        lang = for_repo(repo) if repo else None
    except UnsupportedLanguage:
        lang = None
    nodeid = (lambda n: lang.nodeid(n, repo)) if lang is not None else None
    unverified = unverified_targets(list(check.get("targets") or []), report, nodeid) if report.ok else {}
    if unverified:
        entry["unverified"] = unverified
        return False, "the selected tests report pass, but " + describe_targets(unverified), entry
    why = report.detail or (report.failures[0].message if report.failures else report.status)
    return report.ok, (f"{report.passed} passed in the real repository" if report.ok
                       else f"{report.status}: {why}"), entry


def _inside(repo: str, rel: str) -> str | None:
    """Absolute path of `rel` if it is a regular, non-symlink path inside `repo`; else None."""
    full = os.path.join(repo, rel)
    real = os.path.realpath(full)
    if os.path.islink(full) or not real.startswith(os.path.realpath(repo) + os.sep):
        return None
    return full


def _stage(repo: str, files: list[str], patch: str) -> dict[str, bytes]:
    """Apply the diff to copies of the touched files in a temp dir; return the new bytes."""
    with tempfile.TemporaryDirectory(prefix="pca-stage-") as stage:
        for rel in files:
            dst = os.path.join(stage, rel)
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            if os.path.exists(os.path.join(repo, rel)):  # a file the patch creates has nothing to copy
                shutil.copy2(os.path.join(repo, rel), dst)
        # Outside any git repository on purpose: `git apply` then behaves as a plain patch tool
        # that still refuses paths escaping the directory.
        r = subprocess.run(["git", "apply", "--whitespace=nowarn", "-"], input=patch, cwd=stage,
                           capture_output=True, text=True, timeout=60)
        if r.returncode != 0:
            raise ValueError(f"the verified diff does not apply: {r.stderr.strip()[:500]}")
        out = {}
        for rel in files:
            with open(os.path.join(stage, rel), "rb") as fh:
                out[rel] = fh.read()
        return out


def _undo_failed_write(run_dir: str, error: Exception) -> None:
    """Put back what a promotion wrote before `error`, and note on the error what that left.

    The undo is revert(), which checks every file before touching one and moves the journal on only
    as far as it got: refused, the journal still says `writing`; failed partway, `reverting`. Either
    way recover() can finish it once the cause (their edit, the full disk) is dealt with.
    """
    try:
        r = revert(run_dir)
    except Exception as undo:
        error.add_note(f"putting the files back failed too ({undo!r}); run recover() once that is fixed")
        return
    if r.status == "reverted":
        error.add_note(f"nothing was kept: every file is back as it was ({r.detail})")
    else:
        error.add_note(f"the files written so far were not put back ({r.detail}); run recover() once that is resolved")


def promote(run_dir: str, *, verifier: Verifier | None = None, checker: Checker | None = None) -> PromoteResult:
    """Replay the receipt's ran checks exactly as recorded: no caller can replace the recorded test selection
    (D4). `checker` (default: `verifier.check`) runs the static checks a tier-3 record names."""
    jpath = os.path.join(run_dir, JOURNAL)
    if os.path.exists(jpath):
        j = _load(jpath)
        if j["state"] in UNFINISHED:
            return PromoteResult("refused", f"{UNFINISHED[j['state']]}; run recover() first")
        if j["state"] in ("promoted", "verified"):
            return PromoteResult("nothing", f"already {j['state']}", list(j["files"]))

    try:
        state = _load(os.path.join(run_dir, "state.json"))
        # Status before artifacts: "the run ended exhausted" is the useful refusal, not
        # "final.json is missing", which is only a consequence of it.
        if state.get("status") != "fixed":
            return PromoteResult("refused", f"the run's status is {state.get('status')!r}, not 'fixed'")
        final = _load(os.path.join(run_dir, "final.json"))
        with open(os.path.join(run_dir, "final.diff"), encoding="utf-8") as fh:
            patch = fh.read()
    except FileNotFoundError as e:
        return PromoteResult("refused", f"not a finished run: {os.path.basename(e.filename or '')} is missing")
    except ValueError as e:
        return PromoteResult("refused", f"the run's record is unreadable: {e}")
    legacy = isinstance(final, dict) and "receipt" not in final and R.ACCEPT_LEGACY_RECORDS
    if not legacy:
        try:
            R.validate(final if isinstance(final, dict) else {})
        except R.ReceiptError as e:
            return PromoteResult("refused", str(e))
    if _sha_bytes(patch.encode()) != final.get("patch_sha256"):
        return PromoteResult("refused", "final.diff does not match the diff that was verified")

    repo = state["repo"]
    pre: dict[str, str | None] = final.get("preimages") or {}  # None: the patch creates the file
    if not pre:
        return PromoteResult("refused", "the run changed no file: nothing to promote (no pre-image hashes "
                                        "recorded)")
    files = sorted(pre)

    for rel in files:
        full = _inside(repo, rel)
        if full is None:
            return PromoteResult("refused", f"{rel} is a symlink or outside the repository")
        if _sha(full) != pre[rel]:
            if pre[rel] is None:
                return PromoteResult("refused", f"{rel} now exists, but the patch creates it; re-run pca fix")
            return PromoteResult("refused", f"{rel} changed since the patch was verified; re-run pca fix")
    if not legacy or final.get("base"):  # fix F2: None (no supported language) is compared too, never skipped
        now = base_sha256(repo)
        if now != final.get("base"):
            return PromoteResult("refused", f"the repository moved since the patch was checked (base "
                                            f"{str(final.get('base'))[:12]}, now {str(now)[:12]}); re-run pca fix")
    if R.REFUSE_ON_COMMIT_MOVE and final.get("commit") and R.head_commit(repo) != final["commit"]:
        return PromoteResult("refused", f"HEAD moved since the patch was checked (was {final['commit'][:12]}); "
                                        "re-run pca fix")
    checks = _legacy_checks(run_dir, state, final) if legacy else [dict(c) for c in R.ran(final)]
    if checker is None:
        checker = getattr(verifier, "check", None)
    if verifier is not None and checker is None and any(c["kind"] == "static" for c in checks):
        return PromoteResult("refused", "this run was checked by static checks only, and the verifier given "
                                        "cannot run them")

    try:
        post = _stage(repo, files, patch)
    except (ValueError, subprocess.TimeoutExpired) as e:
        return PromoteResult("refused", str(e))

    backup = os.path.join(run_dir, "backup")
    for rel in files:
        if pre[rel] is None:
            continue  # nothing to back up: revert deletes what promotion created
        dst = os.path.join(backup, rel)
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        shutil.copy2(os.path.join(repo, rel), dst)

    journal = {"state": "writing", "repo": repo,
               "files": {rel: {"pre": pre[rel], "post": _sha_bytes(post[rel])} for rel in files}}
    _save(jpath, journal)  # BEFORE the first write: a crash from here on is recoverable
    try:
        for rel in files:
            _atomic_write(os.path.join(repo, rel), post[rel])
    except Exception as e:  # not BaseException: a kill or Ctrl-C is recover()'s, from `writing`
        _undo_failed_write(run_dir, e)
        raise
    # The check belongs to the promotion: `verifying` until it passes, so an exception or a kill inside
    # the verifier leaves recover() an unverified promotion to undo, not a `promoted` it leaves alone.
    journal["state"] = "promoted" if verifier is None else "verifying"
    _save(jpath, journal)

    if verifier is None:
        return PromoteResult("promoted", "written; not re-verified (no verifier given)", files)

    journal["verify"] = []
    shown = []
    for check in checks:
        ok, why, entry = _rerun(check, verifier, checker, repo)
        journal["verify"].append(entry)
        if not ok:
            _save(jpath, journal)  # still `verifying`: if the revert below is refused, recover() can retry it
            r = revert(run_dir)
            return PromoteResult("reverted" if r.status == "reverted" else "refused",
                                 f"the real repository did not pass after promotion ({why}); {r.detail}", files)
        shown.append(why)
    journal["state"] = "verified"
    _save(jpath, journal)
    return PromoteResult("verified", "; ".join(shown) or "nothing to rerun", files)


def revert(run_dir: str) -> PromoteResult:
    jpath = os.path.join(run_dir, JOURNAL)
    if not os.path.exists(jpath):
        return PromoteResult("nothing", "nothing was promoted from this run")
    j = _load(jpath)
    if j["state"] == "reverted":
        return PromoteResult("nothing", "already reverted", list(j["files"]))
    repo, files = j["repo"], j["files"]

    # All-or-nothing: check every file before restoring any.
    to_restore = []
    for rel, h in files.items():
        cur = _sha(os.path.join(repo, rel))
        if cur == h["post"]:
            to_restore.append(rel)
        elif cur != h["pre"]:
            return PromoteResult("refused", f"{rel} was edited after promotion; not overwriting your changes")
    # Every backup is read and checked BEFORE any file is touched; the first version checked each one
    # as it restored it, so a corrupt backup late in the list left the earlier files restored.
    restore: dict[str, bytes | None] = {}
    for rel in to_restore:
        if files[rel]["pre"] is None:
            restore[rel] = None  # promotion created it: undo by deleting
            continue
        with open(os.path.join(run_dir, "backup", rel), "rb") as fh:
            data = fh.read()
        if _sha_bytes(data) != files[rel]["pre"]:
            return PromoteResult("refused", f"the backup of {rel} is corrupt; restore it by hand")
        restore[rel] = data
    if restore:
        # BEFORE the first restore: killed halfway, a revert of a `verified` promotion would leave the
        # journal saying `verified` over half-restored files, and recover() would leave it alone.
        j["state"] = "reverting"
        _save(jpath, j)
    for rel, data in restore.items():
        if data is None:
            os.unlink(os.path.join(repo, rel))
        else:
            _atomic_write(os.path.join(repo, rel), data)
    j["state"] = "reverted"
    _save(jpath, j)
    return PromoteResult("reverted", f"restored {len(to_restore)} file(s)", sorted(files))


def recover(run_dir: str) -> PromoteResult:
    """Undo whatever did not finish: a promotion killed while writing, one written but never verified
    (the verifier raised, the tests were interrupted, or the failed check's revert was refused), or a
    revert killed halfway. Leaves finished promotions alone."""
    jpath = os.path.join(run_dir, JOURNAL)
    if not os.path.exists(jpath) or _load(jpath)["state"] not in UNFINISHED:
        return PromoteResult("nothing", "no interrupted promotion")
    r = revert(run_dir)
    return PromoteResult("recovered" if r.status == "reverted" else r.status, r.detail, r.files)
