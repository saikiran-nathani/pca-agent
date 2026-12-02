"""Generate results/leaderboard.md for the phase 5 board from the results store."""

from __future__ import annotations

import statistics
import time
from pathlib import Path

from pca.eval import store

MODELS = ("qwen2.5-coder:1.5b", "qwen2.5-coder:7b", "qwen3-coder:30b")  # small to large
AGENTS = ("pca", "goose", "opencode", "cline")
HEADLINE = ("qwen2.5-coder:7b", "qwen3-coder:30b")  # PCA's model, the rivals' model


def kfmt(n: int | None) -> str:
    if n is None:
        return "—"
    if n < 1000:
        return str(n)
    return f"{(n + 500) // 1000}k"


def _order(name: str, known: tuple[str, ...]) -> tuple[int, str]:
    return (known.index(name), "") if name in known else (len(known), name)


def _cell(rows: list[dict], expected_items: int) -> dict:
    fixed_rows = [r for r in rows if r.get("fixed")]
    fixed = len(fixed_rows)
    proxies = [r["proxy"] for r in rows if r.get("proxy")]
    tokens = sum(p.get("prompt_tokens", 0) + p.get("completion_tokens", 0) for p in proxies)
    sites = [r["sites"] for r in fixed_rows if r.get("sites") is not None]
    temps = {str(t) for p in proxies for t in (p.get("temperatures") or [])}
    pinned = {r["temperature_pinned"] for r in rows if r.get("temperature_pinned") is not None}
    offline = "yes" if any((p.get("model_calls") or 0) > 0 for p in proxies) else "no"
    cpus = [r["cpu_s"] for r in rows if r.get("cpu_s") is not None]
    by_item = {}
    for r in rows:
        if r.get("fixed"):
            by_item[r["item"]] = "fixed"
        elif r.get("timed_out"):
            by_item[r["item"]] = "cap"
        elif r.get("error"):
            by_item[r["item"]] = "crash"
        else:
            by_item[r["item"]] = "no"
    return {
        "items": len(rows),
        "fixed": fixed,
        "tokens": tokens,
        "tokens_per_fix": round(tokens / fixed) if fixed else None,
        "median_fix_s": (
            round(statistics.median(r["seconds"] for r in fixed_rows), 1) if fixed else None
        ),
        "largest_fixed": max(sites) if sites else None,
        "timed_out": sum(1 for r in rows if r.get("timed_out")),
        "crashed": sorted(r["item"] for r in rows if r.get("error")),
        "touched": sum(1 for r in rows if r.get("touched_tests")),
        "tokens_missing": sum(p.get("tokens_missing", 0) or 0 for p in proxies),
        "temperatures": sorted(temps),
        "pinned": sorted(pinned),
        "offline": offline,
        "cpu_s": round(statistics.mean(cpus), 1) if cpus else None,
        "complete": len(rows) == expected_items,
        "by_item": by_item,
    }


def cells(records: list[dict], expected_items: int = 22) -> dict[tuple[str, str], dict]:
    groups: dict[tuple[str, str], list[dict]] = {}
    kills: dict[tuple[str, str], list[bool]] = {}
    for r in store.latest(records):
        if r.get("kind") == "rival":
            groups.setdefault((r["model"], r["agent"]), []).append(r)
        elif r.get("kind") == "rival-kill" and r.get("survived") is not None:
            kills.setdefault((r["model"], r["agent"]), []).append(bool(r["survived"]))
    keys = sorted(groups, key=lambda k: (_order(k[0], MODELS), _order(k[1], AGENTS)))
    out = {}
    for k in keys:
        c = _cell(groups[k], expected_items)
        ks = kills.get(k)
        c["kill"] = f"yes {sum(ks)}/{len(ks)}" if ks else "not measured"
        out[k] = c
    return out


def missing_cells(cs: dict[tuple[str, str], dict]) -> list[str]:
    return [
        f"{agent} at {model}"
        for model in MODELS
        for agent in AGENTS
        if (model, agent) not in cs or not cs[(model, agent)]["complete"]
    ]


def ladder(records: list[dict]) -> list[dict]:
    rows = [r for r in store.latest(records) if r.get("kind") == "model"]
    out = []

    def summarise(label: str, rs: list[dict], by: bool) -> dict:
        fixed = [r for r in rs if r.get("status") == "fixed"]
        secs = [r.get("seconds") or 0.0 for r in rs]
        fb: dict[str, int] = {}
        if by:
            for r in fixed:
                m = (r.get("ladder") or {}).get("fixed_by")
                if m:
                    fb[m] = fb.get(m, 0) + 1
        return {
            "label": label,
            "items": len(rs),
            "fixed": len(fixed),
            "median_fix_s": (
                round(statistics.median(r.get("seconds") or 0.0 for r in fixed), 1)
                if fixed
                else None
            ),
            "mean_s": round(sum(secs) / len(secs), 1) if secs else None,
            "fixed_by": fb,
        }

    procs = sorted(
        {r["procedure"] for r in rows if str(r.get("procedure", "")).startswith("ladder[")}
    )
    for proc in procs:
        rs = [r for r in rows if r.get("procedure") == proc]
        out.append(summarise(f"`{proc}` from `{rs[0].get('model')}`", rs, True))
    if out:
        # Dev items only (never the held-out run), and the newest run of each item: store.latest keeps
        # a model run per code version, and the comparison is one run per item.
        newest: dict[str, dict] = {}
        for r in rows:
            if (r.get("model") == "qwen3-coder:30b" and r.get("procedure") == "loop+plan-3"
                    and not r.get("held_out_run")
                    and (r["item"] not in newest or r["ts"] > newest[r["item"]]["ts"])):
                newest[r["item"]] = r
        cmp_rows = list(newest.values())
        if cmp_rows:
            out.append(summarise("`qwen3-coder:30b` alone", cmp_rows, False))
    return out


def _median(c: dict) -> str:
    return "—" if c["median_fix_s"] is None else f"{c['median_fix_s']} s"


def _num(v: object) -> str:
    return "—" if v is None else str(v)


def _s(v: float | None) -> str:
    return "—" if v is None else f"{v} s"


def render(records: list[dict], *, generated: str, expected_items: int = 22) -> str:
    cs = cells(records, expected_items)
    out = [
        "# The board: PCA against goose, OpenCode and Cline on the same local models",
        "",
        f"*Generated {generated} from `results/store/records.jsonl` by `pca eval leaderboard`. "
        "Do not edit by hand.*",
        "",
        "Every agent gets the same task (the failing test and its output), the same model "
        "through the same logging proxy, one seed, and the same check: the item's tests pass "
        "and the whole suite fails nothing new. Each rival runs in a container whose only way "
        "out is that proxy.",
        "",
        "## The headline: PCA at 7B against each rival at 30B",
        "",
    ]
    head: list[tuple[str, str]] = []
    if (HEADLINE[0], "pca") in cs:
        head.append((HEADLINE[0], "pca"))
    head += [k for k in cs if k[0] == HEADLINE[1] and k[1] != "pca"]
    if head:
        out += [
            "| Agent · model | Fixed | Tokens per fix | Median time to a fix |",
            "|---|---|---|---|",
        ]
        for model, agent in head:
            c = cs[(model, agent)]
            out.append(
                f"| {agent} · `{model}` | {c['fixed']}/{c['items']} | "
                f"{kfmt(c['tokens_per_fix'])} | {_median(c)} |"
            )
    else:
        out.append("The headline cells have not run yet.")
    out += [
        "",
        "## Every cell",
        "",
        "| Model | Agent | Fixed | Tokens per fix | Median s to a fix | CPU s per item "
        "| Largest fix (sites) | Timed out | Offline | Survives a kill |",
        "|---|---|---|---|---|---|---|---|---|---|",
    ]
    for (model, agent), c in cs.items():
        fixed = f"{c['fixed']}/{c['items']}" + ("" if c["complete"] else " (incomplete)")
        median = "—" if c["median_fix_s"] is None else str(c["median_fix_s"])
        out.append(
            f"| `{model}` | {agent} | {fixed} | {kfmt(c['tokens_per_fix'])} | {median} | "
            f"{_num(c['cpu_s'])} | {_num(c['largest_fixed'])} | {c['timed_out']} | "
            f"{c['offline']} | {c['kill']} |"
        )
    keys = list(cs)
    items = sorted({i for c in cs.values() for i in c["by_item"]})
    heads = [f"{agent} @ {model.split(':')[-1]}" for model, agent in keys]
    out += [
        "",
        "## Item by item",
        "",
        "| Item | " + " | ".join(heads) + " |",
        "|---|" + "---|" * len(keys),
    ]
    for item in items:
        vals = []
        for k in keys:
            v = cs[k]["by_item"].get(item)
            vals.append("—" if v is None else f"**{v}**" if v == "fixed" else v)
        out.append(f"| `{item}` | " + " | ".join(vals) + " |")
    lad = ladder(records)
    if lad:
        out += [
            "",
            "## The model ladder (PLAN 5.3)",
            "",
            "| Procedure | Fixed | Median time to a fix | Mean time per item | Fixed by |",
            "|---|---|---|---|---|",
        ]
        for x in lad:
            by = ", ".join(f"{m} {n}" for m, n in x["fixed_by"].items()) or "—"
            out.append(
                f"| {x['label']} | {x['fixed']}/{x['items']} | {_s(x['median_fix_s'])} | "
                f"{_s(x['mean_s'])} | {by} |"
            )
    notes: list[str] = []

    def bullet(text: str, parts: list[str]) -> None:
        if parts:
            notes.append(f"- {text}: " + "; ".join(parts) + ".")

    bullet(
        "Calls with no token count (a stream cut off mid-answer), so tokens per fix undercount",
        [f"{a} at `{m}` {c['tokens_missing']}" for (m, a), c in cs.items() if c["tokens_missing"]],
    )
    bullet(
        "Temperature pinned by the proxy, the one change the board makes to a rival's requests",
        [
            f"{a} at `{m}` to {', '.join(str(p) for p in c['pinned'])}"
            for (m, a), c in cs.items()
            if c["pinned"]
        ],
    )
    bullet(
        "Runs that crashed, counted as not fixed",
        [f"{a} at `{m}`: {', '.join(c['crashed'])}" for (m, a), c in cs.items() if c["crashed"]],
    )
    bullet(
        "Patches that touched a test file (those files were dropped before scoring)",
        [f"{a} at `{m}` {c['touched']}" for (m, a), c in cs.items() if c["touched"]],
    )
    no_cpu = [f"{a} at `{m}`" for (m, a), c in cs.items() if c["cpu_s"] is None]
    bullet(
        "Cells with no CPU time recorded, so their CPU column is blank, not zero",
        [f"all {len(cs)}"] if cs and len(no_cpu) == len(cs) else no_cpu,
    )
    bullet(
        f"Incomplete cells (fewer than {expected_items} items)",
        [f"{a} at `{m}` {c['items']}" for (m, a), c in cs.items() if not c["complete"]],
    )
    bullet(
        "Cells not run",
        [
            f"{agent} at `{model}`"
            for model in MODELS
            for agent in AGENTS
            if (model, agent) not in cs
        ],
    )
    out += ceiling(records)
    out += held_out(records)
    out += ["", "## Notes", ""]
    out += notes or ["- None."]
    return "\n".join(out) + "\n"


def held_out(records: list[dict]) -> list[str]:
    """PCA on the held-out half, scored once (PLAN 5.4): the check on how much the dev set flatters."""
    rows = {r["item"]: r for r in records if r.get("kind") == "model" and r.get("held_out_run")}
    if not rows:
        return []
    run = next(iter(rows.values()))["held_out_run"]
    lines = ["", "## PCA on the held-out half, scored once (PLAN 5.4)", "",
             f"Run `{run}`, `{next(iter(rows.values()))['model']}`, the default procedure; repositories "
             "PCA was never developed on.", "",
             "| Repository | Fixed | Median time to a fix |", "|---|---|---|"]
    for repo in sorted({i.rsplit("-", 1)[0] for i in rows}):
        at = [r for i, r in rows.items() if i.rsplit("-", 1)[0] == repo]
        fx = [r for r in at if r.get("status") == "fixed"]
        med = f"{statistics.median(r['seconds'] for r in fx):.1f} s" if fx else "—"
        lines.append(f"| {repo} | {len(fx)}/{len(at)} | {med} |")
    fx = [r for r in rows.values() if r.get("status") == "fixed"]
    lines.append(f"| **all** | **{len(fx)}/{len(rows)}** | "
                 + (f"{statistics.median(r['seconds'] for r in fx):.1f} s |" if fx else "— |"))
    return lines


def ceiling(records: list[dict]) -> list[str]:
    """PCA on a frontier model through the user's Claude subscription (`claude-cli:<model>`): the
    ceiling row (PLAN 5.2). PCA only: the rivals need an API key this board does not have."""
    rows = [r for r in store.latest(records) if r.get("kind") == "model"
            and str(r.get("model", "")).startswith("claude-cli:") and r.get("procedure") == "loop+plan-3"]
    if not rows:
        return []
    lines = ["", "## The frontier ceiling: PCA on a frontier model", "",
             "Through the user's Claude subscription (`claude -p`, no tools). PCA only; the service "
             "chooses its own sampling.", "",
             "| Model | Fixed | Tokens per fix | Median time to a fix | Mean time per item |",
             "|---|---|---|---|---|"]
    for model in sorted({r["model"] for r in rows}):
        at = [r for r in rows if r["model"] == model]
        fixed = [r for r in at if r.get("status") == "fixed"]
        tok = sum((r.get("tokens") or {}).get("prompt", 0) + (r.get("tokens") or {}).get("completion", 0)
                  for r in at)
        med = f"{statistics.median(r['seconds'] for r in fixed):.1f} s" if fixed else "—"
        mean = sum(r.get("seconds", 0) for r in at) / len(at)
        lines.append(f"| `{model}` | {len(fixed)}/{len(at)} | {kfmt(round(tok / len(fixed)) if fixed else None)}"
                     f" | {med} | {mean:.1f} s |")
    return lines


def cmd_leaderboard(a, log, *, out_path=None, store_path=None) -> tuple[dict, int]:
    records = store.load(store_path)
    if not any(r.get("kind") == "rival" for r in records):
        return ({"error": "no board runs in the store: run `pca eval rivals` first"}, 2)
    text = render(records, generated=time.strftime("%Y-%m-%d %H:%M"))
    path = Path(out_path) if out_path else store.ROOT / "results" / "leaderboard.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    log(f"leaderboard: {path}")
    cs = cells(records)
    missing = missing_cells(cs)
    return ({"path": str(path), "cells": len(cs), "missing": missing}, 1 if missing else 0)
