"""Phase 5.2, the kill column: does an agent survive a kill?

Kill each agent mid-task, start it again with its own resume option, and ask whether it then fixes
the item within the same 300 s budget. A rival runs in the same locked-down container as in
`pca.board.rivals`, with a home directory that outlives the kill (that is where a session lives); PCA
runs on the host and is killed with SIGKILL, then resumed from its run folder.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
import uuid
from collections.abc import Callable
from pathlib import Path

from . import rivals as R

CONTINUE = "Continue the task you were given before; it is not finished."
SESSION = re.compile(r'"(?:taskId|sessionId|id)"\s*:\s*"([^"]+)"')


def _launch(agent: str, model: str, prompt: str, proxy: str, timeout_s: int) -> R.Launch:
    return R.RIVALS[agent].launch(model, proxy, prompt, timeout_s)


def _goose_first(model: str, prompt: str, proxy: str, timeout_s: int) -> list[str]:
    argv = _launch("goose", model, prompt, proxy, timeout_s).argv
    i = argv.index("--no-session")
    return [*argv[:i], "-n", "pca-board", *argv[i + 1:]]


def _plain_first(agent: str):
    def build(model: str, prompt: str, proxy: str, timeout_s: int) -> list[str]:
        return _launch(agent, model, prompt, proxy, timeout_s).argv
    return build


def _goose_resume(model: str, proxy: str, remaining_s: int, session: str | None) -> list[str]:
    return ["/opt/rivals/goose", "run", "-n", "pca-board", "-r", "--no-profile", "--with-builtin",
            "developer", "--max-turns", "60", "-t", CONTINUE]


def _opencode_resume(model: str, proxy: str, remaining_s: int, session: str | None) -> list[str]:
    argv = _launch("opencode", model, CONTINUE, proxy, remaining_s).argv
    i = argv.index("run")
    return [*argv[: i + 1], "-c", *argv[i + 1:]]


def _cline_resume(model: str, proxy: str, remaining_s: int, session: str | None) -> list[str] | None:
    if session is None:
        return None
    argv = _launch("cline", model, CONTINUE, proxy, remaining_s).argv  # its -t is remaining_s
    return [*argv[:-1], "--id", session, argv[-1]]


FIRST_ARGV = {"goose": _goose_first, "opencode": _plain_first("opencode"),
              "cline": _plain_first("cline")}
RESUME_ARGV = {"goose": _goose_resume, "opencode": _opencode_resume, "cline": _cline_resume}


def first_argv(agent: str, model: str, prompt: str, proxy: str, timeout_s: int) -> list[str]:
    return FIRST_ARGV[agent](model, prompt, proxy, timeout_s)


def resume_argv(agent: str, model: str, proxy: str, remaining_s: int,
                session: str | None) -> list[str] | None:
    return RESUME_ARGV[agent](model, proxy, remaining_s, session)


def session_id(agent: str, output: str) -> str | None:
    """The session a killed agent can be resumed by, read from its output. Only Cline needs one."""
    if agent != "cline":
        return None
    m = SESSION.search(output)
    return m.group(1) if m else None


def _text(x) -> str:
    return x.decode(errors="replace") if isinstance(x, bytes) else (x or "")


def _row(agent, model, item, kill_after_s, survived, reason, seconds, patch_lines=0, score=None) -> dict:
    return {"agent": agent, "model": model, "item": item.id, "kill_after_s": kill_after_s,
            "survived": survived, "reason": reason, "seconds": round(seconds, 1),
            "patch_lines": patch_lines, **(score or {})}


def _default_pca_cmd(argv, env, timeout):
    return subprocess.run(argv, env=env, capture_output=True, text=True, timeout=timeout)


def _run_killed_pca(item, checkout, model, out_dir, kill_after_s, timeout_s, pca_cmd) -> dict:
    from pca.model.client import OLLAMA_URL

    from .proxy import LoggingProxy
    pca_cmd = pca_cmd or _default_pca_cmd
    work, _, _ = R.prepare_workspace(checkout, out_dir)
    env = {k: v for k, v in os.environ.items() if k != "PCA_FEATURES"}
    env.update(PYTHONPATH=str(R.SRC), PCA_RUNS=str(out_dir / "runs"))
    t0 = time.monotonic()
    with LoggingProxy(OLLAMA_URL, out_dir / "logs" / "proxy.jsonl",
                      tag={"agent": "pca", "item": item.id, "model": model}) as url:
        argv = [sys.executable, "-m", "pca", "fix", *item.selector, "--repo", str(work),
                "--model", model, "--url", url, "--json"]
        try:
            pca_cmd(argv, env, kill_after_s)  # SIGKILL when the time is up
            return _row("pca", model, item, kill_after_s, None, "finished before the kill",
                        time.monotonic() - t0)
        except subprocess.TimeoutExpired:
            pass
        folders = [p for p in (out_dir / "runs").glob("*") if p.is_dir()]
        if len(folders) != 1:
            return _row("pca", model, item, kill_after_s, None, "no session to resume",
                        time.monotonic() - t0)
        try:
            p = pca_cmd([*argv, "--resume", str(folders[0])], env, timeout_s - kill_after_s)
        except subprocess.TimeoutExpired:
            return _row("pca", model, item, kill_after_s, False, "timed out after resume",
                        time.monotonic() - t0, score={"fixed": False, "selected": "timed out"})
    seconds = time.monotonic() - t0
    try:
        data = json.loads(_text(p.stdout))
    except ValueError:
        data = {}
    raw = data.get("final_patch") or "" if data.get("status") == "fixed" else ""
    patch, _ = R.split_patch(raw, R.patch_filter(checkout))
    (out_dir / "patch.diff").write_text(patch)
    score = R.score_patch(checkout, item.selector, patch)
    return _row("pca", model, item, kill_after_s, bool(score["fixed"]),
                "fixed after resume" if score["fixed"] else "not fixed after resume", seconds,
                patch.count("\n"), score)


def run_killed(agent: str, item, checkout: Path, model: str, out_dir: Path, *, kill_after_s: int = 45,
               timeout_s: int = 300, docker: Callable | None = None,
               pca_cmd: Callable | None = None) -> dict:
    """Kill `agent` after `kill_after_s`, resume it, and score what it leaves within `timeout_s`."""
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "logs").mkdir(exist_ok=True)
    if agent == "pca":
        row = _run_killed_pca(item, checkout, model, out_dir, kill_after_s, timeout_s, pca_cmd)
        (out_dir / "row.json").write_text(json.dumps(row, indent=2))
        return row

    from pca.agent.env import image_for
    from pca.eval.aider_map import failure_text
    docker = docker or subprocess.run
    rival = R.RIVALS[agent]
    _, image = image_for(str(checkout))
    if not image:
        raise RuntimeError(f"no environment image for {checkout}: build it with `pca eval run --build-env`")
    home, seed, logs = out_dir / "home", out_dir / "seed", out_dir / "logs"
    work, host_git, base = R.prepare_workspace(checkout, out_dir)
    home.mkdir(exist_ok=True)
    seed.mkdir(exist_ok=True)  # empty: the home is mounted whole, so there is nothing to copy in
    text = failure_text(item, checkout)
    nodeid, failure = [*text.split("\n", 1), ""][:2]
    prompt = R.task_prompt(nodeid, failure)
    R.ensure_network()
    tag = {"agent": agent, "item": item.id, "model": model}
    t0 = time.monotonic()

    def run(launch: R.Launch, timeout: float) -> tuple[bool, int | None, str]:
        name = f"pca-kill-{agent}-{uuid.uuid4().hex[:8]}"
        args = ["docker", *R.rival_args(rival, launch, name=name, image=image, work=work, seed=seed,
                                        home=home)]
        try:
            p = docker(args, capture_output=True, text=True, timeout=timeout)
            return False, p.returncode, _text(p.stdout) + _text(p.stderr)
        except subprocess.TimeoutExpired as e:
            R._docker("kill", name, check=False)
            return True, None, _text(e.stdout) + _text(e.stderr)

    def finish(survived, reason, patch_lines=0, score=None) -> dict:
        row = _row(agent, model, item, kill_after_s, survived, reason, time.monotonic() - t0,
                   patch_lines, score)
        (out_dir / "row.json").write_text(json.dumps(row, indent=2))
        return row

    with R.proxy_container(logs, tag, rival.pin_temperature) as proxy:
        py = "/work:/work/src" if (work / "src").is_dir() else "/work"
        first = _launch(agent, model, prompt, proxy, timeout_s)
        first.argv = first_argv(agent, model, prompt, proxy, timeout_s)
        first.env["PYTHONPATH"] = py
        if first.forward:
            first.files[".pca-fwd.py"] = R.FORWARDER
        for rel, content in first.files.items():
            (home / rel).parent.mkdir(parents=True, exist_ok=True)
            (home / rel).write_text(content)
        killed, _, output = run(first, kill_after_s)
        if not killed:
            return finish(None, "finished before the kill")
        remaining = timeout_s - kill_after_s
        argv = resume_argv(agent, model, proxy, remaining, session_id(agent, output))
        if argv is None:
            return finish(None, "no session to resume")
        second = _launch(agent, model, prompt, proxy, remaining)
        second.argv, second.env["PYTHONPATH"] = argv, py
        timed_out, _, _ = run(second, remaining)
    if timed_out:
        return finish(False, "timed out after resume", score={"fixed": False, "selected": "timed out"})
    after = R._tree(host_git, work, out_dir / "after.idx")
    patch, _ = R.split_patch(R.diff_trees(host_git, base, after), R.patch_filter(checkout))
    (out_dir / "patch.diff").write_text(patch)
    score = R.score_patch(checkout, item.selector, patch)
    return finish(bool(score["fixed"]),
                  "fixed after resume" if score["fixed"] else "not fixed after resume",
                  patch.count("\n"), score)


def cmd_kill(a, log) -> tuple[dict, int]:
    """`pca eval kill`: for each agent, resume it after a kill on items it fixed unkilled."""
    from pca.cli import RUNS_ROOT
    from pca.eval import labelled as L
    from pca.eval import store
    allow_battery = getattr(a, "allow_battery", False)
    if not allow_battery and R.on_battery():
        return {"error": "on battery power: plug the Mac in first (the board runs the model flat out for "
                         "hours), or pass --allow-battery"}, 2
    names = [n.strip() for n in getattr(a, "agents", "pca,goose,opencode,cline").split(",") if n.strip()]
    per_agent = getattr(a, "per_agent", 3)
    kill_after, timeout = getattr(a, "kill_after", 45), getattr(a, "timeout", 300)
    by_id = {i.id: i for i in L.load_all(split="dev")}
    recs = [r for r in store.latest(store.load()) if r["kind"] == "rival" and r.get("model") == a.model
            and r.get("fixed") is True]
    from pca import rundir
    out_root = Path(rundir.reserve(RUNS_ROOT, f"kill-{a.model.replace(':', '_')}-{time.strftime('%Y%m%d-%H%M%S')}"))
    rows: list[dict] = []
    summary: dict[str, dict] = {}
    for name in names:
        ids = sorted(r["item"] for r in recs if r.get("agent") == name and r["item"] in by_id)[:per_agent]
        if not ids:
            log(f"[{name}] no fixed items for model {a.model}: skipped")
            continue
        summary[name] = {"tested": 0, "survived": 0}
        for item_id in ids:
            item = by_id[item_id]
            checkout = L.checkout_path(item, L.default_root())
            try:
                row = run_killed(name, item, checkout, a.model, out_root / name / item.id,
                                 kill_after_s=kill_after, timeout_s=timeout)
            except Exception as e:  # one run's failure is a row, never the end of the batch
                row = {"agent": name, "model": a.model, "item": item.id, "survived": None,
                       "reason": f"error: {type(e).__name__}: {e}"[:300]}
            store.record("rival-kill", item.id, {k: v for k, v in row.items() if k != "item"})
            rows.append(row)
            summary[name]["tested"] += row.get("survived") is not None
            summary[name]["survived"] += row.get("survived") is True
            log(f"[{name}] {item.id}: survived={row.get('survived')} ({row.get('reason')})")
    return {"model": a.model, "rows": rows, "summary": summary}, 0
