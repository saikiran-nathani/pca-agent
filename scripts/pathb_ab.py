#!/usr/bin/env python3
"""Path B A/B pilot: validate tasks, run the matrix, report, smoke-check."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from pca.abtest import report, runner, tasks  # noqa: E402


def _cmd_validate(args) -> int:
    files = sorted(Path(args.tasks).glob("*.json"))
    n = 0
    for f in files:
        try:
            spec = tasks.load_spec(f)
            tasks.validate(spec)
        except tasks.SpecError as e:
            print(f"invalid {f.name}: {e}")
            continue
        print(f"ok {spec.id}")
        n += 1
    print(f"valid: {n} of {len(files)}")
    return 0 if n >= 1 else 1


def _cmd_run(args) -> int:
    specs: dict[str, tasks.TaskSpec] = {}
    for f in sorted(Path(args.tasks).glob("*.json")):
        try:
            spec = tasks.load_spec(f)
        except tasks.SpecError as e:
            print(f"invalid {f.name}: {e}")
            return 2
        if spec.id in specs:
            print(f"duplicate task id {spec.id}: {f.name}")
            return 2
        specs[spec.id] = spec
    if not specs:
        print(f"no task specs in {args.tasks}")
        return 2
    arms = [a for a in args.arms.split(",") if a]
    for a in arms:
        if a not in runner.ARMS:
            print(f"unknown arm {a!r}")
            return 2
    n = len(specs) * len(arms) * args.seeds
    print(f"planned runs: {n} ({len(specs)} tasks x {len(arms)} arms x {args.seeds} seeds)")
    msg = runner.check_budget(n, args.yes)
    if msg:
        print(msg, file=sys.stderr)
        return 2
    if args.plan_only:
        return 0
    plugin_dir = Path(args.plugin_dir)
    if any(a != "native" for a in arms):
        manifest = plugin_dir / ".claude-plugin" / "plugin.json"
        if not manifest.is_file():
            print(f"plugin not found: {manifest}", file=sys.stderr)
            return 2
    out = Path(args.out)
    try:
        plan = runner.load_or_create_plan(out, list(specs), arms, args.seeds, args.order_seed)
    except ValueError as e:
        print(e)
        return 2
    print(f"order seed: {plan['order_seed']}")
    runner.run_matrix(
        specs,
        plan,
        out,
        max_runs=args.max_runs,
        model=args.model,
        max_turns=args.max_turns,
        wall_s=args.wall_s,
        plugin_dir=plugin_dir,
        pca_python=args.pca_python,
    )
    return 0


def _cmd_report(args) -> int:
    d = Path(args.dir)
    lines = runner.read_results(d / "results.jsonl")
    if not lines:
        print(f"no results in {d}")
        return 1
    plan = None
    if (d / "plan.json").exists():
        plan = json.loads((d / "plan.json").read_text())
    text = report.render(lines, plan)
    print(text)
    (d / "report.md").write_text(text)
    return 0


def _cmd_smoke(args) -> int:
    d = Path(args.dir)
    lines = runner.read_results(d / "results.jsonl")
    problems = report.smoke_problems(lines, args.model)
    for p in problems:
        print(p)
    if problems or not lines:
        if not lines:
            print(f"no results in {d}")
        return 1
    print(f"smoke ok: {len(lines)} runs")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="pathb_ab")
    sub = ap.add_subparsers(dest="cmd", required=True)

    v = sub.add_parser("validate")
    v.add_argument("--tasks", required=True)
    v.set_defaults(fn=_cmd_validate)

    r = sub.add_parser("run")
    r.add_argument("--tasks", required=True)
    r.add_argument("--arms", default="native,all")
    r.add_argument("--seeds", type=int, default=2)
    r.add_argument("--model", default=runner.DEFAULT_MODEL)
    r.add_argument("--max-turns", type=int, default=40)
    r.add_argument("--wall-s", type=float, default=1800)
    r.add_argument("--out", required=True)
    r.add_argument("--order-seed", type=int, default=None)
    r.add_argument("--plugin-dir", default=str(ROOT / "plugins" / "pca-claude"))
    r.add_argument("--pca-python", default=sys.executable)
    r.add_argument("--max-runs", type=int, default=None)
    r.add_argument("--plan-only", action="store_true")
    r.add_argument("--yes", action="store_true")
    r.set_defaults(fn=_cmd_run)

    rp = sub.add_parser("report")
    rp.add_argument("dir")
    rp.set_defaults(fn=_cmd_report)

    s = sub.add_parser("smoke")
    s.add_argument("dir")
    s.add_argument("--model", default=runner.DEFAULT_MODEL)
    s.set_defaults(fn=_cmd_smoke)

    args = ap.parse_args(argv)
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(main())
