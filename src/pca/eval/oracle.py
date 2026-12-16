"""The oracle model — phase 3.1. Right whenever it can see the code; so every failure is PCA's.

    Oracle(item, checkout)(prompt, attempt) -> answer      a drop-in `propose` for pca.agent.loop.fix

It reads the prompt the way a model must -- it parses the numbered spans out of the CODE section,
nothing else -- and:

* **if every line the human fix changes is visible and editable** in those spans, it answers in
  PCA's edit format with the real fix applied to the shown text: folded docstrings stay folded,
  and a fence longer than any backtick run in the code is used;
* **otherwise** it says it cannot see the code to change, which the loop refuses as "no EDIT".

So the loop, run with the oracle, can fail only for reasons that belong to the infrastructure,
and `layer()` names which: the context did not show the fix site; the patch builder refused a
correct edit; or the check refused a correct fix. This is the measurement results/09-11 kept
finding by hand, one painful model run per bug, now with no model, no GPU and no tokens.
"""

from __future__ import annotations

import argparse
import json
import re
import time
from dataclasses import dataclass, field
from pathlib import Path

from pca.context.spans import ELIDED, FENCE_TAGS, fence_for
from pca.eval import labelled as L
from pca.lang import for_name, is_test_path

FENCE_LANG = {tag: lang for lang, tag in FENCE_TAGS.items()}  # 'ts' -> 'typescript'

# The path and the name may contain spaces (P5): the path runs to the last ":a-b ", the name to "  (".
_HDR = re.compile(r"^\[(\d+)\] (.+):(\d+)-(\d+) (.+?)  \((.*)\)$")
CANNOT_SEE = "I cannot see the code that needs to change."


@dataclass
class Shown:
    n: int
    path: str
    start: int
    end: int
    name: str
    why: str
    text: str
    lang: str = "python"  # from the span's own fence (```ts -> typescript)

    @property
    def editable(self) -> bool:
        return ", windowed" not in self.why and not is_test_path(self.path, self.lang)

    @property
    def folded(self) -> bool:
        return "docstring folded" in self.why

    def doc_range(self) -> range:
        """Original line numbers hidden behind the folded docstring marker."""
        if not self.folded:
            return range(0)
        shown = self.text.split("\n")
        m = next((i for i, ln in enumerate(shown) if ELIDED in ln), None)
        if m is None:
            return range(0)
        doc_len = (self.end - self.start + 1) - (len(shown) - 1)
        return range(self.start + m, self.start + m + doc_len)

    def visible(self) -> set[int]:
        return set(range(self.start, self.end + 1)) - set(self.doc_range())


def parse_spans(prompt: str) -> list[Shown]:
    """Every numbered span in the prompt's CODE section, as the model was shown it."""
    code = prompt.rsplit("CODE:\n\n", 1)[-1]
    lines = code.split("\n")
    out, i = [], 0
    while i < len(lines):
        m = _HDR.match(lines[i])
        f = re.match(r"^(`{3,})(python|ts|rust)\s*$", lines[i + 1]) if m and i + 1 < len(lines) else None
        if m and f:
            close = re.compile(rf"^ {{0,3}}`{{{len(f.group(1))},}}\s*$")
            j, body = i + 2, []
            while j < len(lines) and not close.match(lines[j]):
                body.append(lines[j])
                j += 1
            out.append(Shown(int(m.group(1)), m.group(2), int(m.group(3)), int(m.group(4)), m.group(5),
                             m.group(6), "\n".join(body), FENCE_LANG[f.group(2)]))
            i = j + 1
            continue
        i += 1
    return out


@dataclass
class Oracle:
    item: L.Item
    checkout: str | Path
    covered: list[bool] = field(default_factory=list)  # one entry per call: could it see the fix?

    def __post_init__(self) -> None:
        # The item's language picks the docstring rules and the answer's fence: a TypeScript file parsed
        # as Python reads a leading string statement as a module docstring.
        self.adapter = for_name(getattr(self.item, "lang", None) or "python")
        self.hunks = L.parse_patch(self.item.src_patch)
        self.originals: dict[str, list[str]] = {}
        self.deleted: dict[str, set[int]] = {}
        self.inserted: dict[str, dict[int, list[str]]] = {}
        self.required: list[tuple[str, list[int], list[int]]] = []
        self.blank: dict[str, set[int]] = {}
        # Files the fix creates: written with a CREATE block, needing nothing to be visible.
        self.new_files: dict[str, str] = {
            h.path: "\n".join(ln[1:] for ln in h.lines if ln.startswith("+"))
            for h in self.hunks if h.old_start == 0 and h.old_count == 0}
        self.fixed_text: dict[str, str] = {}
        self.expressible: list[bool | None] = []
        self.doc_owner: dict[str, dict[int, int]] = {}
        for h in self.hunks:
            if h.path in self.new_files:
                continue
            if h.path not in self.originals:
                f = Path(self.checkout) / h.path
                text = f.read_bytes().decode(errors="replace") if f.exists() else ""
                self.originals[h.path] = text.split("\n")
                self.blank[h.path] = L.blank_lines(text)
            d, ins = h.ops()
            self.deleted.setdefault(h.path, set()).update(d)
            for k, new in ins.items():
                self.inserted.setdefault(h.path, {}).setdefault(k, []).extend(new)
            # Only REQUIRED changes decide whether it can do the fix: blank lines, comments and
            # docstring text are applied when visible and skipped when not, as a real model would.
        self.gone: dict[str, set[int]] = {}
        for path in self.originals:  # the real fixed text: for survival by name, and the self-check
            self.fixed_text[path] = L.apply_ops("\n".join(self.originals[path]), self.deleted.get(path, set()),
                                                self.inserted.get(path, {}))
            self.doc_owner[path] = L.docstring_owners("\n".join(self.originals[path]), self.adapter)
            self.gone[path] = L.removed_owners("\n".join(self.originals[path]), self.fixed_text[path],
                                               self.adapter)
        for h in self.hunks:
            if h.path in self.new_files:
                continue
            doc = L.optional_doc_lines("\n".join(self.originals[h.path]), self.fixed_text[h.path],
                                       self.adapter)
            self.required.append((h.path, *h.required(doc, self.adapter.line_comment)))

    def sees(self, spans: list[Shown]) -> bool:
        """Is every required fix line visible and editable in these shown spans? The coverage rule of one
        prompt, shared by `__call__` and `pca eval recall` so the two cannot drift apart (phase 9 T1)."""
        vis: dict[str, set[int]] = {}
        for s in spans:
            if s.editable:
                vis.setdefault(s.path, set()).update(self._deletable(s))
        return all(
            all(d in vis.get(p, set()) for d in dels)
            and all(any(x in vis.get(p, set()) for x in L.anchors(k, self.blank[p])) for k in ins)
            for p, dels, ins in self.required)

    def __call__(self, prompt: str, attempt: int) -> str:
        spans = [s for s in parse_spans(prompt) if s.editable]
        ok = self.sees(spans)
        self.covered.append(ok)
        if not ok:
            self.expressible.append(None)  # one entry per call, aligned with `covered`
            return CANNOT_SEE
        ins_map = self._reanchor(spans)
        edits, claimed, rewrites = [], set(), []
        for path, text in sorted(self.new_files.items()):
            fence = "`" * max(3, max((len(r) for r in re.findall(r"`{3,}", text)), default=2) + 1)
            edits.append(f"CREATE {path}\n{fence}{fence_for(self.adapter)}\n{text}\n{fence}")
        for s in spans:
            new = self._rewrite(s, claimed, ins_map)
            if new is not None:
                rewrites.append((s, new))
                fence = "`" * max(3, max((len(r) for r in re.findall(r"`{3,}", new)), default=2) + 1)
                edits.append(f"EDIT {s.n}\n{fence}{fence_for(self.adapter)}\n{new}\n{fence}")
        # Self-check: applied to the original files, would these rewrites give the real fix's CODE
        # (blank lines, comments and docstrings aside)? If not, span edits cannot express this fix
        # here, and sending a broken answer would blame the patch builder for the oracle's mistake.
        ok_expr = self._expresses(rewrites)
        self.expressible.append(ok_expr)
        if not ok_expr:
            return CANNOT_SEE
        return "\n\n".join(edits) if edits else CANNOT_SEE

    def _expresses(self, rewrites: list[tuple[Shown, str]]) -> bool:
        by_path: dict[str, list[tuple[Shown, str]]] = {}
        for s, new in rewrites:
            by_path.setdefault(s.path, []).append((s, new))
        for path, original in self.originals.items():
            lines = list(original)
            for s, new in sorted(by_path.get(path, []), key=lambda t: -t[0].start):
                text = new
                if s.folded:  # what the patch builder does: the original docstring back in place of the marker
                    doc = s.doc_range()
                    text = text.replace(next((ln for ln in s.text.split("\n") if ELIDED in ln), ELIDED),
                                        "\n".join(original[d - 1] for d in doc), 1)
                lines[s.start - 1: s.end] = text.split("\n")
            if _code_lines("\n".join(lines)) != _code_lines(self.fixed_text[path]):
                return False
        return True

    def _deletable(self, s: Shown) -> set[int]:
        """Lines the model can see -- plus a folded docstring whose own def line is visible and being
        deleted: deleting the whole function is possible without seeing its docstring."""
        vis = s.visible()
        if s.path in self.originals:
            owners, gone = self.doc_owner.get(s.path, {}), self.gone.get(s.path, set())
            vis |= {d for d in s.doc_range() if owners.get(d) in gone and owners.get(d) in vis}
        return vis

    def _reanchor(self, spans: list[Shown]) -> dict[str, dict[int, list[str]]]:
        """Insertions git placed inside a span the fix deletes entirely belong to the code before it.
        humanize 0f5d294 deletes `_carry` whole, and git puts the new tail of the function above it
        AFTER the deleted function; left there, that indented code became the deleted span's
        replacement and landed at module level (results/12)."""
        out = {p: dict(m) for p, m in self.inserted.items()}
        by_path: dict[str, list[Shown]] = {}
        for s in spans:
            by_path.setdefault(s.path, []).append(s)
        for path, ss in by_path.items():
            ss.sort(key=lambda s: s.start)
            dels, blank = self.deleted.get(path, set()), self.blank.get(path, set())
            for i, s in enumerate(ss):
                whole = all(j in dels or j in blank for j in range(s.start, s.end + 1))
                prev = next((p for p in reversed(ss[:i]) if p.end < s.start), None)
                if not whole or prev is None:
                    continue
                for k in [k for k in out.get(path, {}) if s.start <= k <= s.end]:
                    out[path].setdefault(prev.end, []).extend(out[path].pop(k))
        return out

    def _rewrite(self, s: Shown, claimed: set, ins_map: dict | None = None) -> str | None:
        """The shown span with the real fix applied, or None if the fix does not touch it."""
        if s.path not in self.originals:  # a file the fix does not change: nothing to rewrite
            return None
        orig = self.originals[s.path]
        vis = self._deletable(s)
        # Only deletions the model can SEE. A deletion inside a folded docstring is documentation the
        # model was never shown (optional by the required-lines rule); applying it anyway once removed
        # every docstring line of humanize 0f5d294's precisedelta, leaving no line to fold back into
        # the marker, and the patch builder refused the oracle's own answer (results/12).
        dels = {d for d in self.deleted.get(s.path, set()) if s.start <= d <= s.end and d in vis}
        after: dict[int, list[str]] = {}   # emit after original line j
        before: dict[int, list[str]] = {}  # emit before original line m
        for k, new in (ins_map if ins_map is not None else self.inserted).get(s.path, {}).items():
            if (s.path, k) in claimed:
                continue
            j, m = L.anchors(k, self.blank[s.path])
            if k in vis:
                after.setdefault(k, []).extend(new)
            elif k + 1 in vis:
                before.setdefault(k + 1, []).extend(new)
            elif j in vis:  # past blank lines: append to the code above
                after.setdefault(j, []).extend(new)
            elif m in vis:  # past blank lines: prepend to the code below
                before.setdefault(m, []).extend(new)
            else:
                continue
            claimed.add((s.path, k))
        if not dels and not after and not before:
            return None
        out: list[tuple[int | None, str]] = []
        for j in range(s.start, s.end + 1):
            out += [(None, t) for t in before.get(j, [])]
            if j not in dels:
                out.append((j, orig[j - 1]))
            out += [(None, t) for t in after.get(j, [])]
        doc = s.doc_range()
        if doc:
            marker = next(ln for ln in s.text.split("\n") if ELIDED in ln)
            folded, placed = [], False
            for src, t in out:
                if src is not None and src in doc:
                    if not placed:
                        folded.append((None, marker))
                        placed = True
                    continue
                folded.append((src, t))
            out = folded
        return "\n".join(t for _, t in out)


def _code_lines(text: str) -> list[str]:
    """The lines that decide behaviour: no blank lines, comments or docstring text."""
    doc = L.docstring_lines(text)
    return [ln.rstrip() for i, ln in enumerate(text.split("\n"), 1)
            if i not in doc and ln.strip() and not ln.strip().startswith("#")]


def layer(oracle: Oracle, result) -> tuple[str, str]:
    """Which part of PCA lost the fix, when the oracle did not get a pass."""
    if result.status == "fixed":
        return "delivered", ""
    if result.status in ("baseline_error", "no_tests", "already_passing"):
        return "harness: baseline", result.detail
    if result.status == "unseeded":
        return "context: seeding", result.detail
    # Classify by the first attempt where the oracle could actually see the fix site.
    seen = [i for i, c in enumerate(oracle.covered) if c]
    if not seen:
        return "context: fix site not shown", ""
    if seen[0] < len(oracle.expressible) and oracle.expressible[seen[0]] is False:
        return "edit: the fix cannot be expressed as span rewrites", ""
    first = result.attempts[seen[0]] if seen[0] < len(result.attempts) else None
    if first is None:
        return "harness", result.detail
    if first.status == "refused":
        return "edit: patch builder refused a correct edit", first.detail
    if first.status == "regressed":
        return "check: whole-suite check refused the real fix", first.detail
    return f"check: the real fix did not pass ({first.status})", first.detail


def load_expect(path: str | Path, set_name: str) -> tuple[list[str], list[str]]:
    """(keep ids, gain ids) of one labelled set from an expectations file
    {"keep": {set: [ids]}, "gain": {set: [ids]}} (results/21-phase9-baseline.json). A set with no keep ids is
    an error: a check with nothing to check must not pass. A set with no gain entry expects no gain."""
    d = json.loads(Path(path).read_text())
    keep = d.get("keep") if isinstance(d, dict) else None
    if not isinstance(keep, dict) or not keep.get(set_name):
        raise ValueError(f"{path} lists no keep ids for set {set_name!r}")
    return list(keep[set_name]), list((d.get("gain") or {}).get(set_name, []))


def expect_verdict(shown: set[str], ran: set[str], path: str | Path, set_name: str,
                   require_gain: bool) -> tuple[dict, bool]:
    """The --expect check of one run: every keep id must be shown (an id with no row is lost too), and with
    `require_gain` every gain id. Returns (the report, failed). Ids shown beyond both lists are `extra`:
    reported, never a failure."""
    keep, gain = load_expect(path, set_name)
    lost = [i for i in keep if i not in shown]
    unshown = [i for i in gain if i not in shown]
    report = {"file": str(path), "set": set_name, "keep": len(keep), "kept": len(keep) - len(lost),
              "lost": lost, "no_row": [i for i in keep + gain if i not in ran], "gain": gain,
              "gained": [i for i in gain if i in shown], "unshown_gains": unshown,
              "extra": sorted(shown - set(keep) - set(gain)), "require_gain": require_gain}
    return report, bool(lost) or (require_gain and bool(unshown))


def cmd_oracle(a: argparse.Namespace, log) -> tuple[dict, int]:
    """`pca eval oracle`: the loop with the oracle on every item of a split, of v1 or of `--set NAME`
    (D6). Each record carries the set, split, language and image key, and the run's evidence (D3)."""
    from pca import rundir
    from pca.agent.bridge import ContainerVerifier, VerifierUnavailable
    from pca.agent.env import suite_args
    from pca.agent.loop import fix
    from pca.cli import RUNS_ROOT
    from pca.eval import store
    set_name = getattr(a, "set", None)
    if set_name is not None:
        try:
            L.set_dir(set_name)
        except ValueError as e:
            return {"error": str(e)}, 2
    label = set_name or L.DATASET
    expect = getattr(a, "expect", None)
    require_gain = getattr(a, "require_gain", False)
    if require_gain and not expect:
        return {"error": "--require-gain needs --expect FILE"}, 2
    if expect:
        try:
            load_expect(expect, label)
        except (OSError, ValueError) as e:
            return {"error": f"--expect: {e}"}, 2
    items = L.load_all(split=a.split, set=set_name)
    total = len(items)
    if getattr(a, "items", ""):
        wanted = set(a.items.split(","))
        items = [i for i in items if i.id in wanted]
    if not items:
        where = L.set_dir(label)
        if total:
            msg = f"the --items filter selected none of the {total} {a.split} items in {where}"
        else:
            msg = f"no {a.split} items in {where}; run `pca eval harvest` first"
        empty: dict = {"error": msg}
        if expect:
            empty["expect"], _ = expect_verdict(set(), set(), expect, label, require_gain)
        return empty, 2
    rows = []
    for item in items:
        checkout = L.checkout_path(item, L.default_root())
        if not checkout.exists():
            rows.append({"item": item.id, "status": "missing checkout", "layer": "harness", "detail": str(checkout)})
            continue
        try:
            verifier = ContainerVerifier(str(checkout))
        except VerifierUnavailable as e:
            rows.append({"item": item.id, "status": "no verifier", "layer": "harness: env", "detail": str(e)[:200]})
            continue
        tags = store.run_tags(item, set_name, a.split, getattr(verifier, "image", None))
        oracle = Oracle(item, checkout)
        run_dir = Path(rundir.reserve(RUNS_ROOT, f"oracle-{item.id}-{time.strftime('%Y%m%d-%H%M%S')}"))
        try:
            r = fix(str(checkout), item.selector, oracle, verifier, str(run_dir), max_attempts=2,
                    budget=a.budget, suite=suite_args(str(checkout)), log=lambda m, i=item.id: log(f"[{i}] {m}"))
        except Exception as e:  # one item's crash is a row in the report, never the end of the batch
            row = {"item": item.id, "status": "crash", "attempts": 0, "layer": "harness: crash",
                   "detail": f"{type(e).__name__}: {e}"[:300], "budget": a.budget, "run_dir": str(run_dir)}
            rows.append(row)
            store.record("oracle", item.id, {**{k: v for k, v in row.items() if k != "item"},
                                             "evidence": {}, **tags})
            continue
        where, detail = layer(oracle, r)
        row = {"item": item.id, "status": r.status, "attempts": len(r.attempts), "layer": where,
               "detail": detail[:300], "budget": a.budget, "run_dir": str(run_dir)}
        rows.append(row)
        store.record("oracle", item.id, {**{k: v for k, v in row.items() if k != "item"},
                                         "evidence": r.evidence, **tags})
    lost: dict[str, int] = {}
    for r in rows:
        lost[r["layer"]] = lost.get(r["layer"], 0) + 1
    out = {"split": a.split, "set": label, "items": len(items),
           "delivered": lost.get("delivered", 0), "by_layer": lost, "rows": rows}
    if expect:
        report, failed = expect_verdict({r["item"] for r in rows if r["layer"] == "delivered"},
                                        {r["item"] for r in rows}, expect, label, require_gain)
        out["expect"] = report
        return out, 2 if failed else 0
    return out, 0
