"""`pca` — the command line. Phase 2.5. JSON first.

    pca fix TEST_ID... [--repo DIR] [--model NAME] [--max-attempts N] [--budget TOKENS] [--resume RUN]
    pca promote RUN [--no-verify]
    pca revert RUN
    pca recover RUN
    pca status [RUN]
    pca env [--repo DIR] [--check]     build the project's dependency image (the only network step)

**Every command builds one result dict.** `--json` prints it as a single JSON object on stdout;
without it, the same dict is rendered for a person. There is no second code path for humans, so
the two outputs cannot disagree — the contract that keeps a later AI Workspace or MCP
integration cheap (DECISIONS S11).

**Exit codes are part of the contract:**

    0  done: fixed / already passing · promoted / verified / nothing to do · status read
    1  ran, and did not get there: exhausted, no_progress, refused, reverted, ...
    2  could not run: bad arguments, Docker unreachable, model server unreachable, not a run folder

A harness failure is 2 and never 1, for the same reason the bridge raises instead of returning a
Report: "the model could not fix it" and "Docker was off" must never look the same.

Model and verifier are built through `Deps`, so tests drive the whole CLI with fakes.
"""

from __future__ import annotations

import argparse
import ipaddress
import json
import os
import sys
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import TextIO
from urllib.parse import urlparse

from pca.agent import promote as promotion
from pca.agent.bridge import VerifierUnavailable
from pca.agent.loop import TERMINAL, fix
from pca.model.client import OLLAMA_URL, ModelError, OllamaClient

DEFAULT_MODEL = os.environ.get("PCA_MODEL", "qwen2.5-coder:32b")  # DECISIONS L1, 2026-11-27
RUNS_ROOT = Path(os.environ.get("PCA_RUNS", Path.home() / ".local" / "state" / "pca" / "runs"))

EXIT_DONE, EXIT_NOT_DONE, EXIT_ERROR = 0, 1, 2


def _default_verifier(repo: str):
    from pca.agent.bridge import ContainerVerifier  # needs docker on PATH; only built when used
    return ContainerVerifier(repo)


@dataclass
class Deps:
    make_client: Callable[[str, str], object] = lambda model, url: OllamaClient(model, url)
    make_verifier: Callable[[str], object] = _default_verifier
    clock: Callable[[], float] = time.monotonic
    now: Callable[[], str] = field(default=lambda: time.strftime("%Y%m%d-%H%M%S"))


def _is_local(url: str) -> bool:
    host = urlparse(url).hostname or ""
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _load(path: Path) -> dict | None:
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return None


# ------------------------------------------------------------------------------- commands


def cmd_fix(a: argparse.Namespace, deps: Deps, log: Callable[[str], None]) -> tuple[dict, int]:
    repo = os.path.abspath(a.repo)
    if not os.path.isdir(repo):
        return {"error": f"no such repository: {repo}"}, EXIT_ERROR
    if a.resume:
        run_dir = os.path.abspath(a.resume)
    else:
        run_dir = str(RUNS_ROOT / f"{os.path.basename(repo)}-{deps.now()}")

    tokens = {"prompt": 0, "completion": 0, "calls": 0}
    try:
        client = deps.make_client(a.model, a.url)
        verifier = deps.make_verifier(repo)
    except (VerifierUnavailable, ModelError) as e:
        return {"error": str(e), "run_dir": run_dir}, EXIT_ERROR

    def propose(prompt: str, n: int) -> str:
        # Temperature 0 first; a little variety after a failure, seeded so a rerun is the same.
        c = client.chat([{"role": "user", "content": prompt}], max_tokens=512,
                        temperature=0.0 if n == 1 else 0.4, seed=n)
        tokens["prompt"] += c.prompt_tokens
        tokens["completion"] += c.completion_tokens
        tokens["calls"] += 1
        return c.text

    t0 = deps.clock()
    try:
        r = fix(repo, a.selector, propose, verifier, run_dir, max_attempts=a.max_attempts,
                budget=a.budget, resume=bool(a.resume), log=log)
    except (VerifierUnavailable, ModelError) as e:
        # The run folder holds every completed step; `--resume RUN` continues from it.
        return {"error": f"{type(e).__name__}: {e}", "run_dir": run_dir,
                "resume": f"pca fix {' '.join(a.selector)} --repo {repo} --resume {run_dir}"}, EXIT_ERROR

    final = _load(Path(run_dir, "final.json")) or {}
    sent = 0 if _is_local(a.url) else tokens["prompt"] + tokens["completion"]
    out = {
        "status": r.status, "ok": r.ok, "detail": r.detail,
        "repo": repo, "selector": a.selector, "model": a.model, "run_dir": run_dir,
        "attempts": [asdict(x) for x in r.attempts],
        "files": sorted(final.get("preimages", {})),
        "final_patch": r.final_patch,
        "seconds": round(deps.clock() - t0, 1),
        "tokens": tokens,
        "tokens_sent_off_machine": sent,
    }
    if r.ok:
        out["next"] = f"pca promote {run_dir}"
    return out, EXIT_DONE if r.status in ("fixed", "already_passing") else EXIT_NOT_DONE


def _run_state(run_dir: str) -> tuple[dict | None, dict | None]:
    return _load(Path(run_dir, "state.json")), _load(Path(run_dir, promotion.JOURNAL))


def cmd_promote(a: argparse.Namespace, deps: Deps, log) -> tuple[dict, int]:
    run_dir = os.path.abspath(a.run)
    state, _ = _run_state(run_dir)
    if state is None:
        return {"error": f"not a run folder (no readable state.json): {run_dir}"}, EXIT_ERROR
    verifier = None
    if not a.no_verify:
        try:
            verifier = deps.make_verifier(state["repo"])
        except VerifierUnavailable as e:
            return {"error": f"{e}; re-run with --no-verify to promote without re-verifying"}, EXIT_ERROR
    try:
        r = promotion.promote(run_dir, verifier=verifier)
    except VerifierUnavailable as e:
        return {"error": f"re-verify failed to run: {e}. Run `pca recover {run_dir}` to restore the files."}, EXIT_ERROR
    return {"run_dir": run_dir, **asdict(r)}, EXIT_DONE if r.ok or r.status == "nothing" else EXIT_NOT_DONE


def _undo(fn, a) -> tuple[dict, int]:
    run_dir = os.path.abspath(a.run)
    if _run_state(run_dir)[0] is None:
        return {"error": f"not a run folder (no readable state.json): {run_dir}"}, EXIT_ERROR
    r = fn(run_dir)
    return {"run_dir": run_dir, **asdict(r)}, EXIT_DONE if r.status in ("reverted", "recovered", "nothing") else EXIT_NOT_DONE


def _summary(run_dir: Path) -> dict:
    state, journal = _run_state(str(run_dir))
    state = state or {}
    return {
        "run_dir": str(run_dir), "repo": state.get("repo"), "selector": state.get("selector"),
        "status": state.get("status", "unreadable"), "detail": state.get("detail", ""),
        "attempts": len(state.get("attempts", [])),
        "promotion": (journal or {}).get("state"),
    }


def cmd_env(a: argparse.Namespace, deps: Deps, log) -> tuple[dict, int]:
    from pca.agent import env
    repo = os.path.abspath(a.repo)
    if not os.path.isdir(repo):
        return {"error": f"no such repository: {repo}"}, EXIT_ERROR
    try:
        spec = env.detect(repo)
        if a.check:
            if not spec.needed:
                return {**env.describe(spec), "image": env.BASE_IMAGE, "built": True}, EXIT_DONE
            tag = env.image_tag(spec)
            built = env.image_exists(tag)
            return {**env.describe(spec), "image": tag, "built": built}, EXIT_DONE if built else EXIT_NOT_DONE
        log(f"env       {len(spec.requirements)} requirement(s) from {', '.join(spec.sources) or 'nothing'} -- network ON for this step")
        r = env.build(spec)
    except FileNotFoundError as e:  # docker or uv missing from PATH
        return {"error": f"{e.filename or e} not found"}, EXIT_ERROR
    out = {**env.describe(spec), "image": r.image, "built": r.ok, "detail": r.detail}
    if not r.ok:
        out["log_tail"] = r.log_tail
    return out, EXIT_DONE if r.ok else EXIT_NOT_DONE


def cmd_status(a: argparse.Namespace, deps: Deps, log) -> tuple[dict, int]:
    if a.run:
        run_dir = Path(os.path.abspath(a.run))
        if _run_state(str(run_dir))[0] is None:
            return {"error": f"not a run folder (no readable state.json): {run_dir}"}, EXIT_ERROR
        return {"run": _summary(run_dir)}, EXIT_DONE
    runs = sorted((p for p in RUNS_ROOT.glob("*") if (p / "state.json").exists()),
                  key=lambda p: p.stat().st_mtime, reverse=True)
    return {"runs_root": str(RUNS_ROOT), "runs": [_summary(p) for p in runs[: a.limit]],
            "total": len(runs)}, EXIT_DONE


# ------------------------------------------------------------------------------- rendering


def render(command: str, d: dict) -> str:
    """The person-facing view of exactly the dict --json prints."""
    if "error" in d:
        lines = [f"  error     {d['error']}"]
        if d.get("resume"):
            lines.append(f"  resume    {d['resume']}")
        return "\n".join(lines)
    if command == "fix":
        n = len(d["attempts"])
        lines = ["", f"  {d['status']:9} {d['detail']}",
                 f"  {n} attempt{'s' if n != 1 else ''} · {d['seconds']:.0f}s · "
                 f"{d['tokens_sent_off_machine']} tokens sent off this machine"]
        if d.get("next"):
            lines += [f"  review    {d['run_dir']}/final.diff", f"  apply     {d['next']}"]
        else:
            lines.append(f"  run       {d['run_dir']}")
        return "\n".join(lines)
    if command == "env":
        lines = [f"  {'built' if d['built'] else 'not built':9} {d['image']}",
                 f"  from      {', '.join(d['sources']) or '-'} · {len(d['requirements'])} requirement(s)"]
        lines += [f"  dropped   {x}  (installs the project itself; tests import the scratch copy)" for x in d["dropped"]]
        lines += [f"  warning   {w}" for w in d["warnings"]]
        if d.get("detail"):
            lines.append(f"  detail    {d['detail']}")
        if d.get("log_tail"):
            lines.append(d["log_tail"])
        return "\n".join(lines)
    if command in ("promote", "revert", "recover"):
        files = ", ".join(d.get("files", [])) or "-"
        return f"  {d['status']:9} {d['detail']}\n  files     {files}"
    if command == "status":
        if "run" in d:
            r = d["run"]
            return (f"  {r['status']:15} {r['attempts']} attempt(s) · promotion: {r['promotion'] or '-'}\n"
                    f"  repo      {r['repo']}\n  tests     {' '.join(r['selector'] or [])}\n  run       {r['run_dir']}")
        if not d["runs"]:
            return f"  no runs under {d['runs_root']}"
        rows = [f"  {r['status']:15} {r['promotion'] or '-':9} {os.path.basename(r['run_dir'])}" for r in d["runs"]]
        return "\n".join([f"  {d['total']} run(s) under {d['runs_root']}", *rows])
    return json.dumps(d, indent=2)


# ------------------------------------------------------------------------------- entry


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="pca", description="A coding agent where code orchestrates.")
    sub = p.add_subparsers(dest="command", required=True)

    f = sub.add_parser("fix", help="fix failing tests; writes nothing to the repository")
    f.add_argument("selector", nargs="+", help="pytest node ids or paths, e.g. tests/test_x.py::test_y")
    f.add_argument("--repo", default=".", help="repository root (default: current directory)")
    f.add_argument("--model", default=DEFAULT_MODEL, help=f"Ollama model (default: {DEFAULT_MODEL})")
    f.add_argument("--url", default=OLLAMA_URL, help="model server URL")
    f.add_argument("--max-attempts", type=int, default=4)
    f.add_argument("--budget", type=int, default=1024, help="context budget in tokens")
    f.add_argument("--resume", metavar="RUN", help="continue an interrupted run folder")

    pr = sub.add_parser("promote", help="write a fixed run's diff into the repository, then re-verify")
    pr.add_argument("run")
    pr.add_argument("--no-verify", action="store_true", help="skip re-running the tests on the real repository")
    for name, text in (("revert", "undo a promotion"), ("recover", "undo a promotion that was interrupted")):
        sub.add_parser(name, help=text).add_argument("run")

    en = sub.add_parser("env", help="build the repository's dependency image (uses the network, once)")
    en.add_argument("--repo", default=".")
    en.add_argument("--check", action="store_true", help="only report whether it is built")

    st = sub.add_parser("status", help="one run, or the most recent runs")
    st.add_argument("run", nargs="?")
    st.add_argument("--limit", type=int, default=10)

    for sp in sub.choices.values():
        sp.add_argument("--json", action="store_true", help="print one JSON object instead of text")
    return p


def main(argv: list[str] | None = None, *, deps: Deps | None = None,
         out: TextIO | None = None) -> int:
    out = out or sys.stdout
    deps = deps or Deps()
    try:
        a = parser().parse_args(argv)
    except SystemExit as e:  # argparse already printed why
        return EXIT_ERROR if e.code else EXIT_DONE

    def log(msg: str) -> None:
        # The loop logs its terminal status too; the summary below already says it, and it is the
        # copy that is also there when a finished run is resumed. Skip the loop's.
        if not a.json and msg.split(maxsplit=1)[0] not in TERMINAL:
            print(f"  {msg}", file=out, flush=True)

    handlers = {
        "fix": cmd_fix, "promote": cmd_promote, "status": cmd_status, "env": cmd_env,
        "revert": lambda a, _deps, _log: _undo(promotion.revert, a),
        "recover": lambda a, _deps, _log: _undo(promotion.recover, a),
    }
    result, code = handlers[a.command](a, deps, log)
    result = {"command": a.command, **result}
    if a.json:
        print(json.dumps(result), file=out)
    else:
        print(render(a.command, result), file=out)
    return code


if __name__ == "__main__":
    sys.exit(main())
