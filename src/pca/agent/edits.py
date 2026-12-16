"""From a model's answer to a unified diff. The model never writes a diff; PCA does.

**Why span rewrites, not diffs.** A unified diff needs exact hunk headers (`@@ -22,10 +22,11 @@`)
and exact context lines. A 1.5B model gets those wrong constantly, and a malformed diff costs a
whole container run to discover. So the contract the model sees is one it can actually hold:

    EDIT 3
    ```python
    <the complete new code for span [03]>
    ```

PCA maps span 3 back to its file and line range, splices the new text in, checks the result
parses, and only then builds the diff with `difflib`. Everything that can be checked on the host
is checked before the container is paid for: unknown span, partial (windowed) span, overlapping
edits, a file that changed since indexing, a syntax error.

**Indentation is repaired, not trusted.** Small models routinely dedent a method to column 0.
If the first line of the new text is indented differently from the span's, the whole block is
shifted by the difference — a fix for a predictable formatting slip, not for the model's logic.
"""

from __future__ import annotations

import difflib
import hashlib
import itertools
import os
import re
from dataclasses import dataclass, field

from pca.context.spans import ELIDED, Chosen, fence_for
from pca.lang import Adapter, UnsupportedLanguage, for_path, for_repo
from pca.lang.python import PYTHON

# "EDIT 3", "EDIT [03]", "### EDIT 3" -- or "CREATE path/to/new.py" -- on a line of its own; the
# fenced block follows. One scanner for both, so a block always ends at the next header of either kind.
_HEAD = re.compile(r"^[#*\s]*(?:EDIT\s*\[?0*(\d+)\]?|CREATE\s+([^\s`*]+))[^\n]*$", re.M)
_OPEN = re.compile(r"^[ \t]*(`{3,})[\w+-]*[ \t]*\n", re.M)

# The fence tag the model is asked to answer in is pca.context.spans.fence_for (one table for the context's
# fences and the prompt's wording); it is imported above, and pca.agent.loop imports it from here.


def _blocks(answer: str) -> list[tuple[str, str, str]]:
    """[(kind, target, code)] for every header followed by a fenced block; kind is EDIT or CREATE."""
    heads = list(_HEAD.finditer(answer))
    out = []
    for i, h in enumerate(heads):
        seg = answer[h.end(): heads[i + 1].start() if i + 1 < len(heads) else len(answer)]
        m = _OPEN.search(seg)
        if not m:
            continue
        body = seg[m.end():]
        n = len(m.group(1))
        close = re.search(rf"^ {{0,3}}`{{{n},}}[ \t]*$", body, re.M)
        if close:
            kind, target = ("EDIT", h.group(1)) if h.group(1) else ("CREATE", h.group(2))
            out.append((kind, target, body[: close.start()].rstrip("\n")))
    return out


def parse_creates(answer: str) -> list[tuple[str, str]]:
    """Every (repo-relative path, file content) a CREATE block asks for."""
    return [(target, code) for kind, target, code in _blocks(answer) if kind == "CREATE"]


def parse_edits(answer: str) -> list[tuple[int, str]]:
    """Every (span id, new code) pair in the answer, in order. Nothing found → [].

    **The closing fence follows CommonMark:** a line of only backticks, at least as long as the
    opening fence, indented at most 3 spaces. A fence *inside* the code -- a docstring's
    ```` ```pycon ```` example, indented with the function body -- does not end the block. The
    first version ended at the first ``` anywhere, which cut humanize's `intcomma` off inside its
    docstring and refused a correct answer four times as a syntax error (M0 gate, 2026-11-28).
    """
    return [(int(target), code) for kind, target, code in _blocks(answer) if kind == "EDIT"]


@dataclass
class PatchResult:
    ok: bool
    patch: str = ""   # unified diff against the ORIGINAL repository, all changes so far included
    detail: str = ""  # why it was refused; fed back to the model verbatim
    files: list[str] = field(default_factory=list)
    spans: list[int] = field(default_factory=list)
    # sha256 of each touched file in the ORIGINAL repository. Promotion (2.4) refuses unless the
    # repository still holds exactly these bytes, so what lands is what verify() measured.
    preimages: dict[str, str | None] = field(default_factory=dict)  # None: the file does not exist yet
    # The full new text of every file that differs from the original: the next overlay, if this
    # attempt becomes the best so far.
    after: dict[str, str] = field(default_factory=dict)
    retargeted: list[str] = field(default_factory=list)  # "EDIT 3 → 2 (total)", said in the transcript


def _indent(line: str) -> str:
    return line[: len(line) - len(line.lstrip())]


def _reindent(new: str, original: str) -> str:
    want = _indent(next((ln for ln in original.splitlines() if ln.strip()), ""))
    lines = new.splitlines()
    first = next((ln for ln in lines if ln.strip()), "")
    have = _indent(first)
    if have == want:
        return new
    out = []
    for ln in lines:
        if not ln.strip():
            out.append("")
        elif ln.startswith(have):
            out.append(want + ln[len(have):])
        else:  # less indented than the first line; leave it for the parser to judge
            out.append(ln)
    return "\n".join(out)


def _diff(path: str, before: str | None, after: str) -> str:
    """Unified diff; `before=None` is a new file, written with the /dev/null header git apply expects."""
    out = []
    for line in difflib.unified_diff((before or "").splitlines(keepends=True), after.splitlines(keepends=True),
                                     "/dev/null" if before is None else f"a/{path}", f"b/{path}"):
        out.append(line if line.endswith("\n") else line + "\n\\ No newline at end of file\n")
    return "".join(out)


def _repo_lang(repo: str) -> Adapter:
    """The repository's language adapter. A repository whose language has no registered adapter is
    edited by Python's rules, which is how every repository was edited before phase 8."""
    try:
        return for_repo(repo)
    except UnsupportedLanguage:
        return PYTHON


def _file_lang(path: str, lang: Adapter) -> Adapter | None:
    """The adapter whose syntax module checks `path`: the one its extension names, the repository's
    adapter first. None when no registered adapter claims the extension or the one that does has no
    syntax module: that file gets no syntax check, as a non-.py file got none before phase 8."""
    a = for_path(path, prefer=lang)
    return a if a is not None and a.syntax_module else None


# What a span's folded doc is called, by adapter name: the words pca.agent.loop's instructions use for
# the same marker (a test pins that they agree). Any other adapter's is Python's.
DOC_WORDS = {"typescript": "doc comment", "rust": "doc comment"}


def doc_word(lang: Adapter) -> str:
    """What a folded doc is called in `lang`: "doc comment" for TypeScript and Rust, else "docstring"."""
    return DOC_WORDS.get(lang.name, "docstring")


def _syntax_problem(text: str, path: str, a: Adapter | None) -> str:
    """Where `text` stops being valid in `a`'s language, or "" (always "" when `a` is None).
    CPython's compile() is Python's second check and runs only for Python files."""
    if a is None:
        return ""
    syn = a.syntax()
    return syn.syntax_error(text, path) or (syn.compile_error(text, path) if a is PYTHON else "")


def _editable(c: Chosen, lang: Adapter) -> bool:
    return not c.truncated and not lang.is_test_path(c.span.path)


def _retarget(n: int, code: str, chosen: list[Chosen], lang: Adapter) -> int:
    """Move an edit to the span whose name its code defines, when the label clearly disagrees.

    Small models get the number wrong and the code right: results/06 has the 1.5B model rewriting
    `def total(` under the label of span 3 (a test file's imports). Only when the code's def/class
    name matches exactly one editable span, and the labelled span is not that name, is the edit
    moved -- and the move is reported, never silent. The tests still decide whether it was right.

    A part (an editable piece of a span too big to show whole) is never moved from and never
    moved onto: its label names the lines the model was shown, and its code is a slice of a larger
    span, so a name that slice defines (a nested `fn other`) says nothing about which span the model
    meant.
    """
    labelled = chosen[n - 1] if 1 <= n <= len(chosen) else None
    if labelled is not None and labelled.part:
        return n
    path = labelled.span.path if labelled is not None else ""
    a = _file_lang(path, lang) if path else (lang if lang.syntax_module else None)
    name = a.syntax().defined_name(code, path) if a is not None else ""
    if not name:
        return n
    if labelled is not None and labelled.span.short == name:
        return n
    matches = [i for i, c in enumerate(chosen, 1)
               if not c.part and c.span.kind in ("function", "method", "class") and c.span.short == name
               and _editable(c, lang)]
    return matches[0] if len(matches) == 1 else n


def _drop_eol(text: str) -> str:
    """`text` without one terminal line ending (CRLF or LF): the one way a part's text may differ from its lines."""
    if text.endswith("\r\n"):
        return text[:-2]
    return text[:-1] if text.endswith("\n") else text


def _new_file_problem(repo: str, path: str, overlay: dict[str, str], lang: Adapter) -> str:
    norm = os.path.normpath(path).replace(os.sep, "/")
    if os.path.isabs(path) or norm.startswith("..") or norm != path.strip("/"):
        return "must be a plain path inside the repository"
    if not lang.is_source(norm):
        return "must be a Python file" if lang is PYTHON else f"must be a {lang.name} source file"
    if lang.is_test_path(norm):
        return "is a test file; tests are the oracle"
    full = os.path.realpath(os.path.join(repo, norm))
    if not full.startswith(os.path.realpath(repo) + os.sep):
        return "resolves outside the repository"
    if os.path.lexists(os.path.join(repo, norm)) and norm not in overlay:
        return "already exists; edit its spans instead"
    return ""


def build_patch(repo: str, chosen: list[Chosen], edits: list[tuple[int, str]],
                overlay: dict[str, str] | None = None, creates: list[tuple[str, str]] = (),
                base: dict[str, str] | None = None) -> PatchResult:
    """Turn span edits into one unified diff against `repo`, or say exactly why not.

    `overlay` is the loop's best patch so far (full file texts). Edits apply on top of it, and the
    diff returned is cumulative -- overlay plus this attempt -- against the original repository,
    with the original files' hashes as pre-images.

    One read per file per call (H5): each file is opened once, in bytes. The text a span is spliced into
    (when the overlay does not hold the file), the diff's base and the pre-image hash all come from that
    one read, so they can never disagree.

    `base` is the run's start manifest (pca.agent.snapshot.take). When it is given, every path this patch
    writes -- each edited or created file and every overlay file -- must still hold its start bytes, or
    still be absent when it was absent at the start. A path changed, created or deleted since the run
    started refuses the attempt, so the cumulative diff can never revert a change PCA did not make. Source
    files the patch does not touch are not checked here: promotion checks them through the receipt's base
    digest. `base=None` (a repository with no supported language, or a caller outside a run) skips this
    check; the one-read rule holds either way.
    """
    overlay = overlay or {}
    disk: dict[str, bytes | None] = {}  # each file's bytes, read once for this call; None: no such file

    def raw(path: str) -> bytes | None:
        # Bytes, decoded with .decode("utf-8"), keep \r\n as it is. Text mode would turn it into \n, so a
        # CRLF file never matched the index (which reads bytes) and every edit to it was refused as stale.
        if path not in disk:
            try:
                with open(os.path.join(repo, path), "rb") as fh:
                    disk[path] = fh.read()
            except FileNotFoundError:
                disk[path] = None
        return disk[path]

    def since_start(path: str) -> str:
        """Why `path` no longer holds its start bytes (changed, created or deleted since the run started),
        or "" when it does, or when there is no `base` to compare with."""
        if base is None:
            return ""
        now = raw(path)
        if now is None and path not in base:
            return ""
        if now is not None and hashlib.sha256(now).hexdigest() == base.get(path):
            return ""
        return (f"{path} changed since the run started; PCA will not patch over a change it did not make. "
                "Re-run pca fix.")

    lang = _repo_lang(repo)
    if not edits and not creates:
        return PatchResult(False, detail=f"no EDIT blocks found. Answer with EDIT <n> and a ```{fence_for(lang)} block.")

    by_file: dict[str, list[tuple[Chosen, str, int]]] = {}
    moved: list[str] = []
    seen: dict[int, str] = {}
    for n, code in edits:
        t = _retarget(n, code, chosen, lang)
        if t != n:
            moved.append(f"EDIT {n} → {t} ({chosen[t - 1].span.name})")
            n = t
        if not 1 <= n <= len(chosen):
            return PatchResult(False, detail=f"EDIT {n}: there is no span [{n:02d}] (spans are 1-{len(chosen)}).")
        c = chosen[n - 1]
        if lang.is_test_path(c.span.path):
            # verify() would restore it anyway; refusing here saves a container run and tells
            # the model why, instead of letting it watch its edit silently vanish. Checked before
            # "windowed": a large failing test is shown windowed, and qwen3 was told three times its
            # edit was "partial" when the real reason was that tests are the oracle (results/12).
            return PatchResult(False, detail=f"EDIT {n}: span [{n:02d}] is in a test file. Tests are the oracle; fix the code under test.")
        if c.truncated:
            return PatchResult(False, detail=f"EDIT {n}: span [{n:02d}] is shown partially (windowed) and cannot be rewritten.")
        if n in seen:
            if seen[n].strip() == code.strip():
                continue  # the same edit sent twice is unambiguous: apply it once (3 refusals in 66 attempts, results/13)
            return PatchResult(False, detail=f"EDIT {n} appears twice with different code. Send one EDIT per span.")
        seen[n] = code
        by_file.setdefault(c.span.path, []).append((c, code, n))

    ids: list[int] = []
    new_texts: dict[str, str] = {}
    changed = False
    for path, items in sorted(by_file.items()):
        if stale := since_start(path):
            return PatchResult(False, detail=stale)
        file_lang = _file_lang(path, lang)
        if path in overlay:
            before = overlay[path]
        else:
            data = raw(path)
            if data is None:
                return PatchResult(False, detail=f"{path} no longer exists; refusing a stale edit.")
            before = data.decode("utf-8")
        lines = before.splitlines(keepends=True)
        items.sort(key=lambda t: t[0].start)
        for (a, _, na), (b, _, nb) in itertools.pairwise(items):
            if b.start <= a.end:
                return PatchResult(False, detail=f"EDIT {na} and EDIT {nb} overlap in {path}.")
        # Splice bottom-up so earlier line numbers stay valid.
        for c, code, n in reversed(items):
            # A part's span.text is its original lines c.start..c.end (pca.context.spans.pick_parts), but a
            # part that ends on its owner's last line has no line ending there. So a part is compared exactly,
            # bar one terminal line ending: a space added to its last line is a change (P3). A whole span's
            # text is its node's bytes (pca.lang.*_syntax), without the last line's ending or trailing
            # whitespace, so a whole span is compared with trailing whitespace stripped on both sides.
            # A part is never elided, so the docstring restoration below is for whole spans only.
            current = "".join(lines[c.start - 1:c.end])
            if c.part:
                stale = _drop_eol(current) != _drop_eol(c.span.text)
            else:
                stale = current.rstrip() != c.span.text.rstrip()
            if stale:
                return PatchResult(False, detail=f"EDIT {n}: {path} changed since it was read; refusing a stale edit.")
            if not code.strip():
                new = ""  # an empty or blank EDIT deletes the span's lines and leaves no blank line (P4)
            else:
                new = _reindent(code, c.text if c.elided else c.span.text).rstrip("\n") + "\n"
            if c.elided and new:
                # The model saw the docstring folded to ELIDED. Put the original back; a rewrite
                # that dropped the marker would delete the docstring, so it is refused instead.
                a, b = c.span.doc
                if ELIDED in new:
                    new = new.replace(ELIDED, c.span.text[a:b], 1)
                elif file_lang is not None and not file_lang.syntax().defines(new, c.span.short, path):
                    pass  # the function itself is deleted or replaced: its docstring goes with it
                elif file_lang is not None and (
                    restored := file_lang.syntax().restore_docstring(new, c.span.text[a:b], path)
                ):
                    new = restored  # the marker was dropped: the original docstring goes back (results/13)
                else:
                    doc = doc_word(file_lang or lang)
                    return PatchResult(False, detail=f"EDIT {n}: span [{n:02d}] showed its {doc} as {ELIDED}. "
                                                     f"Keep that line exactly as it is; PCA restores the {doc}.")
            lines[c.start - 1:c.end] = new.splitlines(keepends=True)
            ids.append(n)
        after = "".join(lines)
        where = _syntax_problem(after, path, file_lang)
        if where:
            what = "Python" if file_lang is PYTHON or file_lang is None else f"{file_lang.name} syntax"
            return PatchResult(False, detail=f"the edited {path} does not parse ({where}). Rewrite the whole span, keeping valid {what}.")
        changed = changed or after != before
        new_texts[path] = after

    for path, code in creates:
        path = path.strip()
        problem = _new_file_problem(repo, path, overlay, lang)
        if problem:
            return PatchResult(False, detail=f"CREATE {path}: {problem}.")
        if stale := since_start(path):  # in the start and deleted since, or created by someone else since
            return PatchResult(False, detail=stale)
        text = code.rstrip("\n") + "\n"
        where = _syntax_problem(text, path, _file_lang(path, lang))
        if where:
            return PatchResult(False, detail=f"CREATE {path}: the new file does not parse ({where}).")
        changed = changed or overlay.get(path) != text
        new_texts[path] = text

    if not changed:
        return PatchResult(False, detail="the edits change nothing: the new code is identical to the code shown.")

    # Cumulative: everything the overlay already changed, plus this attempt, against the original.
    final = {**overlay, **new_texts}
    diffs, files, after_map, pre = [], [], {}, {}
    for path in sorted(final):
        if stale := since_start(path):  # an overlay file the user changed since an earlier attempt read it
            return PatchResult(False, detail=stale)
        data = raw(path)  # the same bytes the splice used: one read per file per call
        original = None if data is None else data.decode("utf-8")  # None: a file this patch creates
        if final[path] == original:
            continue
        diffs.append(_diff(path, original, final[path]))
        files.append(path)
        after_map[path] = final[path]
        # None: promotion checks it is still absent, and revert deletes it
        pre[path] = None if data is None else hashlib.sha256(data).hexdigest()
    if not diffs:
        return PatchResult(False, detail="the edits undo every change so far: the code would be back to the original.")
    return PatchResult(True, patch="".join(diffs), files=files, spans=sorted(ids),
                       preimages=pre, after=after_map, retargeted=moved)
