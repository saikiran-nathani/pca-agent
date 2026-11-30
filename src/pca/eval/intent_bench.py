"""Intent benchmark: resolve each labelled item's requirement text; score type, pick and ask rate."""

from __future__ import annotations

import tempfile
from collections import Counter
from pathlib import Path

from pca.eval import labelled as L
from pca.eval import store
from pca.eval.candidates import site_keys
from pca.gateway import Gateway
from pca.index.project import ProjectIndex
from pca.intent.resolve import resolve
from pca.model.client import OLLAMA_URL, ModelError, OllamaClient


def score_item(client, item, checkout, pi) -> dict:
    res = resolve(client, pi, item.title)
    keys = site_keys(item, checkout)
    picks = []
    hit = False
    for p in res.picks:
        s = p.choice
        if s is not None and (s.path, s.start, s.end) in keys:
            hit = True
        picks.append({"slot": p.slot, "phrase": p.phrase, "symbol": s.name if s else None,
                      "path": s.path if s else None, "start": s.start if s else None,
                      "new": p.is_new, "ask": p.ask})
    return {"type": res.frame.type, "core": res.frame.type != "general",
            "slots": res.frame.slots, "picks": picks, "hit": hit,
            "asked": bool(res.questions), "calls": res.calls}


def cmd_intent(a, log, make_client=None) -> tuple[dict, int]:
    split = getattr(a, "split", None) or "dev"
    model = a.model
    items = L.load_all(split=split)
    root = L.default_root()
    todo, missing = [], []
    for it in items:
        co = L.checkout_path(it, root)
        (todo if Path(co).exists() else missing).append((it, co))
    if not todo:
        return {"error": f"no items with a checkout in split {split!r}",
                "missing_checkouts": [i.id for i, _ in missing]}, 2
    client = make_client(model) if make_client else Gateway(OllamaClient(model, OLLAMA_URL), cache=False)
    rows, types = [], Counter()
    core = hits = asked = calls = 0
    for it, co in todo:
        try:
            with tempfile.TemporaryDirectory() as td:
                pi = ProjectIndex.open(str(co), str(Path(td) / "index.db"))
                try:
                    pi.update()
                    r = score_item(client, it, co, pi)
                finally:
                    pi.close()
        except ModelError as e:
            return {"error": f"model unavailable: {e}"}, 2
        store.record("intent", it.id, {"model": model, "type": r["type"], "core": r["core"],
                                       "hit": r["hit"], "asked": r["asked"], "calls": r["calls"]})
        log(f"{it.id}: {r['type']} hit={r['hit']} asked={r['asked']} calls={r['calls']}")
        types[r["type"]] += 1
        core += r["core"]
        hits += r["hit"]
        asked += r["asked"]
        calls += r["calls"]
        rows.append({"item": it.id, "type": r["type"], "hit": r["hit"], "asked": r["asked"],
                     "calls": r["calls"]})
    n = len(rows)
    return {"split": split, "model": model, "items": n, "types": dict(types),
            "core_share": round(core / n, 3), "hit": hits, "asked": asked,
            "mean_calls": round(calls / n, 2), "rows": rows,
            # PLAN 4.4's "format failures": frames answered through the gateway's forced-JSON path.
            "format_calls": getattr(getattr(client, "usage", None), "format_calls", None),
            "format_failures": getattr(getattr(client, "usage", None), "format_failures", None),
            "missing_checkouts": [i.id for i, _ in missing]}, 0
