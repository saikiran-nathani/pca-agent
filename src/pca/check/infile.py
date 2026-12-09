"""In-file tests are protected like test files (Rust `#[cfg(test)]` modules and `#[test]` functions).

verify() restores touched test FILES by path inside the container, where tree-sitter is absent. Tests that
live inside a source file need a host-side rule, and this is it: for every file a patch touches whose
adapter's syntax module has `test_ranges`, each changed line (never context) is classified on both
revisions. A removed line inside a test range of the original is put back; an added line inside a test
range of the patched file, or inserted inside an original test range, is dropped. A changed group that
begins on a test range's first line keeps its test lines first, in place, and what replaces its production
lines after them; if the protected file then lacks any original test range line for line (a kept line
that switches the restored tests off, such as `#[cfg(not(test))]`), every such group stays as in the
repository instead (P34). Patches and files are split on "\n" only, as git splits them (P35). The
protected file is built first, then its diff is regenerated with difflib. Pure and idempotent; a file with nothing to
protect, and every file whose language has no `test_ranges` (Python, TypeScript), keeps its section of
the patch byte for byte.
"""

from __future__ import annotations

import difflib
import os
import re
from collections.abc import Callable
from dataclasses import dataclass, field

from pca.lang import Adapter

_HUNK = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")


@dataclass
class _Hunk:
    old_start: int
    old_len: int
    body: list[str]  # the hunk's lines after the @@ line, "\ No newline" lines included


@dataclass
class _Section:
    start: int  # index of the section's first line in the patch's lines
    end: int  # exclusive
    old: str | None  # repo-relative path, None for /dev/null
    new: str | None
    hunks: list[_Hunk] = field(default_factory=list)


@dataclass
class Protected:
    patch: str  # the protected patch: what verify measures and what is stored and promoted
    findings: list[str]  # one line per protected range, naming the file and the lines
    texts: dict[str, str] = field(default_factory=dict)  # path -> protected full text, rebuilt files only
    patched: dict[str, str | None] = field(default_factory=dict)  # path -> the input patch's text (None: deleted)
    created: set[str] = field(default_factory=set)  # rebuilt paths the input patch creates


def _path(header: str, prefix: str) -> str | None:
    p = header[4:].rstrip("\n").split("\t", 1)[0].strip()
    if p == "/dev/null":
        return None
    return p[2:] if p.startswith(prefix) else p


def _sections(lines: list[str]) -> list[_Section]:
    out: list[_Section] = []
    i, n = 0, len(lines)
    git_header = False  # inside a `diff --git` header that has not reached its ---/+++ pair
    while i < n:
        ln = lines[i]
        if ln.startswith("diff --git "):
            if out:
                out[-1].end = i
            out.append(_Section(i, n, None, None))
            git_header = True
            i += 1
        elif ln.startswith("--- ") and i + 1 < n and lines[i + 1].startswith("+++ "):
            if not git_header:
                if out:
                    out[-1].end = i
                out.append(_Section(i, n, None, None))
            git_header = False
            out[-1].old, out[-1].new = _path(ln, "a/"), _path(lines[i + 1], "b/")
            i += 2
        elif (m := _HUNK.match(ln)) and out:
            old_len = int(m.group(2)) if m.group(2) is not None else 1
            new_len = int(m.group(4)) if m.group(4) is not None else 1
            body: list[str] = []
            i += 1
            o, w = old_len, new_len
            while i < n and (o > 0 or w > 0 or lines[i].startswith("\\")):
                b = lines[i]
                if b.startswith("\\"):
                    pass
                elif b.startswith("-"):
                    o -= 1
                elif b.startswith("+"):
                    w -= 1
                else:  # context; an empty line is context whose newline was trimmed
                    o -= 1
                    w -= 1
                body.append(b)
                i += 1
            out[-1].hunks.append(_Hunk(int(m.group(1)), old_len, body))
        else:
            i += 1
    return out


def _lines(text: str) -> list[str]:
    """`text` split after each "\n" only, ends kept. git splits patches and files on "\n" alone, so a form
    feed, "\r" or U+2028 inside a line stays in it; str.splitlines cut there, the hunks stopped matching
    and the section went through unprotected (P35)."""
    return re.findall(r"[^\n]*\n|[^\n]+\Z", text)


def _content(body: list[str], k: int) -> str:
    """Line k of a hunk body without its marker; a line followed by '\\ No newline' has no newline."""
    text = body[k][1:] if body[k][:1] in (" ", "-", "+") else body[k]
    if k + 1 < len(body) and body[k + 1].startswith("\\"):
        return text[:-1] if text.endswith("\n") else text
    return text if text.endswith("\n") else text + "\n"


def _inside(ranges: list[tuple[int, int]], line: int) -> tuple[int, int] | None:
    for a, b in ranges:
        if a <= line <= b:
            return a, b
    return None


def _apply(orig: list[str], hunks: list[_Hunk]) -> list[str] | None:
    """The patched lines, or None when a hunk does not match the original (verify will reject it)."""
    out: list[str] = []
    cur = 0  # original lines consumed
    for h in hunks:
        at = h.old_start if h.old_len == 0 else h.old_start - 1
        if at < cur or at > len(orig):
            return None
        out.extend(orig[cur:at])
        cur = at
        for k, b in enumerate(h.body):
            if b.startswith("\\"):
                continue
            text = _content(h.body, k)
            if b.startswith("+"):
                out.append(text)
                continue
            if cur >= len(orig) or orig[cur].rstrip("\n") != text.rstrip("\n"):
                return None
            if not b.startswith("-"):
                out.append(orig[cur])
            cur += 1
    out.extend(orig[cur:])
    return out


def _protect_file(path: str, orig: list[str], hunks: list[_Hunk], old_r: list[tuple[int, int]],
                  new_r: list[tuple[int, int]], strict: bool = False) -> tuple[list[str], list[str]]:
    """(protected lines, findings). Findings == [] means no line was restored or dropped. `strict`: a group
    that begins on a test range's first line stays as in the repository, production lines too."""
    out: list[str] = []
    hit_old: set[tuple[int, int]] = set()
    hit_new: set[tuple[int, int]] = set()
    cur = 0  # original lines consumed: the 1-based number of the last one
    pj = 0  # patched lines produced: the 1-based number of the last one
    plus: list[tuple[str, tuple[int, int] | None, tuple[int, int] | None]] = []
    restored: list[str] = []
    removed: list[str] = []
    state = {"open": False, "g0": 0, "first": None}

    def close() -> None:
        first = state["first"]
        kept: list[str] = []
        for text, rn, ro in plus:
            if rn is None and ro is None and not (first and strict):
                kept.append(text)
                continue
            if rn is not None:
                hit_new.add(rn)
            if ro is not None:
                hit_old.add(ro)
            if first:
                hit_old.add(first)
        if first and strict:
            out.extend(removed)
        elif first:  # the group begins in a test range: its test lines come back in place, first
            out.extend(restored)
            out.extend(kept)
        else:
            out.extend(kept)
            out.extend(restored)
        plus.clear()
        restored.clear()
        removed.clear()
        state.update(open=False, first=None)

    for h in hunks:
        at = h.old_start if h.old_len == 0 else h.old_start - 1
        out.extend(orig[cur:at])
        pj += at - cur
        cur = at
        for k, b in enumerate(h.body):
            if b.startswith("\\"):
                continue
            if b.startswith(("-", "+")):
                if not state["open"]:
                    state.update(open=True, g0=cur, first=None)
                if b.startswith("-"):
                    cur += 1
                    removed.append(orig[cur - 1])
                    r = _inside(old_r, cur)
                    if state["first"] is None:
                        state["first"] = r or False
                    if r is not None:
                        restored.append(orig[cur - 1])
                        hit_old.add(r)
                else:
                    pj += 1
                    g0 = state["g0"]
                    ro = next(((a, b2) for a, b2 in old_r if a <= g0 < b2), None)
                    plus.append((_content(h.body, k), _inside(new_r, pj), ro))
                continue
            if state["open"]:
                close()
            out.append(orig[cur])
            cur += 1
            pj += 1
        if state["open"]:
            close()
    out.extend(orig[cur:])
    findings = [f"protected in-file tests in {path}: lines {a}-{b} kept as in the repository"
                for a, b in sorted(hit_old)]
    findings += [f"protected in-file tests in {path}: test code at lines {a}-{b} of the patched file removed"
                 for a, b in sorted(hit_new)]
    return out, findings


def _diff(path: str, before: str | None, after: str | None) -> str:
    """Unified diff with a/ b/ prefixes (git apply -p1); None is /dev/null on that side."""
    out = []
    for line in difflib.unified_diff(_lines(before or ""), _lines(after or ""),
                                     "/dev/null" if before is None else f"a/{path}",
                                     "/dev/null" if after is None else f"b/{path}"):
        out.append(line if line.endswith("\n") else line + "\n\\ No newline at end of file\n")
    return "".join(out)


def _ranges_fn(adapter: Adapter | None) -> Callable[[str], list[tuple[int, int]]] | None:
    if adapter is None:
        return None
    try:
        mod = adapter.syntax()
    except (NotImplementedError, ImportError):
        return None
    return getattr(mod, "test_ranges", None)


def _ranges_intact(orig: list[str], old_r: list[tuple[int, int]], out: list[str],
                   ranges: Callable[[str], list[tuple[int, int]]]) -> bool:
    """Every test range of the original is, line for line, a test range of the protected file."""
    if not old_r:
        return True
    text = "".join(out)
    have = {"".join(out[a - 1:b]) for a, b in ranges(text)} if text else set()
    return all("".join(orig[a - 1:b]) in have for a, b in old_r)


def protect_texts(repo: str, patch: str, adapter_for: Callable[[str], Adapter | None]) -> Protected:
    """`protect`, with the protected and patched full text of every rebuilt file."""
    lines = _lines(patch)
    result = Protected(patch, [])
    pieces: list[str] = []
    done = 0
    for sec in _sections(lines):
        path = sec.new or sec.old
        ranges = _ranges_fn(adapter_for(path)) if path and sec.hunks else None
        if ranges is None:
            continue
        if sec.old is None:
            original = ""
        else:
            full = os.path.join(repo, sec.old)
            if not os.path.isfile(full):
                continue
            with open(full, encoding="utf-8", newline="") as fh:
                original = fh.read()
        orig = _lines(original)
        patched = _apply(orig, sec.hunks)
        if patched is None:
            continue
        patched_text = "".join(patched)
        old_r = ranges(original) if original else []
        new_r = ranges(patched_text) if patched_text else []
        if not old_r and not new_r:
            continue
        out, found = _protect_file(path, orig, sec.hunks, old_r, new_r)
        if found and not _ranges_intact(orig, old_r, out, ranges):
            out, found = _protect_file(path, orig, sec.hunks, old_r, new_r, strict=True)
        if not found:
            continue
        protected = "".join(out)
        pieces.append("".join(lines[done:sec.start]))
        if protected != original or (sec.old is None and protected):
            pieces.append(_diff(path, None if sec.old is None else original, protected))
        done = sec.end
        result.findings.extend(found)
        result.texts[path] = protected
        result.patched[path] = None if sec.new is None else patched_text
        if sec.old is None:
            result.created.add(path)
    if result.texts:
        pieces.append("".join(lines[done:]))
        result.patch = "".join(pieces)
    return result


def protect(repo: str, patch: str, adapter_for: Callable[[str], Adapter | None]) -> tuple[str, list[str]]:
    """(the patch with every in-file test edit taken out, one finding per protected range). Pure and
    idempotent: protect(repo, protect(repo, p, f)[0], f) == protect(repo, p, f)[0] with no findings."""
    got = protect_texts(repo, patch, adapter_for)
    return got.patch, got.findings


def split_tests(repo: str, patch: str, adapter_for: Callable[[str], Adapter | None]) -> tuple[str, str]:
    """(fix patch, test patch): the fix patch is protect()'s; the test patch applies on top of it and
    restores the input patch's in-file test edits, so parent + fix + tests == parent + patch (D7)."""
    got = protect_texts(repo, patch, adapter_for)
    tests = []
    for path in sorted(got.texts):
        before: str | None = got.texts[path]
        if path in got.created and before == "":
            before = None
        tests.append(_diff(path, before, got.patched[path]))
    return got.patch, "".join(tests)
