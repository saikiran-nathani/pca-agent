"""Test selection (PLAN 4.3) against the full suite: "tests wrongly skipped", target 0.

    pca eval selection [--split dev]

Every attempt in the stored model runs whose selected tests passed was also checked against the
WHOLE suite (`suite.json` beside its `patch.diff`, against the run's `suite-baseline.json`). So the
question can be answered from what was already measured, with no model: had PCA run only the tests
that execute a line the patch changed (the coverage map, PLAN 4.1), would it have missed a test the
patch broke? A miss is a test wrongly skipped. Model-free; needs the project's environment image to
build each item's coverage map (in the sandbox, no network).

Also reported: the test runs selection would have avoided -- the full suite's size minus the
selected tests, per check.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from pca.eval import labelled as L
from pca.index.coverage import CoverageMap, cached, changed_lines, to_junit, wrongly_skipped


def _failing(report: dict) -> set[str]:
    return {f["test"] for f in report.get("failures", [])}


def checks_in(run_dir: Path) -> list[tuple[str, dict]]:
    """(patch, suite report) for every attempt of a run that went to the whole-suite check."""
    out = []
    for adir in sorted(run_dir.glob("attempt-*")):
        suite, patch = adir / "suite.json", adir / "patch.diff"
        if suite.exists() and patch.exists():
            out.append((patch.read_text(), json.loads(suite.read_text())))
    return out


_SCORED = ("pass", "fail", "error")


def incomplete_checks(run_dir: Path) -> int:
    """Whole-suite checks of a run that did not finish (timeout, crash): they say nothing either way."""
    return sum(1 for _, suite in checks_in(run_dir) if suite.get("status") not in _SCORED)


def score_run(cov: CoverageMap, run_dir: Path) -> list[dict]:
    base = run_dir / "suite-baseline.json"
    before = _failing(json.loads(base.read_text())) if base.exists() else set()
    rows = []
    for patch, suite in checks_in(run_dir):
        if suite.get("status") not in _SCORED:
            continue  # a timeout or crash is not a clean check
        after = _failing(suite)
        selected = {to_junit(t) for t in cov.select(changed_lines(patch))}
        missed = wrongly_skipped(cov, patch, before, after)
        total = int(suite.get("total", 0))
        rows.append({"run": run_dir.name, "newly_failing": sorted(after - before), "selected": len(selected),
                     "suite": total, "avoided": max(total - len(selected), 0), "wrongly_skipped": sorted(missed)})
    return rows


def cmd_selection(a: argparse.Namespace, log, build_fn=None) -> tuple[dict, int]:
    from pca.eval import store
    items = {i.id: i for i in L.load_all(split=a.split)}
    if not items:
        return {"error": f"no {a.split} items"}, 2
    runs: dict[str, list[Path]] = {}
    for r in store.load():
        if r.get("kind") == "model" and r.get("item") in items and r.get("run_dir"):
            d = Path(r["run_dir"])
            if d.is_dir() and d not in runs.setdefault(r["item"], []):
                runs[r["item"]].append(d)
    rows: list[dict] = []
    incomplete: dict[str, int] = {}
    unavailable: dict[str, str] = {}
    root = L.default_root()
    for item_id, dirs in sorted(runs.items()):
        checkout = L.checkout_path(items[item_id], root)
        if not checkout.exists() or not any(checks_in(d) for d in dirs):
            continue
        cov = cached(str(checkout), build_fn=build_fn) if build_fn else cached(str(checkout))
        if cov.status != "ok":
            unavailable[item_id] = f"{cov.status}: {cov.detail}"
            continue
        for d in dirs:
            if n := incomplete_checks(d):
                incomplete[d.name] = n
            for row in score_run(cov, d):
                rows.append({"item": item_id, **row})
        log(f"{item_id}: {sum(1 for r in rows if r['item'] == item_id)} suite checks")
    if not rows:
        return {"error": "no whole-suite checks found in the stored runs", "unavailable": unavailable}, 2
    missed = sum(len(r["wrongly_skipped"]) for r in rows)
    breaking = sum(1 for r in rows if r["newly_failing"])
    summary = {"split": a.split, "checks": len(rows), "incomplete_checks": sum(incomplete.values()),
               "incomplete_by_run": incomplete, "checks_with_a_broken_test": breaking,
               "tests_wrongly_skipped": missed,
               "mean_selected": round(sum(r["selected"] for r in rows) / len(rows), 1),
               "mean_suite": round(sum(r["suite"] for r in rows) / len(rows), 1),
               "test_runs_avoided": sum(r["avoided"] for r in rows), "unavailable": unavailable,
               "rows": rows}
    store.record("selection", a.split, {k: v for k, v in summary.items() if k != "rows"})
    return summary, (0 if missed == 0 else 1)
