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

import inspect
import math
import os
import posixpath
import re
import shutil
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field

from pca.lang import Adapter, for_name, for_repo, to_repo
from pca.sandbox.verify import IGNORE, TEST_PATH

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
# Rust, a binary-only crate driven from tests/ (fd): its `main`/`run`, its clap struct(s) and the src/
# spans holding a string the failing test passes. Between imports (40) and callees (50), because they
# are evidence by kind, not by a call path; one above (46) for a flag a clap struct declares. The callees
# of `main`/`run`: 43 in main.rs or a clap struct's file, 41 elsewhere, both above imports (40).
S_ENTRY = 45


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
    lang: str = "python"  # the language adapter whose syntax module parses this index's files
    # path -> the relative specifiers the file imports ('../src/a'). Filled only for a language whose
    # syntax module has `relative_imports` (TypeScript/JavaScript); always empty for Python.
    imports: dict[str, tuple[str, ...]] = field(default_factory=dict)

    def add(self, s: Span) -> None:
        self.spans.append(s)
        self.by_path.setdefault(s.path, []).append(s)
        if s.kind not in ("imports", "module"):
            self.by_name.setdefault(s.short, []).append(s)

    def alias(self, name: str, s: Span) -> None:
        """Make `s` findable under `name` too: `Utils.w = wrapper` puts wrapper's span in by_name['w'].
        TS/JS only (index_source); the span keeps its own name, and is listed under `name` once."""
        found = self.by_name.setdefault(name, [])
        if all(d.key != s.key for d in found):
            found.append(s)

    def enclosing(self, path: str, line: int) -> Span | None:
        """The innermost function/method span covering `line`, else the class, else None."""
        best = None
        for s in self.by_path.get(path, []):
            if s.kind != "imports" and s.start <= line <= s.end and (best is None or s.end - s.start < best.end - best.start):
                best = s
        return best


def index_source(path: str, src: bytes, idx: Index) -> None:
    """Add one file's spans to `idx`, parsed by the syntax module of the index's language."""
    syntax = for_name(idx.lang).syntax()
    found, had_error = syntax.spans(path, src)
    if had_error:
        idx.parse_errors.append(path)
    for s in found:
        idx.add(s)
    relative = getattr(syntax, "relative_imports", None) if idx.lang != "python" else None
    if relative is not None and (specs := relative(path, src)):
        idx.imports[path] = specs
    alias = getattr(syntax, "aliases", None) if idx.lang != "python" else None
    if alias is not None:
        functions = {s.name: s for s in found if s.kind == "function"}
        for prop, ident in alias(path, src):
            if ident in functions:
                idx.alias(prop, functions[ident])


def index(repo: str, overlay: dict[str, str] | None = None) -> Index:
    """Parse every source file of the repository's language, skipping what verify() would not copy.

    The language is the adapter `for_repo` detects; only files its `is_source` accepts are read.
    A non-Python adapter's `ignore` directories (node_modules, target) are pruned as well; Python's
    are already in IGNORE, so a Python repository indexes exactly the files it always did.

    `overlay` maps repo-relative paths to replacement text: the loop's best patch so far. Those
    files are indexed as they would read with the patch applied, so the next attempt sees -- and
    edits -- the improved code, while the repository itself is never written.
    """
    overlay = overlay or {}
    root = os.path.abspath(repo)
    adapter = for_repo(root)
    idx = Index(root, lang=adapter.name)
    extra = shutil.ignore_patterns(*adapter.ignore) if adapter.name != "python" else None
    for dirpath, dirnames, filenames in os.walk(root):
        ignored = IGNORE(dirpath, dirnames + filenames)
        if extra is not None:
            ignored |= extra(dirpath, dirnames)
        dirnames[:] = sorted(d for d in dirnames if d not in ignored)
        for fn in sorted(filenames):
            if fn in ignored:
                continue
            full = os.path.join(dirpath, fn)
            rel = os.path.relpath(full, root).replace(os.sep, "/")
            if not adapter.is_source(rel):
                continue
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
        if adapter.is_source(rel) and rel not in seen and not os.path.exists(os.path.join(root, rel)):
            index_source(rel, overlay[rel].encode(), idx)
    return idx


# ---------------------------------------------------------------------------------------------
# Seeds: evidence from the failure.
# ---------------------------------------------------------------------------------------------

def frames(traceback: str, repo: str) -> list[tuple[str, int]]:
    """Traceback frames inside `repo`, outermost first, as (repo-relative path, line).

    Frames in the stdlib, site-packages or a scratch copy's absolute path are mapped back where
    they can be (verify() runs in a copy, so its paths are not the repo's) and dropped otherwise.
    Reading the traceback is the repository's language adapter's job (`Adapter.frames`).
    """
    return for_repo(repo).frames(traceback, repo)


def span_for_nodeid(idx: Index, nodeid: str) -> Span | None:
    """The span a test node id names, e.g. pytest's `path::Class::test[param]` → `Class.test` in `path`."""
    adapter = for_name(idx.lang)
    span_ref: Callable[..., tuple[str, str] | None] = adapter.span_ref
    if "repo" in inspect.signature(span_ref).parameters:
        ref = span_ref(nodeid, repo=idx.root)  # an adapter that maps module paths through the disk
    else:
        ref = span_ref(nodeid)
    if ref is None:
        return None
    path, name = ref
    candidates = idx.by_path.get(path, [])
    for s in candidates:
        if s.name == name:
            return s
    # A table test (`it.each`) is indexed under its template title ("emits %s") while the runner
    # reports the expanded one ("emits a</b "). Only an adapter that can match the two has
    # `title_matches`; Python and Rust do not, so their lookups end here as before.
    matches: Callable[[str, str], bool] | None = getattr(adapter, "title_matches", None)
    if matches is None:
        return None
    return next((s for s in candidates if s.kind == "test" and matches(s.name, name)), None)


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


# The info string of each shown span's code fence, by the index's language: the model answers in the
# fence it is shown. A language not listed keeps "python", the only fence before phase 8.
FENCE_TAGS = {"python": "python", "typescript": "ts", "rust": "rust"}


def fence_for(lang: str | Adapter) -> str:
    """The fence tag for a language name or an adapter: "ts", "rust", else "python". pca.agent.edits and
    pca.agent.loop ask the model to answer in it, so the one table here serves the prompt and the context."""
    return FENCE_TAGS.get(lang if isinstance(lang, str) else lang.name, "python")


def _chunk(path: str, start: int, end: int, name: str, why: str, text: str, n: int = 0,
           lang: str = "python") -> str:
    """Exactly what one span renders as. Budgeting counts this string and nothing else, so the
    cost charged and the text sent cannot drift apart. Fenced, because the model is asked to
    answer in fences and imitates what it is shown."""
    # A span that itself contains ``` (a docstring's code example) gets a longer fence, so the
    # block it sits in stays unambiguous to the model and to parse_edits (CommonMark rule).
    longest = max((len(m) for m in re.findall(r"`{3,}", text)), default=2)
    fence = "`" * max(3, longest + 1)
    return _header(path, start, end, name, why, n) + f"{fence}{fence_for(lang)}\n" + text.rstrip("\n") + f"\n{fence}\n\n"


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


def _module_files(dotted: str, idx: Index) -> list[str]:
    """Indexed files a dotted module name can be, in the language adapter's candidate order."""
    return [c for c in for_name(idx.lang).module_files(dotted) if c in idx.by_path]


def _imported_files(idx: Index, path: str) -> list[str]:
    """Indexed files `path` imports by a relative specifier: each specifier joined to `path`'s directory
    and resolved by the adapter's `module_files` to its first indexed candidate. One that leaves the
    repository resolves to nothing."""
    out: list[str] = []
    for spec in idx.imports.get(path, ()):
        rel = posixpath.normpath(posixpath.join(posixpath.dirname(path), spec))
        if rel in (".", "..") or rel.startswith("../"):
            continue
        for c in _module_files("./" + rel, idx)[:1]:
            if c != path and c not in out:
                out.append(c)
    return out


def _import_error_targets(traceback: str, idx: Index) -> list[str]:
    """Repo files an import error points at: the module a name was missing from, or the package a
    missing module would live in (feature `import-seeds`).

    The adapter extracts the names, in order: a name its `is_source` accepts is a file path the
    error printed (mapped into the repository); any other is a dotted module name, resolved
    through `_module_files`. Duplicates are dropped, first occurrence kept.
    """
    adapter = for_name(idx.lang)
    out: list[str] = []
    for name in adapter.import_error_modules(traceback):
        if adapter.is_source(name):
            rel = to_repo(name, idx.root)
            cands = [rel] if rel else []
        else:
            cands = _module_files(name, idx)
        out += [c for c in cands if c not in out]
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

    # Rust: an integration test cannot import a binary-only crate's items, so no call from that
    # package's tests/ reaches its src/ (fd: `.push()` on a Vec resolved to OutputBuffer.push).
    package: Callable[[str, str], str | None] | None = (
        getattr(for_name(idx.lang).syntax(), "binary_package", None) if idx.lang != "python" else None)
    bin_of: dict[str, str | None] = {}  # path -> its binary-only package, computed once per path

    def binary_pkg(path: str) -> str | None:
        if package is None:
            return None
        if path not in bin_of:
            bin_of[path] = package(path, idx.root)
        return bin_of[path]

    def unreachable(caller: str, target: str) -> bool:
        pkg = binary_pkg(caller)
        return pkg is not None and target.startswith(pkg + "src/")

    # The function called on a failing line is the code under test. On humanize #354 the failure was
    # an assertion inside the test, so the raising frame was the test itself and `fractional` came in
    # only as an ordinary callee -- then lost the budget to a smaller function two calls away.
    for path, line in fr:
        for name in sorted(_failing_line_calls(idx, path, line)):
            defs = [d for d in idx.by_name.get(name, []) if d.kind in ("function", "method")]
            if 0 < len(defs) <= MAX_DEFS_PER_NAME:
                for d in defs:
                    if (d.path != path or not (d.start <= line <= d.end)) and not unreachable(path, d.path):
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
    not_python = idx.lang != "python"
    imported: dict[str, set[str]] = {}  # path -> the files it imports (TS/JS), computed once per path

    def callees(spans: list[Span]) -> list[tuple[Span, str]]:
        out = []
        for s in spans:
            for name in sorted(s.calls):
                defs = idx.by_name.get(name, [])
                if package is not None and binary_pkg(s.path) is not None:
                    defs = [d for d in defs if not unreachable(s.path, d.path)]
                if not_python:
                    # A test's title is not a name code calls ("... in proto.tz" has short "tz"). And a
                    # name defined too often (`startOf` in five dayjs plugins) is narrowed to the files
                    # the caller's file imports: the test that imports the timezone plugin means its one.
                    defs = [d for d in defs if d.kind != "test"]
                    if len(defs) > MAX_DEFS_PER_NAME:
                        if s.path not in imported:
                            imported[s.path] = set(_imported_files(idx, s.path))
                        defs = [d for d in defs if d.path in imported[s.path]]
                if 0 < len(defs) <= MAX_DEFS_PER_NAME:
                    out += [(d, s.short) for d in defs if d.key != s.key]
        return out

    hop1 = callees(seeds)
    for d, by in hop1:
        offer(d, S_CALLEE, f"called by {by}")
    for d, by in callees([d for d, _ in hop1]):
        offer(d, S_CALLEE2, f"called by {by}, two hops")
    # TS/JS: a file whose functions a seed calls shows those functions, so its module code ranks below
    # every two-hop callee (cheerio d44af0f: attributes.ts's <module> runs at 35 pushed out `setProp`).
    # A file imported for its data (a dayjs locale table) has no such function and keeps S_HEADER - 5.
    called_in = {d.path for d, _ in hop1 if d.kind in ("function", "method")} if not_python else set()

    def module_score(path: str) -> int:
        return S_CALLEE2 - 5 if path in called_in else S_HEADER - 5

    # Rust: a test under tests/ that drives a binary-only crate reaches no src/ span by a call, so the
    # binary's entry, its command line and the spans holding the test's strings are offered instead.
    entry: list[Span] = []
    if package is not None:
        syntax = for_name(idx.lang).syntax()
        for pkg in sorted({p for s in seeds if (p := binary_pkg(s.path)) is not None}):
            src = [s for path, ss in sorted(idx.by_path.items()) if path.startswith(pkg + "src/") for s in ss]
            for s in idx.by_path.get(pkg + "src/main.rs", []):
                if s.kind == "function" and s.name in ("main", "run"):
                    offer(s, S_ENTRY, "entry of the binary the test runs")
                    entry.append(s)
            for s in src:
                if s.kind == "class" and syntax.is_cli_struct(s.text):
                    offer(s, S_ENTRY, "command line of the binary the test runs")
                    entry.append(s)
            strings = syntax.test_strings(t.text) if t is not None and binary_pkg(t.path) == pkg else []
            for s in src:
                if s.kind == "imports":
                    continue
                for v in strings:
                    if hit := syntax.string_match(v, s.text):
                        offer(s, S_ENTRY + (hit == 2), f"holds {v!r}, which the test passes")
                        break
        # Callees in the entry's own file first: `run`'s helpers live in main.rs, while a method call
        # resolved by its short name (`.parse()`, `.is_empty()`) lands anywhere in the crate.
        entry_paths = {s.path for s in entry}
        hop = callees([s for s in entry if s.kind == "function"])
        for d, by in hop:
            offer(d, S_ENTRY - 2 if d.path in entry_paths else S_ENTRY - 4, f"called by {by}")
        for d, by in callees([d for d, _ in hop]):
            offer(d, S_CALLEE2, f"called by {by}, two hops")

    for s in seeds + entry:
        for h in idx.by_path.get(s.path, []):
            if h.kind == "imports":
                offer(h, S_HEADER, "imports of a seed file")
            elif h.kind == "module":
                offer(h, module_score(h.path), "module code of a seed file")
        # A method's class header carries the bases and attributes the method relies on.
        if s.kind == "method":
            for c in idx.by_name.get(s.name.split(".")[0], []):
                if c.kind == "class" and c.path == s.path:
                    offer(c, S_HEADER, f"class of {s.short}")
    # TS/JS only: a test reaches a locale table or a plugin by importing it (`import '../src/locale/ar'`),
    # not by calling a name, so the module code of every file a seed's file imports is offered too.
    if not_python:
        for path in sorted({s.path for s in seeds}):
            for target in _imported_files(idx, path):
                for h in idx.by_path.get(target, []):
                    if h.kind == "module":
                        offer(h, module_score(h.path), "module code of a file a seed imports")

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
    # TS/JS spans nest (`proto.tz = function` inside its plugin's <module> span); two overlapping
    # editable spans would make the patch builder refuse the pair ("EDIT a and EDIT b overlap").
    for score, why, s, focus in order:
        inside: list[Chosen] = []  # whole chosen spans `s` contains: it replaces them if it fits
        if not_python:
            over = [c for c in chosen if c.span.path == s.path and not c.truncated
                    and c.span.start <= s.end and s.start <= c.span.end]
            outer = [c for c in over if not (s.start <= c.span.start and c.span.end <= s.end)]
            if outer:
                inner = all(c.span.start <= s.start and s.end <= c.span.end for c in outer)
                dropped.append((_label(s), "inside a chosen span" if inner else "overlaps a chosen span"))
                continue
            inside = over
        folded = elide(s)
        shown, swhy = (folded, why + ", docstring folded") if folded is not None else (s.text, why)
        cost = count(_chunk(s.path, s.start, s.end, s.name, swhy, shown, lang=idx.lang))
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
            frame = count(_chunk(s.path, s.start, s.end, s.name, wwhy, "", lang=idx.lang)) + 1
            w = _window(s, focus, cap - frame, count)
            if w is not None:
                text, a, b = w
                tok = count(_chunk(s.path, a, b, s.name, wwhy, text, lang=idx.lang))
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
        freed = sum(c.tokens for c in inside)
        if used - freed + cost <= budget:
            if inside:
                gone = {id(c) for c in inside}
                chosen = [c for c in chosen if id(c) not in gone]
                used -= freed
                readonly_used -= sum(c.tokens for c in inside if TEST_PATH.search(c.span.path))
                dropped += [(_label(c.span), "inside a chosen span") for c in inside]
            chosen.append(Chosen(s, score, swhy, shown, s.start, s.end, cost, elided=folded is not None))
            used += cost
            readonly_used += cost if is_test else 0
            continue
        if score >= S_FRAME and focus is not None:
            wwhy = why + ", windowed"
            # Header and separator cost, charged before the window is sized.
            frame = count(_chunk(s.path, s.start, s.end, s.name, wwhy, "", lang=idx.lang)) + 1
            w = _window(s, focus, budget - used - frame, count)
            if w is not None:
                text, a, b = w
                tok = count(_chunk(s.path, a, b, s.name, wwhy, text, lang=idx.lang))
                if used + tok <= budget:
                    chosen.append(Chosen(s, score, wwhy, text, a, b, tok, truncated=True))
                    used += tok
                    continue
        dropped.append((_label(s), "budget"))
        dropped_spans.append(s)

    chosen.sort(key=lambda c: (c.span.path, c.start))
    # Ids are 1-based in render order; the loop's edit format refers to spans by them.
    text = "".join(_chunk(c.span.path, c.start, c.end, c.span.name, c.why, c.text, i, lang=idx.lang)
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
