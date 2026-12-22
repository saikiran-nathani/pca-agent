"""`pca` — the command line. Phase 2.5. JSON first.

    pca fix TEST_ID... | --task TEXT [--static-only] [--repo DIR] [--model NAME] [--max-attempts N] [--budget TOKENS] [--resume RUN]
    pca approve RUN                    approve a test-first run's new test; then pca fix --resume RUN
    pca promote RUN [--no-verify]
    pca revert RUN
    pca recover RUN
    pca status [RUN]
    pca env [--repo DIR] [--check]     build the project's dependency image (the only network step)
    pca doctor [--model NAME] [--url URL] [--build]   what this machine can run: assets, Docker, sandbox, model, grammars
    pca index | plan | explain | complete | check | rename ...   phase 4's engine (pca.engine_cli)
    pca call REQUEST_JSON              any command as one JSON object in, one JSON object out
    pca capabilities                   what this PCA offers an outside host: version, languages, Docker, features
    pca verify-patch --repo DIR --patch FILE [--test ID ...]   verify someone else's diff in the container, no model

**Every command builds one result dict.** `--json` prints it as a single JSON object on stdout;
without it, the same dict is rendered for a person. There is no second code path for humans, so
the two outputs cannot disagree — the contract that keeps a later AI Workspace or MCP
integration cheap (DECISIONS S11).

**Exit codes are part of the contract:**

    0  done: fixed / already passing · promoted / verified / nothing to do · status read
    1  ran, and did not get there: exhausted, no_progress, refused, reverted, ...
    2  could not run: bad arguments, Docker unreachable, model server unreachable, not a run folder

`pca verify-patch` maps its verdict onto the same three: verified 0 · failed 1 · patch_rejected 1 ·
env_error 2 (pca.verifypatch.EXIT_CODES); a host tells failed from patch_rejected by `verdict`.

A harness failure is 2 and never 1, for the same reason the bridge raises instead of returning a
Report: "the model could not fix it" and "Docker was off" must never look the same.

Model and verifier are built through `Deps`, so tests drive the whole CLI with fakes.
"""

from __future__ import annotations

import argparse
import contextlib
import io
import ipaddress
import json
import os
import shlex
import subprocess
import sys
import time
import uuid
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, TextIO
from urllib.parse import urlparse

from pca import assets, doctor, rundir
from pca.agent import promote as promotion
from pca.agent import receipt, usage
from pca.agent.bridge import VerifierUnavailable
from pca.agent.loop import TERMINAL, fix
from pca.lang import UnsupportedLanguage, tiers
from pca.model.client import OLLAMA_URL, ModelError, OllamaClient

DEFAULT_MODEL = os.environ.get("PCA_MODEL", "qwen3-coder:30b")  # DECISIONS L1, 2026-11-30
# Retries must diverge: with 0 then 0.4, 3 of 8 gate runs ended re-proposing a failed patch
# (results/10). Seeded per attempt, so a rerun of the same run is still reproducible.
TEMPERATURES = (0.0, 0.4, 0.7, 0.9)
RUNS_ROOT = Path(os.environ.get("PCA_RUNS", Path.home() / ".local" / "state" / "pca" / "runs"))

EXIT_DONE, EXIT_NOT_DONE, EXIT_ERROR = 0, 1, 2
MACHINE_COMMANDS = ("verify-patch", "capabilities")  # driven by a host: bad arguments get a JSON error on stdout


def _default_verifier(repo: str):
    from pca.agent.bridge import ContainerVerifier  # needs docker on PATH; only built when used
    return ContainerVerifier(repo)


@dataclass
class Deps:
    make_client: Callable[[str, str], object] = lambda model, url: make_backend(model, url)
    make_verifier: Callable[[str], object] = _default_verifier
    clock: Callable[[], float] = time.monotonic
    now: Callable[[], str] = field(default=lambda: time.strftime("%Y%m%d-%H%M%S"))
    run: Callable[..., Any] = subprocess.run          # pca doctor's subprocesses
    http_get: Callable[[str, float], Any] = doctor.http_get  # pca doctor's model-server GETs


def make_backend(model: str, url: str):
    """One interface over the backends (PLAN 4.4): `anthropic:<model>` -> the Anthropic API, `openai:<model>` -> an
    OpenAI-compatible server at `url`, anything else -> Ollama at `url`. API keys come from the environment."""
    if model.startswith("anthropic:"):
        from pca.model.api import AnthropicClient
        return AnthropicClient(model.split(":", 1)[1])
    if model.startswith("claude-cli:"):  # the user's Claude subscription, through `claude -p` (PLAN 5.2 ceiling)
        from pca.model.claude_cli import ClaudeCliClient
        return ClaudeCliClient(model.split(":", 1)[1])
    if model.startswith("openai:"):
        from pca.model.api import OpenAICompatClient
        return OpenAICompatClient(model.split(":", 1)[1], url)
    return OllamaClient(model, url)


# Room the prompt needs besides the context: instructions, the failing cases and history (measured
# ~1.3-1.5k tokens on humanize, results/10).
PROMPT_OVERHEAD = 1536


def window_budget(client, budget: int, answer_tokens: int) -> int:
    """The context budget, clamped to what the model's window can hold next to the answer and the rest of
    the prompt (PLAN 4.2: sized to the model's window). Unknown window: the budget as given."""
    window = getattr(getattr(client, "client", client), "num_ctx", None)
    if not window:
        return budget
    return max(256, min(budget, window - answer_tokens - PROMPT_OVERHEAD))


def model_propose(client, answer_tokens: int, tokens: dict, log: usage.UsageLog | None = None):
    """The loop's `propose` for a real model: rising temperature, seeded, token-counted. Shared by
    `pca fix` and `pca eval run`, so the measured loop and the shipped loop are the same loop.

    Every call goes through the gateway (PLAN 4.4: the only place a model is touched), with its answer
    cache OFF -- a repair attempt or a measured run must never be answered from disk -- so a remote
    backend's prompts are redacted and its tokens counted as leaving the machine.

    `log`: the run's usage log (H2): every call is appended to it, a failed call with unknown usage."""
    from pca.gateway import Gateway
    if not isinstance(client, Gateway):
        client = Gateway(client, cache=False)

    def propose(prompt: str, n: int):
        try:
            c = client.chat([{"role": "user", "content": prompt}], max_tokens=answer_tokens,
                            temperature=TEMPERATURES[min(n, len(TEMPERATURES)) - 1], seed=n)
        except Exception as e:
            if log is not None:
                log.record(error=f"{type(e).__name__}: {e}"[:300])
            raise
        if log is not None:
            log.record(prompt=c.prompt_tokens, completion=c.completion_tokens,
                       cost_usd=getattr(c, "cost_usd", None))
        tokens["prompt"] += c.prompt_tokens
        tokens["completion"] += c.completion_tokens
        tokens["calls"] += 1
        tokens["prompt_ms"] = tokens.get("prompt_ms", 0) + getattr(c, "prompt_ms", 0)
        tokens["gen_ms"] = tokens.get("gen_ms", 0) + getattr(c, "gen_ms", 0)
        return c  # the loop reads .text and .stop, so a truncated answer is reported as one
    return propose


def total_tokens(by_model: dict[str, dict]) -> dict:
    """Every model's counters summed into one: the `tokens` a run reports."""
    out: dict = {"prompt": 0, "completion": 0, "calls": 0}
    for counts in by_model.values():
        for k, v in counts.items():
            out[k] = out.get(k, 0) + v
    return out


def tokens_sent(clients: dict, by_model: dict[str, dict]) -> int:
    """Prompt and completion tokens of the remote clients only (5d): a local rung's tokens never left."""
    from pca.gateway import Gateway
    return sum(c["prompt"] + c["completion"] for m, c in by_model.items()
               if m in clients and not Gateway(clients[m]).local)


def usage_log(run_dir: str, model: str, client, invocation: str) -> usage.UsageLog:
    """The usage log of `run_dir` for `model`'s calls in this invocation."""
    from pca.gateway import Gateway
    return usage.UsageLog(run_dir, model, off_machine=not Gateway(client).local, invocation=invocation)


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


def suite_ran(final: dict, r) -> bool:
    """Whether a whole-suite check actually ran (A5): from the receipt when the run has one, else from the
    run's own regression record -- never from the --no-suite-check flag."""
    if "receipt" in final:
        return receipt.suite_ran(final)
    return bool((getattr(r, "regression", None) or {}).get("checked"))


def promotable(final: dict) -> bool:
    """A run is offered to `pca promote` only with a receipt that changes at least one file (A6)."""
    return "receipt" in final and bool(final.get("preimages"))


def resume_command(a: argparse.Namespace, repo: str, run_dir: str) -> str:
    """The command that continues this run as it was started: the same model, limits and features, quoted for
    a shell. A resume without them is a different run -- without `--plan-nodes 0` a plain-loop run would gain
    a plan, and without `--model` the default model takes over."""
    from pca.agent.features import active
    args = ["pca", "fix", *a.selector, "--repo", repo, "--model", a.model, "--url", a.url,
            "--max-attempts", str(a.max_attempts), "--budget", str(a.budget),
            "--answer-tokens", str(a.answer_tokens)]
    if a.plan_nodes is not None:
        args += ["--plan-nodes", str(a.plan_nodes)]
    if getattr(a, "ladder", None):
        args += ["--ladder", a.ladder]
    if a.no_suite_check:
        args.append("--no-suite-check")
    for name in active():
        args += ["--feature", name]
    return shlex.join([*args, "--resume", run_dir])


# ------------------------------------------------------------------------------- commands


def cmd_fix(a: argparse.Namespace, deps: Deps, log: Callable[[str], None]) -> tuple[dict, int]:
    repo = os.path.abspath(a.repo)
    resumed = _load(Path(os.path.abspath(a.resume), "state.json")) if a.resume else None
    if resumed is not None and ("test_first" in resumed or "static_only" in resumed):
        if a.selector or a.task or a.static_only:
            return {"error": "a test-first run takes its task and its test from the run folder: "
                             f"pca fix --resume {os.path.abspath(a.resume)}"}, EXIT_ERROR
        return cmd_fix_task(a, deps, log, resumed["repo"], os.path.abspath(a.resume), resume=True)
    if bool(a.selector) == bool(a.task):
        return {"error": "give test selectors or --task TEXT: exactly one of the two"}, EXIT_ERROR
    if a.static_only and not a.task:
        return {"error": "--static-only needs --task TEXT"}, EXIT_ERROR
    if a.task and (a.ladder or a.plan_nodes not in (None, 0)):
        return {"error": "--task runs the plain loop: drop --ladder and --plan-nodes"}, EXIT_ERROR
    if a.task and a.resume:
        return {"error": f"{a.resume} is not a test-first run folder; --task starts a new run"}, EXIT_ERROR
    if not os.path.isdir(repo):
        return {"error": f"no such repository: {repo}"}, EXIT_ERROR
    if a.resume:
        run_dir = os.path.abspath(a.resume)
    else:
        # H2 (invariant 1): the folder is created here, atomically and with a random suffix, before any client,
        # model or verifier exists, so two runs started in the same second (in one process or two) never share it.
        run_dir = rundir.reserve(RUNS_ROOT, f"{os.path.basename(repo)}-{deps.now()}")
    if a.task:
        return cmd_fix_task(a, deps, log, repo, run_dir, resume=False)

    by_model: dict[str, dict] = {a.model: {"prompt": 0, "completion": 0, "calls": 0}}  # 5d: one counter per client
    try:
        client = deps.make_client(a.model, a.url)
        verifier = deps.make_verifier(repo)
    except (VerifierUnavailable, ModelError) as e:
        return {"error": str(e), "run_dir": run_dir}, EXIT_ERROR

    invocation = uuid.uuid4().hex[:12]
    propose = model_propose(client, a.answer_tokens, by_model[a.model],
                            usage_log(run_dir, a.model, client, invocation))
    budget = window_budget(client, a.budget, a.answer_tokens)
    clients = {a.model: client}
    ladder = None
    rungs = [a.model, *(m.strip() for m in (a.ladder or "").split(",") if m.strip())]
    if len(rungs) > 1 and len(set(rungs)) < len(rungs):
        return {"error": f"a model appears twice on the ladder: {rungs}"}, EXIT_ERROR

    t0 = deps.clock()
    try:
        from pca.agent.env import suite_args
        suite = None if a.no_suite_check else suite_args(repo)
        from pca.agent.features import enabled
        from pca.plan.loopstep import FALLBACK_NODES, PLAN_NODES
        if len(rungs) > 1:
            # PLAN 5.3: --model first, then each --ladder model in turn, only while a rung spends every
            # attempt. Each rung is the default procedure, in RUN/rung-<n>-<model>.
            if a.plan_nodes == 0 or enabled("multi-node"):
                return {"error": "--ladder runs the default procedure on every rung: drop --plan-nodes 0 "
                                 "and --feature multi-node"}, EXIT_ERROR
            from pca.plan.ladder import fix_on_ladder

            def make_propose(m: str):
                if m not in clients:
                    clients[m] = deps.make_client(m, a.url)
                counts = by_model.setdefault(m, {"prompt": 0, "completion": 0, "calls": 0})
                return model_propose(clients[m], a.answer_tokens, counts,
                                     usage_log(run_dir, m, clients[m], invocation))

            lr = fix_on_ladder(repo, a.selector, rungs, make_propose, verifier, run_dir,
                               max_attempts=a.max_attempts, budget=budget, suite=suite,
                               max_nodes=FALLBACK_NODES if a.plan_nodes is None else a.plan_nodes,
                               resume=bool(a.resume), log=log)
            r = lr.result
            ladder = {"rungs": rungs, "tried": lr.tried, "fixed_by": lr.fixed_by}
        elif a.plan_nodes == 0:
            # The plain loop alone: the baseline every change to the default is measured against. First,
            # so that 0 means no plan whatever else is asked for (a 0-node plan would be no plan at all).
            r = fix(repo, a.selector, propose, verifier, run_dir, max_attempts=a.max_attempts,
                    budget=budget, suite=suite, resume=bool(a.resume), log=log)
        elif enabled("multi-node"):
            # PLAN 4.6: one node per likely edit site, each through a short focused loop, then a check.
            # Writes the same final.diff/final.json/state.json, so `pca promote` works unchanged; a second
            # call with --resume replays the plan journal instead of starting over.
            from pca.plan.loopstep import fix_with_plan
            r = fix_with_plan(repo, a.selector, propose, verifier, run_dir, budget=budget, suite=suite, log=log,
                              max_nodes=PLAN_NODES if a.plan_nodes is None else a.plan_nodes)
        else:
            # The default (results/16): the loop, and a plan only where the loop is exhausted, in RUN/plan.
            # --resume continues whichever of the two was interrupted.
            from pca.plan.loopstep import fix_then_plan
            r = fix_then_plan(repo, a.selector, propose, verifier, run_dir, max_attempts=a.max_attempts,
                              budget=budget, suite=suite, resume=bool(a.resume),
                              max_nodes=FALLBACK_NODES if a.plan_nodes is None else a.plan_nodes, log=log)
    except (VerifierUnavailable, ModelError) as e:
        # The run folder holds every completed step; `--resume RUN` continues from it.
        return {"error": f"{type(e).__name__}: {e}", "run_dir": run_dir,
                "resume": resume_command(a, repo, run_dir), "tokens_lifetime": usage.stamp(run_dir)}, EXIT_ERROR

    # Where the outcome is: the run folder, or with multi-node-fallback the plan's folder inside it when the plan
    # fixed it. That folder is the one to promote; `run_dir` stays the run's own (the one --resume takes).
    final = _load(Path(r.run_dir, "final.json")) or {}
    tokens, sent = total_tokens(by_model), tokens_sent(clients, by_model)
    out = {
        "status": r.status, "ok": r.ok, "detail": r.detail,
        "tier": r.tier, "tier_label": tiers.label(r.tier), "checked_by": r.checked_by,
        "repo": repo, "selector": a.selector, "model": a.model, "run_dir": run_dir,
        "attempts": [asdict(x) for x in r.attempts],
        "files": sorted(final.get("preimages", {})),
        "final_patch": r.final_patch,
        "seconds": round(deps.clock() - t0, 1),
        "tokens": tokens,  # this invocation's calls
        "tokens_lifetime": usage.stamp(run_dir),  # every invocation of this run, resumes included (H2)
        "tokens_sent_off_machine": sent,
        "best": r.best,  # the best partial patch when the run did not fix it: {"attempt", "passed", "total"}
        "suite_check": suite_ran(final, r),
        "features": __import__("pca.agent.features", fromlist=["active"]).active(),
    }
    if r.fallback:
        out["fallback"] = r.fallback
    if ladder:
        out["ladder"] = ladder
    if r.ok and promotable(final):
        out["final_diff"] = str(Path(r.run_dir, "final.diff"))
        out["next"] = f"pca promote {r.run_dir}"
    return out, EXIT_DONE if r.status in ("fixed", "already_passing") else EXIT_NOT_DONE


def _run_state(run_dir: str) -> tuple[dict | None, dict | None]:
    return _load(Path(run_dir, "state.json")), _load(Path(run_dir, promotion.JOURNAL))


def cmd_fix_task(a: argparse.Namespace, deps: Deps, log: Callable[[str], None], repo: str, run_dir: str, *,
                 resume: bool) -> tuple[dict, int]:
    """`pca fix --task`: test-first (write, prove, wait for approval; then on --resume fix at tier 2), or
    with --static-only the static checks as the only oracle (tier 3)."""
    from pca.agent import testfirst
    from pca.agent.env import suite_args
    from pca.agent.features import active
    from pca.gateway import Gateway
    tokens = {"prompt": 0, "completion": 0, "calls": 0}
    try:
        client = deps.make_client(a.model, a.url)
        verifier = deps.make_verifier(repo)
    except (VerifierUnavailable, ModelError) as e:
        return {"error": str(e), "run_dir": run_dir}, EXIT_ERROR
    propose = model_propose(client, a.answer_tokens, tokens, usage_log(run_dir, a.model, client, uuid.uuid4().hex[:12]))
    budget = window_budget(client, a.budget, a.answer_tokens)
    t0 = deps.clock()
    try:
        if resume and "static_only" in (_load(Path(run_dir, "state.json")) or {}):  # 1b: never fix_approved
            r = testfirst.resume_static_only(run_dir, propose, verifier.check, max_attempts=a.max_attempts,
                                             budget=budget, log=log)
        elif resume:  # every stored status has its next action (testfirst.RESUME, H2)
            suite = None if a.no_suite_check else suite_args(repo)
            r = testfirst.resume(run_dir, propose, verifier, max_attempts=a.max_attempts,
                                 budget=budget, suite=suite, log=log)
        elif a.static_only:
            r = testfirst.static_only(repo, a.task, propose, verifier.check, run_dir,
                                      max_attempts=a.max_attempts, budget=budget, log=log)
        else:
            r = testfirst.write_test(repo, a.task, propose, verifier, run_dir, log=log)
    except testfirst.TestFirstError as e:
        return {"error": str(e), "run_dir": run_dir}, EXIT_ERROR
    except (VerifierUnavailable, ModelError) as e:
        # Fresh or resumed, the run folder holds its state: `--resume RUN` continues it (H2, invariant 5).
        return {"error": f"{type(e).__name__}: {e}", "run_dir": run_dir,
                "resume": resume_command(a, repo, run_dir), "tokens_lifetime": usage.stamp(run_dir)}, EXIT_ERROR
    st = _load(Path(run_dir, "state.json")) or {}
    final = _load(Path(run_dir, "final.json")) or {}
    tf = st.get("test_first") or {}
    sent = 0 if Gateway(client).local else tokens["prompt"] + tokens["completion"]
    out = {
        "status": r.status, "ok": r.ok, "detail": r.detail,
        "tier": r.tier, "tier_label": tiers.label(r.tier), "checked_by": r.checked_by,
        "mode": "static-only" if "static_only" in st else "test-first",
        "task": (tf or st.get("static_only") or {}).get("task", a.task),
        "repo": repo, "selector": st.get("selector", []), "model": a.model, "run_dir": run_dir,
        "attempts": [asdict(x) for x in r.attempts],
        "files": sorted(final.get("preimages", {})),
        "final_patch": r.final_patch,
        "seconds": round(deps.clock() - t0, 1),
        "tokens": tokens,  # this invocation's calls
        "tokens_lifetime": usage.stamp(run_dir),  # every invocation of this run, resumes included (H2)
        "tokens_sent_off_machine": sent,
        "best": r.best,
        "suite_check": suite_ran(final, r),
        "features": active(),
        "test": {"path": r.test_path, "sha256": r.test_sha256, "failing": r.failing,
                 "file": str(Path(run_dir, tf["file"])) if tf.get("file") else ""},
        "approval": r.approval,
    }
    if r.status == "awaiting_approval":
        out["next"] = f"pca approve {run_dir}"
        out["then"] = resume_command(a, repo, run_dir)
    elif r.ok and promotable(final):
        out["final_diff"] = str(Path(run_dir, "final.diff"))
        out["next"] = f"pca promote {run_dir}"
    return out, EXIT_DONE if r.status == "fixed" else EXIT_NOT_DONE


def cmd_approve(a: argparse.Namespace, deps: Deps, log) -> tuple[dict, int]:
    from pca.agent import testfirst
    run_dir = os.path.abspath(a.run)
    try:
        r = testfirst.approve(run_dir)
    except testfirst.TestFirstError as e:
        return {"error": str(e), "run_dir": run_dir}, EXIT_ERROR
    out = {"run_dir": run_dir, "status": r.status, "detail": r.detail, "approval": r.approval,
           "test": {"path": r.test_path, "sha256": r.test_sha256, "failing": r.failing}}
    if r.status == "approved":
        out["next"] = f"pca fix --resume {run_dir}"
    return out, EXIT_DONE if r.status == "approved" else EXIT_NOT_DONE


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
    out = {"run_dir": run_dir, **asdict(r)}
    fb = state.get("fallback") or {}
    if r.status == "refused" and fb.get("status") == "fixed":
        # multi-node-fallback: the loop did not fix it, the plan after it did -- in a folder of its own
        out["next"] = f"pca promote {fb['run_dir']}"
    return out, EXIT_DONE if r.ok or r.status == "nothing" else EXIT_NOT_DONE


def _undo(fn, a) -> tuple[dict, int]:
    run_dir = os.path.abspath(a.run)
    if _run_state(run_dir)[0] is None:
        return {"error": f"not a run folder (no readable state.json): {run_dir}"}, EXIT_ERROR
    r = fn(run_dir)
    return {"run_dir": run_dir, **asdict(r)}, EXIT_DONE if r.status in ("reverted", "recovered", "nothing") else EXIT_NOT_DONE


def _summary(run_dir: Path) -> dict:
    state, journal = _run_state(str(run_dir))
    state = state or {}
    out = {
        "run_dir": str(run_dir), "repo": state.get("repo"), "selector": state.get("selector"),
        "status": state.get("status", "unreadable"), "detail": state.get("detail", ""),
        "attempts": len(state.get("attempts", [])),
        "tier": tiers.tier_for_state(state), "checked_by": state.get("checked_by", ""),
        "promotion": (journal or {}).get("state"),
    }
    out["tier_label"] = tiers.label(out["tier"])
    fb = state.get("fallback")
    if fb:  # multi-node-fallback: the loop ended exhausted and a plan went on in a folder of its own
        out["fallback"] = {"run_dir": fb["run_dir"], "status": fb.get("status"),
                           "promotion": (_run_state(fb["run_dir"])[1] or {}).get("state")}
    return out


def cmd_env(a: argparse.Namespace, deps: Deps, log) -> tuple[dict, int]:
    from pca.agent import env
    repo = os.path.abspath(a.repo)
    if not os.path.isdir(repo):
        return {"error": f"no such repository: {repo}"}, EXIT_ERROR
    try:
        name = env.language(repo)
    except UnsupportedLanguage as e:
        return {"error": f"{repo}: {e}"}, EXIT_ERROR
    if name != "python":
        return _env_other(a, env, name, repo, log)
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


def _env_other(a: argparse.Namespace, env, name: str, repo: str, log) -> tuple[dict, int]:
    """`pca env` for a language with its own env module (pca.agent.env.ENV_MODULES)."""
    try:
        mod = env.env_module(name)
        spec = mod.detect(repo)
        desc = {"language": name, **asdict(spec), "requirements": [], "dropped": [], "needed": spec.needed}
        if spec.refusal:
            return {**desc, "image": "", "built": False, "detail": spec.refusal}, EXIT_NOT_DONE
        if a.check:
            if spec.needed:
                tag = mod.image_tag(spec)
                built = env.image_exists(tag)
            else:
                _, found = mod.image_for(repo)
                tag, built = found or "", found is not None
            return {**desc, "image": tag, "built": built}, EXIT_DONE if built else EXIT_NOT_DONE
        log(f"env       {name}: {', '.join(spec.sources) or 'no lockfile'} -- network ON for this step")
        r = env.build(spec)
    except FileNotFoundError as e:  # docker missing from PATH
        return {"error": f"{e.filename or e} not found"}, EXIT_ERROR
    except UnsupportedLanguage as e:
        return {"error": f"{repo}: {e}"}, EXIT_ERROR
    out = {**desc, "image": r.image, "built": r.ok, "detail": r.detail}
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


def cmd_doctor(a: argparse.Namespace, deps: Deps, log) -> tuple[dict, int]:
    report = doctor.diagnose(model=a.model, url=a.url, build=a.build, run=deps.run, get=deps.http_get)
    return report, EXIT_DONE if report["ok"] else EXIT_NOT_DONE


def cmd_capabilities(a: argparse.Namespace, deps: Deps, log) -> tuple[dict, int]:
    from pca import verifypatch  # lazy: it imports the board and the loop
    return verifypatch.capabilities(deps.run), EXIT_DONE


def cmd_verify_patch(a: argparse.Namespace, deps: Deps, log) -> tuple[dict, int]:
    from pca import verifypatch
    return verifypatch.verify_patch(a.repo, a.patch, list(a.test), deps.make_verifier)


def _eval(a: argparse.Namespace, log) -> tuple[dict, int]:
    if assets.mode() != "checkout":  # phase 10: eval reads data/ and writes results/ of a PCA checkout
        return {"eval_command": a.eval_command,
                "error": "pca eval runs from a checkout of the PCA repository (it reads data/ and writes "
                         f"results/ there); this pca is installed at {assets.PACKAGE}"}, EXIT_ERROR
    from pca.eval import commands as eval_commands
    result, code = eval_commands.handle(a, log)
    return {"eval_command": a.eval_command, **result}, code


def _engine_handlers() -> dict:
    from pca import engine_cli as E
    return {"index": E.cmd_index, "plan": E.cmd_plan, "run-plan": E.cmd_run_plan, "do": E.cmd_do,
            "explain": E.cmd_explain, "complete": E.cmd_complete, "check": E.cmd_check, "rename": E.cmd_rename}


def render(command: str, d: dict) -> str:
    """The person-facing view of exactly the dict --json prints."""
    if "error" in d:
        lines = [f"  error     {d['error']}"]
        if d.get("resume"):
            lines.append(f"  resume    {d['resume']}")
        return "\n".join(lines)
    if command == "doctor":
        return doctor.render(d)
    if command == "fix":
        n = len(d["attempts"])
        lines = ["", f"  {d['status']:9} {d['detail']}",
                 f"  {n} attempt{'s' if n != 1 else ''} · {d['seconds']:.0f}s · "
                 f"{d['tokens_sent_off_machine']} tokens sent off this machine",
                 f"  checked   {d['tier_label']}" + (f" · {d['checked_by']}" if d.get("checked_by") else "")]
        lt = d.get("tokens_lifetime") or {}
        if lt.get("read_error"):  # D10: an unreadable usage log is not an empty one
            lines.append(f"  usage     the whole run: unknown (usage.jsonl is unreadable: {lt['read_error']})")
        elif lt and lt.get("calls") != d["tokens"].get("calls"):  # a resumed run: say what the whole run spent
            lines.append(f"  usage     the whole run: {lt['calls']} model call(s), {lt['prompt'] + lt['completion']} "
                         f"tokens" + (f", {lt['errors']} failed call(s)" if lt.get("errors") else ""))
        if d.get("status") == "awaiting_approval":
            t = d["test"]
            lines += [f"  test      {t['file']} · fails before the change: {', '.join(t['failing'])}",
                      f"  approve   {d['next']}", f"  then      {d['then']}"]
            return "\n".join(lines)
        if d.get("fallback"):
            f = d["fallback"]
            lines.append(f"  fallback  the loop {f['loop_status']} after {f['loop_attempts']} attempt(s) · the plan "
                         f"{f['plan_status']}, {f.get('plan_calls', 0)} of {f['plan_max_calls']} model calls")
        if d.get("next"):
            lines += [f"  review    {d['final_diff']}", f"  apply     {d['next']}"]
        else:
            if d.get("best"):
                b = d["best"]
                lines.append(f"  best      attempt {b['attempt']}: {b['passed']} of {b['total']} passing · {d['run_dir']}/best.diff")
            lines.append(f"  run       {d['run_dir']}")
        return "\n".join(lines)
    if command == "eval":
        from pca.eval import commands as eval_commands
        return eval_commands.render(d)
    if command == "plan" and "text" in d:
        return f"{d['text']}\n  baseline  {d['baseline']}\n  note      {d['note']}"
    if command == "rename":
        return d["diff"].rstrip("\n") if d["ok"] else f"  refused   {d['refused']}"
    if command == "complete":
        return d["text"] if d["text"] else f"  quiet     {d['quiet']}"
    if command == "check":
        rows = [f"  {i['path']}:{i['line']}: {i['code']} {i['message']}" for i in d["issues"]]
        return "\n".join([f"  {'ok' if d['ok'] else 'issues':9} {len(d['checked'])} file(s) · {d['ms']} ms", *rows,
                          *[f"  note      {n}" for n in d["notes"]]])
    if command == "env":
        head = [f"  language  {d['language']} · manager {d.get('manager') or '-'}"] if d.get("language") else []
        lines = [*head, f"  {'built' if d['built'] else 'not built':9} {d['image']}",
                 f"  from      {', '.join(d['sources']) or '-'} · {len(d['requirements'])} requirement(s)"]
        lines += [f"  dropped   {x}  (installs the project itself; tests import the scratch copy)" for x in d["dropped"]]
        lines += [f"  warning   {w}" for w in d["warnings"]]
        if d.get("detail"):
            lines.append(f"  detail    {d['detail']}")
        if d.get("log_tail"):
            lines.append(d["log_tail"])
        return "\n".join(lines)
    if command == "approve":
        return f"  {d['status']:9} {d['detail']}" + (f"\n  next      {d['next']}" if d.get("next") else "")
    if command in ("promote", "revert", "recover"):
        files = ", ".join(d.get("files", [])) or "-"
        return f"  {d['status']:9} {d['detail']}\n  files     {files}" + (f"\n  next      {d['next']}" if d.get("next") else "")
    if command == "status":
        if "run" in d:
            r = d["run"]
            out = (f"  {r['status']:15} {r['attempts']} attempt(s) · promotion: {r['promotion'] or '-'}\n"
                   f"  tier      {r['tier_label']}" + (f" · {r['checked_by']}" if r.get("checked_by") else "") + "\n"
                   f"  repo      {r['repo']}\n  tests     {' '.join(r['selector'] or [])}\n  run       {r['run_dir']}")
            if r.get("fallback"):
                f = r["fallback"]
                out += f"\n  plan      {f['status']} · promotion: {f['promotion'] or '-'} · {f['run_dir']}"
            return out

        def shown(r: dict) -> tuple[str, str]:  # a fallback run is what its plan made of it
            f = r.get("fallback")
            if not f:
                return r["status"], r["promotion"] or "-"
            return f"{r['status']}, plan {f['status']}", f["promotion"] or r["promotion"] or "-"

        if not d["runs"]:
            return f"  no runs under {d['runs_root']}"
        rows = [f"  {shown(r)[0]:15} {shown(r)[1]:9} {os.path.basename(r['run_dir'])}  {r['tier_label']}" for r in d["runs"]]
        return "\n".join([f"  {d['total']} run(s) under {d['runs_root']}", *rows])
    return json.dumps(d, indent=2)


# ------------------------------------------------------------------------------- entry


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="pca", description="A coding agent where code orchestrates.")
    from pca._version import describe
    p.add_argument("--version", action="version", version=describe())
    sub = p.add_subparsers(dest="command", required=True)

    f = sub.add_parser("fix", help="fix failing tests; writes nothing to the repository")
    f.add_argument("selector", nargs="*", help="pytest node ids or paths, e.g. tests/test_x.py::test_y (or --task)")
    f.add_argument("--task", default=None, metavar="TEXT",
                   help="no failing test yet: write one new test for TEXT, prove it fails, then wait for "
                        "`pca approve RUN` (test-first)")
    f.add_argument("--static-only", action="store_true",
                   help="with --task: no test; the project's static checks are the only check (tier 3)")
    f.add_argument("--repo", default=".", help="repository root (default: current directory)")
    f.add_argument("--model", default=DEFAULT_MODEL, help=f"Ollama model (default: {DEFAULT_MODEL})")
    f.add_argument("--url", default=OLLAMA_URL, help="model server URL")
    f.add_argument("--max-attempts", type=int, default=4)
    # 1,024 came from the 1.5B-on-4GB plan. Under DECISIONS S9 the package follows the model; on
    # humanize #354 1,016 of 1,024 were used and the file's imports were dropped (results/10).
    # 2,048 estimated tokens is ~1,450 real ones, well inside the client's 8,192-token window.
    f.add_argument("--budget", type=int, default=2048, help="context budget in tokens (clamped to the model's window)")
    f.add_argument("--plan-nodes", type=int, default=None,
                   help="the most edit nodes a plan holds: 3 for the plan after an exhausted loop (the default), "
                        "6 with --feature multi-node; 0 runs the plain loop alone")
    f.add_argument("--ladder", default=None, metavar="MODELS",
                   help="after --model spends every attempt, try these models in turn, comma-separated "
                        "(PLAN 5.3); each rung runs in RUN/rung-<n>-<model>")
    # A span rewrite costs output tokens in proportion to the span: humanize's intcomma, with its
    # docstring, is ~650 tokens. 2048 + a ~1.3k prompt fits the client's 4096-token window.
    f.add_argument("--answer-tokens", type=int, default=2048, help="output limit per model answer")
    f.add_argument("--resume", metavar="RUN", help="continue an interrupted run folder")
    f.add_argument("--feature", action="append", default=[], metavar="NAME",
                   help="turn on an opt-in behaviour (see pca.agent.features); repeatable")
    f.add_argument("--no-suite-check", action="store_true",
                   help="skip the whole-suite regression check (a fix is then only proven on the selected tests)")

    pr = sub.add_parser("promote", help="write a fixed run's diff into the repository, then re-verify")
    pr.add_argument("run")
    pr.add_argument("--no-verify", action="store_true", help="skip re-running the tests on the real repository")
    sub.add_parser("approve", help="approve a test-first run's new test; then pca fix --resume RUN").add_argument("run")
    for name, text in (("revert", "undo a promotion"), ("recover", "undo a promotion that was interrupted")):
        sub.add_parser(name, help=text).add_argument("run")

    en = sub.add_parser("env", help="build the repository's dependency image (uses the network, once)")
    en.add_argument("--repo", default=".")
    en.add_argument("--check", action="store_true", help="only report whether it is built")

    dr = sub.add_parser("doctor", help="what this machine can run: assets, Docker, the sandbox, the model, grammars")
    dr.add_argument("--model", default=DEFAULT_MODEL, help=f"the model to look for (default: {DEFAULT_MODEL})")
    dr.add_argument("--url", default=OLLAMA_URL, help="model server URL")
    dr.add_argument("--build", action="store_true",
                    help="build pca-sandbox:dev first if it is absent or stale (docker build; may use the network)")

    sub.add_parser("capabilities", help="what this PCA offers an outside host, as one JSON object")
    vp = sub.add_parser("verify-patch", help="verify someone else's unified diff in the container; no model")
    vp.add_argument("--repo", required=True, help="repository root the patch is against")
    vp.add_argument("--patch", required=True, metavar="FILE", help="a git-style unified diff (git diff)")
    vp.add_argument("--test", action="append", default=[], metavar="ID",
                    help="a test the patch must turn green, e.g. tests/test_x.py::test_y; repeatable. "
                         "None: the whole suite must pass with the patch")

    from pca.eval import commands as eval_commands
    eval_commands.add_parser(sub)

    from pca import engine_cli
    engine_cli.add_parsers(sub, DEFAULT_MODEL)

    st = sub.add_parser("status", help="one run, or the most recent runs")
    st.add_argument("run", nargs="?")
    st.add_argument("--limit", type=int, default=10)

    for name, sp in sub.choices.items():
        if name != "eval":  # its own subcommands carry --json
            sp.add_argument("--json", action="store_true", help="print one JSON object instead of text")
    return p


def main(argv: list[str] | None = None, *, deps: Deps | None = None,
         out: TextIO | None = None) -> int:
    out = out or sys.stdout
    deps = deps or Deps()
    args = list(sys.argv[1:] if argv is None else argv)
    machine = bool(args) and args[0] in MACHINE_COMMANDS and "--json" in args
    refusal = io.StringIO()
    try:
        with contextlib.redirect_stderr(refusal) if machine else contextlib.nullcontext():
            a = parser().parse_args(args)
    except SystemExit as e:  # argparse already printed why
        if machine and e.code:  # a host reads stdout: the same JSON error object `pca call` gives
            lines = [ln for ln in refusal.getvalue().splitlines() if ln.strip()]
            print(json.dumps({"command": args[0], "error": lines[-1] if lines else "bad arguments"}), file=out)
        return EXIT_ERROR if e.code else EXIT_DONE
    if a.command == "call":
        # JSON in: the request becomes the Namespace argparse would have built, then runs through the
        # same handlers -- one code path, so `pca call` and the flags cannot disagree (DECISIONS S11).
        from pca import engine_cli
        try:
            a = engine_cli.namespace_from_json(parser(), engine_cli.load_request(a.request, sys.stdin))
        except ValueError as e:  # bad JSON included: JSONDecodeError is a ValueError
            print(json.dumps({"command": "call", "error": str(e)}), file=out)
            return EXIT_ERROR
    if hasattr(a, "feature"):
        # The commands that read features: a bad name or a conflicting pair is refused here, whether it came from
        # --feature or from PCA_FEATURES alone -- not raised from deep inside a run.
        from pca.agent import features
        try:
            if a.feature:
                features.turn_on(a.feature)
            else:
                features.active()
        except ValueError as e:
            print(json.dumps({"command": a.command, "error": str(e)}) if a.json else f"  error     {e}", file=out)
            return EXIT_ERROR

    def log(msg: str) -> None:
        # The loop logs its terminal status too; the summary below already says it, and it is the
        # copy that is also there when a finished run is resumed. Skip the loop's.
        if not a.json and msg.split(maxsplit=1)[0] not in TERMINAL:
            print(f"  {msg}", file=out, flush=True)

    handlers = {
        "fix": cmd_fix, "promote": cmd_promote, "status": cmd_status, "env": cmd_env, "doctor": cmd_doctor, "approve": cmd_approve,
        "capabilities": cmd_capabilities, "verify-patch": cmd_verify_patch,
        "revert": lambda a, _deps, _log: _undo(promotion.revert, a),
        "recover": lambda a, _deps, _log: _undo(promotion.recover, a),
        "eval": lambda a, _deps, log: _eval(a, log),
        **_engine_handlers(),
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
