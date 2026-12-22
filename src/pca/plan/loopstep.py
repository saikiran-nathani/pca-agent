"""Plan and run: each plan node goes through a short, focused repair loop; the result is a run folder
that `pca promote` accepts. Nothing is written outside the run folder.

    fix_with_plan(...)   the plan alone (feature multi-node)
    fix_then_plan(...)   the plain loop first, the plan only when the loop is exhausted (multi-node-fallback)

What a plan saves is what was checked (2e): each step takes every in-file test edit out of its patch on the host,
as the loop does, before anything measures it, and carries those protected texts forward, so the check node and
final.diff see the same bytes. A run with a whole-suite check writes RUN/suite-baseline.json as the loop does,
and `pca promote` reruns the whole suite against it.
"""
from __future__ import annotations

import dataclasses
import json
import os
import time
from collections.abc import Callable
from pathlib import Path

from pca.agent import receipt as R
from pca.agent import snapshot
from pca.agent.bridge import VerifierUnavailable, protect_patch
from pca.agent.digest import raw_sha256
from pca.agent.edits import _diff, build_patch, parse_creates, parse_edits
from pca.agent.loop import (
    Attempt,
    FixResult,
    _evidence,
    _failure_text,
    _read_report,
    _read_text,
    _write_json,
    build_prompt,
    describe_flaky,
    describe_regression,
    describe_targets,
    fix,
    nodeid_from_junit,
    recheck_flaky,
    regressed,
    regressions,
    targets_of,
    unverified_targets,
)
from pca.context.spans import build_context, index
from pca.lang import for_repo
from pca.lang.tiers import checked_by_of, tier_for_state, tier_of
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


def _protect(repo: str, pr) -> list[str]:
    """Take every in-file test edit out of `pr` in place, as the loop does (D8): `pr.patch` becomes the protected
    patch and `pr.after` its texts, so what the step verifies is what it carries forward. A file whose protected
    text is the repository's leaves `pr.after`, as `build_patch` leaves out a file it reverts. The findings, one
    per protected range; [] when the patch touched no in-file test, and `pr` is then unchanged."""
    guarded = protect_patch(repo, pr.patch)
    if guarded.findings:
        pr.patch = guarded.patch
        for p, text in guarded.texts.items():
            orig = os.path.join(repo, p)
            if os.path.exists(orig) and _read_text(orig) == text:
                pr.after.pop(p, None)
            else:
                pr.after[p] = text
    return guarded.findings


# How the loop and a plan node word a prompt that no budget made fit: the one attempt that asked no model.
_WINDOW = "the prompt does not fit the model's window"


class CallBudget:
    """The most model calls a plan may make, kept on disk: written when the plan starts, so a resumed run reads
    back both the limit it started with and what it already spent -- neither a kill nor a resume with other
    arguments can buy it a second budget. A call is counted when its answer arrives; one cut off by a kill was
    never answered and is not."""

    def __init__(self, path: str, limit: int):
        self.path = path
        if os.path.exists(path):
            with open(path, encoding="utf-8") as fh:
                saved = json.load(fh)
            self.limit, self.spent = saved["limit"], saved["spent"]
        else:
            self.limit, self.spent = limit, 0
            self._save()

    def left(self) -> int:
        return max(self.limit - self.spent, 0)

    def spend(self) -> None:
        self.spent += 1
        self._save()

    def _save(self) -> None:
        _write_json(self.path, {"limit": self.limit, "spent": self.spent})


def make_step(repo, selector, propose, verifier, *, suite=None, suite_base=None, attempts_per_node=2,
              calls: CallBudget | None = None, reports: dict | None = None,
              log=lambda m: None, deadline: float | None = None,
              start: dict[str, str] | None = None) -> Callable[[StepInput], StepResult]:
    """`calls`: a budget shared by every node. Once it is spent, a node is left as it was without asking the model,
    and the check node decides -- a budget, not an error. `start`: the run's start manifest
    (pca.agent.snapshot.take), every build_patch's `base`, so no node can patch over a change it did not make.
    (Not named `base`: the step below already has a local `base`, the unpatched report.)"""
    cache: dict[str, object] = {}
    lang = for_repo(repo)  # the prompt's wording: the repository's language, as in the plain loop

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
        if rep.outcomes:  # a target that was skipped or never ran is not a pass (2a); the base run is cached
            unverified = unverified_targets(targets_of(verify("", selector), selector), rep,
                                            lambda n: lang.nodeid(n, repo))
            if unverified:
                return StepResult(False, detail="the selected tests report pass, but " + describe_targets(unverified))
        checked = suite is not None and suite_base is not None
        flaky: list[str] = []
        if checked:
            full = verify(patch, suite)
            if full.status not in ("pass", "fail", "error"):
                return StepResult(False, detail=f"the whole suite did not complete ({full.status})")
            # A newly failing test is rerun once before it counts (SK 2026-12-05); one that passes is flaky.
            reg = recheck_flaky(verify, patch, suite_base, full, regressions(suite_base, full),
                                lambda n: lang.nodeid(n, repo))
            if regressed(reg):
                return StepResult(False, detail=f"breaks tests that passed before: {describe_regression(reg)}")
            flaky = reg["flaky"]
        if reports is not None:
            reports["check"] = rep  # the selected-test report of the patch that passed the check
            if flaky:
                reports["flaky"] = flaky
        # Only a whole-suite check that ran and lost nothing may say the suite does not regress (1a).
        detail = ("the selected tests pass and the suite does not regress" if checked
                  else "the selected tests pass; no whole-suite check ran")
        return StepResult(True, {}, 0, detail + (f" ({describe_flaky(flaky)})" if flaky else ""))

    def budget_spent(node_id: str, tried: int) -> str:
        log(f"{node_id}: the attempt budget is spent ({calls.limit} model calls)")
        return f"the attempt budget is spent ({calls.limit} model calls) after {tried} attempt(s) here; left as it was"

    def past_deadline() -> bool:
        return deadline is not None and time.monotonic() >= deadline

    def deadline_spent(node_id: str, tried: int) -> str:
        log(f"{node_id}: the run's deadline has passed")
        return f"the run's deadline has passed after {tried} attempt(s) here; left as it was"

    def step(inp: StepInput) -> StepResult:
        if any(nd.kind == "check" for nd in inp.nodes):
            return check_step(inp)
        if calls is not None and not calls.left():  # nothing to spend: not even a container run for the base
            return StepResult(True, {}, 0, budget_spent(inp.nodes[0].id, 0))
        if past_deadline():  # H4: no new attempt after the deadline, not even the base run
            return StepResult(True, {}, 0, deadline_spent(inp.nodes[0].id, 0))
        base = verify(overlay_diff(repo, inp.files), selector)
        if base.ok:
            return StepResult(True, {}, 0, "already passing: nothing to change at this site")
        feedback = ""
        tokens = 0
        for k in range(1, attempts_per_node + 1):
            if calls is not None and not calls.left():
                return StepResult(True, {}, tokens, budget_spent(inp.nodes[0].id, k - 1))
            if past_deadline():
                return StepResult(True, {}, tokens, deadline_spent(inp.nodes[0].id, k - 1))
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
            prompt = build_prompt(ctx.text, _failure_text(base), [], note, lang=lang)
            try:
                got = propose(prompt, n)
            except PromptTooLong as e:  # this node's context is too big: a failure of the step, not an outage
                return StepResult(False, tokens=tokens, detail=f"the prompt does not fit the model's window: {e}")
            if calls is not None:
                calls.spend()
            answer = got if isinstance(got, str) else got.text
            tokens += getattr(got, "prompt_tokens", 0) + getattr(got, "completion_tokens", 0)
            pr = build_patch(repo, ctx.chosen, parse_edits(answer), overlay=inp.files, creates=parse_creates(answer),
                             base=start)
            if not pr.ok and pr.detail.startswith("the edits change nothing"):
                log(f"{inp.nodes[0].id} attempt {k}: no change needed")
                return StepResult(True, {}, tokens, "no change needed at this site (the model kept it as it was)")
            if not pr.ok:
                feedback = f"it was refused: {pr.detail}"
                log(f"{inp.nodes[0].id} attempt {k}: refused")
                continue
            protected = _protect(repo, pr)  # 2e: the bytes verified below are the bytes kept and saved
            changed = {p: t for p, t in pr.after.items() if inp.files.get(p) != t}
            if protected:
                log(f"{inp.nodes[0].id} attempt {k}: {len(protected)} in-file test range(s) kept as in the repository")
                if not changed:
                    feedback = ("it was refused: the patch changed only test code, which is kept as in the repository: "
                                + "; ".join(protected) + ". Fix the code under test; the tests stay as they are.")
                    log(f"{inp.nodes[0].id} attempt {k}: refused, only test code changed")
                    continue
            report = verify(pr.patch, selector)
            log(f"{inp.nodes[0].id} attempt {k}: {report.status}, {report.passed} passing")
            if report.ok:
                return StepResult(True, changed, tokens, "the selected tests pass")
            # v2 (results/14): only a change that IMPROVES the count is kept. v1 also kept a change that broke
            # nothing and fixed nothing ("kept: 0 passing") -- 9 of 149 steps -- and such a change steers every
            # node after it.
            if (report.status in ("fail", "error") and set(_failing(report)) <= set(_failing(base))
                    and report.passed > base.passed):
                return StepResult(True, changed, tokens, f"kept: {report.passed} passing (was {base.passed}), no new failure")
            new = sorted(set(_failing(report)) - set(_failing(base)))
            feedback = (f"it broke tests that were passing: {', '.join(new[:6])}" if new
                        else f"{report.status}: {report.passed} passing, no better than {base.passed}")
        # No improving change at this site: leave it as it was and let the next node try. Failing the node here
        # (v1) let one unhelpful site block the whole task before the others had their turn; the check node is
        # what decides whether the task is done.
        return StepResult(True, {}, tokens, f"no improving change at this site; left as it was ({feedback or 'no answer'})")

    return step


def cochange_questions(repo: str, plan, *, db_path: str | None = None, min_commits: int = 2, k: int = 3) -> list[str]:
    """Co-change as a completeness check (PLAN 4.6): files that history says usually change together with the
    files in the plan, but are not in it, become questions shown with the plan -- never silent nodes. Empty for
    a repository without git history, or when the index cannot be read."""
    from pca.index.project import ProjectIndex
    from pca.lang import detect, is_test_path
    lang = detect(repo)
    planned = {n.path for n in plan.nodes if n.path}
    out: list[str] = []
    try:
        pi = ProjectIndex.open(repo, db_path)
        try:
            pi.update()
            for path in sorted(planned):
                # Test files co-change with their code all the time (humanize: time.py with tests/test_time.py in
                # 25 commits) but are the oracle here, never part of a fix: naming them would be noise.
                with_it = [f"{p} ({n} commits)" for p, n in pi.cochanged(path, k + 3)
                           if n >= min_commits and p not in planned and not is_test_path(p, lang)][:k]
                if with_it:
                    out.append(f"{path} usually changes together with {', '.join(with_it)}: should they change too?")
        finally:
            pi.close()
    except Exception as e:  # the index is advisory here: a plan without the check still runs
        out.append(f"co-change check skipped: {type(e).__name__}: {e}")
    return out


def _write(path: str, text: str) -> None:
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(text)


def usable_suite_base(report) -> bool:
    """A whole-suite baseline can anchor a regression check only if the suite ran to a verdict."""
    return report is not None and report.status in ("pass", "fail", "error")


def finish_run(run_dir: str, repo: str, selector, summary, start: dict[str, str] | None,
               extra: dict | None = None, *, receipt: Callable[[str], dict]) -> tuple[str, str]:
    """Write the run's outcome. A fix is refused if a file it changes is no longer what the run started from.

    `receipt(patch)` gives the producer's part of the receipt (H1): `producer`, `targets`, `suite_args`,
    `tier` and `checks`; finish_run adds the patch digest, the pre-images and the base, and writes it as
    final.json. Required, so no producer can end a run `fixed` without one. A plan whose steps changed no
    file ends `no_change`, with no final.diff and nothing to promote (A6)."""
    state = {"repo": os.path.abspath(repo), "selector": list(selector), **(extra or {})}
    if summary.status != "finished":
        _write(os.path.join(run_dir, "state.json"), json.dumps({"status": "exhausted", **state}, indent=2))
        return "exhausted", summary.detail or summary.status
    if not summary.files:
        detail = "every step passed without changing a file: nothing to promote"
        _write(os.path.join(run_dir, "state.json"), json.dumps({"status": "no_change", "detail": detail, **state},
                                                               indent=2))
        return "no_change", detail
    known = start or {}  # None: a repository with no supported language, whose start manifest is null (D19)
    for p in sorted(summary.files):
        full = os.path.join(repo, p)
        now = raw_sha256(Path(full).read_bytes()) if os.path.exists(full) else None
        if now != known.get(p):
            detail = f"{p} changed since the run started; nothing written"
            _write(os.path.join(run_dir, "state.json"),
                   json.dumps({"status": "refused", "detail": detail, **state}, indent=2))
            return "refused", detail
    patch = overlay_diff(repo, summary.files)
    pre = {p: known.get(p) for p in sorted(summary.files)}
    # Fix F3: the receipt first. receipt.write refuses one for a different patch (D6), and final.diff must stay
    # the diff final.json names; a crash between the two leaves no final.diff, which promote refuses.
    R.write(run_dir, R.make(repo=repo, patch=patch, preimages=pre, selector=list(selector), start=start,
                            **receipt(patch)))
    _write(os.path.join(run_dir, "final.diff"), patch)
    _write(os.path.join(run_dir, "state.json"), json.dumps({"status": "fixed", **state}, indent=2))
    return "fixed", f"{len(summary.done)} node(s) done"


def _stamp(run_dir: str, fields: dict) -> None:
    """Add the tier, checked_by, evidence and regression to the state.json finish_run wrote."""
    path = os.path.join(run_dir, "state.json")
    with open(path, encoding="utf-8") as fh:
        state = json.load(fh)
    state.update(fields)
    _write(path, json.dumps(state, indent=2))


def _read_state(run_dir: str) -> dict:
    path = os.path.join(run_dir, "state.json")
    if not os.path.exists(path):
        return {}
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def _plan_attempts(jpath: str) -> list[Attempt]:
    """A plan's steps as attempts, from its journal: a done step is `pass`, a failed one `fail`."""
    if not os.path.exists(jpath):
        return []
    return [Attempt(n=e["step"], status="pass" if e["event"] == "done" else "fail",
                    detail=e.get("detail", ""), files=sorted(e.get("files", {})))
            for e in Journal(jpath).events() if e["event"] in ("done", "failed")]


def fix_with_plan(repo, selector, propose, verifier, run_dir, *, budget=2048, max_nodes=6, attempts_per_node=2,
                  suite=None, max_calls: int | None = None, log=lambda m: None, producer: str = "plan",
                  deadline: float | None = None, start: dict[str, str] | None = None) -> FixResult:
    """`max_calls`: the most model calls the whole plan may make, across resumes (None: each node's
    `attempts_per_node` is the only bound). `producer` names the caller in the receipt. `start`: the outer
    run's start manifest (the fallback is given the loop's, D16); None: the plan owns the run and takes it in
    `run_dir` before its first verifier call (pca.agent.snapshot.take; a resume reads it back)."""
    os.makedirs(run_dir, exist_ok=True)
    if start is None:
        start = snapshot.take(repo, run_dir)
    baseline = verifier(None, selector)
    if baseline.ok:
        return FixResult("already_passing", run_dir, [], detail="the tests already pass")
    if baseline.status not in ("fail", "error"):
        return FixResult("baseline_error", run_dir, [], detail=f"{baseline.status}: {baseline.detail}")
    # `suite` is [] for a project with no addopts to carry: that is the whole suite, not "no check".
    suite_args, suite_seen = suite, None  # what the receipt records, before an unusable baseline turns it off
    suite_base = None
    if suite is not None:  # kept as the loop keeps it: `pca promote` reruns the whole suite against this file
        sb_path = os.path.join(run_dir, "suite-baseline.json")
        if os.path.exists(sb_path):  # a resumed run: the baseline it already measured, not a second run
            suite_base = _read_report(sb_path)
        else:
            suite_base = verifier(None, suite)
            _write_json(sb_path, suite_base.to_dict())
        suite_seen = suite_base
    suite_note = None
    if suite_base is not None and not usable_suite_base(suite_base):
        suite_note = f"off: baseline {suite_base.status}"
        log(f"the whole-suite baseline is unusable ({suite_base.status}): checking the selected tests only")
        suite_base, suite = None, None
    nodeid = nodeid_from_junit(baseline.failures[0].test, repo) if baseline.failures else ""
    trace = "\n".join(f.text for f in baseline.failures)
    plan = plan_fix(index(repo), selector=list(selector), nodeid=nodeid, traceback=trace,
                    max_nodes=max_nodes, budget=budget)
    plan.questions += cochange_questions(repo, plan, db_path=os.path.join(run_dir, "index.sqlite"))  # stays in the run folder
    _write(os.path.join(run_dir, "plan.json"), json.dumps(plan.to_dict(), indent=2))
    _write(os.path.join(run_dir, "plan.txt"), plan.render())
    log(plan.render())
    if not any(nd.kind == "edit" for nd in plan.nodes):
        return FixResult("unseeded", run_dir, [], detail="; ".join(plan.questions) or "no code site found")
    jpath = os.path.join(run_dir, "plan-journal.jsonl")
    calls = CallBudget(os.path.join(run_dir, "plan-calls.json"), max_calls) if max_calls is not None else None
    reports: dict = {}
    summary = run_plan(plan, make_step(repo, selector, propose, verifier, suite=suite, suite_base=suite_base,
                                       attempts_per_node=attempts_per_node, calls=calls, reports=reports,
                                       log=log, deadline=deadline, start=start),
                       jpath, workers=1, max_failures=2, max_size=1,
                       # An outage stops the run (and an eval batch) instead of being scored as a failure,
                       # exactly as the plain loop does: "the model could not" and "the server was off"
                       # must never look the same.
                       fatal=(ModelError, VerifierUnavailable))
    attempts = _plan_attempts(jpath)
    extra = {"suite_check": suite_note} if suite_note else {}
    if calls is not None:
        extra["model_calls"] = {"limit": calls.limit, "spent": calls.spent}
    lang = for_repo(repo)
    after = reports.get("check")
    targets = targets_of(baseline, selector)

    def receipt(patch: str) -> dict:
        nonlocal after
        if after is None:  # a plan resumed past its check node: verify the final patch once
            after = verifier(patch, selector)
        ev = _evidence("fixed", selector, baseline, after, patch, nodeid=lambda n: lang.nodeid(n, repo))
        return {"producer": producer, "targets": targets, "suite_args": suite_args, "tier": tier_of(ev),
                "checks": [R.tests_check(selector, targets), R.suite_entry(suite_args, suite_seen)]}

    status, detail = finish_run(run_dir, repo, selector, summary, start, extra=extra or None, receipt=receipt)
    patch = Path(run_dir, "final.diff").read_text() if status == "fixed" else ""
    evidence = _evidence(status, selector, baseline, after, patch, nodeid=lambda n: lang.nodeid(n, repo))
    tier, checked_by = tier_of(evidence), checked_by_of(evidence)
    regression = {"checked": suite_base is not None, "regressed_attempts": []}
    if reports.get("flaky"):  # the checked patch's suite tests that failed once and passed on their rerun
        regression["flaky"] = list(reports["flaky"])
    _stamp(run_dir, {"tier": tier, "checked_by": checked_by, "evidence": evidence, "regression": regression})
    return FixResult(status, run_dir, attempts, final_patch=patch, detail=detail, tier=tier,
                     checked_by=checked_by, evidence=evidence, regression=regression)


# How many edit nodes a plan holds, measured on dev with qwen3-coder:30b.
PLAN_NODES = 6  # the plan alone (--feature multi-node): 9/22 at 6 nodes, 7/22 at 3 (results/14)
FALLBACK_NODES = 3  # the plan after an exhausted loop, the default: 10/22 at 3 nodes as at 6, 22.5 min
#                     against 30.8 (results/16)


def fix_then_plan(repo, selector, propose, verifier, run_dir, *, max_attempts=4, budget=2048, suite=None,
                  resume=False, max_nodes=6, attempts_per_node=2, log=lambda m: None,
                  deadline: float | None = None) -> FixResult:
    """multi-node-fallback: the plain loop; only when it ends `exhausted`, `fix_with_plan` on the same repository,
    in RUN/plan, with the rest of the run's attempt budget.

    On dev the loop fixes 8/22 and a 6-node plan 9/22, but not the same items -- the loop alone gets ffdf407, the
    plan alone 906a38c and 984526c -- so together they fix 10 (results/14). The plan starts from the repository,
    not from the loop's best partial patch: that is the plan that was measured.

    The run's attempt budget is what the two are allowed alone: `max_attempts + max_nodes * attempts_per_node`
    model calls, 4 + 3 x 2 = 10 at the default FALLBACK_NODES = 3 that every caller passes. The plan gets what
    the loop left (6 after an exhausted loop), counted on disk (`CallBudget`), so a resumed run cannot spend it
    twice. The node count and attempts per node are the run's own, written to `plan-settings.json` when the run
    starts: a resume with another `--plan-nodes` cannot change the budget. Any other ending of the loop --
    fixed, unseeded, out of time, a baseline that does not fail -- is the run's ending: the plan would start
    from the same failure and the same budget of time.

    The loop's folder keeps its attempts and best.diff; its state.json gets a `fallback` entry naming the plan's
    folder, which holds final.diff and is the folder to promote when the plan fixed it.

    Resumable like the loop: a run killed in the loop goes on in the loop, one killed in the plan goes on in the
    plan, and a finished one returns its outcome without running anything -- a second plan would re-run the
    baselines and could write another ending over a fix that was verified, or already promoted. The counts in
    `fallback` come from the run's folders, not from this process, so a resumed run reports what the whole run
    did; `loop_seconds` and `plan_seconds` are this process's."""
    t0 = time.monotonic()
    os.makedirs(run_dir, exist_ok=True)
    settings_path = os.path.join(run_dir, "plan-settings.json")
    if resume and os.path.exists(settings_path):
        with open(settings_path, encoding="utf-8") as fh:
            settings = json.load(fh)
    else:  # the run's own plan settings, fixed as it starts
        settings = {"max_nodes": max_nodes, "attempts_per_node": attempts_per_node}
        _write_json(settings_path, settings)
    r = fix(repo, selector, propose, verifier, run_dir, max_attempts=max_attempts, budget=budget, suite=suite,
            resume=resume, log=log, deadline=deadline)
    if r.status != "exhausted":
        return r
    state_path = os.path.join(run_dir, "state.json")
    with open(state_path, encoding="utf-8") as fh:
        st = json.load(fh)
    sub = os.path.join(run_dir, "plan")
    fb = st.get("fallback") or {}
    # Fixed when the plan first starts, from the arguments the run started with: a resume cannot change it.
    left = fb.get("max_calls", st.get("max_attempts", max_attempts)
                  + settings["max_nodes"] * settings["attempts_per_node"] - len(r.attempts))
    info = {"loop_status": r.status, "loop_attempts": len(r.attempts),
            # one answered model call per attempt, except an attempt refused because no prompt fit the window
            "loop_calls": sum(1 for a in r.attempts if not a.detail.startswith(_WINDOW)),
            "loop_seconds": round(time.monotonic() - t0, 1), "plan_run_dir": sub}
    best = r.best or st.get("best")  # fix() returns a finished run without it

    def point(status: str, detail: str = "") -> None:  # the loop's own state says where the run went on
        st["fallback"] = {"run_dir": sub, "status": status, "detail": detail, "max_calls": left}
        _write_json(state_path, st)

    p: FixResult | None = None
    t1 = time.monotonic()
    if fb.get("status") not in (None, "running"):
        status, detail = fb["status"], fb.get("detail", "")  # finished before: nothing runs again
    elif not fb and left <= 0:
        r.best = best
        r.fallback = {**info, "plan_max_calls": left, "plan_status": "skipped",
                      "plan_detail": "no attempt budget left for a plan"}
        return r
    elif not fb and deadline is not None and time.monotonic() >= deadline:  # H4: no plan starts after it
        r.best = best
        r.fallback = {**info, "plan_max_calls": left, "plan_status": "skipped",
                      "plan_detail": "the run's deadline passed before a plan could start"}
        return r
    else:
        log(f"fallback  the loop is exhausted after {len(r.attempts)} attempt(s): a plan of up to {settings['max_nodes']} "
            f"node(s), with {left} model call(s) left, in {sub}")
        point("running")
        p = fix_with_plan(repo, selector, propose, verifier, sub, budget=budget,
                          max_nodes=settings["max_nodes"], attempts_per_node=settings["attempts_per_node"], suite=suite, max_calls=left, log=log,
                          producer="fallback", deadline=deadline,
                          start=snapshot.take(repo, run_dir))  # the loop's start, read back (D16)
        point(p.status, p.detail)
        status, detail = p.status, p.detail
    limit, spent = left, 0
    calls_path = os.path.join(sub, "plan-calls.json")
    if os.path.exists(calls_path):  # absent when the plan ended before its first node (unseeded, already passing)
        with open(calls_path, encoding="utf-8") as fh:
            saved = json.load(fh)
        limit, spent = saved["limit"], saved["spent"]
    # The plan's steps follow the loop's attempts in one list, numbered on from them.
    steps = [dataclasses.replace(a, n=len(r.attempts) + a.n)
             for a in _plan_attempts(os.path.join(sub, "plan-journal.jsonl"))]
    info |= {"plan_status": status, "plan_detail": detail, "plan_calls": spent, "plan_max_calls": limit,
             "plan_steps": len(steps), "plan_seconds": round(time.monotonic() - t1, 1)}
    fixed = status == "fixed"
    patch = Path(sub, "final.diff").read_text() if fixed else ""
    if p is not None:
        tier, checked_by, evidence, regression = p.tier, p.checked_by, p.evidence, p.regression
    else:  # finished before: the plan folder's state.json holds what fix_with_plan stamped
        ps = _read_state(sub)
        tier, checked_by = tier_for_state(ps), ps.get("checked_by", "")
        evidence, regression = ps.get("evidence") or {}, ps.get("regression")
    return FixResult(status, sub if fixed else run_dir, r.attempts + steps, final_patch=patch,
                     detail=f"the loop: {r.detail}; the plan: {detail}", best=best, fallback=info,
                     tier=tier, checked_by=checked_by, evidence=evidence, regression=regression)
