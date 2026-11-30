"""Site recall (PLAN 3.4 / 4.6): does the plan make a node of every place the real fix changed?

    pca eval sites [--split dev] [--caps 3,6,10]

A real fix's **edit sites** are the spans that hold the lines it NEEDS to change (the same rule as
context recall: blank lines, comments and docstring text a fix updates in passing are optional).
An insertion between two spans can be made from either neighbour, so a node on either one covers
it. A new file is a site no plan can name yet -- it is counted, and reported as such.

**Site recall** = sites that became nodes / sites, at a node cap. Model-free and Docker-free: the
plan is built from the failure each item recorded when it was harvested.
"""

from __future__ import annotations

import argparse
import time
from dataclasses import dataclass, field
from pathlib import Path

from pca.context.spans import index
from pca.eval import labelled as L
from pca.eval.recall import blank_lines_of, doc_lines_of
from pca.plan.fixplan import plan_fix, sites, smallest_span


@dataclass(frozen=True)
class Site:
    path: str
    line: int  # a line the fix needs to change (or the insertion's anchor above)
    start: int  # the span holding it; 0 for a new file, -1 for a line no span covers
    end: int
    name: str
    gap: tuple[int, int] | None = None  # an insertion between spans: the anchors (above, below)


@dataclass
class ItemSites:
    item: str
    cap: int
    sites: int
    matched: int
    nodes: int
    missed: list[str] = field(default_factory=list)
    ms: int = 0

    @property
    def full(self) -> bool:
        return self.matched == self.sites


def real_sites(item: L.Item, checkout: str | Path) -> list[Site]:
    idx = index(str(checkout))
    by_path: dict[str, list[L.Hunk]] = {}
    for h in L.parse_patch(item.src_patch):
        by_path.setdefault(h.path, []).append(h)
    out: list[Site] = []
    seen: set[tuple] = set()

    def add(site: Site) -> None:
        key = (site.path, site.start, site.end, site.gap)
        if key not in seen:
            seen.add(key)
            out.append(site)

    for path, hunks in by_path.items():
        if not (Path(checkout) / path).exists():
            add(Site(path, 0, 0, 0, "<new file>"))
            continue
        doc = doc_lines_of(checkout, path, hunks)
        blank = blank_lines_of(checkout, path)
        for h in hunks:
            deleted, inserted = h.required(doc)
            for k in deleted:
                s = smallest_span(idx, path, k)
                # A line no span covers (a class attribute after the first method) is a site no node
                # can hold: counted and missed, never dropped -- dropping it would raise recall.
                add(Site(path, k, s.start, s.end, s.name) if s is not None else Site(path, k, -1, -1, OUTSIDE))
            for k in inserted:
                above, below = L.anchors(k, blank)
                s = smallest_span(idx, path, above) if above >= 1 else None
                t = smallest_span(idx, path, below)
                if s is not None and t is not None and (s.start, s.end) != (t.start, t.end):
                    # Between two spans: either neighbour can take it (the recall and oracle rule).
                    add(Site(path, above, s.start, s.end, s.name, (above, below)))
                elif s is not None or t is not None:
                    # Inside one span, or at a file's edge where only one neighbour exists -- e.g.
                    # replacing a function's last line: "delete 18, insert after 18" is one site.
                    one = s or t
                    add(Site(path, above if s else below, one.start, one.end, one.name))
                else:
                    add(Site(path, above, -1, -1, OUTSIDE))
    return out


OUTSIDE = "<outside any span>"


def _covers(node, path: str, line: int) -> bool:
    return node.path == path and node.start <= line <= node.end


def matched(site: Site, nodes) -> bool:
    edits = [n for n in nodes if n.kind == "edit"]
    if site.start <= 0:  # a new file, or a line outside every span
        return False
    if site.gap is not None:
        return any(_covers(n, site.path, site.gap[0]) or _covers(n, site.path, site.gap[1]) for n in edits)
    return any(n.path == site.path and (n.start, n.end) == (site.start, site.end) for n in edits)


def score(item: L.Item, checkout: str | Path, cap: int) -> ItemSites:
    t0 = time.monotonic()
    from pca.agent.loop import nodeid_from_junit
    checkout = str(checkout)
    fails = item.baseline_failures
    nodeid = nodeid_from_junit(fails[0]["test"], checkout) if fails else ""
    trace = "\n".join(f["text"] for f in fails)
    idx = index(checkout)
    plan = plan_fix(idx, selector=item.selector, nodeid=nodeid, traceback=trace, max_nodes=cap)
    ranked = [(s.path, s.start, s.end) for s, _ in sites(idx, nodeid=nodeid, traceback=trace)]
    real = real_sites(item, checkout)
    missed = []
    for s in real:
        if matched(s, plan.nodes):
            continue
        if s.start == 0:
            why = "a new file: no plan names one yet"
        elif s.start == -1:
            why = "outside any span: no node can hold it"
        elif (s.path, s.start, s.end) in ranked:
            why = f"beyond the node cap (candidate {ranked.index((s.path, s.start, s.end)) + 1})"
        else:
            why = "not found by the planner"
        missed.append(f"{s.path}:{s.line} {s.name} — {why}")
    edits = sum(1 for n in plan.nodes if n.kind == "edit")
    return ItemSites(item.id, cap, len(real), len(real) - len(missed), edits, missed,
                     round((time.monotonic() - t0) * 1000))


def cmd_sites(a: argparse.Namespace, log) -> tuple[dict, int]:
    from pca.eval import store
    items = L.load_all(split=a.split)
    if not items:
        return {"error": f"no {a.split} items in {L.DATA_DIR}; run `pca eval harvest` first"}, 2
    caps = [int(c) for c in a.caps.split(",")]
    root = L.default_root()
    rows, missing = [], []
    for item in items:
        checkout = L.checkout_path(item, root)
        if not checkout.exists():
            missing.append(item.id)
            continue
        for cap in caps:
            r = score(item, checkout, cap)
            rows.append(r)
            store.record("sites", item.id, {"cap": cap, "sites": r.sites, "matched": r.matched,
                                            "nodes": r.nodes, "missed": r.missed})
            log(f"{item.id} cap {cap}: {r.matched}/{r.sites} sites, {r.nodes} nodes")
    summary = []
    for cap in caps:
        at = [r for r in rows if r.cap == cap]
        if at:
            summary.append({"cap": cap, "items": len(at), "full": sum(r.full for r in at),
                            "site_recall": f"{sum(r.matched for r in at)}/{sum(r.sites for r in at)}",
                            "mean_nodes": round(sum(r.nodes for r in at) / len(at), 1)})
    reasons: dict[str, int] = {}
    for r in rows:
        if r.cap == max(caps):
            for m in r.missed:
                why = m.split(" — ", 1)[-1].split(" (")[0]
                reasons[why] = reasons.get(why, 0) + 1
    out = {"split": a.split, "summary": summary, "missed_at_largest_cap": reasons,
           "rows": [vars(r) for r in rows], "missing_checkouts": missing}
    return out, (0 if rows else 2)
