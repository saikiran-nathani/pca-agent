"""Context recall at budget — phase 3.4. Does the model even get to see the lines the fix changes?

For each labelled item, build exactly the context the loop's first attempt builds (the item's
baseline failures, the unpatched checkout) and ask, for every hunk of the human fix:

    is every deleted line, and every insertion point, VISIBLE AND EDITABLE in the context?

Visible and editable excludes: spans not chosen, windowed spans (partial, read-only), lines inside
a folded docstring, and test files. A model cannot fix what it cannot see, so a missed hunk caps
every model's score -- this number belongs to the infrastructure, not to any model.

Every miss carries its reason, which is the layer attribution phase 3 exists to produce:

    never selected      the seeding and expansion did not reach the function       (layer 2: selection)
    dropped for budget  ranked, but the budget ran out first                       (layer 2: budget)
    windowed            only part of the function was shown                        (layer 2: budget)
    docstring folded    the fix edits a docstring the model was shown folded       (layer 2: folding)
    outside any span    code no function, class, import or module span covers     (layer 1: index)
    (a new file needs nothing visible: the edit format's CREATE block makes it, results/12)

**Required lines only.** Blank lines, comments and docstring text a fix updates in passing are not
needed to make its tests pass, so they do not count against the context; documentation-only hunks
are counted separately (`doc_hunks`) rather than dropped from view (results/12).
"""

from __future__ import annotations

import argparse
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path

from pca.context.spans import Chosen, Context, build_context, index
from pca.eval import labelled as L
from pca.sandbox.verify import TEST_PATH


def _doc_lines(c: Chosen) -> set[int]:
    if not c.elided or c.span.doc is None:
        return set()
    a, b = c.span.doc
    first = c.span.start + c.span.text.count("\n", 0, a)
    last = c.span.start + c.span.text.count("\n", 0, b)
    return set(range(first, last + 1))


def visible(chosen: list[Chosen]) -> dict[str, set[int]]:
    """Original line numbers the model can see AND rewrite, per file."""
    out: dict[str, set[int]] = {}
    for c in chosen:
        if c.truncated or TEST_PATH.search(c.span.path):
            continue
        out.setdefault(c.span.path, set()).update(set(range(c.start, c.end + 1)) - _doc_lines(c))
    return out


def covered(h: L.Hunk, vis: dict[str, set[int]], doc: set[int], blank: set[int] = frozenset()) -> bool:
    if h.old_start == 0 and h.old_count == 0:
        return True  # a new file: nothing to show; the model has to decide to CREATE it
    lines = vis.get(h.path, set())
    deleted, inserts = h.required(doc)
    return all(d in lines for d in deleted) and all(any(a in lines for a in L.anchors(k, blank)) for k in inserts)


def doc_only(h: L.Hunk, doc: set[int]) -> bool:
    deleted, inserts = h.required(doc)
    return not deleted and not inserts


def why_missed(h: L.Hunk, ctx: Context, idx, doc: set[int]) -> str:
    if h.old_start == 0 and h.old_count == 0:
        return "new file"
    deleted, inserts = h.required(doc)
    probe = (deleted or [k + 1 for k in inserts] or [h.old_start])[0]
    # Any span, import and module blocks included. `Index.enclosing` skips import blocks on purpose
    # (it finds the function a traceback frame is in), and using it here labelled a line inside
    # __init__.py's imports "outside any span" when the truth was "never selected" (results/12).
    around = [s for s in idx.by_path.get(h.path, []) if s.start <= probe <= s.end]
    span = min(around, key=lambda s: s.end - s.start) if around else None
    if span is None:
        return "outside any span"
    for c in ctx.chosen:
        if c.span.key == span.key:
            if c.truncated:
                return "windowed"
            if probe in _doc_lines(c):
                return "docstring folded"
            return "partly outside the shown span"
    label = f"{span.path}:{span.start}-{span.end} {span.name}"
    if any(d == label for d, _ in ctx.dropped):
        return "dropped for budget"
    return "never selected"


@dataclass
class ItemRecall:
    item: str
    budget: int
    hunks: int  # hunks with at least one required line
    covered: int
    tokens: int
    seeded: bool
    ms: int
    missed: list[str] = field(default_factory=list)
    doc_hunks: int = 0  # documentation-only hunks, not required

    @property
    def full(self) -> bool:
        return self.hunks > 0 and self.covered == self.hunks


def context_for(item: L.Item, checkout: str | Path, budget: int):
    """The loop's first-attempt context for this item, and the index it came from."""
    from pca.agent.loop import nodeid_from_junit
    checkout = str(checkout)
    fails = item.baseline_failures
    nodeid = nodeid_from_junit(fails[0]["test"], checkout) if fails else ""
    trace = "\n".join(f["text"] for f in fails)
    idx = index(checkout)
    return build_context(idx, nodeid=nodeid, traceback=trace, budget=budget), idx


def _texts(checkout: str | Path, path: str, hunks: list[L.Hunk]) -> tuple[str, str]:
    """(original, fixed) text of `path`."""
    f = Path(checkout) / path
    text = f.read_bytes().decode(errors="replace") if f.exists() else ""
    deleted, inserted = set(), {}
    for h in hunks:
        d, ins = h.ops()
        deleted.update(d)
        for k, v in ins.items():
            inserted.setdefault(k, []).extend(v)
    return text, L.apply_ops(text, deleted, inserted)


def doc_lines_of(checkout: str | Path, path: str, hunks: list[L.Hunk] = ()) -> set[int]:
    """Optional docstring lines of `path`: those whose function or class survives the fix."""
    text, fixed = _texts(checkout, path, list(hunks))
    return L.optional_doc_lines(text, fixed) if text else set()


def blank_lines_of(checkout: str | Path, path: str) -> set[int]:
    f = Path(checkout) / path
    return L.blank_lines(f.read_bytes().decode(errors="replace")) if f.exists() else set()


def score(item: L.Item, checkout: str | Path, budget: int) -> ItemRecall:
    t0 = time.monotonic()
    ctx, idx = context_for(item, checkout, budget)
    hunks = L.parse_patch(item.src_patch)
    by_path: dict[str, list[L.Hunk]] = {}
    for h in hunks:
        by_path.setdefault(h.path, []).append(h)
    docs = {p: doc_lines_of(checkout, p, hs) for p, hs in by_path.items()}
    blanks = {h.path: blank_lines_of(checkout, h.path) for h in hunks}
    code = [h for h in hunks if not doc_only(h, docs[h.path])]
    vis = visible(ctx.chosen)
    # A folded docstring whose def line is visible and deleted is deletable with it (the patch builder
    # accepts a rewrite that removes the function without the marker).
    for c in ctx.chosen:
        if c.elided and not c.truncated and c.span.path in by_path:
            text, fixed = _texts(checkout, c.span.path, by_path[c.span.path])
            owners, gone = L.docstring_owners(text), L.removed_owners(text, fixed)
            here = vis.get(c.span.path, set())
            vis.setdefault(c.span.path, set()).update(
                d for d in _doc_lines(c) if owners.get(d) in gone and owners.get(d) in here)
    missed = [f"{h.path}:{h.old_start} — {why_missed(h, ctx, idx, docs[h.path])}" for h in code
              if not covered(h, vis, docs[h.path], blanks[h.path])]
    return ItemRecall(item.id, budget, len(code), len(code) - len(missed), ctx.tokens, ctx.seeded,
                      int((time.monotonic() - t0) * 1000), missed, len(hunks) - len(code))


def cmd_recall(a: argparse.Namespace, log) -> tuple[dict, int]:
    from pca.eval import store
    items = L.load_all(split=a.split)
    if not items:
        return {"error": f"no {a.split} items in {L.DATA_DIR}; run `pca eval harvest` first"}, 2
    budgets = [int(b) for b in a.budgets.split(",")]
    root = L.default_root()
    rows, missing = [], []
    for item in items:
        checkout = L.checkout_path(item, root)
        if not checkout.exists():
            missing.append(item.id)
            continue
        for b in budgets:
            r = score(item, checkout, b)
            rows.append(r)
            store.record("recall", item.id, {"budget": b, "hunks": r.hunks, "covered": r.covered,
                                             "full": r.full, "tokens": r.tokens, "missed": r.missed,
                                             "doc_hunks": r.doc_hunks})
    summary = []
    for b in budgets:
        at = [r for r in rows if r.budget == b]
        if at:
            summary.append({"budget": b, "items": len(at), "full_recall": sum(r.full for r in at),
                            "hunk_recall": f"{sum(r.covered for r in at)}/{sum(r.hunks for r in at)}",
                            "mean_tokens": round(sum(r.tokens for r in at) / len(at))})
    reasons: dict[str, int] = {}
    for r in rows:
        if r.budget == max(budgets):
            for m in r.missed:
                why = m.split(" — ", 1)[-1]
                reasons[why] = reasons.get(why, 0) + 1
    return {"split": a.split, "summary": summary, "missed_at_largest_budget": reasons,
            "rows": [asdict(r) | {"full": r.full} for r in rows], "missing_checkouts": missing}, 0
