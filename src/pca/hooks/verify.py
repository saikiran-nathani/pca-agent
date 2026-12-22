"""Verify the session's change on Claude Code's Stop hook, and write a receipt.

`on_stop` reads the pytest node ids recorded at the session's first prompt, builds the agent's whole change
against HEAD as one binary-safe patch (through a temporary git index, never the user's own), extracts a clean
copy of HEAD as the verification base, runs the selector on base + patch through the container verifier,
writes a receipt under `state_dir/receipt/NNN/` and returns a `systemMessage`. It never blocks the stop (no
`decision` key, ever). When the verifier cannot run, no receipt is written and the message says `unverified`.

The two file contracts T5 writes:
- `state_dir/selector.json`: `{"selector": ["tests/test_m.py::test_x", ...]}` -- a JSON object whose
  `"selector"` is a list of pytest node ids (non-empty str, repo-root-relative, de-duplicated, in prompt
  order). T5 writes it on the session's first UserPromptSubmit whenever inject or verify is on and at least one
  node id was found. Absent file, or an empty list: no selector.
- `state_dir/start.json`: the start manifest, written once by T5 on the session's first UserPromptSubmit
  whenever verify is on (whether or not node ids were found), before the agent changes anything:
  `json.dumps(pca.agent.snapshot.source_hashes(<repo root>))`, i.e. `{"rel/path.py": "<64 lowercase hex>",
  ...}` or `null` (repository with no supported language), written to a temp file then `os.replace`d, never
  overwritten. T6 only reads it. Absent or unreadable: `start=None` and the message says `base unknown`.
  (`receipt.make` forbids a base taken at the finish, so T6 never computes it at Stop.)

Every outcome appends one JSON line to `state_dir/events.jsonl`:
`{"event": "Stop", "switch": "verify", "decision": "skipped|unavailable|passed|failed", "detail": str,
"ms": int}`.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import shutil
import subprocess
import tarfile
import tempfile
import time
from pathlib import Path
from typing import Any

PRODUCER = "pca-hooks-claude"
SELECTOR_FILE = "selector.json"
START_FILE = "start.json"
EVENTS_FILE = "events.jsonl"
RECEIPT_DIR = "receipt"
SUITE_WAIVED = "the Stop hook runs only the selected tests"
GIT_TIMEOUT_S = 120


class PatchError(RuntimeError):
    """The change could not be turned into a patch."""


def _git(root: str, *args: str, env: dict[str, str] | None = None) -> bytes:
    """`git -C root *args`, stdout as bytes; PatchError with git's stderr on a non-zero exit."""
    try:
        p = subprocess.run(
            ["git", "-C", root, *args], capture_output=True, timeout=GIT_TIMEOUT_S, env=env
        )
    except (OSError, subprocess.TimeoutExpired) as e:
        raise PatchError(f"git {args[0]}: {e}") from e
    if p.returncode != 0:
        raise PatchError(f"git {args[0]} failed: {p.stderr.decode(errors='replace').strip()[-400:]}")
    return p.stdout


def _event(state_dir: Path, decision: str, detail: str, t0: float) -> None:
    state_dir.mkdir(parents=True, exist_ok=True)
    line = json.dumps(
        {
            "event": "Stop",
            "switch": "verify",
            "decision": decision,
            "detail": detail,
            "ms": int((time.monotonic() - t0) * 1000),
        }
    )
    with open(state_dir / EVENTS_FILE, "a", encoding="utf-8") as f:
        f.write(line + "\n")


def _read_selector(state_dir: Path) -> tuple[list[str], str]:
    path = state_dir / SELECTOR_FILE
    if not path.exists():
        return [], "no selector"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return [], "unreadable selector.json"
    if not isinstance(data, dict) or not isinstance(data.get("selector"), list):
        return [], "unreadable selector.json"
    items = data["selector"]
    if any(not isinstance(i, str) or not i for i in items):
        return [], "unreadable selector.json"
    if not items:
        return [], "no selector"
    return list(dict.fromkeys(items)), ""


def _valid_hash(v: Any) -> bool:
    return (
        isinstance(v, str)
        and len(v) == 64
        and all(c in "0123456789abcdef" for c in v)
    )


def _read_start(state_dir: Path) -> tuple[dict[str, str] | None, bool]:
    path = state_dir / START_FILE
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None, False
    if data is None:
        return None, True
    if isinstance(data, dict) and all(
        isinstance(k, str) and _valid_hash(v) for k, v in data.items()
    ):
        return data, True
    return None, False


def _repo_root(cwd: str) -> str:
    try:
        root = _git(cwd, "rev-parse", "--show-toplevel").decode().strip()
    except PatchError as e:
        raise PatchError(f"{cwd} is not inside a git work tree with git available") from e
    try:
        _git(root, "rev-parse", "--verify", "-q", "HEAD")
    except PatchError as e:
        raise PatchError(
            "the repository has no commit yet, so there is no base to verify against"
        ) from e
    return root


def build_patch(root: str, state_dir: Path) -> tuple[str, dict[str, str | None]]:
    """The whole change against HEAD as one binary-safe patch, and the preimage hashes."""
    state_dir.mkdir(parents=True, exist_ok=True)
    index = state_dir / f"stop-index-{os.getpid()}"
    env = {**os.environ, "GIT_INDEX_FILE": str(index)}
    pathspec = ["--", "."]
    sd, rt = Path(state_dir).resolve(), Path(root).resolve()
    if sd.is_relative_to(rt):
        pathspec.append(f":(exclude){sd.relative_to(rt).as_posix()}")
    try:
        _git(root, "read-tree", "HEAD", env=env)
        _git(root, "add", "-A", *pathspec, env=env)
        raw = _git(
            root, "diff", "--cached", "--binary", "--no-renames", "--no-color", "--no-ext-diff",
            "HEAD", env=env,
        )
        names = _git(
            root, "diff", "--cached", "--name-only", "-z", "--no-renames", "HEAD", env=env
        )
    finally:
        for f in (index, index.with_name(index.name + ".lock")):
            with contextlib.suppress(FileNotFoundError):
                f.unlink()
    try:
        patch = raw.decode("utf-8")
    except UnicodeDecodeError as e:
        raise PatchError("the change holds a text file that is not UTF-8") from e
    preimages: dict[str, str | None] = {}
    for name in sorted(n for n in names.decode("utf-8", errors="surrogateescape").split("\0") if n):
        try:
            p = subprocess.run(
                ["git", "-C", root, "cat-file", "blob", f"HEAD:{name}"],
                capture_output=True, timeout=GIT_TIMEOUT_S,
            )
        except (OSError, subprocess.TimeoutExpired) as e:
            raise PatchError(f"git cat-file: {e}") from e
        preimages[name] = hashlib.sha256(p.stdout).hexdigest() if p.returncode == 0 else None
    return patch, preimages


def extract_base(root: str, state_dir: Path) -> Path:
    """A clean extraction of HEAD, streamed from `git archive` into a new dir under state_dir."""
    state_dir.mkdir(parents=True, exist_ok=True)
    base = Path(tempfile.mkdtemp(prefix="base-", dir=state_dir))
    try:
        proc = subprocess.Popen(
            ["git", "-C", root, "archive", "--format=tar", "HEAD"],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        )
    except OSError as e:
        shutil.rmtree(base, ignore_errors=True)
        raise PatchError(f"git archive failed: {e}") from e
    try:
        with tarfile.open(fileobj=proc.stdout, mode="r|") as tf:
            tf.extractall(base, filter="data")
        _, err = proc.communicate(timeout=GIT_TIMEOUT_S)
    except (tarfile.TarError, subprocess.TimeoutExpired) as e:
        proc.kill()
        proc.communicate()
        shutil.rmtree(base, ignore_errors=True)
        raise PatchError(f"git archive failed: {e}") from e
    if proc.returncode != 0:
        shutil.rmtree(base, ignore_errors=True)
        raise PatchError(f"git archive failed: {err.decode(errors='replace').strip()[-400:]}")
    return base


def _next_run_dir(state_dir: Path) -> Path:
    parent = state_dir / RECEIPT_DIR
    parent.mkdir(parents=True, exist_ok=True)
    n = 1 + max((int(p.name) for p in parent.iterdir() if p.name.isdigit()), default=0)
    while True:
        try:
            d = parent / f"{n:03d}"
            d.mkdir()
            return d
        except FileExistsError:
            n += 1


def _checks(report: Any, selector: list[str]) -> list[dict]:
    from pca.agent import receipt as R

    if report.status == "pass":
        return [R.tests_check(selector, selector), R.waived("suite", SUITE_WAIVED)]
    return [
        {
            "kind": "tests",
            "selector": list(selector),
            "targets": list(selector),
            "status": "ran",
            "outcome": report.status,
            "failing": sorted({f.test for f in report.failures}),
        },
        R.waived("suite", SUITE_WAIVED),
    ]


def _unverified(state_dir: Path, reason: str, t0: float) -> dict:
    _event(state_dir, "unavailable", f"verify unavailable: {reason}", t0)
    return {"systemMessage": f"PCA verify: unverified ({reason}); no receipt written"}


def on_stop(payload: dict, state_dir: Path, *, verifier_factory=None) -> dict | None:
    """Verify the session's change on Stop; report only, never block. See the module docstring."""
    if payload.get("stop_hook_active") is True:
        return None
    t0 = time.monotonic()
    state_dir = Path(state_dir)
    selector, why = _read_selector(state_dir)
    if not selector:
        _event(state_dir, "skipped", f"verify skipped: {why}", t0)
        return None
    from pca.agent import receipt as R
    from pca.agent.bridge import ContainerVerifier, VerifierUnavailable

    factory = verifier_factory or ContainerVerifier
    cwd = payload.get("cwd")
    if not isinstance(cwd, str) or not cwd:
        return _unverified(state_dir, "the Stop payload has no cwd", t0)
    try:
        root = _repo_root(cwd)
        patch, preimages = build_patch(root, state_dir)
        base = extract_base(root, state_dir)
    except PatchError as e:
        return _unverified(state_dir, f"cannot build the patch: {e}", t0)
    try:
        report = factory(str(base))(patch, selector)
    except VerifierUnavailable as e:
        return _unverified(state_dir, str(e), t0)
    finally:
        shutil.rmtree(base, ignore_errors=True)
    start, known = _read_start(state_dir)
    rec = R.make(
        producer=PRODUCER, repo=root, patch=patch, preimages=preimages, selector=selector,
        targets=selector, suite_args=None, tier=None, checks=_checks(report, selector),
        start=start,
    )
    run_dir = _next_run_dir(state_dir)
    R.write(str(run_dir), rec)
    with open(run_dir / "final.diff", "w", encoding="utf-8", newline="") as f:
        f.write(patch)
    path = run_dir / "final.json"
    msg = f"PCA verify: {report.passed}/{report.total} passed"
    if report.status != "pass":
        msg += f", status {report.status}"
    msg += f", receipt {path}"
    if not known:
        msg += " (base unknown: no start manifest)"
    _event(state_dir, "passed" if report.status == "pass" else "failed", msg, t0)
    return {"systemMessage": msg}
