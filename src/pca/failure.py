"""One compact failure record from raw test output (`pca extract-failure`), and the loop's failure text.

Zero model calls, no Docker, nothing written (a Rust report is parsed from a redacted scratch copy that is
removed on exit). Every rule is one PCA already applies: parse_junit and the
adapters' read_report, frames (to_repo), import_error_modules and is_test_path; pca.gateway.core.redact,
applied BEFORE anything is clipped so a cut never leaves a secret fragment the patterns no longer match;
clip / clip_tail for bounds. failure_text is pca.agent.loop._failure_text, moved here verbatim.
Zero tests is `no_tests`, never a pass; an unreadable report is `parse_error`; both set fallback_to_raw.
"""

from __future__ import annotations

import os
import re
import tempfile
import xml.etree.ElementTree as ET
from collections import Counter
from dataclasses import dataclass, field

from pca.gateway.core import redact
from pca.lang import Adapter, UnsupportedLanguage, for_name, for_repo
from pca.lang.junit import Failure, clip, clip_tail, parse_junit

LANGS = ("python", "typescript", "rust")

MAX_INPUT_BYTES = 12 * 1024 * 1024  # the TypeScript adapter's report bound (JEST_MAX_BYTES)
MAX_GROUPS = 20
MAX_TESTS = 50  # test ids listed per group; `tests_total` has the real number
MAX_FRAMES = 5
MAX_IMPORTS = 10
MESSAGE_LIMIT = 300
TEST_LIMIT = 300  # characters of one test id in the record; a case name can be a megabyte
EXCERPT_LIMIT = 1500
RAW_LIMIT = 3000

# What each status exits with, on the CLI's 0/1/2 contract (pca.cli EXIT_DONE, EXIT_NOT_DONE,
# EXIT_ERROR). A record was extracted: 0. Nothing trustworthy came out (no tests, unreadable): 1.
# Bad arguments are 2 and carry {"error": ...} instead of a record.
EXIT_CODES = {"failed": 0, "passed": 0, "no_tests": 1, "parse_error": 1}
EXIT_BAD_ARGS = 2

# verify() checks each patch in a fresh `pca-verify-<random>` scratch copy. A failure message quoting a path
# carried that random name into the prompt, so the same code and the same model gave two runs different
# prompts -- humanize 9627694 diverged at attempt 2 (results/13). Paths are shown repo-relative instead,
# which is also how the CODE section names them. Moved verbatim from pca/agent/loop.py (its _SCRATCH).
SCRATCH = re.compile(r"/(?:private/)?(?:tmp|var/folders/[^\s'\"]+?/T)/pca-verify-[^/\s'\"]+/repo/")
_ANSI = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")

# No --repo: an absolute path maps to no file under this root, so only relative frames are kept.
_NO_ROOT = os.path.join(os.sep, "nonexistent", "pca-extract-failure")

# `ValueError: x` | `E   pkg.mod.CustomError: x` | `Error: expect(...)` | `TypeError` alone on its line.
_CLASS = re.compile(
    r"^(?:E\s+)?((?:[A-Za-z_]\w*\.)*(?:[A-Z]\w*)?(?:Error|Exception|Exit|Interrupt|Warning|Failure))(?::|\s*$)"
)
# pytest strips "AssertionError: " from a rewritten assert's message: `assert 3 == 4`.
_BARE_ASSERT = re.compile(r"^(?:E\s+)?assert\b")

# pytest's terminal output.
_PYTEST_FINAL = re.compile(
    r"^=*\s*(?P<body>\d+ [a-z]+(?:, \d+ [a-z]+)*|no tests ran) in [\d.]+s\b[^\n=]*=*\s*$", re.MULTILINE
)
_PYTEST_ITEM = re.compile(r"(\d+) ([a-z]+)")
_PYTEST_KIND = {"failed": "failed", "passed": "passed", "xpassed": "passed", "error": "errored",
                "errors": "errored", "skipped": "skipped", "xfailed": "skipped"}
# One row of the short test summary. The id runs to the first " - " (a parameter id can hold spaces) and
# must start with a non-space: a captured log line `ERROR    root:x.py:3 msg` is not a row.
_PYTEST_ROW = re.compile(r"^(FAILED|ERROR) (\S.*?)(?: - (.*))?$")
_PYTEST_SUMMARY_TITLE = re.compile(r"short test summary info")
_PYTEST_START = re.compile(r"^=+ test session starts =+\s*$", re.MULTILINE)
_PYTEST_HEADER = re.compile(r"^_{3,} (.+?) _{3,}$")
_PYTEST_RULE = re.compile(r"^={3,}( .* )?={3,}$")


def failure_text(r, limit: int = 1800) -> str:
    """Every failing case, one line each, then the first one's traceback. Scratch paths repo-relative.

    A parametrized test that fails five ways shows its pattern only when all five are on the page;
    the first version listed one and said "(4 more failing)" (humanize #354, results/10).

    `r` is a pca.sandbox.verify.Report, or anything with its `status`, `detail`, `failures`, `total`
    and `skipped`. Moved verbatim from pca.agent.loop._failure_text; loop._counted(r) is inlined.
    """
    if not r.failures:
        return SCRATCH.sub("", f"status {r.status}: {r.detail}")[:limit]
    lines = [f"FAILING: {len(r.failures)} of {max(r.total - r.skipped, 0) or len(r.failures)} selected tests"]
    for f in r.failures[:10]:
        first = (f.message.strip().splitlines() or [""])[0][:160]
        lines.append(f"- {f.test}: {first}")
    if len(r.failures) > 10:
        lines.append(f"- ... and {len(r.failures) - 10} more")
    tail = "\n".join(r.failures[0].text.strip().splitlines()[-14:])
    head = "\n".join(lines)
    room = max(limit - len(head) - 40, 200)
    return SCRATCH.sub("", f"{head}\n\nFIRST FAILURE IN DETAIL:\n{tail[-room:]}")


@dataclass
class _Parsed:
    """The fields of a Report that failure_text reads."""

    status: str
    detail: str = ""
    total: int = 0
    skipped: int = 0
    failures: list[Failure] = field(default_factory=list)


def _block_matches(header: str, test: str) -> bool:
    dotted = ".".join(test.split("::")[1:])
    return header in (dotted, f"ERROR collecting {test}") or bool(dotted and header.endswith(" " + dotted))


def parse_pytest_stdout(text: str) -> tuple[dict[str, int], list[Failure]]:
    """Counts and failures from pytest's terminal output, clipped the way parse_junit clips.

    The counts come from pytest's final `N failed, M passed in Xs` line; each failure from its
    `FAILED id - message` / `ERROR id - message` row in the last short test summary (pytest prints
    them by default, -rfE), with the `____ name ____` block of the same test as its text. A block
    is used only when it can be tied to one test: display names repeat across modules, so a name
    that two tests share is resolved by the test file's path inside the block, else left without text.
    ValueError (never a partial parse) when: there is no final line; text follows it (the run did not
    end there, e.g. an inner pytest's summary followed by the outer process's crash); the output holds
    more session starts than summaries (an inner run's summary closes no outer run); or the rows do
    not match the counts, kind by kind.
    """
    finals = list(_PYTEST_FINAL.finditer(text))
    if not finals:
        raise ValueError("no pytest summary line (`N failed, M passed in Xs`) in the output")
    if text[finals[-1].end():].strip():
        raise ValueError("output continues after pytest's final summary line: the run did not end there")
    starts = len(_PYTEST_START.findall(text))
    if starts > len(finals):
        raise ValueError(f"{starts} pytest sessions started but only {len(finals)} reached a summary line: "
                         "an inner run's summary does not show that the outer run completed")
    counts = {"total": 0, "failed": 0, "errored": 0, "skipped": 0, "passed": 0}
    for n, word in _PYTEST_ITEM.findall(finals[-1].group("body")):
        kind = _PYTEST_KIND.get(word)
        if kind is not None:
            counts[kind] += int(n)
    counts["total"] = counts["failed"] + counts["errored"] + counts["skipped"] + counts["passed"]
    blocks: list[tuple[str, list[str]]] = []
    current: list[str] | None = None
    rows: list[tuple[str, str, str]] = []
    in_summary = False
    for line in text.splitlines():
        m = _PYTEST_HEADER.match(line)
        if m is not None:
            current = []
            blocks.append((m.group(1), current))
        elif _PYTEST_RULE.match(line):
            current = None
            in_summary = bool(_PYTEST_SUMMARY_TITLE.search(line))
            if in_summary:
                rows = []  # the last summary is the outer run's
        elif current is not None:
            current.append(line)
        if in_summary:
            r = _PYTEST_ROW.match(line)
            if r is not None:
                rows.append((r.group(1), r.group(2), r.group(3) or ""))
    got = Counter("failure" if word == "FAILED" else "error" for word, _, _ in rows)
    if (got["failure"], got["error"]) != (counts["failed"], counts["errored"]):
        raise ValueError(f"pytest counts {counts['failed']} failed and {counts['errored']} error(s) but its short "
                         f"summary names {got['failure']} and {got['error']} (run it with -rfE)")
    # Which block belongs to which row: all blocks whose header fits, then (when a block fits several
    # rows or a row several blocks) only those that mention the row's test file, and only if that is one.
    fits = [[i for i, (h, _) in enumerate(blocks) if _block_matches(h, test)] for _, test, _ in rows]
    claims = Counter(i for c in fits for i in c)
    mentions = [[i for i in c if test.split("::")[0] in "\n".join(blocks[i][1])] for c, (_, test, _) in zip(fits, rows, strict=True)]
    claims_m = Counter(i for c in mentions for i in c)
    failures: list[Failure] = []
    for c, mc, (word, test, message) in zip(fits, mentions, rows, strict=True):
        picked: int | None = None
        if len(c) == 1 and claims[c[0]] == 1:
            picked = c[0]
        elif len(mc) == 1 and claims_m[mc[0]] == 1:
            picked = mc[0]
        block = blocks[picked][1] if picked is not None else []
        body = "\n".join(block).strip("\n")
        if not message:
            message = next((x.strip()[1:].strip() for x in block if x.startswith("E ")), "")
        kind = "failure" if word == "FAILED" else "error"
        failures.append(Failure(test=test, kind=kind, message=clip(message, 500), text=clip_tail(body, 2000)))
    return counts, failures


def error_class(lang: str, message: str, text: str) -> str:
    """The exception class a failure raised: the message's first line, then the text's last match."""
    if lang == "rust" and ("panicked at " in text or "panicked at " in message):
        return "panic"
    first = (message.strip().splitlines() or [""])[0].strip()
    m = _CLASS.match(first)
    if m is not None:
        return m.group(1)
    for line in reversed(text.splitlines()):
        m = _CLASS.match(line.strip())
        if m is not None:
            return m.group(1)
    if lang == "python" and (_BARE_ASSERT.match(first) or any(_BARE_ASSERT.match(x.strip()) for x in text.splitlines())):
        return "AssertionError"
    return "unknown"


def function_at(text: str, path: str, line: int) -> str:
    """The function a frame at repo-relative `path`:`line` is in, as the traceback names it; "" if it
    does not (pytest's long format and a panic location name none)."""
    base = re.escape(path.rsplit("/", 1)[-1])
    for pattern in (
        rf'File "[^"]*{base}", line {line}, in (\S+)',  # CPython
        rf'(?:^|[\s/"(]){base}:{line}: in (\S+)',  # pytest --tb=short
        rf"^\s*at (?:async )?([^\s(]+) \([^()\s]*{base}:{line}:\d+\)",  # V8
        rf"^\s*\d+: (\S+)\n\s+at [^\n]*{base}:{line}:\d+",  # Rust backtrace
    ):
        m = re.search(pattern, text, re.MULTILINE)
        if m is not None:
            return m.group(1)
    return ""


def project_frames(adapter: Adapter, text: str, root: str) -> list[dict]:
    """The frames inside the repository, innermost first, test files left out unless nothing else is
    left; at most MAX_FRAMES. Each is {path, line, function}."""
    found = adapter.frames(text, root)
    if adapter.name == "python":  # CPython and pytest print the outermost frame first
        found = list(reversed(found))
    source = [(p, n) for p, n in found if not adapter.is_test_path(p)]
    chosen = source or found
    return [{"path": p, "line": n, "function": function_at(text, p, n)} for p, n in chosen[:MAX_FRAMES]]


class _Scrub:
    """Strip ANSI and scratch paths, then redact, over a WHOLE field or file before anything is clipped.
    Counts what it redacted."""

    def __init__(self) -> None:
        self.count = 0

    def __call__(self, text: str) -> str:
        out, n = redact(SCRATCH.sub("", _ANSI.sub("", text)))
        self.count += n
        return out


def _text(path: str, errors: str) -> str:
    with open(path, "rb") as fh:
        return fh.read().decode("utf-8", errors=errors)


def _check_size(path: str) -> None:
    size = os.path.getsize(path)
    if size > MAX_INPUT_BYTES:
        raise ValueError(f"{path} is {size} bytes, over the {MAX_INPUT_BYTES}-byte limit")


def _raw_excerpt(path: str, scrub: _Scrub) -> str:
    """The end of the whole file, redacted as a whole first: reading only a tail window would start inside
    a private key whose BEGIN line it never saw. A file over the input limit gives no excerpt."""
    _check_size(path)
    return clip_tail(scrub(_text(path, "replace")), RAW_LIMIT)


def _read(adapter: Adapter, stdout: str | None, junit: str | None,
          scrub: _Scrub) -> tuple[str, dict[str, int], list[Failure]]:
    """(source, counts, failures), with secrets redacted before any clip. Raises ValueError, ET.ParseError
    or OSError for a report it cannot read; every supplied file is checked against MAX_INPUT_BYTES."""
    for supplied in (junit, stdout):
        if supplied is not None:
            _check_size(supplied)
    if junit is not None:
        counts, failures = parse_junit(junit, scrub)
        return "junit", counts, failures
    assert stdout is not None
    if adapter.name == "rust":
        with tempfile.TemporaryDirectory(prefix="pca-extract-failure-") as tmp:
            copy = os.path.join(tmp, os.path.basename(stdout))
            with open(copy, "w", encoding="utf-8") as fh:
                fh.write(scrub(_text(stdout, "replace")))
            try:
                counts, failures = adapter.read_report(copy)
            except ValueError as e:
                raise ValueError(str(e).replace(copy, stdout)) from None
        return "stdout", counts, failures
    if adapter.name == "python":
        counts, failures = parse_pytest_stdout(scrub(_text(stdout, "strict")))
        return "stdout", counts, failures
    raise ValueError(f"{adapter.name} stdout is not parsed; pass the runner's JUnit XML report with --junit")


def _bad(message: str) -> tuple[dict, int]:
    return {"error": message}, EXIT_BAD_ARGS


def extract(*, lang: str | None, repo: str | None, stdout: str | None, junit: str | None) -> tuple[dict, int]:
    """The failure record for one test run, and its exit code (EXIT_CODES; 2 for bad arguments).

    `junit`, when given, is the source of the record; `stdout` is then used only for the raw excerpt.
    """
    if stdout is None and junit is None:
        return _bad("pass --stdout FILE, --junit FILE, or both")
    for flag, path in (("--stdout", stdout), ("--junit", junit)):
        if path is not None and not os.path.isfile(path):
            return _bad(f"{flag}: no such file: {path}")
    if repo is not None and not os.path.isdir(repo):
        return _bad(f"--repo: no such directory: {repo}")
    if lang is None and repo is None:
        return _bad("pass --lang (python, typescript, rust) or --repo DIR to detect it")
    try:
        adapter = for_name(lang) if lang is not None else for_repo(repo or "")
    except UnsupportedLanguage as e:
        return _bad(str(e))
    root = os.path.abspath(repo) if repo is not None else _NO_ROOT

    reason = ""
    scrub = _Scrub()
    try:
        source, counts, failures = _read(adapter, stdout, junit, scrub)
    except (ValueError, ET.ParseError, OSError) as e:
        source, counts, failures = ("junit" if junit is not None else "stdout"), {}, []
        reason = f"{type(e).__name__}: {e}"
    counts = {k: counts.get(k, 0) for k in ("total", "passed", "failed", "errored", "skipped")}

    if reason:
        status = "parse_error"
    elif counts["total"] == 0:
        status, reason = "no_tests", "the report holds no test case; zero tests is never a pass"
    elif counts["failed"] + counts["errored"] or failures:
        status = "failed"
    elif counts["passed"] == 0:
        status = "no_tests"
        reason = f"all {counts['total']} case(s) were skipped; with no passing test, a run is never a pass"
    else:
        status = "passed"

    redactions = scrub.count
    safe: list[Failure] = []
    groups: dict[tuple, dict] = {}
    for f in failures:
        # Everything below, frames and identities included, is derived from redacted strings.
        message, n1 = redact(SCRATCH.sub("", _ANSI.sub("", f.message)))
        text, n2 = redact(SCRATCH.sub("", _ANSI.sub("", f.text)))
        # A JUnit name (`tests.test_calc::test_add`) becomes a node id; stdout already prints node ids.
        nodeid = adapter.nodeid(f.test, root) if repo is not None and source == "junit" else ""
        test, n3 = redact(nodeid or f.test)
        test = clip(test, TEST_LIMIT)
        redactions += n1 + n2 + n3
        frames = project_frames(adapter, text, root)
        cls = error_class(adapter.name, message, text)
        first = (message.strip().splitlines() or [""])[0]
        key = (cls, frames[0]["path"], frames[0]["line"]) if frames else (cls, "", first)
        safe.append(Failure(test=test, kind=f.kind, message=message, text=text))
        group = groups.get(key)
        if group is None:
            modules = list(dict.fromkeys(adapter.import_error_modules(text)))[:MAX_IMPORTS]
            groups[key] = {
                "error_class": cls,
                "kind": f.kind,
                "message": clip(message.strip(), MESSAGE_LIMIT),
                "tests": [test],
                "tests_total": 1,
                "frames": frames,
                "import_modules": modules,
                "excerpt": clip_tail(text.strip(), EXCERPT_LIMIT),
            }
        else:
            group["tests_total"] += 1
            if len(group["tests"]) < MAX_TESTS:
                group["tests"].append(test)

    all_groups = list(groups.values())
    summary = ""
    if safe:
        summary = failure_text(_Parsed(status="fail", total=counts["total"], skipped=counts["skipped"], failures=safe))

    fallback = status in ("no_tests", "parse_error")
    raw_excerpt = ""
    if fallback:
        excerpt_scrub = _Scrub()
        try:  # best effort: the file that could not be parsed may not be readable either
            raw_excerpt = _raw_excerpt(stdout if stdout is not None else junit or "", excerpt_scrub)
            redactions += excerpt_scrub.count
        except (ValueError, OSError) as e:
            raw_excerpt = ""
            reason = f"{reason}; raw excerpt unavailable ({type(e).__name__})" if reason else \
                f"raw excerpt unavailable ({type(e).__name__})"

    return {
        "lang": adapter.name,
        "source": source,
        "status": status,
        "fallback_to_raw": fallback,
        "reason": reason,
        "counts": {**counts, "groups": len(all_groups), "groups_omitted": max(len(all_groups) - MAX_GROUPS, 0)},
        "failure_groups": all_groups[:MAX_GROUPS],
        "summary": summary,
        "raw_excerpt": raw_excerpt,
        "redactions": redactions,
    }, EXIT_CODES[status]
