"""Compact failure record from raw pytest output. Pure parsing: no I/O, no PCA imports."""

from __future__ import annotations

import os
import re
from dataclasses import asdict, dataclass

MIN_CHARS = 2000  # shorter output is returned to the caller untouched
MAX_LISTED = 5  # test ids listed by render(), across all groups
FIELD_CHARS = 200  # clip for expected, actual and error_line
ID_CHARS = 120  # clip for one test id in render()

_SUMMARY = re.compile(
    r"^(?:=+ )?(?P<body>\d+ [a-z]+(?:, \d+ [a-z]+)*) in \d+(?:\.\d+)?s(?: \([\d:.]+\))?(?: =+)?$"
)
_COUNT = re.compile(r"(\d+) ([a-z]+)")
_BANNER = re.compile(r"^=+ (?P<title>.+?) =+$")
_HEADER = re.compile(r"^_{3,} (?P<name>.+?) _{3,}$")
_SEPARATOR = re.compile(r"^(?:_ ){3,}_?\s*$")
_CAPTURED = re.compile(r"^-{3,} Captured .* -{3,}$")
_LOCATION = re.compile(
    r"^(?P<path>.+?\.py):(?P<line>\d+):(?: in (?P<func>\S+)| ?(?P<exc>[A-Za-z_][\w.]*)?)\s*$"
)
_DEF = re.compile(r"^\s*(?:>\s*)?(?:async\s+)?def\s+(?P<name>\w+)\s*\(")
_SHORT = re.compile(r"^(?P<kind>FAILED|ERROR) (?P<id>.+?)(?: - (?P<msg>.*))?$")
_ASSERT_EQ = re.compile(r"^(?:AssertionError: )?assert (?P<actual>.+?) == (?P<expected>.+)$")
_EXPLAIN = re.compile(r"^\+\s{2,}(?:where|and)\b")
_COUNT_KEYS = {
    "failed": "failed",
    "passed": "passed",
    "error": "errors",
    "errors": "errors",
    "skipped": "skipped",
}
_HEADER_PREFIXES = ("ERROR at setup of ", "ERROR at teardown of ", "ERROR collecting ")


@dataclass(frozen=True)
class Counts:
    """Counts from pytest's final summary line; every field None when that line is missing."""

    failed: int | None = None
    passed: int | None = None
    errors: int | None = None
    skipped: int | None = None


@dataclass(frozen=True)
class Failure:
    """One message and every test that failed with it, in output order (len(tests) >= 1)."""

    tests: tuple[str, ...]
    first_project_frame: str | None  # "path:line in func", path relative to repo; None when no frame is in the repo
    expected: str | None
    actual: str | None
    error_line: str

    @property
    def test(self) -> str:
        return self.tests[0]

    @property
    def count(self) -> int:
        return len(self.tests)


@dataclass(frozen=True)
class Record:
    """A compact view of one pytest run. Lists what failed and where; never a cause."""

    tool: str  # always "pytest" in this phase
    counts: Counts
    failures: tuple[Failure, ...]  # one per distinct message, first-seen order, all of them
    budget: int = 1500  # render()'s default character cap

    @property
    def total(self) -> int:
        return sum(f.count for f in self.failures)

    def to_dict(self) -> dict:
        return {
            "tool": self.tool,
            "counts": asdict(self.counts),
            "total": self.total,
            "failures": [
                {
                    "tests": list(f.tests),
                    "count": f.count,
                    "first_project_frame": f.first_project_frame,
                    "expected": f.expected,
                    "actual": f.actual,
                    "error_line": f.error_line,
                }
                for f in self.failures
            ],
        }

    def render(self, budget: int | None = None) -> str:
        if budget is None:
            budget = self.budget

        def num(n: int | None) -> str:
            return "?" if n is None else str(n)

        c = self.counts
        header = (
            f"pytest: {num(c.failed)} failed, {num(c.passed)} passed, "
            f"{num(c.errors)} errors, {num(c.skipped)} skipped"
        )
        blocks: list[tuple[str, int]] = []
        slots = MAX_LISTED
        for f in self.failures:
            if slots == 0:
                break
            ids = f.tests[:slots]
            slots -= len(ids)
            lines = [f"- [{f.count}x] {f.error_line}" if f.count > 1 else f"- {f.error_line}"]
            if f.expected is not None:
                lines.append(f"  expected: {f.expected}")
            if f.actual is not None:
                lines.append(f"  actual: {f.actual}")
            if f.first_project_frame is not None:
                lines.append(f"  at: {f.first_project_frame}")
            lines.append("  tests: " + ", ".join(_clip(t, ID_CHARS) for t in ids))
            blocks.append(("\n".join(lines), len(ids)))

        def build(kept: list[tuple[str, int]]) -> str:
            more = self.total - sum(n for _, n in kept)
            parts = [header, *(t for t, _ in kept)]
            if more > 0:
                parts.append(f"and {more} more")
            return "\n".join(parts)

        text = build(blocks)
        while len(text) > budget and len(blocks) > 1:
            blocks = blocks[:-1]
            text = build(blocks)
        if len(text) > budget:
            text = text[: budget - 3] + "..." if budget >= 3 else text[:budget]
        return text


def _clip(s: str, limit: int) -> str:
    return s if len(s) <= limit else s[: limit - 3] + "..."


def _project_frame(path: str, repo: str) -> str | None:
    if os.path.isabs(path):
        rel = os.path.relpath(os.path.normpath(path), os.path.normpath(os.path.abspath(repo)))
    else:
        rel = os.path.normpath(path)
    rel = rel.replace(os.sep, "/")
    parts = rel.split("/")
    if parts[0] == ".." or "site-packages" in parts or "dist-packages" in parts:
        return None
    return rel


def _parse_counts(lines: list[str]) -> tuple[Counts, bool]:
    for line in reversed(lines):
        m = _SUMMARY.match(line.strip())
        if m:
            got = {"failed": 0, "passed": 0, "errors": 0, "skipped": 0}
            for num, word in _COUNT.findall(m.group("body")):
                key = _COUNT_KEYS.get(word)
                if key is not None:
                    got[key] += int(num)
            return Counts(**got), True
    return Counts(), False


def _sections(lines: list[str]) -> list[tuple[str, list[str]]]:
    out: list[tuple[str, list[str]]] = []
    current: tuple[str, list[str]] | None = None
    in_region = False
    for line in lines:
        b = _BANNER.match(line)
        if b:
            if current is not None:
                out.append(current)
                current = None
            in_region = b.group("title") in ("FAILURES", "ERRORS")
            continue
        if not in_region:
            continue
        h = _HEADER.match(line)
        if h:
            if current is not None:
                out.append(current)
            name = h.group("name")
            for prefix in _HEADER_PREFIXES:
                if name.startswith(prefix):
                    name = name[len(prefix) :]
                    break
            current = (name, [])
        elif current is not None:
            current[1].append(line)
    if current is not None:
        out.append(current)
    return out


def _parse_section(
    body: list[str], repo: str
) -> tuple[str | None, str, str | None, str | None]:
    frames: list[tuple[str, int, str]] = []
    e_lines: list[str] = []
    last_def: str | None = None
    for line in body:
        if _CAPTURED.match(line):
            break
        if _SEPARATOR.match(line):
            last_def = None
        elif line.startswith("E") and (line == "E" or line[1] in " \t"):
            e_lines.append(line[1:].strip())
        else:
            loc = None if line[:1] in (" ", "\t", ">") else _LOCATION.match(line)
            if loc:
                func = loc.group("func") or last_def or "?"
                frames.append((loc.group("path"), int(loc.group("line")), func))
                last_def = None
            else:
                d = _DEF.match(line)
                if d:
                    last_def = d.group("name")
    frame = None
    for path, lineno, func in reversed(frames):
        rel = _project_frame(path, repo)
        if rel is not None:
            frame = f"{rel}:{lineno} in {func}"
            break
    error_line = next((e for e in e_lines if e), "")
    expected: str | None = None
    actual: str | None = None
    m = _ASSERT_EQ.match(error_line)
    if m:
        actual = m.group("actual")
        expected = m.group("expected")
    else:
        plus = [e[2:] for e in e_lines if e.startswith("+ ") and not _EXPLAIN.match(e)]
        minus = [e[2:] for e in e_lines if e.startswith("- ")]
        if plus or minus:
            actual = "\n".join(plus) or None
            expected = "\n".join(minus) or None
    return frame, error_line, expected, actual


def compact(text: str, *, repo: str | os.PathLike[str], budget: int = 1500) -> Record | None:
    """Compact raw pytest output into a Record.

    Returns None for short, unrecognised or all-passing output so the caller keeps the raw log.
    """
    if len(text) < MIN_CHARS:
        return None
    repo = os.fspath(repo)
    lines = text.splitlines()
    counts, have_summary = _parse_counts(lines)
    shorts = []
    for line in lines:
        m = _SHORT.match(line)
        if m and ("::" in m.group("id") or m.group("id").endswith(".py")):
            shorts.append(m)
    sections = _sections(lines)
    if not (have_summary or shorts or sections):
        return None

    used = [False] * len(shorts)
    entries: list[tuple[str, str | None, str | None, str | None, str]] = []
    for name, body in sections:
        frame, error_line, expected, actual = _parse_section(body, repo)
        test, msg = name, None
        for i, m in enumerate(shorts):
            if used[i]:
                continue
            sid = m.group("id")
            tail = sid.split("::", 1)[1].replace("::", ".") if "::" in sid else None
            if sid == name or tail == name:
                used[i] = True
                test, msg = sid, m.group("msg")
                break
        if error_line == "":
            error_line = msg or "(no E line)"
        error_line = _clip(error_line, FIELD_CHARS)
        if expected is not None:
            expected = _clip(expected, FIELD_CHARS)
        if actual is not None:
            actual = _clip(actual, FIELD_CHARS)
        entries.append((test, frame, expected, actual, error_line))
    for i, m in enumerate(shorts):
        if not used[i]:
            entries.append(
                (m.group("id"), None, None, None, _clip(m.group("msg") or m.group("kind"), FIELD_CHARS))
            )
    if not entries:
        return None

    groups: dict[tuple[str, str | None, str | None], tuple[str | None, list[str]]] = {}
    for test, frame, expected, actual, error_line in entries:
        key = (error_line, expected, actual)
        if key in groups:
            groups[key][1].append(test)
        else:
            groups[key] = (frame, [test])
    failures = tuple(
        Failure(tuple(ids), frame, key[1], key[2], key[0]) for key, (frame, ids) in groups.items()
    )
    return Record("pytest", counts, failures, budget)
