"""Plan and run: each plan node goes through a short, focused repair loop; the result is a run folder
that `pca promote` accepts. Nothing is written outside the run folder."""
from __future__ import annotations

import hashlib
import json
import os
from collections.abc import Callable
from pathlib import Path

from pca.agent.bridge import VerifierUnavailable
from pca.agent.edits import _diff, build_patch, parse_creates, parse_edits
from pca.agent.loop import Attempt, FixResult, _failure_text, build_prompt, nodeid_from_junit
from pca.context.spans import build_context, index
from pca.model.client import ModelError, PromptTooLong
from pca.plan.fixplan import plan_fix
from pca.plan.journal import Journal
from pca.plan.run import StepInput, StepResult, run_plan


def overlay_diff(repo: str, files: dict[str, str]) -> str:
    """Unified diff of `files` (full texts) against the repository, in sorted path order."""
    out = []
    for path in sorted(files):
        full = os.path.join(repo, path)
        before = None
        if os.path.exists(full):
            with open(full, encoding="utf-8", newline="") as fh:
                before = fh.read()
        if before == files[path]:
            continue
        out.append(_diff(path, before, files[path]))
    return "".join(out)


def _failing(r) -> list[str]:
    return [f.test for f in r.failures]


def make_step(repo, selector, propose, verifier, *, suite=None, suite_base=None, attempts_per_node=2,
              log=lambda m: None) -> Callable[[StepInput], StepResult]:
    cache: dict[str, object] = {}

    def verify(patch, sel):
        key = f"{json.dumps(list(sel))}\n{patch or ''}"
        if key not in cache:
            cache[key] = verifier(patch or None, sel)
        return cache[key]

    def check_step(inp: StepInput) -> StepResult:
        patch = overlay_diff(repo, inp.files)
        rep = verify(patch, selector)
        if not rep.ok:
            return StepResult(False, detail=f"the selected tests do not pass: {rep.passed} of {rep.total} ({rep.status})")
        if suite is not None and suite_base is not None:
            full = verify(patch, suite)
            broke = sorted(set(_failing(full)) - set(_failing(suite_base)))
            if full.status not in ("pass", "fail", "error"):
                return StepResult(False, detail=f"the whole suite did not complete ({full.status})")
            if broke:
                return StepResult(False, detail=f"breaks {len(broke)} test(s) that passed before: {', '.join(broke[:6])}")
        return StepResult(True, {}, 0, "the selected tests pass and the suite does not regress")

    def step(inp: StepInput) -> StepResult:
        if any(nd.kind == "check" for nd in inp.nodes):
            return check_step(inp)
        base = verify(overlay_diff(repo, inp.files), selector)
        if base.ok:
            return StepResult(True, {}, 0, "already passing: nothing to change at this site")
        feedback = ""
        tokens = 0
        for k in range(1, attempts_per_node + 1):
            n = inp.retry * attempts_per_node + k
            nodeid = nodeid_from_junit(base.failures[0].test, repo) if base.failures else ""
            trace = "\n".join(f.text for f in base.failures)
            ctx = build_context(index(repo, inp.files), nodeid=nodeid, traceback=trace, budget=inp.budget,
                                extra_seeds=[(nd.path, nd.start) for nd in inp.nodes])
            if not ctx.seeded:
                return StepResult(False, tokens=tokens, detail=f"context not seeded: {ctx.detail}")
            note = ("FOCUS: " + "; ".join(f"{nd.path}:{nd.start} {nd.symbol}" for nd in inp.nodes)
                    + ". Change the code there if the failure needs it; if it does not, answer with that span unchanged.\n\n")
            if feedback:
                note += f"ABOUT YOUR LAST ANSWER: {feedback}\n\n"
            prompt = build_prompt(ctx.text, _failure_text(base), [], note)
            try:
                got = propose(prompt, n)
            except PromptTooLong as e:  # this node's context is too big: a failure of the step, not an outage
                return StepResult(False, tokens=tokens, detail=f"the prompt does not fit the model's window: {e}")
            answer = got if isinstance(got, str) else got.text
            tokens += getattr(got, "prompt_tokens", 0) + getattr(got, "completion_tokens", 0)
            pr = build_patch(repo, ctx.chosen, parse_edits(answer), overlay=inp.files, creates=parse_creates(answer))
            if not pr.ok and pr.detail.startswith("the edits change nothing"):
                log(f"{inp.nodes[0].id} attempt {k}: no change needed")
                return StepResult(True, {}, tokens, "no change needed at this site (the model kept it as it was)")
            if not pr.ok:
                feedback = f"it was refused: {pr.detail}"
                log(f"{inp.nodes[0].id} attempt {k}: refused")
                continue
            changed = {p: t for p, t in pr.after.items() if inp.files.get(p) != t}
            report = verify(pr.patch, selector)
            log(f"{inp.nodes[0].id} attempt {k}: {report.status}, {report.passed} passing")
            if report.ok:
                return StepResult(True, changed, tokens, "the selected tests pass")
            if (report.status in ("fail", "error") and set(_failing(report)) <= set(_failing(base))
                    and report.passed >= base.passed):
                return StepResult(True, changed, tokens, f"kept: {report.passed} passing, no new failure")
            new = sorted(set(_failing(report)) - set(_failing(base)))
            feedback = (f"it broke tests that were passing: {', '.join(new[:6])}" if new
                        else f"{report.status}: {report.passed} passing, no better than {base.passed}")
        return StepResult(False, {}, tokens, feedback or "no acceptable change")

    return step


def _write(path: str, text: str) -> None:
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(text)


def fix_with_plan(repo, selector, propose, verifier, run_dir, *, budget=2048, max_nodes=6, attempts_per_node=2,
                  suite=None, log=lambda m: None) -> FixResult:
    os.makedirs(run_dir, exist_ok=True)
    baseline = verifier(None, selector)
    if baseline.ok:
        return FixResult("already_passing", run_dir, [], detail="the tests already pass")
    if baseline.status not in ("fail", "error"):
        return FixResult("baseline_error", run_dir, [], detail=f"{baseline.status}: {baseline.detail}")
    suite_base = verifier(None, suite) if suite else None
    nodeid = nodeid_from_junit(baseline.failures[0].test, repo) if baseline.failures else ""
    trace = "\n".join(f.text for f in baseline.failures)
    plan = plan_fix(index(repo), selector=list(selector), nodeid=nodeid, traceback=trace,
                    max_nodes=max_nodes, budget=budget)
    _write(os.path.join(run_dir, "plan.json"), json.dumps(plan.to_dict(), indent=2))
    _write(os.path.join(run_dir, "plan.txt"), plan.render())
    log(plan.render())
    if not any(nd.kind == "edit" for nd in plan.nodes):
        return FixResult("unseeded", run_dir, [], detail="; ".join(plan.questions) or "no code site found")
    jpath = os.path.join(run_dir, "plan-journal.jsonl")
    summary = run_plan(plan, make_step(repo, selector, propose, verifier, suite=suite, suite_base=suite_base,
                                       attempts_per_node=attempts_per_node, log=log),
                       jpath, workers=1, max_failures=2, max_size=1,
                       # An outage stops the run (and an eval batch) instead of being scored as a failure,
                       # exactly as the plain loop does: "the model could not" and "the server was off"
                       # must never look the same.
                       fatal=(ModelError, VerifierUnavailable))
    attempts = [Attempt(n=e["step"], status="pass" if e["event"] == "done" else "fail",
                        detail=e.get("detail", ""), files=sorted(e.get("files", {})))
                for e in Journal(jpath).events() if e["event"] in ("done", "failed")]
    state = {"repo": os.path.abspath(repo), "selector": list(selector)}
    if summary.status == "finished":
        patch = overlay_diff(repo, summary.files)
        _write(os.path.join(run_dir, "final.diff"), patch)
        pre = {}
        for p in sorted(summary.files):
            full = os.path.join(repo, p)
            pre[p] = hashlib.sha256(Path(full).read_bytes()).hexdigest() if os.path.exists(full) else None
        _write(os.path.join(run_dir, "final.json"), json.dumps(
            {"patch_sha256": hashlib.sha256(patch.encode()).hexdigest(), "selector": list(selector),
             "preimages": pre}, indent=2))
        _write(os.path.join(run_dir, "state.json"), json.dumps({"status": "fixed", **state}, indent=2))
        return FixResult("fixed", run_dir, attempts, final_patch=patch, detail=f"{len(summary.done)} node(s) done")
    _write(os.path.join(run_dir, "state.json"), json.dumps({"status": "exhausted", **state}, indent=2))
    return FixResult("exhausted", run_dir, attempts, detail=summary.detail or summary.status)
