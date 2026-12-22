"""The plan runner's two phase-4 measurements, with a fixed-speed fake model (PLAN 4.6).

* **Tasks per hour.** Synthetic plans run with a step that costs a fixed overhead per call plus a
  fixed time per node -- the shape of a model call, where reading the prompt is paid once per call.
  Measured serial, parallel, and with the adaptive step size.
* **Work lost after a random kill.** A child process runs a plan and is killed with SIGKILL at a
  random moment; the plan is then resumed from its journal. Work lost = finished nodes that run
  again after the resume (target 0). The final files must equal those of a run never killed. The
  steps that were in flight at the kill are re-run and reported separately: that is the price of a
  kill, not lost work.

    python -m pca.plan.bench            # prints the measurements as JSON
"""

from __future__ import annotations

import json
import os
import random
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from pca.plan.graph import Node, Plan
from pca.plan.journal import Journal, replay
from pca.plan.run import StepInput, StepResult, run_plan


def synthetic_plan(n_nodes: int = 8, n_files: int = 4, seed: int = 0) -> Plan:
    """Edit nodes over `n_files` files, each waiting on up to two earlier nodes, then a check."""
    rnd = random.Random(seed)
    nodes = []
    for i in range(1, n_nodes + 1):
        earlier = [f"n{k:02d}" for k in range(1, i)]
        deps = tuple(sorted(rnd.sample(earlier, min(len(earlier), rnd.randint(0, 2)))))
        nodes.append(Node(f"n{i:02d}", "edit", f"f{(i - 1) % n_files}.py", f"s{i}", 1, 1, "synthetic", deps))
    nodes.append(Node("check", "check", why="synthetic", deps=tuple(n.id for n in nodes)))
    return Plan({"kind": "synthetic", "seed": seed}, nodes)


def fake_step(per_call: float, per_node: float, calls: list | None = None):
    """A fixed-speed model: each step costs `per_call` + `per_node` x nodes, and appends one line
    per node to that node's file -- so the final files record exactly which steps ran, in order."""

    def step(inp: StepInput) -> StepResult:
        if calls is not None:
            calls.append([n.id for n in inp.nodes])
        time.sleep(per_call + per_node * len(inp.nodes))
        out: dict[str, str] = {}
        for n in inp.nodes:
            if n.path:
                out[n.path] = out.get(n.path, inp.files.get(n.path, "")) + f"# {n.id}\n"
        return StepResult(True, out, tokens=100 * len(inp.nodes))

    return step


def tasks_per_hour(n_tasks: int = 6, *, per_call: float = 0.02, per_node: float = 0.01, workers: int = 1,
                   max_size: int = 4) -> float:
    with tempfile.TemporaryDirectory() as tmp:
        t0 = time.monotonic()
        for k in range(n_tasks):
            s = run_plan(synthetic_plan(seed=k), fake_step(per_call, per_node), Path(tmp, f"j{k}.jsonl"),
                         workers=workers, max_size=max_size)
            assert s.status == "finished", s
        return round(n_tasks / (time.monotonic() - t0) * 3600)


def _child(journal: str, seed: int, per_call: float, per_node: float, workers: int) -> None:
    run_plan(synthetic_plan(seed=seed), fake_step(per_call, per_node), journal, workers=workers)


def kill_trial(tmp: str, seed: int, kill_after: float, *, per_call: float = 0.03, per_node: float = 0.02,
               workers: int = 1) -> dict:
    """Kill a running plan at `kill_after` seconds, resume it, and compare with a run never killed."""
    journal = str(Path(tmp, f"kill-{seed}-{kill_after:.3f}.jsonl"))
    env = {**os.environ, "PYTHONPATH": os.pathsep.join(p for p in sys.path if p)}
    child = subprocess.Popen([sys.executable, "-m", "pca.plan.bench", "--child", journal, str(seed),
                              str(per_call), str(per_node), str(workers)], env=env)
    time.sleep(kill_after)
    child.kill()  # SIGKILL on POSIX (Popen.kill), TerminateProcess on Windows, which has no SIGKILL
    child.wait()
    before = replay(Journal(journal).events())
    calls: list = []
    resumed = run_plan(synthetic_plan(seed=seed), fake_step(per_call, per_node, calls), journal, workers=workers)
    clean = run_plan(synthetic_plan(seed=seed), fake_step(0, 0), str(Path(tmp, f"clean-{seed}.jsonl")),
                     workers=workers)
    redone = sorted({nid for c in calls for nid in c} & set(before.done))
    return {"seed": seed, "kill_after": kill_after, "done_before_kill": len(before.done),
            "in_flight_at_kill": len(before.in_flight), "redone": redone, "status": resumed.status,
            "files_match": resumed.files == clean.files}


def measure(trials: int = 10, seed: int = 0) -> dict:
    rnd = random.Random(seed)
    with tempfile.TemporaryDirectory() as tmp:
        runs = [kill_trial(tmp, k, round(rnd.uniform(0.05, 0.6), 3), workers=1 + k % 2) for k in range(trials)]
    return {
        "tasks_per_hour": {
            "serial_size_1": tasks_per_hour(workers=1, max_size=1),
            "serial_adaptive": tasks_per_hour(workers=1, max_size=4),
            "parallel_4_size_1": tasks_per_hour(workers=4, max_size=1),
            "parallel_4_adaptive": tasks_per_hour(workers=4, max_size=4),
            "model": "fake: 20 ms per call + 10 ms per node, 8 edit nodes + 1 check per task",
        },
        "kill": {
            "trials": trials,
            "work_lost_nodes": sum(len(r["redone"]) for r in runs),
            "files_match": all(r["files_match"] for r in runs),
            "all_finished": all(r["status"] == "finished" for r in runs),
            "in_flight_steps_rerun": sum(r["in_flight_at_kill"] for r in runs),
            "runs": runs,
        },
    }


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "--child":
        _child(sys.argv[2], int(sys.argv[3]), float(sys.argv[4]), float(sys.argv[5]), int(sys.argv[6]))
    else:
        print(json.dumps(measure(), indent=2))
