"""Candidate recall (PLAN 4.5): from the requirement's own words, does a search of the project index
rank the code the fix changed among the top k candidates?

    pca eval candidates [--split dev] [--ks 1,3,8]

Model-free: this is the `candidates` step of intent resolution (frame -> candidates -> pick), the
one that must find the right code before any model is asked to choose. A hit is a candidate whose
span is a real edit site of the fix (the same sites as site recall). The requirement text is the
item's commit title, and title plus body -- issue text is not recorded yet (PLAN 3.2).
"""

from __future__ import annotations

import argparse
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path

from pca.eval import labelled as L
from pca.eval.sites import real_sites
from pca.index.project import ProjectIndex


@dataclass
class ItemCandidates:
    item: str
    query: str  # "title" | "title+body"
    sites: int
    first_hit: int | None  # rank of the best-ranked real site, 1-based; None when no top-k candidate is one
    found_at: dict[str, int] = field(default_factory=dict)  # str(k) -> real sites among the top k
    ms: int = 0


def site_keys(item: L.Item, checkout: str | Path) -> set[tuple[str, int, int]]:
    keys: set[tuple[str, int, int]] = set()
    for s in real_sites(item, checkout):
        if s.start > 0:  # 0 = a new file, -1 = outside every span: nothing in the index can be them
            keys.add((s.path, s.start, s.end))
    return keys


def score(item: L.Item, checkout: str | Path, pi: ProjectIndex, ks: list[int]) -> list[ItemCandidates]:
    keys = site_keys(item, checkout)
    out = []
    for query, text in (("title", item.title), ("title+body", f"{item.title}\n{item.body or ''}")):
        t0 = time.monotonic()
        # Code only: since index v2, config keys are searchable too and would take candidate slots from the code a
        # fix changes (top 8 fell 18 -> 16 with them in, results/14).
        code = [c for c in pi.search(text, k=max(ks) * 3) if getattr(c.symbol, "kind", "") != "config"]
        ranked = [(c.symbol.path, c.symbol.start, c.symbol.end) for c in code[: max(ks)]]
        hits = [i for i, key in enumerate(ranked, 1) if key in keys]
        out.append(ItemCandidates(item.id, query, len(keys), hits[0] if hits else None,
                                  {str(k): len({ranked[i - 1] for i in hits if i <= k}) for k in ks},
                                  round((time.monotonic() - t0) * 1000)))
    return out


def cmd_candidates(a: argparse.Namespace, log) -> tuple[dict, int]:
    from pca.eval import store
    items = L.load_all(split=a.split)
    if not items:
        return {"error": f"no {a.split} items in {L.DATA_DIR}; run `pca eval harvest` first"}, 2
    ks = [int(k) for k in a.ks.split(",")]
    root = L.default_root()
    rows: list[ItemCandidates] = []
    missing = []
    with tempfile.TemporaryDirectory() as tmp:
        for item in items:
            checkout = L.checkout_path(item, root)
            if not checkout.exists():
                missing.append(item.id)
                continue
            pi = ProjectIndex.open(str(checkout), str(Path(tmp, f"{item.id}.sqlite")))
            try:
                pi.update()
                for r in score(item, checkout, pi, ks):
                    if r.sites == 0:  # a fix that only creates a file has no existing site to find
                        continue
                    rows.append(r)
                    store.record("candidates", item.id, {"query": r.query, "sites": r.sites,
                                                         "first_hit": r.first_hit, "found_at": r.found_at})
                    log(f"{item.id} {r.query}: first hit {r.first_hit}")
            finally:
                pi.close()
    summary = []
    for query in ("title", "title+body"):
        at = [r for r in rows if r.query == query]
        if at:
            summary.append({"query": query, "items": len(at),
                            **{f"recall@{k}": sum(1 for r in at if r.first_hit and r.first_hit <= k) for k in ks},
                            **{f"sites@{k}": f"{sum(r.found_at[str(k)] for r in at)}/{sum(r.sites for r in at)}"
                               for k in ks}})
    return {"split": a.split, "summary": summary, "rows": [vars(r) for r in rows],
            "missing_checkouts": missing}, (0 if rows else 2)
