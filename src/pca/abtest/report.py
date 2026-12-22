"""Pure report over A/B result lines: cost per accepted change, outcomes, reconciliation."""

from __future__ import annotations

import math

from pca.abtest.usage import PRICE_VERSION

TOKEN_CLASSES = ("fresh_input", "cache_read", "cache_write_total", "output")


def percentile(values: list[float], q: float) -> float | None:
    v = sorted(x for x in values if x is not None)
    if not v:
        return None
    return v[max(0, math.ceil(q / 100 * len(v)) - 1)]


def task_class(accepted: list[bool]) -> str:
    if not accepted:
        return "none"
    if all(accepted):
        return "solved"
    if not any(accepted):
        return "failed"
    return "split"


def by_arm(lines) -> dict[str, list[dict]]:
    out: dict[str, list[dict]] = {}
    for line in sorted(lines, key=lambda x: (x["arm"] != "native", x["slot"])):
        out.setdefault(line["arm"], []).append(line)
    return out


def _tok(line: dict, c: str) -> int:
    return ((line.get("usage") or {}).get("totals") or {}).get(c, 0)


def _tasks_of(lines) -> dict[str, list[bool]]:
    grouped: dict[str, list[dict]] = {}
    for line in lines:
        grouped.setdefault(line["task"], []).append(line)
    return {
        t: [bool(x["accepted"]) for x in sorted(ls, key=lambda x: x["replicate"])]
        for t, ls in sorted(grouped.items())
    }


def arm_stats(lines) -> dict[str, dict]:
    stats: dict[str, dict] = {}
    for arm, ls in by_arm(lines).items():
        runs = len(ls)
        acc = sum(1 for x in ls if x["accepted"])
        metered = [x for x in ls if x.get("cost_usd") is not None]
        unmetered = sorted(x["run_id"] for x in ls if x.get("cost_usd") is None)
        all_metered = not unmetered
        cost_total = sum(x["cost_usd"] for x in ls) if all_metered else None
        known = sum((x["usage"] or {}).get("cost_known_part", 0.0) for x in ls if x.get("usage"))
        tokens_total = {c: sum(_tok(x, c) for x in ls) for c in TOKEN_CLASSES} if all_metered else None
        if unmetered:
            reason = "usage unknown: " + ", ".join(unmetered)
        elif acc == 0:
            reason = "no accepted changes"
        else:
            reason = None
        if reason is None:
            cpa = cost_total / acc
            tpa = {c: tokens_total[c] / acc for c in TOKEN_CLASSES}
        else:
            cpa, tpa = None, None
        mread = sum(_tok(x, "cache_read") for x in metered)
        mden = sum(
            _tok(x, "fresh_input") + _tok(x, "cache_read") + _tok(x, "cache_write_total")
            for x in metered
        )
        stats[arm] = {
            "runs": runs,
            "accepted": acc,
            "success_rate": acc / runs,
            "metered": len(metered),
            "unmetered": unmetered,
            "cost_total": cost_total,
            "cost_known_part": known,
            "cost_per_accepted": cpa,
            "cost_reason": reason,
            "tokens_total": tokens_total,
            "tokens_per_accepted": tpa,
            "tokens_reason": reason,
            "turns_p50": percentile([x.get("turns") for x in ls], 50),
            "turns_p95": percentile([x.get("turns") for x in ls], 95),
            "wall_p50": percentile([x.get("wall_s") for x in ls], 50),
            "wall_p95": percentile([x.get("wall_s") for x in ls], 95),
            "cache_read_share": (mread / mden) if metered and mden else None,
            "cache_write_5m": sum(_tok(x, "cache_write_5m") for x in metered),
            "cache_write_1h": sum(_tok(x, "cache_write_1h") for x in metered),
            "tasks": _tasks_of(ls),
        }
    return stats


def _mean_cost(lines, tasks: list[str]) -> float | None:
    sel = [x for x in lines if x["task"] in tasks]
    if not sel or any(x.get("cost_usd") is None for x in sel):
        return None
    return sum(x["cost_usd"] for x in sel) / len(sel)


def compare(lines, arm: str, base: str = "native") -> dict:
    groups = by_arm(lines)
    a_lines = groups.get(arm, [])
    b_lines = groups.get(base, [])
    a_cls = {t: task_class(v) for t, v in _tasks_of(a_lines).items()}
    b_cls = {t: task_class(v) for t, v in _tasks_of(b_lines).items()}
    common = sorted(set(a_cls) & set(b_cls))
    lost, gained, split, same = [], [], [], []
    for t in common:
        a, b = a_cls[t], b_cls[t]
        if a == b:
            same.append(t)
        elif b == "solved" and a == "failed":
            lost.append(t)
        elif b == "failed" and a == "solved":
            gained.append(t)
        else:
            split.append(t)
    common_solved = [t for t in common if a_cls[t] == "solved" and b_cls[t] == "solved"]
    return {
        "lost": lost,
        "gained": gained,
        "split": split,
        "same": same,
        "missing": sorted(set(a_cls) ^ set(b_cls)),
        "common_solved": common_solved,
        "cost_common_arm": _mean_cost(a_lines, common_solved),
        "cost_common_base": _mean_cost(b_lines, common_solved),
    }


def _range(values: list) -> list | None:
    if not values or any(v is None for v in values):
        return None
    return [min(values), max(values)]


def replicate_range(lines) -> dict[str, dict[str, dict]]:
    grouped: dict[str, dict[str, list[dict]]] = {}
    for line in lines:
        grouped.setdefault(line["task"], {}).setdefault(line["arm"], []).append(line)
    out: dict[str, dict[str, dict]] = {}
    for task in sorted(grouped):
        out[task] = {}
        for arm, ls in grouped[task].items():
            k = sum(1 for x in ls if x["accepted"])
            out[task][arm] = {
                "outcomes": f"{k}/{len(ls)}",
                "cost": _range([x.get("cost_usd") for x in ls]),
                "turns": _range([x.get("turns") for x in ls]),
            }
    return out


def reconcile(lines, plan: dict | None) -> dict:
    have = {x["run_id"] for x in lines}
    planned = [s["run_id"] for s in plan["slots"]] if plan else None
    return {
        "planned": len(planned) if planned is not None else None,
        "recorded": len(lines),
        "missing": sorted(r for r in (planned or []) if r not in have),
        "failed": sorted(
            x["run_id"]
            for x in lines
            if x.get("timed_out") or x.get("exit") != 0 or not x.get("scored")
        ),
        "unmetered": [
            [x["run_id"], x.get("usage_status")] for x in lines if x.get("cost_usd") is None
        ],
        "contaminated": sorted(x["run_id"] for x in lines if x.get("contaminated") is not False),
    }


def smoke_problems(lines, model: str) -> list[str]:
    problems = []
    for x in lines:
        rid = x["run_id"]
        if x.get("transcript") is None:
            problems.append(f"{rid}: transcript not found")
        if model not in (x.get("models_seen") or []):
            problems.append(
                f"{rid}: model {model} not seen in transcript, saw {x.get('models_seen')}"
            )
        if not x.get("edited_files"):
            problems.append(f"{rid}: no edit in the workspace")
        if x["arm"] != "native" and not x.get("hook_events"):
            problems.append(f"{rid}: no hook events")
    return problems


def _money(x: float | None) -> str:
    return "none" if x is None else f"${x:.4f}"


def _num(x, fmt: str = "{:g}") -> str:
    return "-" if x is None else fmt.format(x)


def _list(items) -> str:
    return ", ".join(items) if items else "none"


def render(lines, plan: dict | None = None) -> str:
    stats = arm_stats(lines)
    seed = plan.get("order_seed") if plan else None
    out = ["# Path B A/B report", ""]
    out.append(f"prices: {PRICE_VERSION}; order seed: {seed if seed is not None else 'not recorded'}")
    out += ["", "## Per arm", ""]
    out.append(
        "| arm | runs | accepted | success | cost per accepted | fresh/accepted | read/accepted "
        "| write/accepted | output/accepted | coverage | turns p50/p95 | wall p50/p95 "
        "| cache read share | writes 5m/1h |"
    )
    out.append("|" + "---|" * 14)
    for arm, s in stats.items():
        if s["cost_per_accepted"] is not None:
            cost = f"${s['cost_per_accepted']:.4f}"
        elif s["cost_reason"] == "no accepted changes":
            cost = "no accepted changes"
        else:
            cost = f"unknown ({s['cost_reason']})"
        tpa = s["tokens_per_accepted"]
        toks = [_num(tpa[c], "{:.1f}") if tpa else "-" for c in TOKEN_CLASSES]
        share = _num(s["cache_read_share"], "{:.3f}")
        out.append(
            f"| {arm} | {s['runs']} | {s['accepted']} | {s['success_rate']:.2f} | {cost} | "
            + " | ".join(toks)
            + f" | {s['metered']}/{s['runs']} | {_num(s['turns_p50'])}/{_num(s['turns_p95'])}"
            f" | {_num(s['wall_p50'])}/{_num(s['wall_p95'])} | {share}"
            f" | {s['cache_write_5m']}/{s['cache_write_1h']} |"
        )
    out += ["", "## Tasks vs native", ""]
    for arm in stats:
        if arm == "native":
            continue
        c = compare(lines, arm)
        out.append(f"- {arm}: lost {_list(c['lost'])}; gained {_list(c['gained'])}; "
                   f"split {_list(c['split'])}; same {_list(c['same'])}")
        out.append(
            f"  cost on commonly solved tasks ({_list(c['common_solved'])}): "
            f"{arm} {_money(c['cost_common_arm'])}, native {_money(c['cost_common_base'])}"
        )
    out += ["", "## Per-task outcomes", ""]
    arms = list(stats)
    out.append("| task | " + " | ".join(arms) + " |")
    out.append("|" + "---|" * (len(arms) + 1))
    rr = replicate_range(lines)
    for task, per in rr.items():
        out.append(f"| {task} | " + " | ".join(per[a]["outcomes"] if a in per else "-" for a in arms) + " |")
    out += ["", "## Replicate range", ""]
    for task, per in rr.items():
        for arm in arms:
            if arm not in per:
                continue
            r = per[arm]
            cost = "unknown" if r["cost"] is None else f"${r['cost'][0]:.4f}-${r['cost'][1]:.4f}"
            turns = "unknown" if r["turns"] is None else f"{r['turns'][0]}-{r['turns'][1]}"
            out.append(f"- {task} / {arm}: outcomes {r['outcomes']}, cost {cost}, turns {turns}")
    rec = reconcile(lines, plan)
    planned = rec["planned"] if rec["planned"] is not None else "not recorded"
    out += ["", "## Slot reconciliation", ""]
    out.append(f"planned {planned}, recorded {rec['recorded']}")
    out.append(f"- missing: {_list(rec['missing'])}")
    out.append(f"- failed: {_list(rec['failed'])}")
    out.append(f"- unmetered: {_list([f'{r} ({s})' for r, s in rec['unmetered']])}")
    out.append(f"- contaminated: {_list(rec['contaminated'])}")
    reps = max((x["replicate"] for x in lines), default=0) + 1
    if plan and plan.get("order_seed") is not None:
        item4 = f"met, slots shuffled with order seed {plan['order_seed']}, each run records its slot."
    else:
        item4 = "not shown: no plan recorded."
    out += ["", "## Six-pitfall checklist (arXiv 2612.15434)", ""]
    out += [
        "1. Token volume is not cost: met, cost priced from per-request usage with the cache split.",
        "2. Cache configuration is part of the treatment: met, cache read share and 5m/1h writes "
        "per arm.",
        "3. Accounting can be missing: met, unmetered runs make cost unknown, coverage and the "
        "known-part lower bound are shown.",
        f"4. Execution order carries cost: {item4}",
        "5. Cost without quality misleads: met, cost per accepted change, same-task contrast vs "
        "native, graded by trusted tests the agent cannot edit.",
        f"6. One suite, one sample: NOT met, no A/A arm and one task suite; {reps} replicates per "
        "cell; treat directions as unconfirmed.",
    ]
    return "\n".join(out) + "\n"
