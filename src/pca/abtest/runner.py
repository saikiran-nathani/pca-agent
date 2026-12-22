"""One A/B run per (task, arm, replicate), scored with trusted tests independently of the plugin."""

from __future__ import annotations

import contextlib
import glob
import json
import os
import random
import shutil
import signal
import subprocess
import time
import uuid
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from pca.abtest import tasks, usage
from pca.abtest.tasks import TaskSpec
from pca.agent.bridge import ContainerVerifier, VerifierUnavailable
from pca.agent.loop import nodeid_from_junit, unverified_targets
from pca.sandbox.verify import Report

ARMS: dict[str, str | None] = {
    "native": None,
    "all": "inject,dedup,mask,verify",
    "inject": "inject",
    "dedup": "dedup",
    "mask": "mask",
    "verify": "verify",
}
PILOT_LIMIT = 72
DEFAULT_MODEL = "claude-opus-5-5"
HOOK_ENV = ("PCA_HOOKS", "PCA_PYTHON", "PCA_HOOK_STATE")
INSTRUCTION = "Fix the code so these tests pass. Do not modify the tests."


@dataclass(frozen=True)
class ClaudeResult:
    exit: int | None
    stdout: str
    stderr: str
    timed_out: bool


def run_claude(argv: list[str], *, cwd: str, env: dict[str, str], timeout: float) -> ClaudeResult:
    p = subprocess.Popen(
        argv,
        cwd=cwd,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        start_new_session=True,
    )
    try:
        out, err = p.communicate(timeout=timeout)
        return ClaudeResult(p.returncode, out, err, False)
    except subprocess.TimeoutExpired:
        with contextlib.suppress(ProcessLookupError):
            os.killpg(p.pid, signal.SIGKILL)
        out, err = p.communicate()
        return ClaudeResult(None, out or "", err or "", True)


def prompt_for(spec: TaskSpec) -> str:
    lines = ["These tests fail:", *[f"- {t}" for t in spec.tests]]
    if spec.visible_failure:
        lines += ["", "Failure output:", spec.visible_failure]
    for key in sorted(spec.prompt_inputs):
        value = spec.prompt_inputs[key]
        if value is not None:
            lines += ["", f"{key}:", value]
    lines += ["", INSTRUCTION]
    return "\n".join(lines)


def claude_argv(
    prompt: str, *, model: str, max_turns: int, session_id: str, plugin_dir: str | None
) -> list[str]:
    argv = [
        "claude",
        "-p",
        prompt,
        "--model",
        model,
        "--output-format",
        "json",
        "--max-turns",
        str(max_turns),
        "--session-id",
        session_id,
        "--permission-mode",
        "acceptEdits",
    ]
    if plugin_dir is not None:
        argv += ["--plugin-dir", plugin_dir]
    return argv


def claude_env(switches: str | None, *, pca_python: str, hook_state: Path) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if k not in HOOK_ENV}
    if switches is not None:
        env["PCA_HOOKS"] = switches
        env["PCA_PYTHON"] = pca_python
        env["PCA_HOOK_STATE"] = str(hook_state)
    return env


def find_transcript(session_id: str, home: Path | None = None) -> tuple[str | None, int]:
    if home is not None:
        root = home / ".claude"
    elif os.environ.get("CLAUDE_CONFIG_DIR"):
        root = Path(os.environ["CLAUDE_CONFIG_DIR"])
    else:
        root = Path.home() / ".claude"
    matches = sorted(
        glob.glob(os.path.join(glob.escape(str(root / "projects")), "*", f"{session_id}.jsonl"))
    )
    return (matches[0] if matches else None, len(matches))


def contamination(spec: TaskSpec, paths: list[str]) -> list[str]:
    chunks = []
    for p in paths:
        try:
            chunks.append(Path(p).read_text(encoding="utf-8", errors="replace"))
        except OSError:
            continue
    text = "".join(chunks)
    hits = []
    if spec.repo_dir and spec.repo_dir in text:
        hits.append("repo_dir")
    if spec.fix_commit in text:
        hits.append("fix_commit")
    if spec.fix_commit[:12] in text:
        hits.append("fix_commit_12")
    return hits


def node_outcomes(
    report: Report, selector: list[str], nodeid: Callable[[str], str]
) -> dict[str, str]:
    if report.outcomes:
        bad = unverified_targets(selector, report, nodeid)
        return {n: bad.get(n, "passed") for n in selector}
    ok = (
        report.status == "pass"
        and report.failed == report.errored == report.skipped == 0
        and report.passed == report.total
        and report.total >= len(selector)
    )
    return dict.fromkeys(selector, "passed" if ok else "unknown")


def hook_events(hook_state: Path, session_id: str) -> tuple[int, dict[str, int]]:
    path = hook_state / session_id / "events.jsonl"
    if not path.is_file():
        return 0, {}
    total = 0
    counter: Counter[str] = Counter()
    for raw in path.read_text(encoding="utf-8", errors="replace").splitlines():
        if not raw.strip():
            continue
        total += 1
        try:
            obj = json.loads(raw)
        except ValueError:
            continue
        if isinstance(obj, dict) and isinstance(obj.get("switch"), str):
            counter[obj["switch"]] += 1
    return total, dict(counter)


def edited_files(work: Path) -> list[str]:
    p = subprocess.run(
        ["git", "-C", str(work), "status", "--porcelain"],
        capture_output=True,
        text=True,
        check=False,
        env={**os.environ, "GIT_OPTIONAL_LOCKS": "0"},
    )
    if p.returncode != 0:
        return []
    return sorted(line[3:] for line in p.stdout.splitlines() if line.strip())


def score(spec: TaskSpec, work: Path, score_dir: Path, verifier_factory) -> dict:
    if score_dir.exists():
        shutil.rmtree(score_dir)
    shutil.copytree(work, score_dir, symlinks=True)
    for path, blob in tasks.test_overlay(spec).items():
        target = score_dir / path
        if target.is_symlink() or target.is_file():
            target.unlink()
        elif target.is_dir():
            shutil.rmtree(target)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(blob)
    passing = sorted(n for n, o in spec.baseline.items() if o == "passed")
    selector = list(dict.fromkeys([*spec.tests, *passing]))

    def nodeid(name: str) -> str:
        try:
            return nodeid_from_junit(name, str(score_dir))
        except Exception:
            return ""

    try:
        report = verifier_factory(str(score_dir))(None, selector)
    except VerifierUnavailable as e:
        return {
            "scored": False,
            "score_error": str(e),
            "selector": selector,
            "node_outcomes": {},
            "report_status": None,
            "all_passed": False,
        }
    outs = node_outcomes(report, selector, nodeid)
    return {
        "scored": True,
        "score_error": None,
        "selector": selector,
        "node_outcomes": outs,
        "report_status": report.status,
        "all_passed": all(o == "passed" for o in outs.values()),
    }


def run(
    spec: TaskSpec,
    arm: str,
    replicate: int,
    slot: int,
    *,
    model: str,
    max_turns: int,
    wall_s: float,
    out_dir,
    claude=run_claude,
    verifier_factory=ContainerVerifier,
    plugin_dir,
    pca_python: str,
    home: Path | None = None,
    new_session: Callable[[], str] | None = None,
    order_seed: int | None = None,
) -> dict:
    if arm not in ARMS:
        raise ValueError(f"unknown arm {arm!r}")
    out = Path(out_dir)
    run_id = f"{spec.id}__{arm}__r{replicate}"
    work = out / "work" / run_id
    if work.exists():
        shutil.rmtree(work)
    work.parent.mkdir(parents=True, exist_ok=True)
    tasks.materialise(spec, work)

    session_id = new_session() if new_session else str(uuid.uuid4())
    switches = ARMS[arm]
    hook_state = out / "hookstate"
    argv = claude_argv(
        prompt_for(spec),
        model=model,
        max_turns=max_turns,
        session_id=session_id,
        plugin_dir=str(plugin_dir) if switches is not None else None,
    )
    env = claude_env(switches, pca_python=pca_python, hook_state=hook_state)

    t0 = time.monotonic()
    res = claude(argv, cwd=str(work), env=env, timeout=wall_s)
    elapsed = round(time.monotonic() - t0, 3)

    cli_num_turns = None
    try:
        parsed = json.loads(res.stdout)
    except ValueError:
        parsed = None
    if (
        isinstance(parsed, dict)
        and isinstance(parsed.get("num_turns"), int)
        and not isinstance(parsed.get("num_turns"), bool)
    ):
        cli_num_turns = parsed["num_turns"]

    transcript, n_matches = find_transcript(session_id, home)
    if transcript:
        reqs, cov = usage.read_claude(transcript)
        summary = usage.summarise(reqs, subagents=cov)
        models = sorted({r.model for r in reqs if r.model})
        paths = [transcript, *(a.path for a in cov.agents)]
    else:
        summary = None
        models = []
        paths = []

    if not transcript:
        usage_status, cost_usd = "unknown: no transcript", None
    elif res.timed_out:
        usage_status, cost_usd = "unknown: killed by wall limit", None
    elif summary is None or summary["cost_usd"] is None:
        usage_status, cost_usd = "unknown: incomplete or unpriced usage", None
    else:
        usage_status, cost_usd = "known", summary["cost_usd"]

    hits = contamination(spec, paths) if transcript else []
    contaminated = bool(hits) if transcript else None

    edited = edited_files(work)
    if res.timed_out:
        sc = {
            "scored": False,
            "score_error": "killed by wall limit",
            "selector": [],
            "node_outcomes": {},
            "report_status": None,
            "all_passed": False,
        }
    else:
        sc = score(spec, work, out / "score" / run_id, verifier_factory)

    outs = sc["node_outcomes"]
    bad = sum(1 for o in outs.values() if o != "passed")
    if res.timed_out:
        reason = "killed by wall limit"
    elif not transcript:
        reason = "contamination unchecked: no transcript"
    elif hits:
        reason = "contaminated: " + ",".join(hits)
    elif not sc["scored"]:
        reason = "unscored: " + str(sc["score_error"])
    elif bad:
        reason = f"tests not passed: {bad} of {len(outs)} nodes"
    else:
        reason = "accepted"
    accepted = reason == "accepted"

    if switches is not None:
        n_events, by_switch = hook_events(hook_state, session_id)
    else:
        n_events, by_switch = None, {}

    return {
        "schema": 1,
        "run_id": run_id,
        "task": spec.id,
        "arm": arm,
        "switches": switches,
        "replicate": replicate,
        "slot": slot,
        "order_seed": order_seed,
        "model": model,
        "session_id": session_id,
        "exit": res.exit,
        "timed_out": res.timed_out,
        "wall_s": elapsed,
        "wall_limit_s": wall_s,
        "stderr_tail": res.stderr[-2000:],
        "cli_num_turns": cli_num_turns,
        "transcript": transcript,
        "transcript_matches": n_matches,
        "models_seen": models,
        "usage": summary,
        "usage_status": usage_status,
        "cost_usd": cost_usd,
        "turns": summary["turns"] if summary else None,
        "tool_calls": summary["tool_calls"] if summary else None,
        "hook_events": n_events,
        "hook_switches": by_switch,
        "edited_files": edited,
        "contaminated": contaminated,
        "contamination_hits": hits,
        "scored": sc["scored"],
        "score_error": sc["score_error"],
        "selector": sc["selector"],
        "node_outcomes": outs,
        "report_status": sc["report_status"],
        "accepted": accepted,
        "reason": reason,
    }


def plan_slots(task_ids: list[str], arms: list[str], replicates: int, order_seed: int) -> list[dict]:
    for a in arms:
        if a not in ARMS:
            raise ValueError(f"unknown arm {a!r}")
    if replicates < 1:
        raise ValueError("replicates must be at least 1")
    canon = [(t, a, r) for t in sorted(task_ids) for a in arms for r in range(replicates)]
    random.Random(order_seed).shuffle(canon)
    return [
        {"slot": i, "task": t, "arm": a, "replicate": r, "run_id": f"{t}__{a}__r{r}"}
        for i, (t, a, r) in enumerate(canon)
    ]


def check_budget(n_runs: int, yes: bool, limit: int = PILOT_LIMIT) -> str | None:
    if n_runs <= limit or yes:
        return None
    return f"{n_runs} runs planned, more than the approved pilot of {limit}; pass --yes to run them"


def load_or_create_plan(
    out_dir, task_ids: list[str], arms: list[str], replicates: int, order_seed: int | None
) -> dict:
    out = Path(out_dir)
    path = out / "plan.json"
    if path.exists():
        plan = json.loads(path.read_text())
        if (
            plan.get("tasks") != sorted(task_ids)
            or plan.get("arms") != list(arms)
            or plan.get("replicates") != replicates
            or (order_seed is not None and plan.get("order_seed") != order_seed)
        ):
            raise ValueError(f"out dir holds a different plan: {path}")
        return plan
    seed = order_seed if order_seed is not None else random.SystemRandom().randrange(2**31)
    plan = {
        "order_seed": seed,
        "tasks": sorted(task_ids),
        "arms": list(arms),
        "replicates": replicates,
        "slots": plan_slots(task_ids, arms, replicates, seed),
    }
    out.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(plan, indent=2) + "\n")
    return plan


def read_results(path: Path) -> list[dict]:
    path = Path(path)
    if not path.exists():
        return []
    return [json.loads(raw) for raw in path.read_text().splitlines() if raw.strip()]


def run_matrix(
    specs: dict[str, TaskSpec],
    plan: dict,
    out_dir,
    *,
    max_runs: int | None = None,
    log=print,
    **run_kwargs,
) -> list[dict]:
    out = Path(out_dir)
    results = out / "results.jsonl"
    done = {r["run_id"] for r in read_results(results)}
    new: list[dict] = []
    for slot in plan["slots"]:
        if slot["run_id"] in done:
            continue
        if max_runs is not None and len(new) >= max_runs:
            break
        line = run(
            specs[slot["task"]],
            slot["arm"],
            slot["replicate"],
            slot["slot"],
            out_dir=out,
            order_seed=plan["order_seed"],
            **run_kwargs,
        )
        out.mkdir(parents=True, exist_ok=True)
        with open(results, "a", encoding="utf-8") as f:
            f.write(json.dumps(line, sort_keys=True) + "\n")
            f.flush()
            os.fsync(f.fileno())
        log(f"slot {slot['slot']} {line['run_id']}: {line['reason']}")
        new.append(line)
    return new
