"""The model ladder: try the smallest model first, escalate only when every attempt was spent.

A rung that ends "exhausted" is the one case a bigger model can change. Any other ending
("fixed", "unseeded", "out_of_time", a test that does not fail) stops the ladder.
"""

from __future__ import annotations

import json
import os
import time
from dataclasses import dataclass

from pca.agent.loop import FixResult
from pca.plan.loopstep import FALLBACK_NODES, fix_then_plan


@dataclass
class LadderResult:
    result: FixResult
    tried: list[dict]
    fixed_by: str | None

    @property
    def status(self) -> str:
        return self.result.status


def escalates(r: FixResult) -> bool:
    """A bigger model is worth a try when this one spent every attempt: the rung ended exhausted, or
    its loop did and the plan after it ended unfixed some other way (it could not place its nodes,
    say) -- a bigger model's loop starts from the same failure with a better chance."""
    if r.status == "fixed":
        return False
    return r.status == "exhausted" or (r.fallback or {}).get("loop_status") == "exhausted"


def rung_dir(run_dir: str, i: int, model: str) -> str:
    safe = model.replace(":", "_").replace("/", "_")
    return os.path.join(run_dir, f"rung-{i}-{safe}")


def fix_on_ladder(
    repo,
    selector,
    rungs: list[str],
    make_propose,
    verifier,
    run_dir,
    *,
    max_attempts: int = 4,
    budget: int = 2048,
    suite=None,
    max_nodes: int = FALLBACK_NODES,
    resume: bool = False,
    log=lambda m: None,
    run_one=None,
    clock=time.monotonic,
) -> LadderResult:
    if not rungs:
        raise ValueError("the ladder needs at least one model")
    seen: set[str] = set()
    for m in rungs:
        if m in seen:
            raise ValueError(f"model {m!r} appears twice on the ladder")
        seen.add(m)
    run_one = run_one or fix_then_plan
    os.makedirs(run_dir, exist_ok=True)
    tried: list[dict] = []
    r = None
    model = rungs[0]
    for i, model in enumerate(rungs, 1):
        d = rung_dir(run_dir, i, model)
        again = resume and os.path.isdir(d)
        log(f"ladder: rung {i} of {len(rungs)}, {model}")
        t = clock()
        r = run_one(
            repo,
            selector,
            make_propose(model),
            verifier,
            d,
            max_attempts=max_attempts,
            budget=budget,
            suite=suite,
            resume=again,
            max_nodes=max_nodes,
            log=log,
        )
        tried.append(
            {
                "rung": i,
                "model": model,
                "status": r.status,
                "seconds": round(clock() - t, 1),
                "calls": len(r.attempts),
                "run_dir": r.run_dir,
            }
        )
        if not escalates(r):
            break
    fixed_by = model if r.status == "fixed" else None
    out = {"rungs": rungs, "tried": tried, "status": r.status, "fixed_by": fixed_by}
    path = os.path.join(run_dir, "ladder.json")
    with open(path + ".tmp", "w") as f:
        f.write(json.dumps(out, indent=2))
    os.replace(path + ".tmp", path)
    return LadderResult(result=r, tried=tried, fixed_by=fixed_by)
