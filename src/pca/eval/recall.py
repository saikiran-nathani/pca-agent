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

Since phase 9 (T1) an item is SHOWN when one attempt of the loop ALONE shows every required line by
the oracle's own rule (Oracle.sees): attempt 1 at the budget, attempt 2 at min(2b, max(b, 4096)) with
--attempts 2. The hunk-level numbers stay those of attempt 1.
"""

from __future__ import annotations

import argparse
import time
from collections import Counter
from dataclasses import asdict, dataclass, field
from pathlib import Path

from pca.context.spans import Chosen, Context, Span, build_context, index
from pca.eval import labelled as L
from pca.eval.oracle import Oracle, expect_verdict, load_expect, parse_spans
from pca.lang import is_test_path

FAILURES_FROM = "item.baseline_failures (harvested)"


def _doc_lines(c: Chosen) -> set[int]:
    if not c.elided or c.span.doc is None:
        return set()
    a, b = c.span.doc
    first = c.span.start + c.span.text.count("\n", 0, a)
    last = c.span.start + c.span.text.count("\n", 0, b)
    return set(range(first, last + 1))


def visible(chosen: list[Chosen], lang: str) -> dict[str, set[int]]:
    """Original line numbers the model can see AND rewrite, per file (`lang`: the index's language)."""
    out: dict[str, set[int]] = {}
    for c in chosen:
        if c.truncated or is_test_path(c.span.path, lang):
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
    parts: list[Chosen] = []
    for c in ctx.chosen:
        if c.part:
            # A part's own span is the piece; it counts for the span it was cut from (P14).
            if c.owner is not None and c.owner.key == span.key:
                parts.append(c)
            continue
        if c.span.key == span.key:
            if c.truncated:
                return "windowed"
            if probe in _doc_lines(c):
                return "docstring folded"
            return "partly outside the shown span"
    if parts:
        if any(c.start <= probe <= c.end for c in parts):
            return "partly outside the shown parts"
        return "outside the shown parts"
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
    set_name: str = L.DATASET
    attempts: int = 1
    shown: bool = False
    shown_at: int | None = None
    per_attempt: list[dict] = field(default_factory=list)

    @property
    def full(self) -> bool:
        return self.hunks > 0 and self.covered == self.hunks


def failure_inputs(item: L.Item, checkout: str | Path) -> tuple[str, str]:
    """(node id, traceback) the loop's attempts read, from the item's harvested baseline_failures
    (FAILURES_FROM): on all 38 dev items, per id the same verdicts as the oracle's run baselines."""
    from pca.agent.loop import nodeid_from_junit
    fails = item.baseline_failures
    nodeid = nodeid_from_junit(fails[0]["test"], str(checkout)) if fails else ""
    return nodeid, "\n".join(f["text"] for f in fails)


def context_for(item: L.Item, checkout: str | Path, budget: int, idx=None):
    """The loop's first-attempt context for this item, and the index it came from (built here unless given)."""
    nodeid, trace = failure_inputs(item, checkout)
    if idx is None:
        idx = index(str(checkout))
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


def attempt_budgets(budget: int, attempts: int) -> list[int]:
    """The loop's budget for each attempt (src/pca/agent/loop.py:576): b, then min(2b, max(b, 4096))."""
    return [budget if n == 1 else min(budget * 2, max(budget, 4096)) for n in range(1, attempts + 1)]


def fix_sites(oracle: Oracle, idx) -> list[Span]:
    """The innermost indexed span of each line the fix must touch (each deletion, and both anchors of each
    insertion, by the oracle's required-lines rule); an import line's span is its import block."""
    found: dict[tuple[str, int], Span] = {}
    for path, dels, ins in oracle.required:
        for ln in [*dels, *(a for k in ins for a in L.anchors(k, oracle.blank[path]))]:
            s = idx.enclosing(path, ln) or next(
                (x for x in idx.by_path.get(path, []) if x.kind == "imports" and x.start <= ln <= x.end), None)
            if s is not None:
                found[s.key] = s
    return [found[k] for k in sorted(found)]


def _attempt(oracle: Oracle, idx, nodeid: str, trace: str, budget: int,
             sites: list[Span]) -> tuple[dict, Context]:
    """One attempt's context and what it shows: the packer's decision on each fix site, recorded at the
    decision (on_decision), and whether the oracle could see the whole fix in it."""
    events: dict[tuple[str, int], tuple[int, str, int, int | None]] = {}
    counts: Counter[str] = Counter()

    def seen(rank: int, key: tuple[str, int], decision: str, before: int, tokens: int | None) -> None:
        events[key] = (rank, decision, before, tokens)
        counts[decision] += 1

    t0 = time.monotonic()
    ctx = build_context(idx, nodeid=nodeid, traceback=trace, budget=budget, on_decision=seen)
    ms = int((time.monotonic() - t0) * 1000)
    # A part's key is the piece's own (path, start); a fix site is the span it was cut from (P10, P14).
    final: dict[tuple[str, int], str] = {}
    for c in ctx.chosen:
        k = c.owner.key if c.part and c.owner is not None else c.span.key
        final[k] = "window" if c.truncated else "parts" if c.part else "whole"
    rows = []
    for s in sites:
        rank, decision, before, tokens = events.get(s.key, (None, "not offered", None, None))
        rows.append({"span": f"{s.path}:{s.start}-{s.end} {s.name}", "rank": rank, "ahead": before,
                     "tokens": tokens, "decision": decision, "final": final.get(s.key, "not shown")})
    sees = ctx.seeded and oracle.sees(parse_spans("CODE:\n\n" + ctx.text))
    return {"budget": budget, "tokens": ctx.tokens, "seeded": ctx.seeded, "sees": sees, "ms": ms,
            "candidates": sum(counts.values()), "decisions": dict(sorted(counts.items())),
            "sites": rows}, ctx


def score(item: L.Item, checkout: str | Path, budget: int, *, attempts: int = 1, idx=None,
          oracle: Oracle | None = None, set_name: str | None = None) -> ItemRecall:
    t0 = time.monotonic()
    if idx is None:
        idx = index(str(checkout))
    if oracle is None:
        oracle = Oracle(item, checkout)
    nodeid, trace = failure_inputs(item, checkout)
    sites = fix_sites(oracle, idx)
    per_attempt: list[dict] = []
    shown_at, ctx = None, None
    for n, b in enumerate(attempt_budgets(budget, attempts), 1):
        rec, got = _attempt(oracle, idx, nodeid, trace, b, sites)
        per_attempt.append(rec)
        if ctx is None:
            ctx = got  # the hunk-level numbers below are attempt 1's
        if rec["sees"]:
            shown_at = n
            break
        if not got.seeded:
            break  # the loop ends an unseeded run here: there is no later attempt
    hunks = L.parse_patch(item.src_patch)
    by_path: dict[str, list[L.Hunk]] = {}
    for h in hunks:
        by_path.setdefault(h.path, []).append(h)
    docs = {p: doc_lines_of(checkout, p, hs) for p, hs in by_path.items()}
    blanks = {h.path: blank_lines_of(checkout, h.path) for h in hunks}
    code = [h for h in hunks if not doc_only(h, docs[h.path])]
    vis = visible(ctx.chosen, idx.lang)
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
                      int((time.monotonic() - t0) * 1000), missed, len(hunks) - len(code),
                      set_name=set_name or L.DATASET, attempts=attempts, shown=shown_at is not None,
                      shown_at=shown_at, per_attempt=per_attempt)


def run_items(items: list[L.Item], root: str | Path, budgets: list[int], *, attempts: int = 1,
              set_name: str | None = None, split: str = "dev") -> tuple[list[ItemRecall], list[str]]:
    """Score every item at every budget and record each row. One index and one Oracle per item, reused
    for every budget and attempt, and dropped before the next checkout. Returns (rows, missing checkouts)."""
    from pca.eval import store
    rows: list[ItemRecall] = []
    missing: list[str] = []
    for item in items:
        checkout = L.checkout_path(item, root)
        if not checkout.exists():
            missing.append(item.id)
            continue
        idx = index(str(checkout))
        oracle = Oracle(item, checkout)
        for b in budgets:
            r = score(item, checkout, b, attempts=attempts, idx=idx, oracle=oracle, set_name=set_name)
            rows.append(r)
            store.record("recall", item.id, {
                "budget": b, "hunks": r.hunks, "covered": r.covered, "full": r.full, "tokens": r.tokens,
                "missed": r.missed, "doc_hunks": r.doc_hunks, "attempts": attempts, "shown": r.shown,
                "shown_at": r.shown_at, "failures_from": FAILURES_FROM, "per_attempt": r.per_attempt,
                **store.run_tags(item, set_name, split)})
        del idx, oracle
    return rows, missing


def cmd_recall(a: argparse.Namespace, log) -> tuple[dict, int]:
    set_name = getattr(a, "set", None)
    if set_name is not None:
        try:
            L.set_dir(set_name)
        except ValueError as e:
            return {"error": str(e)}, 2
    label = set_name or L.DATASET
    attempts = getattr(a, "attempts", 1)
    expect = getattr(a, "expect", None)
    require_gain = getattr(a, "require_gain", False)
    if require_gain and not expect:
        return {"error": "--require-gain needs --expect FILE"}, 2
    if expect:
        try:
            load_expect(expect, label)
        except (OSError, ValueError) as e:
            return {"error": f"--expect: {e}"}, 2
    budgets = [int(b) for b in a.budgets.split(",")]
    if expect and len(budgets) != 1:
        return {"error": "--expect judges one budget: give --budgets one value"}, 2
    items = L.load_all(split=a.split, set=set_name)
    if not items:
        empty: dict = {"error": f"no {a.split} items in {L.set_dir(label)}; run `pca eval harvest` first"}
        if expect:
            empty["expect"], _ = expect_verdict(set(), set(), expect, label, require_gain)
        return empty, 2
    t0 = time.monotonic()
    rows, missing = run_items(items, L.default_root(), budgets, attempts=attempts, set_name=set_name,
                              split=a.split)
    summary = []
    for b in budgets:
        at = [r for r in rows if r.budget == b]
        if at:
            summary.append({"budget": b, "items": len(at), "full_recall": sum(r.full for r in at),
                            "hunk_recall": f"{sum(r.covered for r in at)}/{sum(r.hunks for r in at)}",
                            "mean_tokens": round(sum(r.tokens for r in at) / len(at)),
                            "shown": sum(r.shown for r in at)})
    reasons: dict[str, int] = {}
    for r in rows:
        if r.budget == max(budgets):
            for m in r.missed:
                why = m.split(" — ", 1)[-1]
                reasons[why] = reasons.get(why, 0) + 1
    out = {"split": a.split, "set": label, "attempts": attempts, "failures_from": FAILURES_FROM,
           "seconds": round(time.monotonic() - t0, 1), "summary": summary,
           "missed_at_largest_budget": reasons,
           "rows": [asdict(r) | {"full": r.full} for r in rows], "missing_checkouts": missing}
    if expect:
        report, failed = expect_verdict({r.item for r in rows if r.shown}, {r.item for r in rows},
                                        expect, label, require_gain)
        out["expect"] = report
        return out, 2 if failed else 0
    return out, 0
