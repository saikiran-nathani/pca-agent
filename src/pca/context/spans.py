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
from typing import Any

from pca.lang import Adapter, for_name, for_repo, is_test_path, to_repo
from pca.sandbox.verify import IGNORE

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

# Parts: a span too big to show whole is shown as the editable parts holding its evidence.
# Evidence lines at most PART_GAP apart are one window, shown with PART_MARGIN lines either side.
PART_GAP = 20
PART_MARGIN = 3
# Imports follow: the reason an import block carries when packed right after its file's first edit.
FOLLOW_WHY = "imports of a file being edited"

# Scores. Seeds dominate, the innermost frame most of all; expansion decays per hop.
S_INNERMOST, S_FAILLINE, S_TEST, S_FRAME = 100, 97, 95, 90
S_HEADER, S_CALLEE, S_CALLEE2 = 40, 50, 20
# Rust, a binary-only crate driven from tests/ (fd): its `main`/`run`, its clap struct(s) and the src/
# spans holding a string the failing test passes. Between imports (40) and callees (50), because they
# are evidence by kind, not by a call path; one above (46) for a flag a clap struct declares. The callees
# of `main`/`run`: 43 in main.rs or a clap struct's file, 41 elsewhere, both above imports (40).
S_ENTRY = 45
# Member uses: the score floor of a non-test candidate that reads a member of a struct or enum the
# failing test's flags name (`opts.hidden`, `hidden:`). Above every callee (50), below every seed (90 and up).
S_USES = 60
# Member uses and parts: a reader lifted to S_USES whose whole cost exceeds this share of
# the budget is shown as the parts around its reading lines, even when it would fit whole. Measured on fd
# (2026-12-10): construct_config costs 1,704 tokens whole against 274 as parts, and Opts.from_matches (319) must
# stay whole; shares from 1/10 to 1/5 show both Opts items, 1/16 and 1/4 do not.
READER_SHARE = 0.125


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
    kind: str  # function | method | class | imports | module | test | part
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
        """The bare name code calls it by: 'Parser.parse' -> 'parse', a Rust inline module's
        'util::normalize' -> 'normalize'."""
        return self.name.rsplit(".", 1)[-1].rsplit("::", 1)[-1]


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
    # A parametrised Rust test's id carries its case name (`tests/t.rs::test_x::a` names `test_x`),
    # so trailing `::` segments are stripped and a span carrying `#[test_case(` is accepted.
    parametrised: Callable[[str], bool] | None = (
        getattr(adapter.syntax(), "is_parametrised", None) if idx.lang != "python" else None)
    if parametrised is not None:
        segs = name.split("::")
        for i in range(len(segs) - 1, 0, -1):
            base = "::".join(segs[:i])
            found = next((s for s in candidates if s.name == base and parametrised(s.text)), None)
            if found is not None:
                return found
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
    part: bool = False  # a piece of `owner` shown editable; `span` is the piece itself
    owner: Span | None = None  # the span a part was cut from; None for every other Chosen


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


def in_tests(idx: Index, path: str) -> bool:
    """Is `path` a test file in this index's language? pca.lang.is_test_path, the one rule."""
    return is_test_path(path, idx.lang)


def _path_quals(text: str, name: str) -> list[str]:
    """The module paths `text` calls `name` through: 'util::normalize(' -> ['util'],
    'crate::a::b::normalize::<T>(' -> ['crate::a::b']. In first-seen order, without repeats."""
    pat = rf"((?:[A-Za-z_]\w*::)+){re.escape(name)}\s*(?:::\s*<[^>]*>\s*)?\("
    return list(dict.fromkeys(m.group(1)[:-2] for m in re.finditer(pat, text)))


def path_narrowed(idx: Index, caller_text: str, name: str, defs: list[Span]) -> list[Span]:
    """Rust: of `defs` (definitions of `name`), those in a module that a path call in `caller_text` names
    (`util::normalize(`): top-level in a file module the adapter maps the path to (src/util.rs,
    src/util/mod.rs, also under a workspace member's src/), or inside an inline `mod util`. [] for any other
    language, or when no path call names a module holding one of `defs`: the caller then keeps its old rule."""
    if idx.lang != "rust":
        return []
    adapter = for_name(idx.lang)
    out: list[Span] = []
    for q in _path_quals(caller_text, name):
        segs = [p for p in q.split("::") if p not in ("crate", "self", "super")]
        if not segs:
            continue
        files = adapter.module_files("::".join(segs))[:2]  # deepest first: src/a/b.rs, src/a/b/mod.rs
        inline = f"{segs[-1]}::{name}"
        for d in defs:
            in_file = d.name == name and any(d.path == f or d.path.endswith("/" + f) for f in files)
            in_mod = d.name == inline or d.name.endswith("::" + inline)
            if (in_file or in_mod) and d not in out:
                out.append(d)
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


def physical_lines(text: str) -> list[str]:
    """The lines of `text` split only at line feeds, each keeping its line feed (the last line keeps
    none when `text` does not end in one), with no empty piece after a final line feed; "" gives [].
    This is how tree-sitter counts rows. `str.splitlines` also splits at carriage returns, U+000B,
    U+000C, U+001C to U+001E, U+0085, U+2028 and U+2029, so its indexes drift from the rows that
    `rust_syntax.parts` reports."""
    pieces = text.split("\n")
    out = [p + "\n" for p in pieces[:-1]]
    if pieces[-1]:
        out.append(pieces[-1])
    return out



def part_evidence(s: Span, units: list[tuple[int, int, str]], frame_lines: Iterable[int],
                  strings: list[str], syntax: Any = None) -> list[tuple[int, int, int, int, str]]:
    """Parts: the pieces of `s` holding evidence, best first, as (a, b, lo, hi, name): show
    file lines a..b; lo..hi is the piece with no margin (equal to a..b for a member unit).

    Evidence is each line of `frame_lines` inside `s`, and each of `strings` that `syntax.string_match`es
    with the clap status of `s` itself (`cli=syntax.is_cli_struct(s.text)`). With member `units`
    (rust_syntax.parts) a piece is one whole unit, attributes and docs included, named `<s.name>.<member>`;
    lines outside every unit are not evidence. Without units a piece is a window: evidence lines at most
    PART_GAP apart are one cluster lo..hi, shown widened by PART_MARGIN lines and clamped to `s`, named
    `s.name`. Order: a match of 2 first, then a frame line, then a match of 1; ties in file order. No
    evidence gives []. Cost: one string_match per string on the whole text, and only if that hits, one per
    string per unit or line: linear in the bytes inspected times len(strings)."""
    lines = physical_lines(s.text)
    frames = {ln for ln in frame_lines if s.start <= ln <= s.end}
    use = syntax is not None and bool(strings)
    cli = use and syntax.is_cli_struct(s.text)

    def hit(text: str) -> int:
        best = 0
        for v in strings:
            best = max(best, syntax.string_match(v, text, cli=cli))
            if best == 2:
                break
        return best

    matched = use and hit(s.text) > 0
    ranked: list[tuple[int, int, int, int, int, str]] = []  # (priority, a, b, lo, hi, name)
    if units:
        for a, b, member in units:
            h = hit("".join(lines[a - s.start:b - s.start + 1])) if matched else 0
            framed = any(a <= ln <= b for ln in frames)
            prio = 0 if h == 2 else 1 if framed else 2 if h == 1 else None
            if prio is not None:
                ranked.append((prio, a, b, a, b, f"{s.name}.{member}"))
    else:
        ev = dict.fromkeys(frames, 1)  # line -> priority
        if matched:
            for i, text in enumerate(lines):
                if h := hit(text):
                    ev[s.start + i] = min(ev.get(s.start + i, 2), 0 if h == 2 else 2)
        clusters: list[list[int]] = []
        for ln in sorted(ev):
            if clusters and ln - clusters[-1][-1] <= PART_GAP:
                clusters[-1].append(ln)
            else:
                clusters.append([ln])
        for cl in clusters:
            lo, hi = cl[0], cl[-1]
            ranked.append((min(ev[ln] for ln in cl), max(s.start, lo - PART_MARGIN),
                           min(s.end, hi + PART_MARGIN), lo, hi, s.name))
    ranked.sort(key=lambda r: (r[0], r[1]))
    return [(a, b, lo, hi, name) for _, a, b, lo, hi, name in ranked]


def evidence_members(cands: Iterable[Span], strings: list[str], syntax: Any,
                     cache: dict[tuple[str, int], list[tuple[int, int, str]]] | None = None,
                     ) -> tuple[list[str], set[tuple[str, int]]]:
    """Member uses: M, the sorted member names of the struct and enum spans in `cands` whose member
    unit (`syntax.parts`) `syntax.string_match`es one of `strings` with score 2 under the owner's clap status
    (`cli=syntax.is_cli_struct(s.text)`), and the keys of the spans they came from. A unit named 'a+b'
    (members sharing a line) gives both names. The whole text is matched first; its units only on a 2.
    `cache`, when given, maps an owner span's key to its units: a key already in it is not parsed again,
    and every owner parsed here is stored in it."""
    names: set[str] = set()
    owners: set[tuple[str, int]] = set()
    if not strings:
        return [], owners
    for s in cands:
        if s.kind != "class":
            continue
        cli = syntax.is_cli_struct(s.text)
        if not any(syntax.string_match(v, s.text, cli=cli) == 2 for v in strings):
            continue
        lines = physical_lines(s.text)
        units = cache.get(s.key) if cache is not None else None
        if units is None:
            units = syntax.parts(s.text, s.start)
            if cache is not None:
                cache[s.key] = units
        for a, b, member in units:
            unit = "".join(lines[a - s.start:b - s.start + 1])
            if any(syntax.string_match(v, unit, cli=cli) == 2 for v in strings):
                names.update(member.split("+"))
                owners.add(s.key)
    return sorted(names), owners


def member_pattern(names: Iterable[str]) -> re.Pattern[str] | None:
    """Member uses: one compiled alternation matching a read of any of `names`: `.name` not followed
    by an identifier character, or `name:` (not `name::`) not preceded by an identifier character or a dot.
    Names are escaped and tried longest first. None for no names."""
    alt = "|".join(re.escape(n) for n in sorted(set(names), key=lambda n: (-len(n), n)))
    if not alt:
        return None
    return re.compile(rf"\.(?:{alt})(?!\w)|(?<![\w.])(?:{alt})[ \t]*:(?!:)")


def member_lines(s: Span, pat: re.Pattern[str]) -> list[int]:
    """Member uses: the file lines of `s` where `pat` matches, ascending, each once. One scan; each
    line number is counted on from the previous match, so the cost is linear in the text at any hit count."""
    out: list[int] = []
    line, last = s.start, 0
    for m in pat.finditer(s.text):
        line += s.text.count("\n", last, m.start())
        last = m.start()
        if not out or out[-1] != line:
            out.append(line)
    return out


def build_context(
    idx: Index,
    *,
    nodeid: str = "",
    traceback: str = "",
    budget: int = 1024,
    count: Callable[[str], int] = estimate_tokens,
    extra_seeds: Iterable[tuple[str, int]] = (),
    on_decision: Callable[[int, tuple[str, int], str, int, int | None], None] | None = None,
) -> Context:
    """Choose and render spans for a failure, within `budget` tokens including headers.

    `on_decision`, if given, is called once per candidate in rank order with (rank from 1, span key,
    decision, tokens packed before it, its tokens or None if never costed); it changes nothing in the
    result. A candidate shown as parts is reported once, as
    'parts: K chosen, U units, owner B bytes' with the parts' tokens.
    An import block packed right after its file's first editable span or part
    is reported then, out of rank order, as 'whole, imports of a file being edited'.
    """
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

    frame_at: dict[tuple[str, int], list[int]] = {}  # span key -> its frame lines
    fr = frames(traceback, idx.root) + list(extra_seeds)
    resolved = 0
    for i, (path, line) in enumerate(fr):
        s = idx.enclosing(path, line)
        if s is None:
            continue
        resolved += 1
        frame_at.setdefault(s.key, []).append(line)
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
            if len(defs) > MAX_DEFS_PER_NAME and (here := idx.enclosing(path, line)) is not None:
                defs = path_narrowed(idx, here.text, name, defs) or defs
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
                    if len(defs) > MAX_DEFS_PER_NAME:  # Rust: `util::normalize(` names its module
                        defs = path_narrowed(idx, s.text, name, defs) or defs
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

    # Lazy: the context package stays importable on its own.
    from pca.agent.features import enabled as _feature_on
    # Member uses (Rust): a candidate that reads a member the failing test's flags name ranks at
    # least S_USES, keeping a higher score with its reason and focus; its reading lines are part evidence.
    uses_at: dict[tuple[str, int], list[int]] = {}  # span key -> its lines that read a member of M
    lifted: set[tuple[str, int]] = set()  # keys raised to S_USES by member uses
    # Owner span key -> its member units (syntax.parts), for this build only: each owner is parsed once.
    units_of: dict[tuple[str, int], list[tuple[int, int, str]]] = {}
    msyn: Any = for_name(idx.lang).syntax() if idx.lang != "python" else None
    if msyn is not None and t is not None and all(
            hasattr(msyn, f) for f in ("parts", "string_match", "is_cli_struct", "test_strings")):
        cands = [v[2] for v in scored.values() if not in_tests(idx, v[2].path)]
        members, owners = evidence_members(cands, msyn.test_strings(t.text), msyn, cache=units_of)
        pat = member_pattern(members)
        if pat is not None:
            for s in cands:
                if s.key in owners or s.kind not in ("function", "method") or not (hit := member_lines(s, pat)):
                    continue
                uses_at[s.key] = hit
                score, why, _, focus = scored[s.key]
                if score < S_USES:
                    scored[s.key] = (S_USES, f"reads a member the failing test names, line {hit[0]}", s, focus)
                    lifted.add(s.key)

    # Pack greedily, best first; ties broken by position so the result is deterministic.
    order = sorted(scored.values(), key=lambda v: (-v[0], v[2].path, v[2].start))
    chosen: list[Chosen] = []
    dropped: list[tuple[str, str]] = []
    dropped_spans: list[Span] = []
    used = 0
    readonly_used = 0  # tokens spent on test spans, all of them together
    zoom = _feature_on("zoom-signatures")
    psyn: Any = for_name(idx.lang).syntax() if idx.lang != "python" else None
    if psyn is not None and not all(
            hasattr(psyn, f) for f in ("parts", "string_match", "is_cli_struct", "test_strings")):
        psyn = None  # only Rust's syntax module has member units and test strings
    part_strings = psyn.test_strings(t.text) if psyn is not None and t is not None else []
    have_parts = False  # once a part is chosen, every language checks overlaps against it
    # Imports follow: path -> its import-block candidates as (rank, span), in rank order.
    imports_of: dict[str, list[tuple[int, Span]]] = {}
    for r, v in enumerate(order, 1):
        if v[2].kind == "imports":
            imports_of.setdefault(v[2].path, []).append((r, v[2]))
    followed: set[tuple[str, int]] = set()  # keys of import blocks packed by follow_imports
    full_budget = budget
    if zoom:  # the spans pack into the rest; the signatures get the reserve plus whatever the spans left
        budget = full_budget - int(full_budget * ZOOM_RESERVE)
    # TS/JS spans nest (`proto.tz = function` inside its plugin's <module> span); two overlapping
    # editable spans would make the patch builder refuse the pair ("EDIT a and EDIT b overlap").
    def decide(rank: int, s: Span, decision: str, before: int, tokens: int | None) -> None:
        if on_decision is not None:
            on_decision(rank, s.key, decision, before, tokens)

    def pick_parts(s: Span, score: int, why: str) -> tuple[list[Chosen], int]:
        """The parts of `s` that fit in what is left, best evidence first, and
        how many member units `s` has. ([], n) when `s` has no evidence or none of its parts fits."""
        units: list[tuple[int, int, str]] = []
        if psyn is not None and s.kind == "class":
            got = units_of.get(s.key)
            if got is None:
                got = units_of[s.key] = psyn.parts(s.text, s.start)
            units = got
        found = part_evidence(s, units, [*frame_at.get(s.key, ()), *uses_at.get(s.key, ())], part_strings, psyn)
        if not found:
            return [], len(units)
        lines = physical_lines(s.text)
        pwhy = f"{why}; part of {s.name} {s.start}-{s.end}, an EDIT replaces only these lines"
        out: list[Chosen] = []
        spent = 0
        for a, b, lo, hi, name in found:
            for x, y in dict.fromkeys(((a, b), (lo, hi))):  # with the margin, then without it
                if any(c.span.path == s.path and c.start <= y and x <= c.end for c in chosen + out):
                    continue
                text = "".join(lines[x - s.start:y - s.start + 1])
                tok = count(_chunk(s.path, x, y, name, pwhy, text, lang=idx.lang))
                if used + spent + tok <= budget:
                    out.append(Chosen(Span(s.path, "part", name, x, y, text), score, pwhy, text, x, y,
                                      tok, part=True, owner=s))
                    spent += tok
                    break
        return out, len(units)

    def follow_imports(path: str, now: int) -> None:
        """Pack `path`'s import blocks right after its first editable span or part
        (chosen at rank `now`), each whole if it fits; one that does not fit, overlaps a chosen span or was
        already decided stays at its own rank, as before."""
        nonlocal used
        for r, h in imports_of.pop(path, []):
            if r <= now or any(c.span.path == h.path and c.start <= h.end and h.start <= c.end for c in chosen):
                continue
            cost = count(_chunk(h.path, h.start, h.end, h.name, FOLLOW_WHY, h.text, lang=idx.lang))
            if used + cost > budget:
                continue
            before_h = used
            chosen.append(Chosen(h, scored[h.key][0], FOLLOW_WHY, h.text, h.start, h.end, cost))
            used += cost
            followed.add(h.key)
            decide(r, h, f"whole, {FOLLOW_WHY}", before_h, cost)

    for rank, (score, why, s, focus) in enumerate(order, 1):
        before = used
        if s.key in followed:
            continue  # packed by follow_imports, and reported then
        inside: list[Chosen] = []  # whole chosen spans `s` contains: it replaces them if it fits
        if not_python or have_parts:
            over = [c for c in chosen if c.span.path == s.path and not c.truncated
                    and c.span.start <= s.end and s.start <= c.span.end]
            outer = [c for c in over if not (s.start <= c.span.start and c.span.end <= s.end)]
            if outer:
                inner = all(c.span.start <= s.start and s.end <= c.span.end for c in outer)
                reason = "inside a chosen span" if inner else "overlaps a chosen span"
                dropped.append((_label(s), reason))
                decide(rank, s, "dropped: " + reason, before, None)
                continue
            inside = over
        folded = elide(s)
        shown, swhy = (folded, why + ", docstring folded") if folded is not None else (s.text, why)
        cost = count(_chunk(s.path, s.start, s.end, s.name, swhy, shown, lang=idx.lang))
        # A big lifted reader is shown as the parts around its reading
        # lines, even when it fits whole (READER_SHARE). A small one, or one with no part that fits, goes on below.
        if s.key in lifted and cost > int(budget * READER_SHARE):
            got, units = pick_parts(s, score, why)
            if got:
                chosen += got
                tok = sum(c.tokens for c in got)
                used += tok
                have_parts = True
                decide(rank, s, f"parts: {len(got)} chosen, {units} units, owner {len(s.text.encode())} bytes",
                       before, tok)
                if imports_of:
                    follow_imports(s.path, rank)
                continue
        # The share is for ALL read-only spans together, not per test: three failing tests at a
        # quarter each took three quarters of 4,096 tokens on humanize 0f5d294 and pushed out the
        # helpers the fix edits (results/12).
        cap = int(budget * READONLY_SHARE) - readonly_used
        is_test = in_tests(idx, s.path)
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
                decide(rank, s, "window", before, tok)
                continue
        if is_test and cost > max(cap, 0) and chosen:
            # Over the read-only share and too small to window usefully: its failing cases are in
            # the FAILING section already. The first test chosen always gets in, so the model sees
            # how the code under test is called.
            dropped.append((_label(s), "read-only share spent"))
            decide(rank, s, "dropped: read-only share spent", before, cost)
            continue
        freed = sum(c.tokens for c in inside)
        if used - freed + cost <= budget:
            if inside:
                gone = {id(c) for c in inside}
                chosen = [c for c in chosen if id(c) not in gone]
                used -= freed
                readonly_used -= sum(c.tokens for c in inside if in_tests(idx, c.span.path))
                dropped += [(_label(c.span), "inside a chosen span") for c in inside]
            chosen.append(Chosen(s, score, swhy, shown, s.start, s.end, cost, elided=folded is not None))
            used += cost
            readonly_used += cost if is_test else 0
            decide(rank, s, f"whole, replaced {len(inside)} contained" if inside else "whole", before, cost)
            if imports_of and not is_test and s.kind != "imports":
                follow_imports(s.path, rank)
            continue
        if not is_test:
            got, units = pick_parts(s, score, why)
            if got:
                chosen += got
                tok = sum(c.tokens for c in got)
                used += tok
                have_parts = True
                decide(rank, s, f"parts: {len(got)} chosen, {units} units, owner {len(s.text.encode())} bytes",
                       before, tok)
                if imports_of:
                    follow_imports(s.path, rank)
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
                    decide(rank, s, "window", before, tok)
                    continue
        dropped.append((_label(s), "budget"))
        dropped_spans.append(s)
        decide(rank, s, "dropped: budget", before, cost)

    chosen.sort(key=lambda c: (c.span.path, c.start))
    # Ids are 1-based in render order; the loop's edit format refers to spans by them.
    text = "".join(_chunk(c.span.path, c.start, c.end, c.span.name, c.why, c.text, i, lang=idx.lang)
                   for i, c in enumerate(chosen, 1))
    signatures: list[str] = []
    budget = full_budget
    if zoom:
        cands = [d for d in dropped_spans if d.kind in ("function", "method") and not in_tests(idx, d.path)]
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
