"""The TypeScript/JavaScript adapter: Vitest (JUnit XML) and Jest (JSON) runs, V8 stack frames.

Stdlib-only at import time. The runner comes from package.json's scripts.test (D22); Vitest and
Jest run, mocha and node's built-in runner are detected and refused (D21). PCA's node id is
`FILE::A > B > title` for both runners (D25), and read_report counts only the cases whose file and
name exactly match the selector (D9). The rebuilt command keeps the project's own settings from the
script's last invocation of its runner: leading TZ, LANG, LC_ALL and NODE_OPTIONS assignments, and
the --project and --typecheck flags (--config was always kept).
"""

from __future__ import annotations

import base64
import binascii
import functools
import json
import os
import re
import shlex
import warnings
import xml.etree.ElementTree as ET
from collections.abc import Callable
from typing import Any, NamedTuple

from pca.lang import register
from pca.lang.base import Adapter, TestCommand, to_repo
from pca.lang.junit import Failure, clip, clip_tail

# Where the Node image installs the project's dependencies; prepare_tree links each entry into the tree.
DEPS_NODE_MODULES = "/deps/node_modules"
# Caches a test run creates under node_modules (Vite's bundled config, Vitest's and Babel's caches): never
# linked from the image, so the tree's own node_modules keeps them writable.
TOOL_CACHES = frozenset({".cache", ".vite", ".vite-temp", ".vitest", ".vitest-cache"})

# Vitest under an address-space cap, measured on htmlparser2 (216 tests) in the sandbox's container
# (--memory 2g, runner, 2026-12-02, .orchestrate/phase8/t15-measure.md): 3 GiB hangs; 4, 5 and 6 GiB
# pass; 8 GiB aborts with a V8 heap OOM; 16 GiB fails at start ("WebAssembly.instantiate(): Out of
# memory"); no cap and 1 TiB pass. A window that narrow and unexplained is no cap to ship, so a Vitest
# run gets 1 TiB, in effect none: its memory is held by V8's own limits and the container's 2 GiB
# cgroup. Measured at 1 TiB: a Buffer bomb comes back as a failed test ("Array buffer allocation
# failed") and a heap bomb as V8's heap-limit abort, both contained inside node. Jest runs under the
# default cap (measured).
VITEST_AS_LIMIT_MB = 1 << 20

# json.load holds the raw text and the decoded report at once: an 11.6 MB report of 5,000 failing
# tests measured 21 ms and a 27.8 MB peak. Larger reports are refused, not decoded (budget 50 MB).
JEST_MAX_BYTES = 12 * 1024 * 1024
VITEST_MAX_BYTES = 12 * 1024 * 1024  # the JUnit file is parsed whole, so it needs the same bound

SUPPORTED = ("vitest", "jest")
_LOOKED_FOR = "vitest, jest, mocha, node --test"

# The test script's leading `VAR=value` assignments that reach the rebuilt command; every other one
# is dropped, as are runner flags other than --config, --project and --typecheck.
PASSED_ENV = ("TZ", "LANG", "LC_ALL", "NODE_OPTIONS")
# A script that expands to more runner invocations than this is refused, not expanded.
MAX_INVOCATIONS = 1000
# read_outcomes' values, mildest first: one identity reported twice keeps its most severe outcome.
_SEVERITY = {"passed": 0, "skipped": 1, "failed": 2, "errored": 3}

# TypeScript's own resolution rule for a JavaScript extension in a specifier: the sources it can name.
_TS_SOURCE_OF = {".js": (".ts", ".tsx"), ".jsx": (".tsx",), ".mjs": (".mts",), ".cjs": (".cts",)}
TEST_PATH = re.compile(r"(^|/)(__tests__|tests?)/|(^|/)[^/]*\.(test|spec)\.[^/]+$")

# V8:  at fn (/abs/file.ts:3:9)  |  at /abs/file.ts:3:9  |  at async fn (file:///abs/file.mjs:3:9)
_FRAME_V8 = re.compile(r"^\s*at (?:.*?\()?(?:file://)?([^\s()]+?):(\d+):\d+\)?\s*$", re.MULTILINE)
# Vitest's error output: U+276F, then ` src/a.test.ts:5:17`, or with the function first:
# ` Tokenizer.write src/Tokenizer.ts:3:9` (words before the path are skipped; the path has no spaces)
_FRAME_VITEST = re.compile(r"^\s*" + "\u276f" + r" (?:\S+ )*(?:.*?\()?([^\s()]+?):(\d+):\d+\)?\s*$", re.MULTILINE)
_ANSI = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
# verify()'s scratch copy of the repo, as loop.py's _SCRATCH (src/pca/agent/loop.py:194), anchored at the
# start of a captured path: /tmp/pca-verify-NAME/repo/src/a.ts -> src/a.ts, even if src/a.ts is not on disk.
_SCRATCH_TREE = re.compile(r"^/(?:private/)?(?:tmp|var/folders/[^\s'\"]+?/T)/pca-verify-[^/\s'\"]+/repo/")
# Vitest's and Jest's title placeholders: %% (a literal %), printf-style %s %d %i %f %p %o %O %j %#,
# and $0 / $name / $name.field (a table row's value).
_TITLE_PLACEHOLDER = re.compile(r"%%|%[sdifpoOj#]|\$(?:\d+|[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z0-9_]+)*)")
_ENV_ASSIGN = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
_JS_SPECIAL = re.compile(r"[.*+?^${}()|[\]\\]")
_JEST_REPORT = re.compile(r"^jest-([A-Za-z0-9_-]+)\.json$")
_SHELL_PUNCT = frozenset("();<>|&")
# A command word's last path part -> the runner it starts.
_BIN_NAMES = {
    "vitest": "vitest", "vitest.mjs": "vitest",
    "jest": "jest", "jest.js": "jest",
    "mocha": "mocha", "_mocha": "mocha",
}
# Jest per-test statuses other than passed and failed: the test did not run.
_JEST_SKIPPED = frozenset({"pending", "todo", "skipped", "disabled"})

# Tier 3 (T14): the files that configure ESLint, and tsc's `--pretty false` diagnostics.
ESLINT_CONFIGS = (
    "eslint.config.js", "eslint.config.mjs", "eslint.config.cjs", "eslint.config.ts",
    ".eslintrc", ".eslintrc.json", ".eslintrc.js", ".eslintrc.cjs", ".eslintrc.yml", ".eslintrc.yaml",
)
_TSC_LINE = re.compile(
    r"^(?P<file>.+?)\((?P<line>\d+),(?P<col>\d+)\): error (?P<code>TS\d+): (?P<message>.*)$"
)
_TSC_GLOBAL = re.compile(r"^error (?P<code>TS\d+): (?P<message>.*)$")


class Runner(NamedTuple):
    name: str  # vitest | jest | mocha | node:test
    config: str | None = None  # the value of --config or -c in the test command
    flags: tuple[str, ...] = ()  # its --project / --typecheck words, as written
    env: tuple[tuple[str, str], ...] = ()  # its PASSED_ENV assignments, script order, last wins
    warnings: tuple[str, ...] = ()  # the script's settings the rebuilt command does not reproduce


class _Run(NamedTuple):
    """One runner invocation the test script makes."""

    runner: Runner  # name, config and flags
    env: dict[str, str]  # every leading VAR=value in effect for it, the innermost script's last


class RunnerError(ValueError):
    """package.json names no test runner PCA can run. The message says what was looked for."""


class StaticCheck(NamedTuple):
    """One tier-3 check: its name, its argv (run with cwd = the tree), and its output parser.

    `parse(stdout, tree)` returns (issues, warnings), each a list of {file, line, code, message},
    and raises ValueError on output it cannot read.
    """

    name: str
    argv: list[str]
    parse: Callable[[str, str], tuple[list[dict[str, Any]], list[dict[str, Any]]]]
class _Case(NamedTuple):
    file: str  # repo-relative
    name: str  # "A > B > title"; "" for a file that failed to run
    outcome: str  # passed | failed | errored | skipped
    failure: Failure | None
    test: str  # the report name: the string Failure.test carries for this case


# ------------------------------------------------------------------------------ the runner


def _config(args: list[str]) -> str | None:
    for i, arg in enumerate(args):
        for flag in ("--config", "-c"):
            if arg == flag and i + 1 < len(args):
                return args[i + 1]
            if arg.startswith(flag + "="):
                return arg[len(flag) + 1 :]
    return None


def _flags(args: list[str]) -> tuple[str, ...]:
    """The runner flags that pass through, in order: `--project X`, `--project=X`, `--typecheck`,
    `--typecheck.only` and any one-word `--typecheck...=VALUE`."""
    out: list[str] = []
    i = 0
    while i < len(args):
        arg = args[i]
        if arg == "--project" and i + 1 < len(args):
            out += [arg, args[i + 1]]
            i += 2
            continue
        if (
            arg.startswith("--project=")
            or arg in ("--typecheck", "--typecheck.only")
            or (arg.startswith("--typecheck") and "=" in arg)
        ):
            out.append(arg)
        i += 1
    return tuple(out)


def _runner_in(words: list[str]) -> Runner | None:
    """The test runner one shell command starts, from its words; None when it starts none."""
    if os.path.basename(words[0]) == "node" and "--test" in words[1:]:
        return Runner("node:test")
    for i, word in enumerate(words):
        name = _BIN_NAMES.get(word.rsplit("/", 1)[-1])
        if name is not None:
            return Runner(name, _config(words[i + 1 :]), _flags(words[i + 1 :]))
    return None


def _script_ref(words: list[str]) -> str | None:
    """The package.json script `npm run X`, `npm test`, `yarn X` or `pnpm X` runs, or None."""
    if words[0] not in ("npm", "yarn", "pnpm"):
        return None
    rest = [w for w in words[1:] if not w.startswith("-")]
    if not rest:
        return None
    if rest[0] in ("run", "run-script"):
        return rest[1] if len(rest) > 1 else None
    if rest[0] in ("test", "t"):
        return "test"
    return None if words[0] == "npm" else rest[0]


def _scan(
    cmd: str, scripts: dict[str, Any], stack: frozenset[str], memo: dict[str, list[_Run]]
) -> list[_Run]:
    """Every runner invocation `cmd` makes, in order, each with the leading assignments in effect
    for it. npm/yarn/pnpm script references are followed: one already being expanded (in `stack`)
    is skipped, so a cycle ends; a script expanded before is replayed from `memo` under the new
    reference's assignments (an assignment inside the script wins over the reference's, as in sh).
    More than MAX_INVOCATIONS invocations is a RunnerError."""
    lexer = shlex.shlex(cmd, posix=True, punctuation_chars=True)
    lexer.whitespace_split = True
    try:
        words = list(lexer)
    except ValueError as exc:
        raise RunnerError(f"cannot parse the test command {cmd!r}: {exc}") from None
    found: list[_Run] = []
    segment: list[str] = []
    for word in [*words, ";"]:
        if not word or not set(word) <= _SHELL_PUNCT:
            segment.append(word)
            continue
        own: dict[str, str] = {}
        while segment and _ENV_ASSIGN.match(segment[0]):
            key, _, value = segment.pop(0).partition("=")
            own[key] = value
        if segment:
            ref = _script_ref(segment)
            if ref is not None and isinstance(scripts.get(ref), str):
                if ref not in stack:
                    if ref not in memo:
                        memo[ref] = _scan(scripts[ref], scripts, stack | {ref}, memo)
                    found += [r._replace(env={**own, **r.env}) for r in memo[ref]]
            else:
                hit = _runner_in(segment)
                if hit is not None:
                    found.append(_Run(hit, own))
        if len(found) > MAX_INVOCATIONS:
            raise RunnerError(
                f"the test command {cmd!r} expands to more than {MAX_INVOCATIONS} runner invocations"
            )
        segment = []
    return found


def _settings(run: _Run) -> list[str]:
    """The invocation's passed settings as words: `VAR=value` per PASSED_ENV assignment, then flags."""
    env = [f"{k}={v}" for k, v in run.env.items() if k in PASSED_ENV]
    return [*env, *run.runner.flags]


def _selected(runs: list[_Run], source: str) -> Runner:
    """The script's LAST invocation of its runner, with that invocation's PASSED_ENV assignments
    and passed flags. One warning names the distinct settings of the earlier invocations that
    differ from it (the rebuilt command runs once, under the last one's), and one names each passed
    variable whose value holds `$` or a backquote, which only a shell could expand: it is dropped."""
    last = runs[-1]
    env: list[tuple[str, str]] = []
    notes: list[str] = []
    for key, value in last.env.items():
        if key not in PASSED_ENV:
            continue
        if "$" in value or "`" in value:
            notes.append(f"{source}: {key}={value} needs a shell to expand, so the run does not get it")
        else:
            env.append((key, value))
    mine = _settings(last)
    others = list(dict.fromkeys(" ".join(_settings(r)) or "no settings" for r in runs[:-1]
                                if _settings(r) != mine))
    if others:
        notes.insert(0, (
            f"{source} runs {last.runner.name} {len(runs)} times; PCA runs it once, with the last "
            f"invocation's settings ({' '.join(mine) or 'no settings'}), not with: {', '.join(others)}"
        ))
    return last.runner._replace(env=tuple(env), warnings=tuple(notes))


def _describe(runner: Runner) -> str:
    return runner.name if runner.config is None else f"{runner.name} --config {runner.config}"


def _supported(runner: Runner, source: str) -> Runner:
    if runner.name in SUPPORTED:
        return runner
    raise RunnerError(
        f"{source} uses {runner.name}, which PCA does not support yet (supported: vitest, jest)"
    )


def resolve_runner(tree: str) -> Runner:
    """The one test runner package.json's scripts.test starts (D22); RunnerError otherwise."""
    path = os.path.join(tree, "package.json")
    try:
        with open(path, encoding="utf-8") as fh:
            pkg = json.load(fh)
    except FileNotFoundError:
        raise RunnerError(f"{path} not found; PCA reads the test runner from package.json") from None
    except (OSError, ValueError) as exc:
        raise RunnerError(f"cannot read {path}: {exc}") from None
    if not isinstance(pkg, dict):
        raise RunnerError(f"{path} is not a JSON object")
    scripts = pkg.get("scripts") if isinstance(pkg.get("scripts"), dict) else {}
    cmd = scripts.get("test")
    if isinstance(cmd, str) and cmd.strip():
        source = f"scripts.test {cmd!r}"
        runs = _scan(cmd, scripts, frozenset({"test"}), {})
        found = list(dict.fromkeys(Runner(r.runner.name, r.runner.config) for r in runs))
        if not found:
            raise RunnerError(
                f"{source} runs no test runner PCA recognises (looked for {_LOOKED_FOR})"
            )
        if len(found) > 1:
            names = ", ".join(_describe(r) for r in found)
            raise RunnerError(f"{source} is ambiguous: it runs {names}; PCA needs exactly one runner")
        return _supported(_selected(runs, source), source)
    deps: dict[str, Any] = {}
    for key in ("dependencies", "devDependencies"):
        if isinstance(pkg.get(key), dict):
            deps.update(pkg[key])
    named = [name for name in SUPPORTED if name in deps]
    if len(named) == 1:
        return Runner(named[0])
    if named:
        raise RunnerError(
            "package.json has no scripts.test and depends on both vitest and jest; "
            "PCA needs a scripts.test that names one"
        )
    if "mocha" in deps:
        return _supported(Runner("mocha"), "package.json's dependencies")
    raise RunnerError(
        f"package.json has no scripts.test and no vitest or jest dependency (looked for {_LOOKED_FOR})"
    )


# ---------------------------------------------------------------------------- the command


def _split(entry: str) -> tuple[str, str | None]:
    """`FILE::A > B > title` -> (FILE, `A > B > title`); a bare `FILE` -> (FILE, None)."""
    file, sep, name = entry.partition("::")
    return file, (name if sep else None)


def js_regex(text: str) -> str:
    """`text` as a JavaScript regex that matches it literally (valid with and without the u flag)."""
    return _JS_SPECIAL.sub(r"\\\g<0>", text)


def _anchored(names: list[str]) -> str:
    alts = [js_regex(n) for n in names]
    return f"^{alts[0]}$" if len(alts) == 1 else "^(?:" + "|".join(alts) + ")$"


def jest_report_path(report_dir: str, tree: str) -> str:
    """Where Jest writes its JSON. Jest's file names are absolute, so the report's own name carries
    the tree's real path (URL-safe base64), and read_report makes them repo-relative from it."""
    token = base64.urlsafe_b64encode(os.fsencode(os.path.realpath(tree))).decode("ascii").rstrip("=")
    if len(token) > 200:
        raise ValueError(f"tree path too long to carry in the Jest report name: {tree}")
    return os.path.join(report_dir, f"jest-{token}.json")


def _jest_root(path: str) -> str | None:
    m = _JEST_REPORT.match(os.path.basename(path))
    if m is None:
        return None
    token = m.group(1)
    try:
        return os.fsdecode(base64.urlsafe_b64decode(token + "=" * (-len(token) % 4)))
    except (binascii.Error, ValueError):
        return None


def _env(home: str) -> dict[str, str]:
    """An allowlist: no proxy or registry variables reach the runner."""
    return {
        "PATH": "/usr/local/bin:/usr/bin:/bin",
        "HOME": home,  # Vitest fails to create its API token without a writable HOME (measured)
        "TMPDIR": home,
        "LC_ALL": "C.UTF-8",
        "LANG": "C.UTF-8",
        "CI": "true",
        "NO_COLOR": "1",
        "FORCE_COLOR": "0",
    }


# ----------------------------------------------------------------------------- the report


def _failure(test: str, kind: str, texts: list[Any]) -> Failure:
    text = _ANSI.sub("", "\n\n".join(str(t) for t in texts))
    first = next((line.strip() for line in text.splitlines() if line.strip()), "")
    return Failure(test=test, kind=kind, message=clip(first, 500), text=clip_tail(text, 2000))


def _jest_name(test: dict[str, Any]) -> str:
    if "title" in test:
        return " > ".join([*(str(a) for a in test.get("ancestorTitles") or []), str(test["title"])])
    return str(test.get("fullName", ""))


def _rel(path: str, root: str | None) -> str:
    if root:
        prefix = root.rstrip("/") + "/"
        if path.startswith(prefix):
            return path[len(prefix) :]
    return path


def _jest_cases(path: str) -> list[_Case]:
    size = os.path.getsize(path)  # a missing report raises OSError: a crash, not 0 of 0
    if size > JEST_MAX_BYTES:
        raise ValueError(f"Jest report {path} is {size} bytes, over the {JEST_MAX_BYTES}-byte limit")
    with open(path, "rb") as fh:
        data = json.load(fh)  # empty or truncated: json.JSONDecodeError, a ValueError
    files = data.get("testResults") if isinstance(data, dict) else None
    if not isinstance(files, list):
        raise ValueError(f"Jest report {path} has no testResults list")
    root = _jest_root(path)
    cases: list[_Case] = []
    for entry in files:
        file = _rel(str(entry.get("name") or entry.get("testFilePath") or ""), root)
        tests = entry.get("assertionResults", entry.get("testResults")) or []
        any_failed = False
        for test in tests:
            name = _jest_name(test)
            status = test.get("status")
            if status == "passed":
                cases.append(_Case(file, name, "passed", None, f"{file}::{name}"))
            elif status == "failed":
                any_failed = True
                messages = test.get("failureMessages") or []
                failure = _failure(f"{file}::{name}", "failure", messages)
                cases.append(_Case(file, name, "failed", failure, failure.test))
            elif status in _JEST_SKIPPED:
                cases.append(_Case(file, name, "skipped", None, f"{file}::{name}"))
            else:
                raise ValueError(f"Jest report {path}: unknown status {status!r} for {file}::{name}")
        err = entry.get("testExecError")
        if (err or entry.get("status") == "failed") and not any_failed:
            err = err if isinstance(err, dict) else {}
            sources = (entry.get("message"), entry.get("failureMessage"), err.get("stack"), err.get("message"))
            text = next((s for s in sources if s), "the file failed to run and Jest gave no message")
            cases.append(_Case(file, "", "errored", _failure(file, "error", [text]), file))
    return cases


def _vitest_cases(path: str) -> list[_Case]:
    """Every testcase, read with parse_junit's rules (same names, outcomes and clipping)."""
    size = os.path.getsize(path)  # a missing report raises OSError: a crash, not 0 of 0
    if size > VITEST_MAX_BYTES:
        raise ValueError(f"Vitest report {path} is {size} bytes, over the {VITEST_MAX_BYTES}-byte limit")
    root = ET.parse(path).getroot()
    suites = [root] if root.tag == "testsuite" else list(root.iter("testsuite"))
    cases: list[_Case] = []
    for suite in suites:
        for case in suite.iter("testcase"):
            file, name = case.get("classname", ""), case.get("name", "")
            test = f"{file}::{name}".strip(":")
            for node, kind, outcome in (("failure", "failure", "failed"), ("error", "error", "errored")):
                found = case.find(node)
                if found is None:
                    continue
                message = clip(found.get("message", ""), 500)
                failure = Failure(test=test, kind=kind, message=message, text=clip_tail(found.text or "", 2000))
                cases.append(_Case(file, name, outcome, failure, test))
                break
            else:
                outcome = "skipped" if case.find("skipped") is not None else "passed"
                cases.append(_Case(file, name, outcome, None, test))
    return cases


def _tally(
    cases: list[_Case], selector: list[str]
) -> tuple[dict[str, int], list[Failure], dict[str, str]]:
    """Counts, failures and per-test outcomes of `cases`, keeping only exact selector matches (D9).

    A selector entry that no executed case answers makes the whole run 0 of 0 with no outcomes,
    which verify reports as no_tests. A file that failed to run (name "") answers every entry for
    that file. Outcomes map each counted case's report name (`_Case.test`, the string Failure.test
    carries) to its outcome; a name counted twice keeps its most severe outcome.
    """
    if selector:
        entries = [_split(e) for e in selector]
        whole = {f for f, n in entries if n is None}
        exact = {(f, n) for f, n in entries if n is not None}
        exact_files = {f for f, _ in exact}
        cases = [
            c for c in cases
            if c.file in whole or (c.file, c.name) in exact or (c.name == "" and c.file in exact_files)
        ]
        ran = [c for c in cases if c.outcome != "skipped"]
        ran_files = {c.file for c in ran}
        ran_pairs = {(c.file, c.name) for c in ran}
        broken = {c.file for c in ran if c.name == ""}
        for f, n in entries:
            if not (f in ran_files if n is None else (f, n) in ran_pairs or f in broken):
                return {"total": 0, "failed": 0, "errored": 0, "skipped": 0, "passed": 0}, [], {}
    counts = {"total": len(cases), "failed": 0, "errored": 0, "skipped": 0}
    failures: list[Failure] = []
    outcomes: dict[str, str] = {}
    for c in cases:
        if c.outcome != "passed":
            counts[c.outcome] += 1
        if c.failure is not None:
            failures.append(c.failure)
        if c.test not in outcomes or _SEVERITY[c.outcome] > _SEVERITY[outcomes[c.test]]:
            outcomes[c.test] = c.outcome
    counts["passed"] = counts["total"] - counts["failed"] - counts["errored"] - counts["skipped"]
    return counts, failures, outcomes


# ------------------------------------------------------------------------- static checks


def _issue(file: str, line: int, code: str, message: str) -> dict[str, Any]:
    return {"file": file, "line": line, "code": code, "message": message}


def _tree_rel(path: str, tree: str) -> str:
    """`path` relative to the tree (or its real path) when it lies inside; unchanged otherwise."""
    for root in (tree, os.path.realpath(tree)):
        rel = _rel(path, root)
        if rel != path:
            return rel
    return path


def parse_tsc(text: str, tree: str) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """tsc `--pretty false` output -> (issues, []). A line tsc does not print raises ValueError."""
    issues: list[dict[str, Any]] = []
    for raw in text.splitlines():
        line = raw.rstrip()
        if not line.strip():
            continue
        m = _TSC_LINE.match(line)
        if m:
            issues.append(_issue(_tree_rel(m["file"], tree), int(m["line"]), m["code"], m["message"]))
            continue
        m = _TSC_GLOBAL.match(line)
        if m:  # a project-level error (tsconfig, options): no file, and it fails the check
            issues.append(_issue("", 0, m["code"], m["message"]))
            continue
        if line[:1] in (" ", "\t") and issues:
            issues[-1]["message"] += "\n" + line.strip()
            continue
        raise ValueError(f"unrecognised tsc output line: {line[:200]!r}")
    return issues, []


def parse_eslint(text: str, tree: str) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """eslint `--format json` -> (severity-2 issues, severity-1 warnings); ValueError otherwise."""
    try:
        data = json.loads(text)
    except ValueError as exc:
        raise ValueError(f"eslint output is not JSON: {exc}") from None
    if not isinstance(data, list):
        raise ValueError("eslint JSON is not an array of results")
    issues: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []
    for res in data:
        if not (
            isinstance(res, dict)
            and isinstance(res.get("filePath"), str)
            and isinstance(res.get("messages"), list)
        ):
            raise ValueError("an eslint result lacks filePath or messages")
        file = _tree_rel(res["filePath"], tree)
        for msg in res["messages"]:
            if not isinstance(msg, dict):
                raise ValueError("an eslint message is not an object")
            line = msg.get("line")
            item = _issue(
                file,
                line if isinstance(line, int) else 0,
                str(msg.get("ruleId") or ""),
                str(msg.get("message", "")),
            )
            severity = msg.get("severity")
            if severity == 2:
                issues.append(item)
            elif severity == 1:
                warnings.append(item)
            else:
                raise ValueError(f"eslint message severity {severity!r} is neither 1 nor 2")
    return issues, warnings


def _package(tree: str) -> dict[str, Any]:
    """package.json as a dict; {} when it is missing, unreadable or not an object."""
    try:
        with open(os.path.join(tree, "package.json"), encoding="utf-8") as fh:
            pkg = json.load(fh)
    except (OSError, ValueError):
        return {}
    return pkg if isinstance(pkg, dict) else {}


def find_static_checks(tree: str) -> list[StaticCheck]:
    """tsc and eslint, each only when the project configures it and depends on it (D34)."""
    pkg = _package(tree)
    deps: dict[str, Any] = {}
    for key in ("dependencies", "devDependencies"):
        if isinstance(pkg.get(key), dict):
            deps.update(pkg[key])
    bin_dir = os.path.join(tree, "node_modules", ".bin")
    checks: list[StaticCheck] = []
    if os.path.isfile(os.path.join(tree, "tsconfig.json")) and "typescript" in deps:
        argv = [os.path.join(bin_dir, "tsc"), "--noEmit", "--pretty", "false", "-p", "tsconfig.json"]
        checks.append(StaticCheck("tsc", argv, parse_tsc))
    configured = "eslintConfig" in pkg or any(
        os.path.isfile(os.path.join(tree, n)) for n in ESLINT_CONFIGS
    )
    if configured and "eslint" in deps:
        argv = [os.path.join(bin_dir, "eslint"), "--format", "json", "."]
        checks.append(StaticCheck("eslint", argv, parse_eslint))
    return checks


# ---------------------------------------------------------------------------- the adapter


_TEST_CALL = re.compile(r"""^\s*(?:it|test)(?:\.(?:only|skip|todo|concurrent))?\(\s*(['"`])(.+?)\1""")
_IMPORT_ERROR = re.compile(
    r"""Cannot find module '([^']+)'|Failed to (?:resolve|load url) (?:import )?"?([^"\s]+)"?""")


@functools.lru_cache(maxsize=1024)
def _title_regex(template: str) -> re.Pattern[str]:
    parts: list[str] = []
    pos = 0
    for m in _TITLE_PLACEHOLDER.finditer(template):
        parts.append(re.escape(template[pos:m.start()]))
        parts.append("%" if m.group() == "%%" else ".+?")
        pos = m.end()
    parts.append(re.escape(template[pos:]))
    return re.compile("".join(parts), re.DOTALL)


def title_matches(template: str, title: str) -> bool:
    """Whether `title`, as Vitest or Jest reports it, is an expansion of the table-test `template`
    written in the source: each placeholder matches one or more characters, the rest literally,
    anchored at both ends. 'T > emits %s' matches 'T > emits a</b ' (t15-measure.md section 11)."""
    return _title_regex(template).fullmatch(title) is not None


class TypeScriptAdapter(Adapter):
    name = "typescript"
    syntax_module = "pca.lang.typescript_syntax"
    extensions = (".ts", ".tsx", ".mts", ".cts", ".js", ".jsx", ".mjs", ".cjs")
    markers = ("package.json",)
    ignore = ("node_modules", "dist", "build", "coverage")
    skip_marks = (".skip(", "xit(", "xdescribe(", ".todo(", ".only(")
    assert_starts = ("expect(", "assert(", "assert.")
    line_comment = ("//",)

    def runner(self, tree: str) -> Runner:
        return resolve_runner(tree)

    def is_test_path(self, rel: str) -> bool:
        return TEST_PATH.search(rel) is not None

    def test_command(self, tree: str, home: str, selector: list[str], report_dir: str) -> TestCommand:
        runner = resolve_runner(tree)
        entries = [_split(e) for e in selector]
        files = list(dict.fromkeys(f for f, _ in entries))
        names = list(dict.fromkeys(n for _, n in entries if n is not None))
        by_name = bool(names) and all(n is not None for _, n in entries)
        config = ["--config", runner.config] if runner.config else []
        flags = list(runner.flags)  # right after the subcommand: a flag always follows them
        exe = os.path.join(tree, "node_modules", ".bin", runner.name)
        if runner.name == "vitest":
            report = os.path.join(report_dir, "vitest.xml")
            argv = [
                exe, "run", *flags, "--reporter=junit", f"--outputFile={report}",
                "--pool=forks", "--maxWorkers=1", "--no-file-parallelism",  # one worker process
                *config, *files,
            ]
            pattern = _anchored(names) if by_name else ""
        else:
            report = jest_report_path(report_dir, tree)
            argv = [
                exe, *flags, "--ci", "--runInBand", "--json", f"--outputFile={report}",
                *config, *(js_regex(f) for f in files),
            ]
            pattern = _anchored([n.replace(" > ", " ") for n in names]) if by_name else ""
        if pattern:
            argv += ["-t", pattern]
        return TestCommand(argv=argv, env={**_env(home), **dict(runner.env)}, report=report)

    def prepare_tree(self, tree: str) -> None:
        """A node_modules of the tree's own: a real directory whose entries link into the image's
        read-only DEPS_NODE_MODULES. Tools write beside the dependencies: Vite bundles a TS config into
        node_modules/.vite-temp and Vitest keeps its cache there. One link into the image refused those
        writes under --read-only, and Node reports that refusal from a recursive mkdir as ENOENT, which
        Vite does not tolerate: every such Vitest run crashed (cheerio, htmlparser2; 2026-12-02)."""
        link = os.path.join(tree, "node_modules")
        if not os.path.isdir(DEPS_NODE_MODULES):
            return
        if os.path.lexists(link):
            # The repository's own node_modules wins, so the tests run against it, not the image's.
            warnings.warn(
                f"{link} already exists: the image's prebuilt dependencies are not linked in",
                RuntimeWarning,
                stacklevel=2,
            )
            return
        os.mkdir(link)
        for name in sorted(os.listdir(DEPS_NODE_MODULES)):
            if name not in TOOL_CACHES:
                os.symlink(os.path.join(DEPS_NODE_MODULES, name), os.path.join(link, name))

    def as_limit_mb(self, tree: str, default_mb: int) -> int:
        try:
            runner = resolve_runner(tree)
        except RunnerError:
            return default_mb  # test_command raises the same error where the CLI shows it
        return max(VITEST_AS_LIMIT_MB, default_mb) if runner.name == "vitest" else default_mb

    def static_checks(self, tree: str) -> list[StaticCheck]:
        return find_static_checks(tree)

    def static_env(self, home: str) -> dict[str, str]:
        """The same allowlist the test runner gets."""
        return _env(home)

    def read_report(
        self, path: str, selector: list[str] | None = None, exit_code: int | None = None
    ) -> tuple[dict[str, int], list[Failure]]:
        counts, failures, _ = self._read(path, selector, exit_code)
        return counts, failures

    def read_outcomes(
        self, path: str, selector: list[str] | None = None, exit_code: int | None = None
    ) -> dict[str, str]:
        """`Report.outcomes` (verify finds this method with getattr): each counted case's report
        name, the string its Failure.test carries (`FILE::A > B > title`, or `FILE` for a file that
        failed to run), -> passed | failed | errored | skipped, under read_report's selector rule;
        {} when the selector matched nothing. Raises what read_report raises."""
        return self._read(path, selector, exit_code)[2]

    def _read(
        self, path: str, selector: list[str] | None, exit_code: int | None
    ) -> tuple[dict[str, int], list[Failure], dict[str, str]]:
        """Counts, failures and outcomes from one read of the report."""
        cases = _vitest_cases(path) if path.endswith(".xml") else _jest_cases(path)
        # A worker that dies mid-run (V8's heap-limit abort) can leave a report that still says
        # every test passed while the runner exits 1 (measured on Vitest, t15-measure.md section 9).
        # A nonzero exit that no failure explains is a crash, never a pass. It is decided on every
        # case the run executed, before the selector filter, as the Rust adapter does: one run of two
        # files also runs each file's same-named tests (-t is one pattern), and an unselected one that
        # fails explains the exit while both selected tests passed (P38).
        if exit_code not in (None, 0) and not any(c.outcome in ("failed", "errored") for c in cases):
            raise ValueError(f"the runner exited {exit_code} but its report counts no failure: "
                             "an unexplained exit, scored as a crash")
        return _tally(cases, selector or [])

    def test_name(self, line: str) -> str | None:
        """The title of an `it(...)` or `test(...)` call opened on this line (also `.only`/`.skip`)."""
        m = _TEST_CALL.match(line)
        return m.group(2) if m else None

    def import_error_modules(self, text: str) -> list[str]:
        """Module specifiers named by Node's and Vite's resolution errors, in order of appearance."""
        return [m.group(1) or m.group(2) for m in _IMPORT_ERROR.finditer(text)]

    def module_files(self, dotted: str) -> list[str]:
        """Repo paths a relative or root-relative specifier can resolve to; [] for a package name."""
        spec = dotted.lstrip("/")
        if dotted.startswith("./"):
            spec = dotted[2:]
        elif not (dotted.startswith("/") or "/" in dotted.split("@", 1)[-1]) or dotted.startswith(".."):
            return []
        base, ext = os.path.splitext(spec)
        if ext in _TS_SOURCE_OF:  # NodeNext/ESM: './config.js' names the compiled form of config.ts
            return [base + e for e in _TS_SOURCE_OF[ext]] + [spec]
        if ext in self.extensions:
            return [spec]
        exts = (".ts", ".tsx", ".mts", ".cts", ".js", ".jsx", ".mjs", ".cjs")
        return [spec + e for e in exts] + [f"{spec}/index{e}" for e in exts]

    def suite_args(self, repo: str) -> list[str]:
        return []  # the whole suite is the runner with no file filter

    def span_ref(self, nodeid: str) -> tuple[str, str] | None:
        """`FILE::A > B > title` points at the test span typescript_syntax names `A > B > title`."""
        if "::" not in nodeid:
            return None
        file, name = nodeid.split("::", 1)
        return (file, name) if file and name else None

    def title_matches(self, template: str, title: str) -> bool:
        """A table test's reported title against its span's template name (spans.span_for_nodeid)."""
        return title_matches(template, title)

    def nodeid(self, report_name: str, repo: str) -> str:
        """Report names are already `FILE::A > B > title`; an absolute FILE is made relative."""
        if "::" not in report_name:
            return report_name
        file, name = report_name.split("::", 1)
        if not os.path.isabs(file):
            return report_name
        rel = to_repo(file, os.path.abspath(repo))
        return "" if rel is None else f"{rel}::{name}"

    def frames(self, text: str, repo: str) -> list[tuple[str, int]]:
        """Stack frames inside `repo`, in text order, as (repo-relative path, line); a
        verify scratch-tree path is made repo-relative."""
        root = os.path.abspath(repo)
        hits = sorted(
            (m.start(), m.group(1), int(m.group(2)))
            for rx in (_FRAME_V8, _FRAME_VITEST)
            for m in rx.finditer(text)
        )
        seen: list[tuple[str, int]] = []
        for _, p, line in hits:
            p = _SCRATCH_TREE.sub("", p, count=1)
            if p.startswith("node:") or p.startswith("node_modules/") or "/node_modules/" in p:
                continue
            rel = to_repo(p, root)
            if rel is not None and (rel, line) not in seen:
                seen.append((rel, line))
        return seen


TYPESCRIPT = TypeScriptAdapter()
register(TYPESCRIPT)
