"""Check-chain pieces: static checks, a tamper guard, flaky detection, new-test validation.

Why: a container run costs seconds and a model turn costs more, so everything that can be
decided on the host in milliseconds (does it parse, compile, name an undefined variable) runs
first. The other three pieces guard the loop against a model that "fixes" a failure by editing
the test, by hitting a flaky test, or by writing a test that never exercised the change.
Absence of evidence is never success: a skipped step is recorded in ``notes``.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import warnings
from collections import Counter
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

import tree_sitter_python as tsp
from tree_sitter import Language, Node, Parser

from pca.sandbox.verify import TEST_PATH

_RUFF_SELECT = "E9,F63,F7,F82"  # only rules that mean the code cannot work
_PARSER = Parser(Language(tsp.language()))


@dataclass(frozen=True)
class Issue:
    path: str
    line: int
    code: str  # "parse" | "compile" | a ruff rule code such as "F821"
    message: str


@dataclass
class StaticResult:
    ok: bool
    issues: list[Issue]
    notes: list[str]
    ms: int


def _find_ruff() -> str | None:
    found = shutil.which("ruff")
    if found:
        return found
    sibling = Path(sys.executable).parent / "ruff"
    return str(sibling) if sibling.is_file() else None


def _first_error(node: Node) -> Node | None:
    if node.type == "ERROR" or node.is_missing:
        return node
    if not node.has_error:
        return None
    for child in node.children:
        hit = _first_error(child)
        if hit is not None:
            return hit
    return None


def _parse_issue(path: str, text: str) -> Issue | None:
    root = _PARSER.parse(text.encode()).root_node
    if not root.has_error:
        return None
    node = _first_error(root) or root
    return Issue(path, node.start_point[0] + 1, "parse", "syntax error")


def _compile_issue(path: str, text: str) -> Issue | None:
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            compile(text, path, "exec", dont_inherit=True)
    except (SyntaxError, ValueError) as e:
        return Issue(path, getattr(e, "lineno", None) or 1, "compile", getattr(e, "msg", str(e)))
    return None


def _ruff_issues(ruff: str, path: str, text: str, notes: list[str]) -> list[Issue]:
    cmd = [
        ruff, "check", "--no-cache", "--quiet", "--isolated", "--select", _RUFF_SELECT,
        "--output-format", "json", "--stdin-filename", path, "-",
    ]  # fmt: skip
    try:
        p = subprocess.run(cmd, input=text, capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired) as e:
        notes.append(f"ruff failed: {e}")
        return []
    if p.returncode not in (0, 1):
        notes.append(f"ruff failed: {p.stderr[:200]}")
        return []
    try:
        items = json.loads(p.stdout or "[]")
    except json.JSONDecodeError:
        notes.append(f"ruff failed: unreadable output {p.stdout[:100]!r}")
        return []
    return [
        Issue(path, (i.get("location") or {}).get("row", 1), i.get("code") or "ruff", i["message"])
        for i in items
    ]


def _find_mypy() -> str | None:
    found = shutil.which("mypy")
    if found:
        return found
    sibling = Path(sys.executable).parent / "mypy"
    return str(sibling) if sibling.is_file() else None


_MYPY_FLAGS = [
    "--ignore-missing-imports", "--follow-imports=skip", "--no-error-summary",
    "--show-error-codes", "--no-color-output", "--hide-error-context", "--no-incremental",
]  # fmt: skip
_MYPY_LINE = re.compile(r"^(?P<path>.+?):(?P<line>\d+): error: (?P<msg>.*?)(?:  \[(?P<code>[\w-]+)\])?$")


def _run_mypy(mypy: str, files: dict[str, str], timeout_s: int) -> list[tuple[str, int, str, str]] | str:
    """Errors as (path, line, code, message), or a string describing why it could not run."""
    if not files:
        return []
    with tempfile.TemporaryDirectory() as d:
        for rel, text in files.items():
            f = Path(d) / rel
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_text(text)
            for parent in Path(rel).parents:
                if str(parent) != ".":
                    init = Path(d) / parent / "__init__.py"
                    if not init.exists():
                        init.write_text("")
        cmd = [mypy, *_MYPY_FLAGS, "--explicit-package-bases", *files]
        env = {**os.environ, "MYPYPATH": d}
        try:
            p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout_s, cwd=d, env=env)
        except (OSError, subprocess.TimeoutExpired) as e:
            return f"mypy failed: {e}"
    if p.returncode not in (0, 1):
        return f"mypy failed: {(p.stderr or p.stdout)[:200]}"
    out: list[tuple[str, int, str, str]] = []
    for line in p.stdout.splitlines():
        m = _MYPY_LINE.match(line.strip())
        if m:
            out.append((m["path"], int(m["line"]), m["code"] or "error", m["msg"]))
        elif ": error:" in line:
            return f"mypy failed: unreadable output {line[:100]!r}"
    return out


_LINE_REF = re.compile(r"\(line \d+\)|\bon line \d+|\bline \d+")


def _norm_msg(msg: str) -> str:
    return _LINE_REF.sub("line N", msg)


def type_issues(
    before: dict[str, str | None], after: dict[str, str], *, timeout_s: int = 120
) -> tuple[list[Issue], list[str]]:
    """Type errors the patch introduced; the project's existing ones are not reported."""
    mypy = _find_mypy()
    if mypy is None:
        return [], ["mypy unavailable: type step skipped"]
    py_after = {p: t for p, t in after.items() if p.endswith(".py")}
    py_before = {p: t for p, t in before.items() if p.endswith(".py") and t is not None and p in py_after}
    res_a = _run_mypy(mypy, py_after, timeout_s)
    if isinstance(res_a, str):
        return [], [res_a]
    res_b = _run_mypy(mypy, py_before, timeout_s)  # type: ignore[arg-type]
    if isinstance(res_b, str):
        return [], [res_b]
    budget = Counter((p, c, _norm_msg(m)) for p, _, c, m in res_b)
    issues: list[Issue] = []
    for p, line, c, m in res_a:
        key = (p, c, _norm_msg(m))
        if budget[key] > 0:
            budget[key] -= 1
            continue
        issues.append(Issue(p, line, f"mypy-{c}", m))
    return issues, []


class CheckCache:
    """Check results keyed by a hash of the content, so unchanged files are never re-checked."""

    def __init__(self, path: str | Path | None = None):
        self.path = Path(path) if path is not None else Path.home() / ".cache" / "pca" / "checks.sqlite"
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._conn() as c:
            c.execute("CREATE TABLE IF NOT EXISTS results(key TEXT PRIMARY KEY, issues TEXT)")

    def _conn(self) -> sqlite3.Connection:
        return sqlite3.connect(self.path)

    def key(self, stage: str, path: str, text: str, before: str | None = None) -> str:
        h = hashlib.sha256()
        for part in (stage, path, text, "\0none" if before is None else "\0" + before):
            h.update(part.encode())
            h.update(b"\xff")
        return h.hexdigest()

    def get(self, key: str) -> list[Issue] | None:
        conn = self._conn()
        try:
            row = conn.execute("SELECT issues FROM results WHERE key=?", (key,)).fetchone()
        finally:
            conn.close()
        if row is None:
            return None
        return [Issue(*i) for i in json.loads(row[0])]

    def put(self, key: str, issues: list[Issue]) -> None:
        payload = json.dumps([[i.path, i.line, i.code, i.message] for i in issues])
        conn = self._conn()
        try:
            with conn:
                conn.execute("INSERT OR REPLACE INTO results(key, issues) VALUES(?, ?)", (key, payload))
        finally:
            conn.close()


def run_static(
    files: dict[str, str],
    *,
    before: dict[str, str | None] | None = None,
    types: bool = False,
    cache: CheckCache | None = None,
) -> StaticResult:
    """Parse, compile, lint, then (optionally) type check each file; stop at a file's first failing stage."""
    t0 = time.monotonic()
    issues: list[Issue] = []
    notes: list[str] = []
    ruff = _find_ruff()
    if ruff is None:
        notes.append("ruff unavailable: lint step skipped")
    for path, text in files.items():
        issue = _parse_issue(path, text) or _compile_issue(path, text)
        if issue:
            issues.append(issue)
            continue
        if ruff:
            key = cache.key("ruff", path, text) if cache else ""
            hit = cache.get(key) if cache else None
            if hit is None:
                found = _ruff_issues(ruff, path, text, notes)
                if cache and not any(n.startswith("ruff failed") for n in notes):
                    cache.put(key, found)
            else:
                found = hit
            issues.extend(found)
        if types and before is not None and path.endswith(".py"):
            prev = before.get(path)
            key = cache.key("mypy", path, text, prev) if cache else ""
            hit = cache.get(key) if cache else None
            if hit is None:
                found, tnotes = type_issues({path: prev}, {path: text})
                notes.extend(n for n in tnotes if n not in notes)
                if cache and not tnotes:
                    cache.put(key, found)
            else:
                found = hit
            issues.extend(found)
    return StaticResult(not issues, issues, notes, int((time.monotonic() - t0) * 1000))


_SKIP_MARKS = (
    "pytest.skip(", "@pytest.mark.skip", "@pytest.mark.xfail", "pytest.xfail(",
    "unittest.skip", "@unittest.skip", "self.skipTest(",
)
_ASSERT_STARTS = ("assert ", "self.assert", "with pytest.raises(")


def _test_name(line: str) -> str | None:
    s = line.strip()
    for prefix in ("async def ", "def "):
        if s.startswith(prefix + "test_"):
            return s[len(prefix) :].split("(", 1)[0]
    return None


def _file_findings(path: str, removed: list[str], added: list[str]) -> list[str]:
    out: list[str] = []
    added_asserts = [a.strip() for a in added if a.strip().startswith(_ASSERT_STARTS)]
    added_pool = list(added_asserts)
    for r in removed:
        rs = r.strip()
        if not rs.startswith(_ASSERT_STARTS):
            continue
        if rs in added_pool:
            added_pool.remove(rs)  # moved or reformatted, not removed
            continue
        changed = None
        if "==" in rs:
            head = rs.split("==", 1)[0]
            for a in added_pool:
                if "==" in a and a.split("==", 1)[0] == head and a != rs:
                    changed = a
                    break
        if changed is not None:
            added_pool.remove(changed)
            out.append(f"changed expected value in {path}: {rs} -> {changed}")
        else:
            out.append(f"removed assertion in {path}: {rs}")
    for a in added:
        if any(m in a for m in _SKIP_MARKS):
            out.append(f"added skip/xfail in {path}: {a.strip()}")
    added_names = {n for n in map(_test_name, added) if n}
    for r in removed:
        name = _test_name(r)
        if name and name not in added_names:
            out.append(f"deleted test {name} in {path}")
    return out


def tamper_findings(diff: str) -> list[str]:
    """Flag edits to test files that weaken the oracle; non-test files are ignored."""
    findings: list[str] = []
    path: str | None = None
    old_path: str | None = None
    removed: list[str] = []
    added: list[str] = []

    def flush() -> None:
        if path and TEST_PATH.search(path):
            findings.extend(_file_findings(path, removed, added))
        removed.clear()
        added.clear()

    lines = diff.splitlines()
    for i, line in enumerate(lines):
        if line.startswith("--- ") and i + 1 < len(lines) and lines[i + 1].startswith("+++ "):
            o = line[4:].split("\t", 1)[0].strip()
            old_path = o[2:] if o.startswith("a/") else o
            continue
        if line.startswith("+++ "):
            flush()
            p = line[4:].split("\t", 1)[0].strip()
            path = p[2:] if p.startswith("b/") else p
            if p == "/dev/null" and old_path and old_path != "/dev/null":
                path = old_path
                if TEST_PATH.search(path):
                    findings.append(f"deleted test file {path}")
        elif line.startswith("+"):
            added.append(line[1:])
        elif line.startswith("-"):
            removed.append(line[1:])
    flush()
    return findings


def find_flaky(verifier, selector: list[str] | None, failing: list[str], reruns: int = 1) -> set[str]:
    """Return ids in ``failing`` that did not fail in a re-run of the unchanged code."""
    flaky: set[str] = set()
    for _ in range(reruns):
        report = verifier(None, selector)
        if report.status not in ("pass", "fail", "error"):
            continue  # a timeout says nothing about flakiness
        failed_now = {f.test for f in report.failures}
        flaky |= {t for t in failing if t not in failed_now}
    return flaky


@dataclass
class NewTestVerdict:
    ok: bool
    fails_before: bool
    passes_after: bool
    detail: str


def validate_new_tests(verifier, test_patch: str, src_patch: str, selector: list[str] | None):
    """Model-written tests must FAIL on the old code and PASS with the fix.

    The caller must use a verifier that does NOT restore or remove test files touched by the
    patch (PCA's verify() does that by default to protect the oracle).
    """
    before = verifier(test_patch, selector)
    after = verifier(test_patch + src_patch, selector)
    fails_before = before.status in ("fail", "error")
    passes_after = after.ok
    if not fails_before and not passes_after:
        detail = (
            f"the new tests neither fail on the old code ({before.status}) "
            f"nor pass with the fix ({after.status})"
        )
    elif not fails_before:
        detail = "the new tests already pass on the old code: they do not test the change"
        if before.status != "pass":
            detail = f"the new tests did not fail on the old code ({before.status})"
    elif not passes_after:
        detail = f"the new tests do not pass with the fix ({after.status})"
    else:
        detail = "the new tests fail on the old code and pass with the fix"
    return NewTestVerdict(fails_before and passes_after, fails_before, passes_after, detail)


def baseline_with_flaky(verifier, selector: list[str] | None, reruns: int = 1):
    """Run the unchanged code; re-run once if it fails and report the tests that flipped."""
    report = verifier(None, selector)
    failing = [f.test for f in report.failures]
    if not failing:
        return report, set()
    return report, find_flaky(verifier, selector, failing, reruns)


class Quarantine:
    """Tests seen to flip on unchanged code, persisted as JSON."""

    def __init__(self, path: str | Path):
        self.path = Path(path)

    def list(self) -> dict[str, dict]:
        try:
            return json.loads(self.path.read_text())
        except (OSError, json.JSONDecodeError):
            return {}

    def add(self, tests: set[str]) -> None:
        data = self.list()
        now = datetime.now(UTC).isoformat()
        for t in sorted(tests):
            if t in data:
                data[t]["flips"] = data[t].get("flips", 0) + 1
            else:
                data[t] = {"first_seen": now, "flips": 0}
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_name(self.path.name + f".{os.getpid()}.tmp")
        tmp.write_text(json.dumps(data, indent=2, sort_keys=True))
        os.replace(tmp, self.path)

    def __contains__(self, test: object) -> bool:
        return test in self.list()
