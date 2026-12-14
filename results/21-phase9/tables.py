"""The tables of results/21-phase9-context.md, printed from their sources, and a check that the doc holds them.

    python3 results/21-phase9/tables.py            # print every table
    python3 results/21-phase9/tables.py --check    # exit 1 unless the doc holds every table row

Run from the project root. Sources: results/store/records.jsonl (cited by line),
results/21-phase9/fixsites-2026-12-09.json and results/21-phase9/recall-combos-2026-12-10.jsonl. The check also
asserts that src/pca/agent/features.py's PROMOTED lines state the numbers these sources give, that the oracle runs
below cover every dev oracle record of the store from 2026-12-06 up to their last line (so no run is left out),
and that no record up to that line is on a held-out item. Records appended later are not read.
"""

from __future__ import annotations

import json
import statistics
import sys
from pathlib import Path

STORE = Path("results/store/records.jsonl")
FIX = Path("results/21-phase9/fixsites-2026-12-09.json")
COMBOS = Path("results/21-phase9/recall-combos-2026-12-10.jsonl")
DOC = Path("results/21-phase9-context.md")
GAIN = ("fd-8e7a1ab", "fd-cffdbfe")
SETS = ("v1", "v2-ts", "v2-rust")
SINCE = "2026-12-06"

# The oracle runs the doc reports, by store line (first, last), inclusive.
RUNS = [
    ("before phase 9", 4362, 4399),
    ("before phase 9, v2-rust again", 4425, 4430),
    ("T8, run 1", 4431, 4468),
    ("T8, run 2", 4469, 4506),
    ("T12, run 1", 4507, 4544),
    ("T12, run 2", 4545, 4582),
]
LAST = max(b for _, _, b in RUNS)


def fail(msg: str) -> None:
    raise SystemExit(f"tables.py: {msg}")


def store() -> list[dict]:
    recs = [json.loads(x) for x in STORE.read_text().splitlines()[:LAST]]
    if len(recs) < LAST:
        fail(f"{STORE} has {len(recs)} lines, fewer than {LAST}")
    held = [i for i, r in enumerate(recs, start=1) if r.get("ts", "") >= SINCE and r.get("split") != "dev"]
    if held:
        fail(f"records not on a dev item since {SINCE}: lines {held[:10]}")
    return recs


def oracle_runs(recs: list[dict]) -> tuple[list[str], dict]:
    out = ["| Run | Date | Store lines | Code | Features recorded | v1 | v2-ts | v2-rust | fd-8e7a1ab | fd-cffdbfe |",
           "|---|---|---|---|---|---|---|---|---|---|"]
    covered, score = set(), {}
    for label, a, b in RUNS:
        rs = recs[a - 1:b]
        covered |= set(range(a, b + 1))
        for key in ("kind", "split", "budget", "code", "commit", "features"):
            vals = {json.dumps(r.get(key)) for r in rs}
            if len(vals) != 1:
                fail(f"{label}: lines {a}-{b} mix {key} values {sorted(vals)}")
        if rs[0]["kind"] != "oracle" or rs[0]["split"] != "dev":
            fail(f"{label}: lines {a}-{b} are not dev oracle records")
        days = {r["ts"][:10] for r in rs}
        if len(days) != 1:
            fail(f"{label}: lines {a}-{b} span days {sorted(days)}")
        by_set: dict[str, tuple[int, int]] = {}
        for r in rs:
            n, f = by_set.get(r["set"], (0, 0))
            by_set[r["set"]] = (n + 1, f + (r["status"] == "fixed"))
        st = {r["item"]: r["status"] for r in rs}
        cell = {s: (f"{by_set[s][1]}/{by_set[s][0]}" if s in by_set else "not run") for s in SETS}
        score[label] = {s: by_set.get(s) for s in SETS}
        f = rs[0].get("features") or []
        out.append(f"| {label} | {days.pop()} | {a}-{b} | {rs[0]['code']} ({rs[0]['commit']}) | "
                   f"{' + '.join(f) if f else 'none'} | {cell['v1']} | {cell['v2-ts']} | {cell['v2-rust']} | "
                   f"{st.get(GAIN[0], '-')} | {st.get(GAIN[1], '-')} |")
    missing = [i for i, r in enumerate(recs, start=1) if r.get("kind") == "oracle" and r.get("ts", "") >= SINCE
               and i not in covered]
    if missing:
        fail(f"dev oracle records since {SINCE} that no run covers: lines {missing[:10]}")
    return out, score


def loss_kind(r: dict) -> str:
    """What the measurement shows for a lost item: a required site dropped for budget at 4,096, and/or a
    required site never offered as a candidate (the call graph does not reach it)."""
    outs = [s["b4096"]["outcome"] for s in r["sites"] if not s["alt_only"]]
    kinds = [k for k, hit in (("budget", any(o.startswith("dropped: budget") for o in outs)),
                              ("call graph", any(o == "not offered" for o in outs))) if hit]
    return " and ".join(kinds) or "neither"


def fmt(x: float) -> str:
    return f"{x:,.0f}" if float(x).is_integer() else f"{x:,.1f}"


def losses(rows: list[dict]) -> list[str]:
    out = ["| Item | Required fix site | Whole, tokens | Rank at 4,096 | Packed ahead of it at 4,096 | What the packer did |",
           "|---|---|---|---|---|---|"]
    for r in rows:
        if r["status"] == "fixed":
            continue
        for s in r["sites"]:
            if s["alt_only"]:
                continue
            b = s["b4096"]
            rank = f"{b['rank']} of {b['of']}" if b["rank"] is not None else f"never offered ({b['of']} candidates)"
            ahead = f"{b['used_ahead']:,}" if b["rank"] is not None else "-"
            out.append(f"| {r['id']} | `{s['name']}` | {s['whole_tokens']:,} | {rank} | {ahead} | {b['outcome']} |")
    return out


def sizes(rows: list[dict]) -> list[str]:
    out = ["| Set | Oracle delivered | Model-free rule agrees, items | Required fix-site spans | Median, tokens | "
           "Largest | Over 1,024 | Over 4,096 |", "|---|---|---|---|---|---|---|---|"]
    for name in SETS:
        rs = [r for r in rows if r["set"] == name]
        toks = [s["whole_tokens"] for r in rs for s in r["sites"] if not s["alt_only"]]
        fixed = sum(r["status"] == "fixed" for r in rs)
        agree = sum((r["all_needs_whole_2048"] or r["all_needs_whole_4096"]) == (r["status"] == "fixed") for r in rs)
        out.append(f"| {name} | {fixed}/{len(rs)} | {agree} of {len(rs)} | {len(toks)} | "
                   f"{fmt(statistics.median(toks))} | {max(toks):,} | {sum(t > 1024 for t in toks)} | "
                   f"{sum(t > 4096 for t in toks)} |")
    return out


def still_lost(recs: list[dict], rows: list[dict]) -> list[str]:
    label, a, b = RUNS[-1]
    kinds = {r["id"]: loss_kind(r) for r in rows}
    out = [f"| Item | Set | Store line ({label}) | What the 2026-12-09 measurement shows |", "|---|---|---|---|"]
    for i in range(a, b + 1):
        r = recs[i - 1]
        if r["status"] != "fixed":
            out.append(f"| {r['item']} | {r['set']} | {i} | {kinds.get(r['item'], 'not measured')} |")
    return out


def combos() -> tuple[list[str], dict, dict]:
    lines = [json.loads(x) for x in COMBOS.read_text().splitlines()]
    if len(lines) != 24 or any(x["rc"] != 0 or x["eval_command"] != "recall" for x in lines):
        fail(f"{COMBOS}: expected 24 recall runs with rc 0, got {len(lines)}")
    order, table = [], {}
    for x in lines:
        key = tuple(x["combo"])
        if key not in table:
            order.append(key)
            table[key] = {}
        table[key][x["set"]] = x
    out = ["| Features on | v1 | v2-ts | v2-rust | Gain ids shown | Keep ids lost |", "|---|---|---|---|---|---|"]
    shown, gains = {}, {}
    for key in order:
        row = table[key]
        if set(row) != set(SETS):
            fail(f"{COMBOS}: {key} lacks a set")
        lost = sorted(i for s in SETS for i in row[s]["lost"])
        gained = sorted(i for s in SETS for i in row[s]["gained"])
        shown[key], gains[key] = row["v2-rust"]["shown"], gained
        cells = " | ".join(f"{row[s]['shown']}/{row[s]['items']}" for s in SETS)
        out.append(f"| {' + '.join(key) if key else 'none'} | {cells} | {', '.join(gained) or 'none'} | "
                   f"{', '.join(lost) or 'none'} |")
    return out, shown, gains


def promoted_claims(score: dict, shown: dict, gained: dict) -> dict[str, list[str]]:
    """The numbers features.py's PROMOTED lines must state, computed from the sources. The lines are dated
    2026-12-10, so their oracle numbers are T8's two runs of that day (both must agree). A claim that cannot
    hold is added as a string no PROMOTED line contains, so the check fails and names it."""
    cp_if, all3 = ("context-parts", "imports-follow"), ("context-parts", "imports-follow", "member-uses")
    none, two, three = shown[()], shown[cp_if], shown[all3]
    before = score["before phase 9"]["v2-rust"][1]
    t8 = [score[k] for k in ("T8, run 1", "T8, run 2")]
    if t8[0] != t8[1]:
        return {"context-parts": [f"(T8's two runs differ: {t8})"]}
    after, v1, ts = t8[0]["v2-rust"][1], t8[0]["v1"], t8[0]["v2-ts"]
    new = sorted(set(gained[all3]) - set(gained[cp_if]))
    cp = [f"v2-rust {none} -> {three} of 6", f"v1 {v1[1]}/{v1[0]} and v2-ts {ts[1]}/{ts[0]} kept"]
    if (none, three) != (before, after):
        cp.append(f"(recall {none} -> {three} differs from the oracle's {before} -> {after})")
    singles = [k for k in shown if len(k) == 1 and (shown[k] != none or gained[k])]
    if singles:
        cp.append(f"(a single feature gains: {singles})")
    return {
        "context-parts": cp,
        "imports-follow": [f"context recall {none} -> {two} of 6 at 2,048 tokens ({', '.join(gained[cp_if])})",
                           f"with member-uses too, {three} of 6", f"container oracle {before} -> {after}"],
        "member-uses": [f"context recall {two} -> {three} of 6 at 2,048 tokens ({', '.join(new)})",
                        f"container oracle {before} -> {after} of 6"],
    }


def main() -> int:
    recs = store()
    fix = json.loads(FIX.read_text())
    runs, score = oracle_runs(recs)
    combo, shown, gains = combos()
    tables = {"oracle runs": runs, "losses": losses(fix), "span sizes": sizes(fix), "24 runs": combo,
              "still lost": still_lost(recs, fix)}
    claims = promoted_claims(score, shown, gains)
    if "--check" not in sys.argv:
        for name, rows in tables.items():
            print(f"## {name}\n")
            print("\n".join(rows) + "\n")
        print("## PROMOTED claims\n")
        for k, v in claims.items():
            print(f"- {k}: {v}")
        return 0
    doc = DOC.read_text()
    bad = [f"{name}: {line}" for name, rows in tables.items() for line in rows if line not in doc]
    sys.path.insert(0, "src")
    from pca.agent.features import PROMOTED

    for name, needs in claims.items():
        text = " ".join(PROMOTED[name].split())
        bad += [f"features.py PROMOTED[{name!r}] lacks {n!r}" for n in needs if n not in text]
    for line in bad:
        print("MISSING", line)
    n = sum(len(r) - 2 for r in tables.values())
    print(f"tables.py: {n} table rows and {sum(map(len, claims.values()))} PROMOTED claims checked; "
          f"{len(bad)} missing")
    return 1 if bad or n == 0 else 0


if __name__ == "__main__":
    sys.exit(main())
