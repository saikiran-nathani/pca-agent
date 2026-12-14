"""Phase 9 model-free measurement: fix-site span sizes and ranks, DEV halves only.

    env -u PCA_FEATURES PYTHONPATH=src .venv/bin/python results/21-phase9/fixsites.py OUT_DIR

For every dev item of v1, v2-ts and v2-rust it rebuilds, with today's context code, the contexts the
oracle's two attempts see (2,048 then 4,096 tokens), from the baseline of the item's latest oracle run, and
records for each fix-site span (the innermost indexed span holding a line the human fix must change, by the
oracle's own required-lines rule): its size shown whole, its rank among all context candidates, the tokens
chosen ahead of it, and what the packer did with it. It also sizes the two cut-based directions: one window
over the needed lines, and one window per cluster of needed lines.

Reads only: the dev items (load_all(split="dev")), their checkouts, and baseline.json + state.json of the
latest oracle run. Writes only OUT_DIR. No container, no model, no held-out item.
"""

from __future__ import annotations

import json
import os
import re
import sys
import time
from dataclasses import dataclass
from pathlib import Path

from pca.agent.loop import _read_report, nodeid_from_junit
from pca.context import spans as S
from pca.eval import labelled as L
from pca.eval.oracle import Oracle
from pca.lang import for_name

RUNS = Path(os.environ.get("PCA_RUNS", Path.home() / ".local" / "state" / "pca" / "runs"))
HDR = re.compile(r"^\[(\d\d)\] (\S+):(\d+)-(\d+) (\S+)  \((.*)\)$")
SETS = [("v1", None), ("v2-ts", "v2-ts"), ("v2-rust", "v2-rust")]
BUDGETS = (2048, 4096)
CLUSTER_GAP = 20  # needed lines further apart than this are separate windows ("member-level" proxy)
MARGIN = 3  # lines of context kept on each side of a needed-lines window


EVENTS: list[tuple] = []


@dataclass
class LogChosen(S.Chosen):
    """S.Chosen that logs its acceptance, so tokens used at each candidate's turn can be replayed."""

    def __post_init__(self) -> None:
        EVENTS.append(("chosen", self.span.key, self.tokens, self.truncated, self.span.path, self.span.start,
                       self.span.end))


S.Chosen = LogChosen  # build_context looks the name up at call time


def used_at(lang: str) -> dict[tuple[str, int], int]:
    """Tokens already packed when each candidate was costed, replaying the packer's own replacements
    (TS/JS: a span that contains chosen whole spans replaces them)."""
    live: dict[tuple[str, int], tuple[int, bool, str, int, int]] = {}
    out: dict[tuple[str, int], int] = {}
    for ev in EVENTS:
        if ev[0] == "cost":
            out.setdefault(ev[1], sum(v[0] for v in live.values()))
        else:
            _, key, tok, trunc, path, a, b = ev
            if lang != "python":
                for k in [k for k, v in live.items() if v[2] == path and not v[1] and a <= v[3] and v[4] <= b]:
                    del live[k]
            live[key] = (tok, trunc, path, a, b)
    return out


class Recorder:
    """A token counter that records each candidate's full-cost call, which the packer makes exactly once
    per candidate, in rank order (header id [00], a reason not ending in ', windowed')."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, int, int, str, str, int]] = []

    def __call__(self, text: str) -> int:
        n = S.estimate_tokens(text)
        m = HDR.match(text.split("\n", 1)[0])
        if m and m.group(1) == "00" and not m.group(6).endswith(", windowed"):
            self.calls.append((m.group(2), int(m.group(3)), int(m.group(4)), m.group(5), m.group(6), n))
            EVENTS.append(("cost", (m.group(2), int(m.group(3)))))
        return n


def window_cost(span: S.Span, lo: int, hi: int, lang: str) -> int:
    """Tokens of the span's def line + gap + original lines lo..hi (1-based file lines), as a chunk."""
    lines = span.text.splitlines(keepends=True)
    a, b = max(0, lo - span.start), min(len(lines) - 1, hi - span.start)
    sig = lines[0] if a > 0 else ""
    gap = "    ...\n" if a > 1 else ""
    body = sig + gap + "".join(lines[a:b + 1])
    return S.estimate_tokens(S._chunk(span.path, span.start + a, span.start + b, span.name, "raised here, windowed",
                                      body, lang=lang))


def clusters(lines: list[int]) -> list[tuple[int, int]]:
    out: list[list[int]] = []
    for ln in sorted(set(lines)):
        if out and ln - out[-1][1] <= CLUSTER_GAP:
            out[-1][1] = ln
        else:
            out.append([ln, ln])
    return [(a, b) for a, b in out]


def latest_run(item_id: str) -> Path | None:
    runs = sorted(p for p in RUNS.glob(f"oracle-{item_id}-*") if (p / "baseline.json").exists())
    return runs[-1] if runs else None


def measure(item: L.Item, set_label: str) -> dict:
    row: dict = {"set": set_label, "id": item.id, "lang": item.lang}
    checkout = L.checkout_path(item, L.default_root())
    run = latest_run(item.id)
    if not checkout.exists() or run is None:
        row["error"] = "no checkout" if not checkout.exists() else "no oracle run with a baseline"
        return row
    state = json.loads((run / "state.json").read_text())
    row.update(run=run.name, status=state.get("status"), run_budget=state.get("budget"),
               delivered_at=next((a["n"] for a in state.get("attempts", []) if a.get("status") == "pass"), None))
    repo = str(checkout.resolve())
    base = _read_report(str(run / "baseline.json"))
    nodeid = nodeid_from_junit(base.failures[0].test, repo) if base.failures else ""
    trace = "\n".join(f.text for f in base.failures)
    t0 = time.monotonic()
    idx = S.index(repo)
    row["index_ms"] = round((time.monotonic() - t0) * 1000)
    row["index_spans"] = len(idx.spans)
    oracle = Oracle(item, checkout)
    syntax = for_name(idx.lang).syntax()

    # The lines the fix must touch, as the oracle decides: each deletion, and each insertion by either anchor.
    needs: list[tuple[str, str, int, tuple[int, ...]]] = []
    for path, dels, ins in oracle.required:
        needs += [(path, "del", d, (d,)) for d in dels]
        for k in ins:
            j, m = L.anchors(k, oracle.blank[path])
            needs.append((path, "ins", k, (j, m)))
    row["needs"] = len(needs)
    row["new_files"] = sorted(oracle.new_files)

    # Fix-site spans: the innermost span of each acceptable line.
    site_keys: dict[tuple[str, int], S.Span] = {}
    need_sites: list[list[tuple[str, int] | None]] = []
    for path, _kind, _k, alts in needs:
        opts: list[tuple[str, int] | None] = []
        for ln in alts:
            sp = idx.enclosing(path, ln) or next(
                (x for x in idx.by_path.get(path, []) if x.kind == "imports" and x.start <= ln <= x.end), None)
            if sp is None:
                opts.append(None)
            else:
                site_keys[sp.key] = sp
                opts.append(sp.key)
        need_sites.append(opts)
    row["uncovered_needs"] = sum(1 for o in need_sites if all(x is None for x in o))

    frames = S.frames(trace, repo)
    t = S.span_for_nodeid(idx, nodeid) if nodeid else None
    has_strings = hasattr(syntax, "test_strings")
    strings = syntax.test_strings(t.text) if t is not None and has_strings else []
    row["nodeid_resolves"] = t is not None
    tf = None
    if t is None and frames:
        tf = idx.enclosing(*frames[-1])
    strings_if = syntax.test_strings(tf.text) if tf is not None and has_strings else strings
    row["strings_if_resolved"] = strings_if[:12]

    per_budget = {}
    for b in BUDGETS:
        rec = Recorder()
        EVENTS.clear()
        decisions: list[tuple[int, tuple[str, int], str, int, int | None]] = []
        ctx = S.build_context(idx, nodeid=nodeid, traceback=trace, budget=b, count=rec,
                              on_decision=lambda *e, out=decisions: out.append(e))
        at = used_at(idx.lang)
        # A part is shown for its owner (P12): it is not a candidate, and its key is not its owner's key.
        chosen = {c.span.key: c for c in ctx.chosen if not c.part}
        parts: dict[tuple[str, int], int] = {}
        for c in ctx.chosen:
            if c.part and c.owner is not None:
                parts[c.owner.key] = parts.get(c.owner.key, 0) + 1
        dropped = {}
        for label, why in ctx.dropped:
            path, rest = label.split(":", 1)
            dropped[(path, int(rest.split("-", 1)[0]))] = why
        # The ranked candidates are the packer's decisions, one each, in rank order (P12). The recorder also
        # prices part slices and the import blocks it follows; a candidate's cost is its first full-cost call.
        ranked = [key for _r, key, *_ in sorted(decisions, key=lambda e: e[0])]
        before = {key: bf for _r, key, _d, bf, _t in decisions}
        costs: dict[tuple[str, int], int] = {}
        whys: dict[tuple[str, int], str] = {}
        for p, s, _e, _nm, w, n in rec.calls:
            if (p, s) in before:
                costs.setdefault((p, s), n)
                whys.setdefault((p, s), w)
        per_budget[b] = dict(at=at, ctx=ctx, chosen=chosen, parts=parts, dropped=dropped, ranked=ranked,
                             before=before, costs=costs, whys=whys)
        row[f"ctx_{b}"] = {"tokens": ctx.tokens, "chosen": len(ctx.chosen), "candidates": len(ranked),
                           "candidate_tokens": sum(costs.values()), "seeded": ctx.seeded}

    sites = []
    for key, sp in sorted(site_keys.items()):
        needed = sorted({ln for (path, _kd, _k, alts), opts in zip(needs, need_sites)
                         for ln, o in zip(alts, opts) if o == key})
        shown = S.elide(sp) or sp.text
        pb0 = per_budget[BUDGETS[0]]
        whole = pb0["costs"].get(key) or S.estimate_tokens(
            S._chunk(sp.path, sp.start, sp.end, sp.name, "not offered", shown, lang=idx.lang))
        lo, hi = needed[0], needed[-1]
        one = window_cost(sp, max(sp.start, lo - MARGIN), min(sp.end, hi + MARGIN), idx.lang)
        cl = clusters(needed)
        multi = sum(window_cost(sp, max(sp.start, a - MARGIN), min(sp.end, z + MARGIN), idx.lang) for a, z in cl)
        ev = sorted({ln for p, ln in frames if p == sp.path and sp.start <= ln <= sp.end})
        sev, sev_if = [], []
        for i, text in enumerate(sp.text.splitlines(), sp.start):
            if strings and any(syntax.string_match(v, text) for v in strings):
                sev.append(i)
            if strings_if and any(syntax.string_match(v, text) for v in strings_if):
                sev_if.append(i)
        evidence = sorted(set(ev) | set(sev))
        dist = min((abs(e - n) for e in evidence for n in needed), default=None)
        mine = [i for i, opts in enumerate(need_sites) if key in opts]
        alt_only = bool(mine) and all(any(o is not None and o != key for o in need_sites[i]) for i in mine)
        site = {"path": sp.path, "name": sp.name, "kind": sp.kind, "lines": [sp.start, sp.end], "alt_only": alt_only,
                "span_lines": sp.end - sp.start + 1, "whole_tokens": whole, "needed_lines": needed,
                "needed_spread": hi - lo + 1, "window_tokens": one, "clusters": len(cl),
                "cluster_window_tokens": multi, "evidence_lines": evidence[:20], "evidence_count": len(evidence),
                "evidence_to_fix_lines": dist, "string_lines_if_resolved": sev_if[:20],
                "if_resolved_to_fix_lines": min((abs(e - n) for e in sev_if for n in needed), default=None)}
        for b in BUDGETS:
            pb = per_budget[b]
            ranked = pb["ranked"]
            rank = ranked.index(key) + 1 if key in ranked else None
            ahead = ranked[:rank - 1] if rank else ranked
            used_ahead = pb["before"][key] if key in pb["before"] else pb["at"].get(
                key, sum(pb["chosen"][k].tokens for k in ahead if k in pb["chosen"]))
            all_ahead = sum(pb["costs"].get(k, 0) for k in ahead)  # a candidate dropped unpriced costs 0
            c = pb["chosen"].get(key)
            if pb["parts"].get(key):
                out = "parts"
            elif c is not None:
                out = "window (read-only)" if c.truncated else "whole"
            elif key in pb["dropped"]:
                out = "dropped: " + pb["dropped"][key]
            else:
                out = "not offered"
            # The cut-based direction, simulated: a window around each evidence line, sized to what is left.
            reach = None
            if evidence:
                avail = b - used_ahead
                frame = S.estimate_tokens(S._chunk(sp.path, sp.start, sp.end, sp.name, "x, windowed", "",
                                                   lang=idx.lang)) + 1
                best = None
                for e in evidence:
                    w = S._window(sp, e, avail - frame, S.estimate_tokens)
                    if w is not None:
                        _text, a, z = w
                        best = max(best or 0, sum(1 for n in needed if a <= n <= z))
                reach = None if best is None else f"{best}/{len(needed)}"
            site[f"b{b}"] = {"rank": rank, "of": len(ranked), "why": pb["whys"].get(key), "outcome": out,
                             "used_ahead": used_ahead, "all_ahead": all_ahead,
                             "left_for_it": b - used_ahead, "evidence_window_covers": reach}
        sites.append(site)
    row["sites"] = sites
    for b in BUDGETS:  # my replica of recall: every need has an acceptable line in a span shown whole
        whole = {k for k, c in per_budget[b]["chosen"].items() if not c.truncated}
        row[f"all_needs_whole_{b}"] = all(any(o in whole for o in opts if o is not None) for opts in need_sites)
    sites = [x for x in sites]
    row["need_whole"] = sum(x["whole_tokens"] for x in sites)
    row["need_window"] = sum(min(x["whole_tokens"], x["window_tokens"]) for x in sites)
    row["need_clusters"] = sum(min(x["whole_tokens"], x["cluster_window_tokens"]) for x in sites)
    return row


def main(out_dir: str) -> int:
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    rows = []
    t0 = time.monotonic()
    for label, set_name in SETS:
        for item in L.load_all(split="dev", set=set_name):
            if item.split != "dev":  # belt and braces: never measure a held-out item
                continue
            try:
                rows.append(measure(item, label))
            except Exception as e:  # one item's crash is a row, never the end of the run
                rows.append({"set": label, "id": item.id, "error": f"{type(e).__name__}: {e}"[:300]})
    (out / "fixsites.json").write_text(json.dumps(rows, indent=1) + "\n")
    print(f"{len(rows)} dev items in {time.monotonic() - t0:.1f}s -> {out / 'fixsites.json'}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1] if len(sys.argv) > 1 else ".orchestrate/phase9/measure"))
