"""The container side of tier 3: run a language's static checks once and print the report as JSON.

    python -m pca.sandbox.check_cli [--lang NAME] /target   # patch from /in/patch.diff

The tree is copied, prepared and patched as verify() does it (the same helpers and the same
containment refusal); then every command the adapter's static_checks(tree) returns runs under
verify's limits. A check is read from its own output, never from its exit code alone: a missing
executable, unreadable output or a failed run with no issue is `error`, never `pass` (D34). An
adapter with no static_checks, or a project that configures none, is `none`: tier 3 is
unavailable, which is not a pass. A check whose argv is empty is a tool the adapter found absent
from the image (clippy): it is `skipped`, never run and never a pass, and summarize leaves it out
of the overall status. A failed run with no issue keeps the last TAIL_LINES lines of stderr (D43).
The report goes on ONE line prefixed with `MARKER`. An inbox this side cannot read prints no report and exits 3,
as in verify_cli: a harness failure, never a check of "no patch".
"""

from __future__ import annotations

import json
import os
import re
import shutil
import sys
import tempfile
from collections.abc import Callable
from typing import Any

from pca.lang import UnsupportedLanguage, for_repo
from pca.lang.base import Adapter, TestCommand
from pca.sandbox.executor import _clip
from pca.sandbox.verify import (
    DEFAULT_CPU_S,
    DEFAULT_FSIZE_MB,
    DEFAULT_MEM_MB,
    DEFAULT_WALL_S,
    _apply,
    _copy_ignore,
    _env,
    _run_tests,
    require_containment,
)
from pca.sandbox.verify_cli import inbox_unreadable, read_inbox

MARKER = "PCA-CHECK-JSON "
PATCH_FILE = "/in/patch.diff"
USAGE = "usage: check_cli [--lang NAME] REPO"
NONE_DETAIL = "no static check is configured"
MAX_ISSUES = 200  # per list in one check; `detail` carries the full counts
TAIL_LINES = 20  # stderr lines kept when a check fails without an issue (D43)
TAIL_CHARS = 2000
_UNSAFE = re.compile(r"[^A-Za-z0-9_-]")

Parser = Callable[[str, str], tuple[list[dict[str, Any]], list[dict[str, Any]]]]


def result(
    name: str,
    *,
    ran: bool,
    status: str,
    issues: list[dict[str, Any]] | None = None,
    warnings: list[dict[str, Any]] | None = None,
    detail: str = "",
) -> dict[str, Any]:
    return {
        "name": name,
        "ran": ran,
        "status": status,
        "issues": list(issues or [])[:MAX_ISSUES],
        "warnings": list(warnings or [])[:MAX_ISSUES],
        "detail": detail,
    }


def none_result() -> dict[str, Any]:
    return result("none", ran=False, status="none", detail=NONE_DETAIL)


def skipped_result(name: str) -> dict[str, Any]:
    return result(
        name, ran=False, status="skipped",
        detail=f"{name} is not available in this image; it did not run, which is not a pass",
    )


def _tail(text: str) -> str:
    """The last TAIL_LINES lines of `text`, then at most its last TAIL_CHARS characters."""
    kept = "\n".join(text.rstrip("\n").splitlines()[-TAIL_LINES:])
    return kept if len(kept) <= TAIL_CHARS else "..." + kept[-TAIL_CHARS:]


def report(status: str, checks: list[dict[str, Any]], detail: str = "") -> dict[str, Any]:
    return {"status": status, "checks": checks, "detail": detail}


def summarize(checks: list[dict[str, Any]]) -> str:
    statuses = {c["status"] for c in checks} - {"skipped"}
    if not statuses or statuses == {"none"}:
        return "none"
    if "error" in statuses:
        return "error"
    if "fail" in statuses:
        return "fail"
    return "pass" if statuses == {"pass"} else "error"


def _executable(argv0: str, path: str) -> str | None:
    if os.path.isabs(argv0):
        return argv0 if os.path.isfile(argv0) and os.access(argv0, os.X_OK) else None
    return shutil.which(argv0, path=path)


def run_check(
    name: str,
    argv: list[str],
    parse: Parser,
    tree: str,
    scratch: str,
    env: dict[str, str],
    *,
    wall_s: int = DEFAULT_WALL_S,
    cpu_s: int = DEFAULT_CPU_S,
    mem_mb: int = DEFAULT_MEM_MB,
    fsize_mb: int = DEFAULT_FSIZE_MB,
) -> dict[str, Any]:
    """Run one check in `tree` under verify's limits and read it from its own output."""
    exe = _executable(argv[0], env.get("PATH", ""))
    if exe is None:
        return result(
            name, ran=False, status="error",
            detail=f"executable not found: {argv[0]}; the check did not run, which is not a pass",
        )
    out_path = os.path.join(scratch, f"check-{_UNSAFE.sub('_', name)}.out")
    cmd = TestCommand(argv=[exe, *argv[1:]], env=env, report=out_path, from_stdout=True)
    out, err, rc, timed_out, overflowed = _run_tests(
        cmd, tree, scratch, wall_s, cpu_s, mem_mb, fsize_mb
    )
    if timed_out:
        return result(name, ran=True, status="error", detail=f"{name} did not finish within {wall_s}s")
    if overflowed:
        return result(
            name, ran=True, status="error",
            detail=f"output limit: {name}'s output reached the {fsize_mb} MiB file-size limit "
            f"(RLIMIT_FSIZE); exit {rc}",
        )
    try:
        issues, warnings = parse(out, tree)
    except ValueError as exc:
        return result(
            name, ran=True, status="error",
            detail=f"unreadable {name} output ({exc}); exit {rc}; stderr: {_clip(err, 2000)}",
        )
    if issues:
        return result(
            name, ran=True, status="fail", issues=issues, warnings=warnings,
            detail=f"{len(issues)} issue(s), {len(warnings)} warning(s); exit {rc}",
        )
    if rc != 0:
        return result(
            name, ran=True, status="error", warnings=warnings,
            detail=f"{name} exited {rc} and reported no issue; stderr (last {TAIL_LINES} lines): "
            f"{_tail(err)}",
        )
    return result(
        name, ran=True, status="pass", warnings=warnings,
        detail=f"no issues, {len(warnings)} warning(s)",
    )


def _check_env(adapter: Adapter, home: str, tree: str) -> dict[str, str]:
    static_env = getattr(adapter, "static_env", None)
    return static_env(home) if static_env is not None else _env(home, tree)


def check(
    patch: str | None,
    repo: str,
    *,
    lang: str | None = None,
    wall_s: int = DEFAULT_WALL_S,
    cpu_s: int = DEFAULT_CPU_S,
    mem_mb: int = DEFAULT_MEM_MB,
    fsize_mb: int = DEFAULT_FSIZE_MB,
) -> dict[str, Any]:
    """Apply `patch` to a throwaway copy of `repo` and run the adapter's static checks on it.

    Raises `NotContained` outside the container, as verify() does. Never writes to `repo`.
    """
    require_containment()
    repo = os.path.abspath(repo)
    if not os.path.isdir(repo):
        return report("error", [], f"no such repository: {repo}")
    try:
        adapter = for_repo(repo, lang)
    except UnsupportedLanguage as exc:
        return report("error", [], str(exc))
    static_checks = getattr(adapter, "static_checks", None)
    if static_checks is None:
        return report("none", [none_result()])

    scratch = tempfile.mkdtemp(prefix="pca-check-")
    tree = os.path.join(scratch, "repo")
    home = os.path.join(scratch, "home")
    try:
        os.mkdir(home)
        shutil.copytree(repo, tree, symlinks=True, ignore=_copy_ignore(adapter))
        adapter.prepare_tree(tree)
        if patch:
            applied, why = _apply(patch, tree)
            if not applied:
                return report("error", [], "patch rejected: " + _clip(why, 2000))
        checks = list(static_checks(tree))
        if not checks:
            return report("none", [none_result()])
        env = _check_env(adapter, home, tree)
        results = [
            run_check(
                name, argv, parse, tree, scratch, env,
                wall_s=wall_s, cpu_s=cpu_s, mem_mb=mem_mb, fsize_mb=fsize_mb,
            )
            if argv
            else skipped_result(name)
            for name, argv, parse in checks
        ]
        return report(summarize(results), results)
    finally:
        shutil.rmtree(scratch, ignore_errors=True)


def main(argv: list[str]) -> int:
    lang = None
    if argv[:1] == ["--lang"]:
        if len(argv) < 2:
            print(USAGE, file=sys.stderr)
            return 2
        lang, argv = argv[1], argv[2:]
    if len(argv) != 1:
        print(USAGE, file=sys.stderr)
        return 2
    try:
        patch = read_inbox(PATCH_FILE)
    except OSError as e:  # never checked as "no patch": exit 3, no report line (verify_cli.inbox_unreadable)
        return inbox_unreadable(e)
    try:
        rep = check(patch, argv[0], lang=lang)
    except Exception as e:  # NotContained included: report it, never print a fake pass
        rep = report("error", [], f"{type(e).__name__}: {e}")
    print(MARKER + json.dumps(rep))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
