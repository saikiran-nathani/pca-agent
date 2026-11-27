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

import tree_sitter_python as tsp
from tree_sitter import Language, Parser

from pca.context.spans import Chosen
from pca.sandbox.verify import TEST_PATH

_PY = Language(tsp.language())

# "EDIT 3", "EDIT [03]", "### EDIT 3", then a fenced block, language tag optional.
_EDIT = re.compile(r"EDIT\s*\[?0*(\d+)\]?[^\n]*\n+\s*```[\w+-]*[ \t]*\n(.*?)\n?```", re.S)


def parse_edits(answer: str) -> list[tuple[int, str]]:
    """Every (span id, new code) pair in the answer, in order. Nothing found → []."""
    return [(int(m.group(1)), m.group(2)) for m in _EDIT.finditer(answer)]


@dataclass
class PatchResult:
    ok: bool
    patch: str = ""
    detail: str = ""  # why it was refused; fed back to the model verbatim
    files: list[str] = field(default_factory=list)
    spans: list[int] = field(default_factory=list)
    # sha256 of each touched file as it was read. Promotion (2.4) refuses unless the repository
    # still holds exactly these bytes, so what lands is what verify() measured.
    preimages: dict[str, str] = field(default_factory=dict)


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


def _diff(path: str, before: str, after: str) -> str:
    out = []
    for line in difflib.unified_diff(before.splitlines(keepends=True), after.splitlines(keepends=True),
                                     f"a/{path}", f"b/{path}"):
        out.append(line if line.endswith("\n") else line + "\n\\ No newline at end of file\n")
    return "".join(out)


def _syntax_error(src: str) -> str:
    tree = Parser(_PY).parse(src.encode())
    if not tree.root_node.has_error:
        return ""
    stack = [tree.root_node]
    while stack:
        n = stack.pop()
        if n.type == "ERROR" or n.is_missing:
            return f"line {n.start_point[0] + 1}"
        stack.extend(reversed(n.children))
    return "somewhere"


def build_patch(repo: str, chosen: list[Chosen], edits: list[tuple[int, str]]) -> PatchResult:
    """Turn span edits into one unified diff against `repo`, or say exactly why not."""
    if not edits:
        return PatchResult(False, detail="no EDIT blocks found. Answer with EDIT <n> and a ```python block.")

    by_file: dict[str, list[tuple[Chosen, str, int]]] = {}
    for n, code in edits:
        if not 1 <= n <= len(chosen):
            return PatchResult(False, detail=f"EDIT {n}: there is no span [{n:02d}] (spans are 1-{len(chosen)}).")
        c = chosen[n - 1]
        if c.truncated:
            return PatchResult(False, detail=f"EDIT {n}: span [{n:02d}] is shown partially (windowed) and cannot be rewritten.")
        if TEST_PATH.search(c.span.path):
            # verify() would restore it anyway; refusing here saves a container run and tells
            # the model why, instead of letting it watch its edit silently vanish.
            return PatchResult(False, detail=f"EDIT {n}: span [{n:02d}] is in a test file. Tests are the oracle; fix the code under test.")
        by_file.setdefault(c.span.path, []).append((c, code, n))

    diffs, files, ids = [], [], []
    pre: dict[str, str] = {}
    for path, items in sorted(by_file.items()):
        full = os.path.join(repo, path)
        with open(full, encoding="utf-8") as fh:
            before = fh.read()
        with open(full, "rb") as fh:
            pre[path] = hashlib.sha256(fh.read()).hexdigest()
        lines = before.splitlines(keepends=True)
        items.sort(key=lambda t: t[0].start)
        for (a, _, na), (b, _, nb) in itertools.pairwise(items):
            if b.start <= a.end:
                return PatchResult(False, detail=f"EDIT {na} and EDIT {nb} overlap in {path}.")
        # Splice bottom-up so earlier line numbers stay valid.
        for c, code, n in reversed(items):
            current = "".join(lines[c.start - 1:c.end])
            if current.rstrip() != c.span.text.rstrip():
                return PatchResult(False, detail=f"EDIT {n}: {path} changed since it was read; refusing a stale edit.")
            new = _reindent(code, c.span.text).rstrip("\n") + "\n"
            lines[c.start - 1:c.end] = new.splitlines(keepends=True)
            ids.append(n)
        after = "".join(lines)
        where = _syntax_error(after)
        if where:
            return PatchResult(False, detail=f"the edited {path} does not parse ({where}). Rewrite the whole span, keeping valid Python.")
        if after != before:
            diffs.append(_diff(path, before, after))
            files.append(path)

    if not diffs:
        return PatchResult(False, detail="the edits change nothing: the new code is identical to the old.")
    return PatchResult(True, patch="".join(diffs), files=files, spans=sorted(ids),
                       preimages={f: pre[f] for f in files})
