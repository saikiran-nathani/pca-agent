"""Repo context — phase 2.2. Spans, not files, chosen for a failure and packed into a budget.

A 1.5B model with ~1,024 tokens of room cannot be handed a 412-line file. So the loop hands it
the few syntax-tree spans that explain the failure, and nothing else:

    index(repo)                         every function, method, class header and import block
    build_context(index, failure, ...)  seed → expand → rank → pack → render

**Seeds** come from evidence, never from guessing: the failing test named by its pytest node id,
and every traceback frame that lands inside the repository (innermost first). **Expansion** follows
calls one or two hops out from the seeds, resolved by name against the index. **Packing** is
greedy by score into the budget; a seed too large to fit is cut to a window around the failing
line rather than dropped, because the line that raised is the single most valuable thing to show.

Two rules carried over from the sandbox:

* **No seed is not a context.** If neither the node id nor any frame resolves, `Context.seeded`
  is False and `detail` says why. The loop must know it is guessing; it never gets a plausible
  handful of random spans that look like a selection.
* **Every choice carries its reason**, and every span left out is listed with why. A transcript
  that shows "callee of parse_block, dropped: budget" is debuggable; a bag of code is not.

Rendering is in file order with a `[NN] path:start-end` header and a fenced body per span, and
**no line numbers in the code**: models copy them into patches. Line positions live in the header, where 2.4's patch
builder can use them without the model having to reproduce them.
"""

from __future__ import annotations

import math
import os
import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field

import tree_sitter_python as tsp
from tree_sitter import Language, Node, Parser

from pca.sandbox.verify import IGNORE, TEST_PATH

_PY = Language(tsp.language())
MAX_FILE_BYTES = 1_000_000  # generated or vendored; not worth parsing, never worth showing
# A name defined in more places than this is too ambiguous to follow by name alone (`run`,
# `main`, `__init__`). Following it would spend the budget on the wrong definitions.
MAX_DEFS_PER_NAME = 3
# A test is read-only, and its failing cases are already listed, with expected and actual values, in
# the prompt's FAILING section. So a large failing test is shown windowed around its failing line,
# capped at this share of the budget, leaving room for the code that has to change. Measured on
# humanize: test_naturaldelta took 942 of 2,048 tokens and pushed out naturaldelta itself -- the
# function to fix -- in two items (results/12).
READONLY_SHARE = 0.25

# With `zoom-signatures`, this share of the budget is kept back from the full spans so the signatures of
# what was dropped can fit: without it the greedy packer left room for one in 1 attempt of 69 (results/14).
ZOOM_RESERVE = 0.06

# Scores. Seeds dominate, the innermost frame most of all; expansion decays per hop.
S_INNERMOST, S_FAILLINE, S_TEST, S_FRAME = 100, 97, 95, 90
S_HEADER, S_CALLEE, S_CALLEE2 = 40, 50, 20


# Bytes per Qwen2.5 token, measured over all 239 spans in this repository on 2026-11-21 against
# qwen2.5-coder:1.5b-base's own tokenizer (results/05-repo-context.md): median 3.79, densest 2.72.
# At 3.0 the estimate UNDER-counted 8 of 239 spans, worst by 9%; an under-count overflows the
# model window and the server truncates the prompt with no error. 2.7 under-counts none, at the
# price of charging the median span ~40% more than it costs. Pass a real counter where one exists.
BYTES_PER_TOKEN = 2.7


def estimate_tokens(text: str) -> int:
    """Conservative token estimate. Over-counting wastes budget; under-counting is silent damage."""
    return math.ceil(len(text.encode()) / BYTES_PER_TOKEN)


# ---------------------------------------------------------------------------------------------
# The index.
# ---------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Span:
    path: str  # repo-relative, forward slashes
    kind: str  # function | method | class | imports
    name: str  # qualified: "parse", "Parser.parse", "Parser", "<imports>"
    start: int  # 1-based, inclusive
    end: int
    text: str
    calls: frozenset[str] = frozenset()
    doc: tuple[int, int] | None = None  # the docstring literal's [start, end) in `text`, if any

    @property
    def key(self) -> tuple[str, int]:
        return (self.path, self.start)

    @property
    def short(self) -> str:
        return self.name.rsplit(".", 1)[-1]


@dataclass
class Index:
    root: str
    spans: list[Span] = field(default_factory=list)
    by_name: dict[str, list[Span]] = field(default_factory=dict)
    by_path: dict[str, list[Span]] = field(default_factory=dict)
    parse_errors: list[str] = field(default_factory=list)  # files tree-sitter recovered from
    skipped: list[str] = field(default_factory=list)  # too large, unreadable

    def add(self, s: Span) -> None:
        self.spans.append(s)
        self.by_path.setdefault(s.path, []).append(s)
        if s.kind not in ("imports", "module"):
            self.by_name.setdefault(s.short, []).append(s)

    def enclosing(self, path: str, line: int) -> Span | None:
        """The innermost function/method span covering `line`, else the class, else None."""
        best = None
        for s in self.by_path.get(path, []):
            if s.kind != "imports" and s.start <= line <= s.end and (best is None or s.end - s.start < best.end - best.start):
                best = s
        return best


def _calls(node: Node) -> frozenset[str]:
    """Names called anywhere under `node`: `f(...)` → f, `obj.m(...)` → m."""
    out: set[str] = set()
    stack = [node]
    while stack:
        n = stack.pop()
        if n.type == "call":
            fn = n.child_by_field_name("function")
            if fn is not None:
                if fn.type == "identifier":
                    out.add(fn.text.decode())
                elif fn.type == "attribute":
                    attr = fn.child_by_field_name("attribute")
                    if attr is not None:
                        out.add(attr.text.decode())
        stack.extend(n.children)
    return frozenset(out)


def _text(src: bytes, start_byte: int, end_byte: int) -> str:
    return src[start_byte:end_byte].decode(errors="replace")


def _unwrap(node: Node) -> Node:
    """A decorated definition's span starts at its first decorator; the def is inside."""
    if node.type == "decorated_definition":
        d = node.child_by_field_name("definition")
        return d if d is not None else node
    return node


def _line_start(src: bytes, byte: int) -> int:
    return src.rfind(b"\n", 0, byte) + 1


def _doc_range(fn: Node, src: bytes, span_start_byte: int) -> tuple[int, int] | None:
    """Character offsets, within the span's text, of a function's docstring literal."""
    body = fn.child_by_field_name("body")
    first = body.named_children[0] if body is not None and body.named_children else None
    if first is None or first.type != "expression_statement" or not first.named_children:
        return None
    lit = first.named_children[0]
    if lit.type != "string":
        return None
    a = len(src[span_start_byte:lit.start_byte].decode(errors="replace"))
    b = a + len(src[lit.start_byte:lit.end_byte].decode(errors="replace"))
    return a, b


def index_source(path: str, src: bytes, idx: Index) -> None:
    tree = Parser(_PY).parse(src)
    root = tree.root_node
    if root.has_error:
        idx.parse_errors.append(path)

    imports = [c for c in root.children if c.type in ("import_statement", "import_from_statement", "future_import_statement")]
    if imports:
        a, b = imports[0], imports[-1]
        idx.add(Span(path, "imports", "<imports>", a.start_point[0] + 1, b.end_point[0] + 1,
                     _text(src, a.start_byte, b.end_byte)))

    # Module-level code that is neither a def, a class nor the import block -- `if TYPE_CHECKING:`
    # import blocks, `__all__`, constants -- as "<module>" spans, one per contiguous run. Before
    # these existed, a fix touching such code was "outside any span" and could not be made at all:
    # humanize's natural_list fixes needed a TYPE_CHECKING import and an `__all__` entry (results/12).
    lo, hi = (imports[0].start_byte, imports[-1].end_byte) if imports else (-1, -2)
    run: list[Node] = []

    def flush() -> None:
        if run and any(n.type != "comment" for n in run):
            first, last = run[0], run[-1]
            idx.add(Span(path, "module", "<module>", first.start_point[0] + 1, last.end_point[0] + 1,
                         _text(src, first.start_byte, last.end_byte)))
        run.clear()

    for c in root.children:
        if c.type in ("function_definition", "class_definition", "decorated_definition") or lo <= c.start_byte <= hi:
            flush()
            continue
        run.append(c)
    flush()

    for outer in root.children:
        node = _unwrap(outer)
        if node.type == "function_definition":
            name = node.child_by_field_name("name").text.decode()
            idx.add(Span(path, "function", name, outer.start_point[0] + 1, outer.end_point[0] + 1,
                         _text(src, outer.start_byte, outer.end_byte), _calls(node),
                         _doc_range(node, src, outer.start_byte)))
        elif node.type == "class_definition":
            cname = node.child_by_field_name("name").text.decode()
            body = node.child_by_field_name("body")
            members = [m for m in (body.children if body else []) if _unwrap(m).type == "function_definition"]
            # The class header runs to just before its first method: the bases, the docstring,
            # class attributes. Methods are spans of their own so they can be chosen singly.
            head_end_byte = members[0].start_byte if members else outer.end_byte
            head = _text(src, outer.start_byte, head_end_byte).rstrip()
            idx.add(Span(path, "class", cname, outer.start_point[0] + 1,
                         outer.start_point[0] + 1 + head.count("\n"), head))
            for m in members:
                fn = _unwrap(m)
                mname = fn.child_by_field_name("name").text.decode()
                # Methods are indented; start from the line's first byte so the text keeps it.
                sb = _line_start(src, m.start_byte)
                idx.add(Span(path, "method", f"{cname}.{mname}", m.start_point[0] + 1, m.end_point[0] + 1,
                             _text(src, sb, m.end_byte), _calls(fn), _doc_range(fn, src, sb)))


def index(repo: str, overlay: dict[str, str] | None = None) -> Index:
    """Parse every Python file under `repo`, skipping what verify() would not copy either.

    `overlay` maps repo-relative paths to replacement text: the loop's best patch so far. Those
    files are indexed as they would read with the patch applied, so the next attempt sees -- and
    edits -- the improved code, while the repository itself is never written.
    """
    overlay = overlay or {}
    root = os.path.abspath(repo)
    idx = Index(root)
    for dirpath, dirnames, filenames in os.walk(root):
        ignored = IGNORE(dirpath, dirnames + filenames)
        dirnames[:] = sorted(d for d in dirnames if d not in ignored)
        for fn in sorted(filenames):
            if not fn.endswith(".py") or fn in ignored:
                continue
            full = os.path.join(dirpath, fn)
            rel = os.path.relpath(full, root).replace(os.sep, "/")
            try:
                if os.path.islink(full) or os.path.getsize(full) > MAX_FILE_BYTES:
                    idx.skipped.append(rel)
                    continue
                if rel in overlay:
                    src = overlay[rel].encode()
                else:
                    with open(full, "rb") as fh:
                        src = fh.read()
            except OSError:
                idx.skipped.append(rel)
                continue
            index_source(rel, src, idx)
    # Files that exist only in the overlay -- created by the best patch so far -- are indexed too,
    # so the next attempt can see and edit what the last one created.
    seen = set(idx.by_path) | set(idx.skipped) | set(idx.parse_errors)
    for rel in sorted(overlay):
        if rel.endswith(".py") and rel not in seen and not os.path.exists(os.path.join(root, rel)):
            index_source(rel, overlay[rel].encode(), idx)
    return idx


# ---------------------------------------------------------------------------------------------
# Seeds: evidence from the failure.
# ---------------------------------------------------------------------------------------------

# CPython:  File "/abs/or/rel/path.py", line 42, in func
_FRAME_PY = re.compile(r'File "([^"]+\.py)", line (\d+)')
# pytest --tb=short/long:  path/to/file.py:42: in func   |   path/to/file.py:42: AssertionError
_FRAME_PYTEST = re.compile(r"^([^\s:]+\.py):(\d+):", re.MULTILINE)


def frames(traceback: str, repo: str) -> list[tuple[str, int]]:
    """Traceback frames inside `repo`, outermost first, as (repo-relative path, line).

    Frames in the stdlib, site-packages or a scratch copy's absolute path are mapped back where
    they can be (verify() runs in a copy, so its paths are not the repo's) and dropped otherwise.
    """
    root = os.path.abspath(repo)
    seen: list[tuple[str, int]] = []
    hits = [(m.start(), m.group(1), int(m.group(2))) for m in _FRAME_PY.finditer(traceback)]
    hits += [(m.start(), m.group(1), int(m.group(2))) for m in _FRAME_PYTEST.finditer(traceback)]
    for _, p, line in sorted(hits):
        rel = _to_repo(p, root)
        if rel is not None and (rel, line) not in seen:
            seen.append((rel, line))
    return seen


def _to_repo(p: str, root: str) -> str | None:
    if "site-packages" in p or "dist-packages" in p:
        return None
    if not os.path.isabs(p):
        rel = os.path.normpath(p).replace(os.sep, "/")
        return None if rel.startswith("..") else rel
    ap = os.path.normpath(p)
    if ap.startswith(root + os.sep):
        return os.path.relpath(ap, root).replace(os.sep, "/")
    # A scratch copy: match the longest repo-relative suffix that exists in the repo.
    parts = ap.split(os.sep)
    for i in range(1, len(parts)):
        cand = os.path.join(root, *parts[i:])
        if os.path.isfile(cand):
            return "/".join(parts[i:])
    return None


def span_for_nodeid(idx: Index, nodeid: str) -> Span | None:
    """The span a pytest node id names: `path::Class::test[param]` → `Class.test` in `path`."""
    parts = nodeid.split("::")
    if len(parts) < 2:
        return None
    path = parts[0]
    name = ".".join(re.sub(r"\[.*\]$", "", p) for p in parts[1:])
    for s in idx.by_path.get(path, []):
        if s.name == name:
            return s
    return None


# ---------------------------------------------------------------------------------------------
# Selection and packing.
# ---------------------------------------------------------------------------------------------


@dataclass
class Chosen:
    span: Span
    score: int
    why: str
    text: str  # may be a window of span.text
    start: int
    end: int
    tokens: int
    truncated: bool = False
    elided: bool = False  # the docstring is shown as ELIDED; pca.agent.edits puts it back


@dataclass
class Context:
    text: str
    chosen: list[Chosen]
    dropped: list[tuple[str, str]]  # (span label, reason)
    budget: int
    tokens: int
    seeded: bool
    detail: str = ""
    signatures: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "budget": self.budget, "tokens": self.tokens, "seeded": self.seeded, "detail": self.detail,
            "signatures": self.signatures,
            "chosen": [{"path": c.span.path, "name": c.span.name, "lines": [c.start, c.end], "score": c.score,
                        "why": c.why, "tokens": c.tokens, "truncated": c.truncated} for c in self.chosen],
            "dropped": [{"span": s, "why": w} for s, w in self.dropped],
        }


def signature_line(span: Span) -> str:
    """One line for a span the packer dropped: where it is, its signature, and the docstring's first line."""
    lines = span.text.splitlines()
    i = 0
    while i < len(lines) and lines[i].lstrip().startswith("@"):
        i += 1
    parts = []
    for ln in lines[i:]:
        parts.append(ln.strip())
        if ln.rstrip().endswith(":"):
            break
    out = f"{span.path}:{span.start} {' '.join(p for p in parts if p)}"
    if span.doc:
        a, b = span.doc
        lit = span.text[a:b].strip("\"' \t\r\n")
        first = next((x.strip() for x in lit.splitlines() if x.strip()), "")
        if first:
            out += " # " + first[:80]
    return out


def _label(s: Span) -> str:
    return f"{s.path}:{s.start}-{s.end} {s.name}"


def _header(path: str, start: int, end: int, name: str, why: str, n: int = 0) -> str:
    # Fixed two-digit id: the cost is charged with id 0 during packing and the render uses the
    # real id, so a fixed width keeps the counted string and the sent string the same length.
    return f"[{n:02d}] {path}:{start}-{end} {name}  ({why})\n"


def _chunk(path: str, start: int, end: int, name: str, why: str, text: str, n: int = 0) -> str:
    """Exactly what one span renders as. Budgeting counts this string and nothing else, so the
    cost charged and the text sent cannot drift apart. Fenced, because the model is asked to
    answer in fences and imitates what it is shown."""
    # A span that itself contains ``` (a docstring's code example) gets a longer fence, so the
    # block it sits in stays unambiguous to the model and to parse_edits (CommonMark rule).
    longest = max((len(m) for m in re.findall(r"`{3,}", text)), default=2)
    fence = "`" * max(3, longest + 1)
    return _header(path, start, end, name, why, n) + f"{fence}python\n" + text.rstrip("\n") + f"\n{fence}\n\n"


# Long docstrings are folded to one line in what the model sees, and restored by the patch builder.
# Two costs it removes, both measured on humanize (results/09-10): `fractional()` (67 lines, most
# of them docstring) was dropped for budget so the model never saw the code it had to fix, and
# rewriting `intcomma` cost ~650 output tokens to change one line.
ELIDED = '"""[docstring unchanged; PCA keeps it]"""'
DOC_ELIDE_LINES = 6


def elide(span: Span) -> str | None:
    """The span's text with a long docstring replaced by ELIDED, or None if nothing to fold."""
    if span.doc is None:
        return None
    a, b = span.doc
    if span.text[a:b].count("\n") + 1 < DOC_ELIDE_LINES:
        return None
    return span.text[:a] + ELIDED + span.text[b:]


_CANNOT_IMPORT = re.compile(r"cannot import name '(\w+)' from '([\w.]+)' \(([^)\s]+\.py)\)")
_NO_MODULE = re.compile(r"No module named '([\w.]+)'")
_NO_ATTR = re.compile(r"module '([\w.]+)' has no attribute '\w+'")


def _module_files(dotted: str, idx: Index) -> list[str]:
    """Repo files a dotted module name can be: pkg/mod.py or pkg/mod/__init__.py, with or without src/."""
    base = dotted.replace(".", "/")
    cands = [f"{pre}{base}{suf}" for pre in ("", "src/") for suf in ("/__init__.py", ".py")]
    return [c for c in cands if c in idx.by_path]


def _import_error_targets(traceback: str, idx: Index) -> list[str]:
    """Repo files an import error points at: the module a name was missing from, or the package a
    missing module would live in (feature `import-seeds`)."""
    out: list[str] = []
    for m in _CANNOT_IMPORT.finditer(traceback):
        rel = _to_repo(m.group(3), idx.root)
        if rel and rel not in out:
            out.append(rel)
    for m in _NO_MODULE.finditer(traceback):
        parts = m.group(1).split(".")
        if len(parts) > 1:  # the package a missing module would live in
            out += [f for f in _module_files(".".join(parts[:-1]), idx) if f not in out]
    for m in _NO_ATTR.finditer(traceback):
        # `module 'humanize' has no attribute 'natural_list'`: the test reaches the name through the
        # package, so the package's imports and __all__ are where it must appear (humanize d7f5dc5).
        out += [f for f in _module_files(m.group(1), idx) if f not in out]
    return out


def _failing_line_calls(idx: Index, path: str, line: int) -> set[str]:
    """Names called on a traceback frame's own source line: the code under test, when it is a test."""
    s = idx.enclosing(path, line)
    if s is None:
        return set()
    lines = s.text.splitlines()
    i = line - s.start
    return set(re.findall(r"([A-Za-z_]\w*)\s*\(", lines[i])) if 0 <= i < len(lines) else set()


def _window(span: Span, line: int, budget: int, count: Callable[[str], int]) -> tuple[str, int, int] | None:
    """Largest window of `span` around `line` that fits `budget`, always keeping the def line."""
    lines = span.text.splitlines(keepends=True)
    focus = max(0, min(len(lines) - 1, line - span.start))
    lo = hi = focus
    def body(lo: int, hi: int) -> str:
        sig = lines[0] if lo > 0 else ""
        gap = "    ...\n" if lo > 1 else ""
        return sig + gap + "".join(lines[lo:hi + 1])
    if count(body(lo, hi)) > budget:
        return None
    grew = True
    while grew:
        grew = False
        for nlo, nhi in ((lo - 1, hi), (lo, hi + 1)):
            if nlo >= 0 and nhi < len(lines) and count(body(nlo, nhi)) <= budget:
                lo, hi, grew = nlo, nhi, True
    return body(lo, hi), span.start + lo, span.start + hi


def build_context(
    idx: Index,
    *,
    nodeid: str = "",
    traceback: str = "",
    budget: int = 1024,
    count: Callable[[str], int] = estimate_tokens,
    extra_seeds: Iterable[tuple[str, int]] = (),
) -> Context:
    """Choose and render spans for a failure, within `budget` tokens including headers."""
    scored: dict[tuple[str, int], tuple[int, str, Span, int | None]] = {}  # key -> (score, why, span, focus line)

    def offer(s: Span, score: int, why: str, focus: int | None = None) -> None:
        cur = scored.get(s.key)
        if cur is None or score > cur[0]:
            scored[s.key] = (score, why, s, focus if focus is not None else (cur[3] if cur else None))
        elif focus is not None and cur[3] is None:
            # Keep the line even from a lower-scored offer. The failing test is offered first (by node
            # id, no line) and its traceback frame second (lower score, with the line); dropping the
            # line left the test unwindowable, so it took 974-1,559 tokens in full (results/12).
            scored[s.key] = (cur[0], cur[1], cur[2], focus)

    notes: list[str] = []
    t = span_for_nodeid(idx, nodeid) if nodeid else None
    if nodeid and t is None:
        notes.append(f"node id {nodeid!r} matched no span")
    if t is not None:
        offer(t, S_TEST, "the failing test")

    fr = frames(traceback, idx.root) + list(extra_seeds)
    resolved = 0
    for i, (path, line) in enumerate(fr):
        s = idx.enclosing(path, line)
        if s is None:
            continue
        resolved += 1
        innermost = i == len(fr) - 1
        offer(s, S_INNERMOST if innermost else S_FRAME - (len(fr) - 1 - i),
              "raised here" if innermost else f"traceback frame, line {line}", line)
    if traceback and not resolved:
        notes.append("no traceback frame landed in an indexed span")

    # The function called on a failing line is the code under test. On humanize #354 the failure was
    # an assertion inside the test, so the raising frame was the test itself and `fractional` came in
    # only as an ordinary callee -- then lost the budget to a smaller function two calls away.
    for path, line in fr:
        for name in sorted(_failing_line_calls(idx, path, line)):
            defs = [d for d in idx.by_name.get(name, []) if d.kind in ("function", "method")]
            if 0 < len(defs) <= MAX_DEFS_PER_NAME:
                for d in defs:
                    if d.path != path or not (d.start <= line <= d.end):
                        offer(d, S_FAILLINE, "called on the failing line")

    if traceback:  # import errors name the module to look in (promoted 2026-11-29, results/13)
        for path in _import_error_targets(traceback, idx):
            for h in idx.by_path.get(path, []):
                if h.kind in ("imports", "module"):
                    offer(h, S_FRAME, "named in an import error")

    seeds = [v[2] for v in scored.values()]
    if not seeds:
        return Context("", [], [], budget, 0, False, "; ".join(notes) or "no node id and no traceback given")

    # Expand: callees one and two hops out, plus the import block of each seed's file.
    def callees(spans: list[Span]) -> list[tuple[Span, str]]:
        out = []
        for s in spans:
            for name in sorted(s.calls):
                defs = idx.by_name.get(name, [])
                if 0 < len(defs) <= MAX_DEFS_PER_NAME:
                    out += [(d, s.short) for d in defs if d.key != s.key]
        return out

    hop1 = callees(seeds)
    for d, by in hop1:
        offer(d, S_CALLEE, f"called by {by}")
    for d, by in callees([d for d, _ in hop1]):
        offer(d, S_CALLEE2, f"called by {by}, two hops")
    for s in seeds:
        for h in idx.by_path.get(s.path, []):
            if h.kind == "imports":
                offer(h, S_HEADER, "imports of a seed file")
            elif h.kind == "module":
                offer(h, S_HEADER - 5, "module code of a seed file")
        # A method's class header carries the bases and attributes the method relies on.
        if s.kind == "method":
            for c in idx.by_name.get(s.name.split(".")[0], []):
                if c.kind == "class" and c.path == s.path:
                    offer(c, S_HEADER, f"class of {s.short}")

    # Pack greedily, best first; ties broken by position so the result is deterministic.
    order = sorted(scored.values(), key=lambda v: (-v[0], v[2].path, v[2].start))
    chosen: list[Chosen] = []
    dropped: list[tuple[str, str]] = []
    dropped_spans: list[Span] = []
    used = 0
    readonly_used = 0  # tokens spent on test spans, all of them together
    # Lazy: the context package stays importable on its own.
    from pca.agent.features import enabled as _feature_on
    zoom = _feature_on("zoom-signatures")
    full_budget = budget
    if zoom:  # the spans pack into the rest; the signatures get the reserve plus whatever the spans left
        budget = full_budget - int(full_budget * ZOOM_RESERVE)
    for score, why, s, focus in order:
        folded = elide(s)
        shown, swhy = (folded, why + ", docstring folded") if folded is not None else (s.text, why)
        cost = count(_chunk(s.path, s.start, s.end, s.name, swhy, shown))
        # The share is for ALL read-only spans together, not per test: three failing tests at a
        # quarter each took three quarters of 4,096 tokens on humanize 0f5d294 and pushed out the
        # helpers the fix edits (results/12).
        cap = int(budget * READONLY_SHARE) - readonly_used
        is_test = bool(TEST_PATH.search(s.path))
        if focus is None and is_test and cost > cap:
            focus = s.end  # no traceback line: a test's assertion is usually its last line
        if focus is not None and is_test and cost > cap and cap < budget - used:
            # Read-only and large: go straight to the window, sized to the cap rather than to
            # whatever budget is left -- the room it leaves is for the code under test.
            wwhy = why + ", windowed"
            frame = count(_chunk(s.path, s.start, s.end, s.name, wwhy, "")) + 1
            w = _window(s, focus, cap - frame, count)
            if w is not None:
                text, a, b = w
                tok = count(_chunk(s.path, a, b, s.name, wwhy, text))
                chosen.append(Chosen(s, score, wwhy, text, a, b, tok, truncated=True))
                used += tok
                readonly_used += tok
                continue
        if is_test and cost > max(cap, 0) and chosen:
            # Over the read-only share and too small to window usefully: its failing cases are in
            # the FAILING section already. The first test chosen always gets in, so the model sees
            # how the code under test is called.
            dropped.append((_label(s), "read-only share spent"))
            continue
        if used + cost <= budget:
            chosen.append(Chosen(s, score, swhy, shown, s.start, s.end, cost, elided=folded is not None))
            used += cost
            readonly_used += cost if is_test else 0
            continue
        if score >= S_FRAME and focus is not None:
            wwhy = why + ", windowed"
            # Header and separator cost, charged before the window is sized.
            frame = count(_chunk(s.path, s.start, s.end, s.name, wwhy, "")) + 1
            w = _window(s, focus, budget - used - frame, count)
            if w is not None:
                text, a, b = w
                tok = count(_chunk(s.path, a, b, s.name, wwhy, text))
                if used + tok <= budget:
                    chosen.append(Chosen(s, score, wwhy, text, a, b, tok, truncated=True))
                    used += tok
                    continue
        dropped.append((_label(s), "budget"))
        dropped_spans.append(s)

    chosen.sort(key=lambda c: (c.span.path, c.start))
    # Ids are 1-based in render order; the loop's edit format refers to spans by them.
    text = "".join(_chunk(c.span.path, c.start, c.end, c.span.name, c.why, c.text, i)
                   for i, c in enumerate(chosen, 1))
    signatures: list[str] = []
    budget = full_budget
    if zoom:
        cands = [d for d in dropped_spans if d.kind in ("function", "method") and not TEST_PATH.search(d.path)]
        if cands:
            section = "SIGNATURES (read-only: these exist but are not shown in full; you cannot edit them here):\n"
            lines: list[str] = []
            for d in cands:
                line = signature_line(d)
                if count(text + section + "".join(x + "\n" for x in lines) + line + "\n" + "\n") > budget:
                    break
                lines.append(line)
            if lines:
                text = text + section + "".join(x + "\n" for x in lines) + "\n"
                signatures = lines
    total = count(text)
    # Asserted, not assumed: per-span counts are summed before the join, and a counter that is
    # not additive (a real tokenizer merging across a boundary) could push the render over. An
    # overflow here would be truncated silently by the model server, so it is an error instead.
    if total > budget:
        raise ValueError(f"rendered context is {total} tokens, over the {budget} budget")
    seeded = any(c.score >= S_FRAME for c in chosen)
    if not seeded:
        notes.append("every seed was too large to fit even as a window")
    return Context(text, chosen, dropped, budget, total, seeded, "; ".join(notes), signatures)
