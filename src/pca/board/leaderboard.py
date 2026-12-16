"""Generate results/leaderboard.md for the phase 5 board from the results store."""

from __future__ import annotations

import statistics
import time
from collections import Counter
from pathlib import Path

from pca.eval import labelled as L
from pca.eval import store
from pca.lang import tiers

MODELS = ("qwen2.5-coder:1.5b", "qwen2.5-coder:7b", "qwen3-coder:30b")  # small to large
AGENTS = ("pca", "goose", "opencode", "cline")
HEADLINE = ("qwen2.5-coder:7b", "qwen3-coder:30b")  # PCA's model, the rivals' model
# A new language's set runs PCA and the rivals at 30B only (PLAN 8.6); v1 runs every model (PLAN 5.5).
NEW_SET_MODELS = ("qwen3-coder:30b",)


def grid(set_name: str = store.DATASET) -> list[tuple[str, str]]:
    """Every (model, agent) cell `set_name`'s board must fill (5a): MODELS x AGENTS for v1,
    NEW_SET_MODELS x AGENTS for any other set. Models small to large, agents in AGENTS order."""
    models = MODELS if set_name == store.DATASET else NEW_SET_MODELS
    return [(m, a) for m in models for a in AGENTS]


def kfmt(n: int | None) -> str:
    if n is None:
        return "—"
    if n < 1000:
        return str(n)
    return f"{(n + 500) // 1000}k"


def _order(name: str, known: tuple[str, ...]) -> tuple[int, str]:
    return (known.index(name), "") if name in known else (len(known), name)


def _mixed(rows: list[dict], item_keys: dict[str, str] | None = None) -> list[str]:
    """5c: when a cell's rows carry more than one code hash, each distinct value with its row count
    ("code a (12), b (10)"); [] for a uniform cell. A row with no value counts as `unrecorded`, so a cell
    that mixes recorded and unrecorded rows is named too. Rows are never dropped.

    Images: with `item_keys` (item -> the dependency key its labelled record carries now), a row is named only
    when its image is not its own item's current one. The items of a set have one image per commit or
    repository by design (D45), so distinct images alone say nothing: every Rust cell read as mixed.
    Without `item_keys` (v1), more than one image key in a cell is named, as for code."""
    out = []
    fields = (("code", "code"),) if item_keys is not None else (("code", "code"), ("image", "image_key"))
    for label, field in fields:
        counts = Counter(str(r.get(field) or "unrecorded") for r in rows)
        if len(counts) > 1:
            out.append(f"{label} " + ", ".join(f"{v} ({counts[v]})" for v in sorted(counts)))
    if item_keys is not None:
        stale = sorted(f"{r.get('item')} ({r.get('image_key') or 'unrecorded'}, now {item_keys[str(r.get('item'))]})"
                       for r in rows if item_keys.get(str(r.get("item")))
                       and not str(r.get("image_key") or "").endswith(":" + item_keys[str(r.get("item"))]))
        if stale:
            out.append("image not the item's current one: " + ", ".join(stale))
    return out


def _kill(survived: list[bool]) -> str:
    """The kill cell: "yes k/n" when every killed run resumed, "no 0/n" when none did, "partly k/n" between."""
    k, n = sum(survived), len(survived)
    word = "yes" if k == n else "no" if k == 0 else "partly"
    return f"{word} {k}/{n}"


def _cell(rows: list[dict], expected_items: int, item_keys: dict[str, str] | None = None) -> dict:
    fixed_rows = [r for r in rows if tiers.is_counted(r)]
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
        if tiers.is_counted(r):
            by_item[r["item"]] = "fixed"
        elif tiers.fixed_status(r):
            by_item[r["item"]] = "unverified"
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
        "mixed": _mixed(rows, item_keys),
        "unverified": tiers.counts(rows)["unverified"],
        "tiers": tiers.summary(rows),
    }


def _one_version(rows: list[dict], expected_items: int, order: dict[int, int]) -> tuple[str, list[dict], list[dict]]:
    """H4 (review C4): a cell is built from ONE code version: the newest that has a row for every expected
    item, else the newest. Newest is the version whose latest row comes last in the store. The other
    versions are returned apart as {"code", "items", "fixed"}, newest first, and are never combined."""
    by_code: dict[str, list[dict]] = {}
    for r in rows:
        by_code.setdefault(str(r.get("code") or "unrecorded"), []).append(r)
    newest = sorted(by_code, key=lambda c: max(order[id(r)] for r in by_code[c]), reverse=True)
    chosen = next((c for c in newest if len(by_code[c]) == expected_items), newest[0])
    older = [{"code": c, "items": len(by_code[c]), "fixed": sum(1 for r in by_code[c] if tiers.is_counted(r))}
             for c in newest if c != chosen]
    return chosen, by_code[chosen], older


def cells(records: list[dict], expected_items: int = 22,
          item_keys: dict[str, str] | None = None) -> dict[tuple[str, str], dict]:
    order = {id(r): i for i, r in enumerate(records)}  # file order is time order
    groups: dict[tuple[str, str], list[dict]] = {}
    # H4 (design review D12): a kill outcome keeps its code version, keyed as _one_version keys a row.
    kills: dict[tuple[str, str], list[tuple[str, bool]]] = {}
    for r in store.latest(records):
        if r.get("kind") == "rival":
            groups.setdefault((r["model"], r["agent"]), []).append(r)
        elif r.get("kind") == "rival-kill" and r.get("survived") is not None:
            kills.setdefault((r["model"], r["agent"]), []).append(
                (str(r.get("code") or "unrecorded"), bool(r["survived"])))
    keys = sorted(groups, key=lambda k: (_order(k[0], MODELS), _order(k[1], AGENTS)))
    out = {}
    for k in keys:
        code, rows, older = _one_version(groups[k], expected_items, order)
        c = _cell(rows, expected_items, item_keys)
        c["code"], c["older"] = code, older
        ks = [survived for kill_code, survived in kills.get(k, []) if kill_code == code]  # the cell's version
        c["kill"] = _kill(ks) if ks else "not measured"
        out[k] = c
    return out


def missing_cells(cs: dict[tuple[str, str], dict], set_name: str = store.DATASET) -> list[str]:
    """The cells of `set_name`'s grid that did not run, or ran on fewer items than the set expects."""
    return [
        f"{agent} at {model}"
        for model, agent in grid(set_name)
        if (model, agent) not in cs or not cs[(model, agent)]["complete"]
    ]


def ladder(records: list[dict]) -> list[dict]:
    rows = [r for r in store.latest(records) if r.get("kind") == "model"]
    out = []

    def summarise(label: str, rs: list[dict], by: bool) -> dict:
        fixed = [r for r in rs if tiers.is_counted(r)]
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
            "tiers": tiers.summary(rs),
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


def render(records: list[dict], *, generated: str, expected_items: int = 22,
           all_records: list[dict] | None = None, set_name: str = store.DATASET,
           item_keys: dict[str, str] | None = None) -> str:
    cs = cells(records, expected_items, item_keys)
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
            "| Agent · model | Fixed | Tokens per fix | Median time to a fix | Tiers |",
            "|---|---|---|---|---|",
        ]
        for model, agent in head:
            c = cs[(model, agent)]
            out.append(
                f"| {agent} · `{model}` | {c['fixed']}/{c['items']} | "
                f"{kfmt(c['tokens_per_fix'])} | {_median(c)} | {c['tiers']} |"
            )
    else:
        out.append("The headline cells have not run yet.")
    out += [
        "",
        "## Every cell",
        "",
        "| Model | Agent | Fixed | Tokens per fix | Median s to a fix | CPU s per item "
        "| Largest fix (sites) | Timed out | Offline | Survives a kill | Tiers |",
        "|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for (model, agent), c in cs.items():
        fixed = f"{c['fixed']}/{c['items']}" + ("" if c["complete"] else " (incomplete)")
        median = "—" if c["median_fix_s"] is None else str(c["median_fix_s"])
        out.append(
            f"| `{model}` | {agent} | {fixed} | {kfmt(c['tokens_per_fix'])} | {median} | "
            f"{_num(c['cpu_s'])} | {_num(c['largest_fixed'])} | {c['timed_out']} | "
            f"{c['offline']} | {c['kill']} | {c['tiers']} |"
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
            "| Procedure | Fixed | Median time to a fix | Mean time per item | Fixed by | Tiers |",
            "|---|---|---|---|---|---|",
        ]
        for x in lad:
            by = ", ".join(f"{m} {n}" for m, n in x["fixed_by"].items()) or "—"
            out.append(
                f"| {x['label']} | {x['fixed']}/{x['items']} | {_s(x['median_fix_s'])} | "
                f"{_s(x['mean_s'])} | {by} | {x['tiers']} |"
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
        "Cells whose rows mix images (each item's newest row counts; none is dropped)",
        [f"{a} at `{m}`: {' and '.join(c['mixed'])}" for (m, a), c in cs.items() if c["mixed"]],
    )
    bullet(
        "Cells counted from one code version; the rows of other versions are listed here, never combined",
        [f"{a} at `{m}`: {c['code']} counted; "
         + ", ".join(f"{o['code']} ({o['items']} items, {o['fixed']} fixed)" for o in c["older"])
         for (m, a), c in cs.items() if c["older"]],
    )
    bullet(
        "Cells not run",
        [f"{agent} at `{model}`" for model, agent in grid(set_name) if (model, agent) not in cs],
    )
    out += ceiling(records)
    out += held_out(records)
    out += per_set(records if all_records is None else all_records)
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
             "| Repository | Fixed | Median time to a fix | Tiers |", "|---|---|---|---|"]
    for repo in sorted({i.rsplit("-", 1)[0] for i in rows}):
        at = [r for i, r in rows.items() if i.rsplit("-", 1)[0] == repo]
        fx = [r for r in at if tiers.is_counted(r)]
        med = f"{statistics.median(r['seconds'] for r in fx):.1f} s" if fx else "—"
        lines.append(f"| {repo} | {len(fx)}/{len(at)} | {med} | {tiers.summary(at)} |")
    fx = [r for r in rows.values() if tiers.is_counted(r)]
    lines.append(f"| **all** | **{len(fx)}/{len(rows)}** | "
                 + (f"{statistics.median(r['seconds'] for r in fx):.1f} s" if fx else "—")
                 + f" | {tiers.summary(list(rows.values()))} |")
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
             "| Model | Fixed | Tokens per fix | Median time to a fix | Mean time per item | Tiers |",
             "|---|---|---|---|---|---|"]
    for model in sorted({r["model"] for r in rows}):
        at = [r for r in rows if r["model"] == model]
        fixed = [r for r in at if tiers.is_counted(r)]
        tok = sum((r.get("tokens") or {}).get("prompt", 0) + (r.get("tokens") or {}).get("completion", 0)
                  for r in at)
        med = f"{statistics.median(r['seconds'] for r in fixed):.1f} s" if fixed else "—"
        mean = sum(r.get("seconds", 0) for r in at) / len(at)
        lines.append(f"| `{model}` | {len(fixed)}/{len(at)} | {kfmt(round(tok / len(fixed)) if fixed else None)}"
                     f" | {med} | {mean:.1f} s | {tiers.summary(at)} |")
    return lines


DEFAULT_PROCEDURE = "loop+plan-3"  # the board's procedure for an eval run (results/17)


def set_rows(records: list[dict]) -> list[dict]:
    """The board's rows per labelled set (D6): one per (set, source, model), where the source is
    `eval run` for kind model and `board: AGENT` for kind rival, with ", held-out" added for a record of
    the held-out half, which is never counted with the dev half. An eval run counts only at the default
    procedure with no opt-in features, as the headline and the held-out section count it: ladders,
    other procedures and feature runs are experiments of their own (P37). Each item's newest record
    counts (file order is time order), and a fix counts only as tiers.is_counted says. v1 first, then by
    name."""
    groups: dict[tuple[str, str, str], dict[str, dict]] = {}
    for r in records:
        if r.get("kind") == "model":
            if r.get("procedure") != DEFAULT_PROCEDURE or r.get("features"):
                continue
            source = "eval run"
        elif r.get("kind") == "rival":
            source = f"board: {r.get('agent', '?')}"
        else:
            continue
        if r.get("held_out_run") or r.get("split") == "held-out":
            source += ", held-out"
        groups.setdefault((store.set_of(r), source, str(r.get("model", ""))), {})[str(r.get("item", ""))] = r
    keys = sorted(groups, key=lambda k: (k[0] != store.DATASET, k[0], _order(k[2], MODELS), k[1]))
    return [{"set": k[0], "source": k[1], "model": k[2], "items": len(groups[k]),
             "fixed": sum(1 for r in groups[k].values() if tiers.is_counted(r)),
             "tiers": tiers.summary(groups[k].values())} for k in keys]


def per_set(records: list[dict]) -> list[str]:
    """The per-set section when the records span two sets or more; [] otherwise, so a board of one
    set reads exactly as it did before sets existed."""
    rows = set_rows(records)
    if len({r["set"] for r in rows}) < 2:
        return []
    lines = ["", "## Per labelled set (D6)", "",
             "Each labelled set is counted apart: no row mixes two sets.", "",
             "| Set | Source | Model | Fixed | Tiers |", "|---|---|---|---|---|"]
    lines += [f"| {r['set']} | {r['source']} | `{r['model']}` | {r['fixed']}/{r['items']} | {r['tiers']} |"
              for r in rows]
    return lines


def board_path(set_name: str) -> Path:
    """results/leaderboard.md for v1, as before; results/leaderboard-NAME.md for any other set."""
    name = "leaderboard.md" if set_name == store.DATASET else f"leaderboard-{set_name}.md"
    return store.ROOT / "results" / name


def cmd_leaderboard(a, log, *, out_path=None, store_path=None) -> tuple[dict, int]:
    """One set's board (D6): v1 when no --set is given, built from v1's records only, plus the
    per-set section when the store holds more than one set; `--set NAME` loads that set's records
    only. `a` may be None (the tests call it so): that is no --set."""
    name = getattr(a, "set", None)
    if name is not None:
        try:
            L.set_dir(name)
        except ValueError as e:
            return ({"error": str(e)}, 2)
    board_set = name or store.DATASET
    everything = store.load(store_path)
    records = [r for r in everything if store.set_of(r) == board_set]
    if not any(r.get("kind") == "rival" for r in records):
        where = "" if name is None else f" for set {name}"
        return ({"error": f"no board runs in the store{where}: run `pca eval rivals` first"}, 2)
    # v1's dev half is 22 items (PLAN 5.5); another set's is what its folder holds.
    dev = [] if board_set == store.DATASET else L.load_all(split="dev", set=board_set)
    expected = 22 if board_set == store.DATASET else len(dev)
    item_keys = None if board_set == store.DATASET else {i.id: i.env_key for i in dev if i.env_key}
    text = render(records, generated=time.strftime("%Y-%m-%d %H:%M"), expected_items=expected,
                  all_records=everything if name is None else None, set_name=board_set, item_keys=item_keys)
    if board_set != store.DATASET:  # the page says which set it is, under its title
        text = text.replace("\n", f"\n\n*Labelled set `{board_set}` only (D6).*\n", 1)
    path = Path(out_path) if out_path else board_path(board_set)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    log(f"leaderboard: {path}")
    cs = cells(records, expected, item_keys)
    missing = missing_cells(cs, board_set)
    return ({"path": str(path), "set": board_set, "cells": len(cs), "missing": missing}, 1 if missing else 0)
