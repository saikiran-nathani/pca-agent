"""Running a plan (PLAN 4.6): steps in dependency order, in parallel where files allow, resumable.

    run_plan(plan, step, journal_path, workers=1)

`step` does the work of one step -- a loop run focused on a node's site, a pure-code edit, or the
final check -- and returns the full text of every file it changed. The runner owns everything
else, and every decision it makes is in the journal:

* **Order.** A node starts when everything it waits for is done; nodes editing the same file
  never run at once (the plan chains them).
* **Adaptive step size.** A step takes up to `size` ready nodes: the size doubles after a success
  (fewer, cheaper calls while things go well) and drops back to 1 after a failure, so the node
  that is hard gets a step of its own.
* **Widen before giving up.** A node's retry gets twice its context budget, up to 4,096 tokens
  (design notes §12.2: widen context before escalating the model).
* **Blocked, not guessed.** A node that fails alone `max_failures` times stops the run: its
  dependents never start, and the reason is returned for the user.
* **Resume.** The journal is replayed first: finished steps are never re-run and their files come
  back exactly; only steps that were in flight at the kill are lost, and they are counted.
* **Conflicts.** A step's files are merged only if nobody changed them since it was dispatched;
  otherwise the step counts as failed and runs again on the new text.

The user's repository is never written here: the result is a set of files for promotion, which
writes once, when the whole task has passed (R2).
"""

from __future__ import annotations

import time
from collections.abc import Callable
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from dataclasses import dataclass, field
from pathlib import Path

from pca.plan.graph import Node, Plan
from pca.plan.journal import Journal, replay

MAX_BUDGET = 4096


@dataclass
class StepInput:
    nodes: list[Node]
    files: dict[str, str]  # the run's working files so far: a snapshot, never written by the step
    budget: int  # context tokens: the nodes' own budget, widened on a retry
    retry: int  # how many times these nodes already failed alone


@dataclass
class StepResult:
    ok: bool
    files: dict[str, str] = field(default_factory=dict)  # full new text of every file changed
    tokens: int = 0
    detail: str = ""


Step = Callable[[StepInput], StepResult]


@dataclass
class RunSummary:
    status: str  # finished | blocked | refused
    done: list[str] = field(default_factory=list)
    files: dict[str, str] = field(default_factory=dict)
    blocked: str = ""  # the node that failed too often
    detail: str = ""
    steps: int = 0  # steps this call dispatched
    resumed_steps: int = 0  # steps already completed in the journal when this call started
    lost_in_flight: int = 0  # steps the journal shows dispatched but never completed (a kill)
    rerun_done: int = 0  # finished nodes dispatched again: must always be 0
    tokens: int = 0  # over the whole run, resumed part included
    seconds: float = 0.0


def _budget(nodes: list[Node], retry: int) -> int:
    base = max(n.budget for n in nodes)
    return base if retry == 0 else min(base * 2, max(base, MAX_BUDGET))


def run_plan(plan: Plan, step: Step, journal_path: str | Path, *, workers: int = 1, max_failures: int = 2,
             max_size: int = 4, clock: Callable[[], float] = time.monotonic,
             fatal: tuple[type[BaseException], ...] = ()) -> RunSummary:
    """`fatal`: exceptions that stop the run instead of counting as a failed step -- an outage (the model
    server or the container is down) is not the node's fault, and two of them must not block it. The
    step stays in the journal as dispatched and not completed, so a resume runs it again."""
    j = Journal(journal_path)
    j.repair()
    st = replay(j.events())
    if st.plan is None:
        j.append("plan", plan=plan.to_dict())
    elif st.plan != plan.to_dict():
        return RunSummary("refused", detail=f"{journal_path} holds a different plan; use a new run directory")
    if st.end:
        return RunSummary(st.end, done=list(st.done), files=dict(st.files), detail=st.end_detail,
                          blocked=st.end_node, resumed_steps=len(st.completed), tokens=st.tokens,
                          seconds=st.seconds)

    summary = RunSummary("finished", resumed_steps=len(st.completed), lost_in_flight=len(st.in_flight))
    pos = plan.position()
    waits = plan.edges()
    done: list[str] = list(st.done)
    files: dict[str, str] = dict(st.files)
    failures: dict[str, int] = dict(st.failures)
    tokens, seconds = st.tokens, st.seconds
    step_no = st.steps
    size = 1
    running: set[str] = set()
    blocked = ""
    block_detail = ""
    # A kill between a node's last allowed failure and the `blocked` event must not buy it another try.
    over = sorted((nid for nid, k in failures.items() if k >= max_failures), key=pos.__getitem__)
    if over:
        blocked, block_detail = over[0], "the journal shows it failed before the run was interrupted"

    def ready() -> list[str]:
        # Fewest failures first, then plan order: independent work moves on before a node that just
        # failed gets its next try -- and if that node then blocks, the rest is already done.
        out = [nid for nid in waits if nid not in done and nid not in running and waits[nid] <= set(done)]
        return sorted(out, key=lambda nid: (failures.get(nid, 0), pos[nid]))

    in_flight: dict[Future, tuple[int, list[str], dict[str, str], float, int]] = {}
    with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        while True:
            while not blocked and len(in_flight) < max(1, workers):
                r = ready()
                if not r:
                    break
                take = r[:size]
                summary.rerun_done += sum(1 for nid in take if nid in done)
                retry = max(failures.get(nid, 0) for nid in take)
                nodes = [plan.node(nid) for nid in take]
                b = _budget(nodes, retry)
                step_no += 1
                j.append("start", step=step_no, nodes=take, budget=b)
                summary.steps += 1
                running.update(take)
                snapshot = dict(files)
                fut = pool.submit(_call, step, StepInput(nodes, snapshot, b, retry), fatal)
                in_flight[fut] = (step_no, take, snapshot, clock(), b)
            if not in_flight:
                break
            finished, _ = wait(in_flight, return_when=FIRST_COMPLETED)
            for fut in sorted(finished, key=lambda f: in_flight[f][0]):
                no, take, snapshot, t0, _b = in_flight.pop(fut)
                running.difference_update(take)
                res = fut.result()
                secs = round(clock() - t0, 3)
                conflict = [p for p in res.files if files.get(p) != snapshot.get(p)]
                if res.ok and conflict:
                    res = StepResult(False, tokens=res.tokens,
                                     detail=f"conflict: {', '.join(sorted(conflict))} changed by a parallel step")
                tokens += res.tokens
                seconds += secs
                if res.ok:
                    j.append("done", step=no, nodes=take, files=res.files, tokens=res.tokens, seconds=secs,
                             detail=res.detail)
                    files.update(res.files)
                    done.extend(nid for nid in take if nid not in done)
                    size = min(size * 2, max_size)
                else:
                    j.append("failed", step=no, nodes=take, tokens=res.tokens, seconds=secs, detail=res.detail)
                    size = 1
                    if len(take) == 1:
                        failures[take[0]] = failures.get(take[0], 0) + 1
                        if failures[take[0]] >= max_failures and not blocked:
                            blocked, block_detail = take[0], res.detail
    summary.done, summary.files, summary.tokens, summary.seconds = done, files, tokens, round(seconds, 3)
    if blocked:
        detail = f"{blocked} failed {failures[blocked]} time(s): {block_detail}"
        j.append("blocked", node=blocked, detail=detail)
        summary.status, summary.blocked, summary.detail = "blocked", blocked, detail
    else:
        j.append("finished")
    return summary


def _call(step: Step, inp: StepInput, fatal: tuple[type[BaseException], ...] = ()) -> StepResult:
    try:
        return step(inp)
    except fatal:
        raise  # an outage: stop the run, never score it
    except Exception as e:  # a crashing step is a failed step, journaled like any other
        return StepResult(False, detail=f"step raised {type(e).__name__}: {e}")
