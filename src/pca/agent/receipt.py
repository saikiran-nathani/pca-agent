"""The verification receipt (H1, 2026-12-13): one record per finished run, naming exactly what ran.

Every producer that ends a run `fixed` -- the repair loop, the plan (`fix_with_plan`, the fallback after the
loop, a saved plan's `pca run-plan`, `pca do`), the approved test-first fix and the static-only path -- writes
it as RUN/final.json, beside final.diff, once. `pca promote` reads only this record: it refuses one that is
missing, unreadable or from before receipts, refuses when the base or the patch moved, and replays exactly
the checks whose status is `ran` -- the recorded test selection with its targets, each counted by its own
outcome (loop.unverified_targets); the whole suite with the recorded arguments against the recorded baseline;
the static checks by name.

    {"receipt": 1, "producer": "loop", "patch_sha256": ..., "preimages": {path: sha256 | None},
     "base": the digest of the run's start manifest (pca.agent.snapshot) | None, "commit": git HEAD | None,
     "selector": [...], "targets": [...], "suite_args": [...] | None, "tier": 1 | 2 | 3 | 4 | None,
     "checks": [{"kind": "tests" | "suite" | "static", "status": "ran" | "unavailable" | "waived", ...}]}

A `ran` check also says `"outcome": "pass"` (a run ends `fixed` only when every check it ran passed); an
`unavailable` or `waived` one says why in `reason` and is never replayed. `validate` refuses a receipt with
any field of the wrong shape, naming the field; `write` publishes final.json once, even when two writers race.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import subprocess
import tempfile

from pca.agent import snapshot
from pca.agent.digest import raw_sha256
from pca.sandbox.verify import Report

VERSION = 1
FINAL = "final.json"
PRODUCERS = ("loop", "plan", "fallback", "run-plan", "do", "test-first", "static-only")
_DIGEST = re.compile(r"[0-9a-f]{64}")
KINDS = ("tests", "suite", "static")
STATUSES = ("ran", "unavailable", "waived")
# NEEDS-OWNER (H1, decision 1): False refuses a final.json written before receipts; True promotes it the
# old way (promote._legacy_checks), with the old weaknesses (A2, A3, A4).
ACCEPT_LEGACY_RECORDS = False
# NEEDS-OWNER (H1, decision 2): False records the commit as provenance only; True also refuses promotion
# when HEAD moved since the run, even with every source file unchanged.
REFUSE_ON_COMMIT_MOVE = False


class ReceiptError(ValueError):
    """A receipt that is missing, malformed, or would overwrite another one."""


def sha256(text: str) -> str:
    """The patch digest a receipt records: sha256 of the exact bytes (pca.agent.digest)."""
    return raw_sha256(text)


def head_commit(repo: str) -> str | None:
    """The repository's HEAD commit, or None outside git (or with no commit yet)."""
    try:
        r = subprocess.run(["git", "-C", repo, "rev-parse", "--verify", "-q", "HEAD"],
                           capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return (r.stdout.strip() or None) if r.returncode == 0 else None


def tests_check(selector: list[str], targets: list[str], *, approved: list[str] | None = None) -> dict:
    """The selected-test check a run passed: rerun `selector`; every target must pass by its own outcome."""
    check = {"kind": "tests", "selector": list(selector), "targets": list(targets), "status": "ran",
             "outcome": "pass"}
    if approved is not None:
        check["approved"] = list(approved)
    return check


def suite_entry(suite_args: list[str] | None, baseline: Report | dict | None, reason: str = "") -> dict:
    """The whole-suite check as it happened: `waived` when the run had none (`suite_args` None), `unavailable`
    when its baseline did not reach a verdict (or was never taken), else `ran` with the baseline promotion
    compares against and the exact arguments it ran with."""
    from pca.agent.promote import suite_check  # lazy: promote imports this module
    if suite_args is None:
        return {"kind": "suite", "status": "waived", "reason": reason or "the whole-suite check was turned off"}
    rep = baseline.to_dict() if isinstance(baseline, Report) else baseline
    check = suite_check(rep, list(suite_args))
    if check is None:
        seen = (rep or {}).get("status") or "never taken"
        return {"kind": "suite", "selector": list(suite_args), "status": "unavailable",
                "reason": reason or f"the whole-suite baseline was {seen}"}
    return {**check, "status": "ran", "outcome": "pass"}


def static_entry(names: list[str]) -> dict:
    return {"kind": "static", "names": list(names), "status": "ran", "outcome": "pass"}


def waived(kind: str, reason: str) -> dict:
    return {"kind": kind, "status": "waived", "reason": reason}


def make(*, producer: str, repo: str, patch: str, preimages: dict, selector: list[str], targets: list[str],
         suite_args: list[str] | None, tier: int | None, checks: list[dict],
         start: dict[str, str] | None) -> dict:
    """A receipt for `patch`. Its `base` is the digest of the run's start manifest: `start`, the per-file hashes
    pca.agent.snapshot.take recorded before the run's first verifier call -- not an atomic snapshot of the
    repository at one moment, and never read again at the finish (H5). Promotion refuses when the repository's
    source files no longer digest to it, so an untouched source file that changed at any time after the run
    started moves the base. None for a repository with no supported language (D19). Required, so no producer
    can write a base taken at the finish."""
    return {"receipt": VERSION, "producer": producer, "patch_sha256": sha256(patch),
            "preimages": dict(preimages), "base": snapshot.digest(start), "commit": head_commit(repo),
            "selector": list(selector), "targets": list(targets),
            "suite_args": None if suite_args is None else list(suite_args), "tier": tier,
            "checks": [dict(c) for c in checks]}


def _strs(value: object, *, nonempty: bool = False) -> bool:
    """`value` is a list of str (non-empty, of non-empty strings, when `nonempty`)."""
    if not isinstance(value, list) or not all(isinstance(x, str) for x in value):
        return False
    return not nonempty or (bool(value) and all(value))


def validate(rec: dict) -> dict:
    """`rec` when it is a receipt promotion can replay; else ReceiptError naming the field that is wrong.

    Fail-closed (D3): the version is the int VERSION (a bool is refused), the producer one of PRODUCERS, `base`
    present and a digest or None (None: base_sha256 does not support the repository). A ran tests check names
    its `selector` and `targets` as non-empty lists of non-empty str; only producer "do" may record both
    empty together (the whole-suite form, H1 decision 3); a ran suite check its `selector` as a list of str (empty: a
    whole-suite run with no arguments) and the baseline suite_check recorded (`baseline_failing` a list of str,
    `baseline_passed` an int, `baseline_outcomes` a dict); a ran static check its `names`, a non-empty list of
    non-empty str. Every ran check says `"outcome": "pass"`, and at least one check ran."""
    if "receipt" not in rec:
        raise ReceiptError("this run was saved before verification receipts (H1, 2026-12-13): nothing records "
                           "which checks it passed; re-run pca fix")
    version = rec["receipt"]
    if type(version) is not int or version != VERSION:
        raise ReceiptError(f"unknown receipt version {version!r} in 'receipt' (this pca reads {VERSION})")
    if rec.get("producer") not in PRODUCERS:
        raise ReceiptError(f"the receipt's 'producer' {rec.get('producer')!r} is not one of {', '.join(PRODUCERS)}")
    base = rec.get("base", "missing")
    # A digest (snapshot.digest's sha256 hex) or None; "" or any other string is refused, never read as "no base"
    # (phase 11 fix F1: promote used to skip its base check for a falsy base).
    if not (base is None or (isinstance(base, str) and _DIGEST.fullmatch(base))):
        raise ReceiptError("the receipt's 'base' is missing or neither a digest nor null")
    for key, kind in (("patch_sha256", str), ("preimages", dict), ("selector", list), ("targets", list),
                      ("checks", list)):
        if not isinstance(rec.get(key), kind):
            raise ReceiptError(f"the receipt's {key!r} is missing or not a {kind.__name__}")
    for c in rec["checks"]:
        if not isinstance(c, dict) or c.get("kind") not in KINDS or c.get("status") not in STATUSES:
            raise ReceiptError(f"the receipt holds a check it cannot replay: {c!r}")
        if c["status"] != "ran":
            continue
        kind = c["kind"]
        if kind == "tests":
            # Both empty is the whole-suite form, and only pca do records it (H1 decision 3).
            whole = rec["producer"] == "do" and c.get("selector") == [] and c.get("targets") == []
            for key in ("selector", "targets"):
                if not _strs(c.get(key), nonempty=not whole):
                    raise ReceiptError(f"a recorded tests check's {key!r} is missing or not a non-empty list of "
                                       "str (both empty, the whole-suite form, only for producer 'do')")
        elif kind == "suite":
            if not _strs(c.get("selector")):
                raise ReceiptError("a recorded suite check's 'selector' is missing or not a list of str")
            for key, ok in (("baseline_failing", _strs(c.get("baseline_failing"))),
                            ("baseline_passed", type(c.get("baseline_passed")) is int),
                            ("baseline_outcomes", isinstance(c.get("baseline_outcomes"), dict))):
                if not ok:
                    raise ReceiptError(f"a recorded suite check's {key!r} is missing or of the wrong type")
        elif not _strs(c.get("names"), nonempty=True):
            raise ReceiptError("a recorded static check's 'names' is not a non-empty list of check names")
        if c.get("outcome") != "pass":
            raise ReceiptError(f"a recorded {kind} check's 'outcome' is {c.get('outcome')!r}, not 'pass'")
    if not ran(rec):
        raise ReceiptError("the receipt records no check that ran; nothing can re-verify this patch")
    return rec


def ran(rec: dict) -> list[dict]:
    """The checks promotion replays, in the recorded order."""
    return [c for c in rec.get("checks") or [] if isinstance(c, dict) and c.get("status") == "ran"]


def suite_ran(rec: dict | None) -> bool:
    """Whether the run's whole-suite check ran (what `suite_check` reports)."""
    return any(c["kind"] == "suite" for c in ran(rec or {}))


def _publish(run_dir: str, path: str, rec: dict) -> None:
    """Put `rec` at `path` without ever replacing a file there (FileExistsError when another writer won)."""
    data = json.dumps(rec, indent=2)
    fd, tmp = tempfile.mkstemp(dir=run_dir, prefix=".final.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        try:
            os.link(tmp, path)  # a hard link never replaces an existing file
        except FileExistsError:
            raise
        except OSError:  # this filesystem refuses hard links: an exclusive create instead
            with open(path, "x", encoding="utf-8") as fh:
                fh.write(data)
                fh.flush()
                os.fsync(fh.fileno())
    finally:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(tmp)


def _existing(path: str, rec: dict) -> dict | None:
    """The receipt already at `path` when it is for `rec`'s patch; None when `path` held a pre-receipt record,
    now moved aside to final.pre-receipt.json; ReceiptError for anything else, which stays where it is."""
    try:
        with open(path, encoding="utf-8") as fh:
            old = json.load(fh)
    except (OSError, ValueError):
        old = None
    if not isinstance(old, dict):
        raise ReceiptError(f"{path} exists but cannot be read; it is kept as evidence; start a new run")
    if "receipt" not in old:
        os.replace(path, path[: -len(".json")] + ".pre-receipt.json")
        return None
    validate(old)
    if old.get("patch_sha256") == rec["patch_sha256"]:
        return old
    raise ReceiptError(f"{path} already records another patch; start a new run")


def write(run_dir: str, rec: dict) -> dict:
    """Write `rec` as RUN/final.json, once, even when two writers race (D6). Returns the receipt on disk.

    The JSON goes to a private temp file in `run_dir` (flushed and fsynced) and is published with `os.link`,
    which never replaces an existing file (`open(path, "x")` where the filesystem refuses hard links). When
    final.json is already there, or another writer published first: an unreadable one, or one that is not a
    JSON object, raises ReceiptError and is kept as evidence; a receipt is validated, then returned when it
    records the same patch (a resumed run ending on the same patch) and refused with ReceiptError when it
    records another; a record from before receipts is moved aside to final.pre-receipt.json and `rec`
    published in its place."""
    path = os.path.join(run_dir, FINAL)
    if os.path.exists(path):
        old = _existing(path, rec)
        if old is not None:
            return old
    try:
        _publish(run_dir, path, rec)
    except FileExistsError:
        old = _existing(path, rec)
        if old is not None:
            return old
        _publish(run_dir, path, rec)
    return rec
