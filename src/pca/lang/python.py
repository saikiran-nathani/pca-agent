"""The Python adapter: pytest with a JUnit report, CPython and pytest tracebacks.

Every hook is a verbatim move of code that lives elsewhere today: verify._run_pytest's argv,
verify._env and verify.TEST_PATH, loop.nodeid_from_junit, spans' frame and import-error regexes,
chain's skip and assert markers, env.suite_args. Stdlib-only at import time.
"""

from __future__ import annotations

import os
import re
import sys

from pca.lang import register
from pca.lang.base import Adapter, TestCommand, to_repo
from pca.lang.junit import Failure, parse_junit

# What counts as a test file when deciding whether a patch touched the oracle.
TEST_PATH = re.compile(r"(^|/)(tests?|testing)/|(^|/)test_[^/]*\.py$|(^|/)[^/]*_test\.py$|(^|/)conftest\.py$")

# CPython:  File "/abs/or/rel/path.py", line 42, in func
_FRAME_PY = re.compile(r'File "([^"]+\.py)", line (\d+)')
# pytest --tb=short/long:  path/to/file.py:42: in func   |   path/to/file.py:42: AssertionError
_FRAME_PYTEST = re.compile(r"^([^\s:]+\.py):(\d+):", re.MULTILINE)

_CANNOT_IMPORT = re.compile(r"cannot import name '(\w+)' from '([\w.]+)' \(([^)\s]+\.py)\)")
_NO_MODULE = re.compile(r"No module named '([\w.]+)'")
_NO_ATTR = re.compile(r"module '([\w.]+)' has no attribute '\w+'")


def _env(home: str, tree: str) -> dict[str, str]:
    """An allowlist; the scratch copy (and its src/) first on PYTHONPATH. Verbatim verify._env."""
    path = [tree] + ([os.path.join(tree, "src")] if os.path.isdir(os.path.join(tree, "src")) else [])
    return {
        "PYTHONPATH": os.pathsep.join(path),
        "PATH": "/usr/local/bin:/usr/bin:/bin",
        "HOME": home,
        "TMPDIR": home,
        "LC_ALL": "C.UTF-8",
        "LANG": "C.UTF-8",
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONIOENCODING": "utf-8",
        "PYTHONHASHSEED": "0",
    }


class PythonAdapter(Adapter):
    name = "python"
    extensions = (".py",)
    markers = ("pyproject.toml", "setup.py", "setup.cfg")
    ignore = (
        ".venv", "venv", "env",
        "__pycache__", "*.pyc", "*.pyo",
        ".pytest_cache", ".ruff_cache", ".mypy_cache", ".tox", ".nox",
    )
    syntax_module = "pca.lang.python_syntax"
    skip_marks = (
        "pytest.skip(", "@pytest.mark.skip", "@pytest.mark.xfail", "pytest.xfail(",
        "unittest.skip", "@unittest.skip", "self.skipTest(",
    )
    assert_starts = ("assert ", "self.assert", "with pytest.raises(")
    line_comment = ("#",)

    def is_test_path(self, rel: str) -> bool:
        return TEST_PATH.search(rel) is not None

    def test_command(self, tree: str, home: str, selector: list[str], report_dir: str) -> TestCommand:
        report = os.path.join(report_dir, "report.xml")
        argv = [
            sys.executable, "-m", "pytest",
            "-p", "no:cacheprovider",
            "--junitxml", report,
            # Short tracebacks: frames as `path:line: in func`, the source line, then the error.
            "--tb=short",
            "-o", "addopts=",  # the project's own addopts may carry -q, -x or coverage flags
            *selector,
        ]
        return TestCommand(argv=argv, env=_env(home, tree), report=report)

    def read_report(
        self, path: str, selector: list[str] | None = None, exit_code: int | None = None
    ) -> tuple[dict[str, int], list[Failure]]:
        counts, failures = parse_junit(path)
        # H4 (review C2), the TypeScript and Rust adapters' rule (D4): a nonzero exit that no failed or
        # errored case explains is a crash, never a pass. Exit 5 is pytest's "collected nothing", which
        # the report's 0 of 0 already says (verify reports no_tests). Exit 4 with a selector and 0 of 0 is
        # pytest's "not found" for a node id or path that matches nothing: no_tests too, as the container
        # suite's test_a_selector_that_matches_nothing_is_not_a_pass pins. Exit 4 with no selector is a
        # usage error in the harness's own command line, so it stays a crash.
        matched_nothing = counts["total"] == 0 and (exit_code == 5 or (exit_code == 4 and bool(selector)))
        if exit_code not in (None, 0) and not (counts["failed"] or counts["errored"]) and not matched_nothing:
            raise ValueError(f"pytest exited {exit_code} but its report counts no failure: "
                             "an unexplained exit, scored as a crash")
        return counts, failures

    def span_ref(self, nodeid: str) -> tuple[str, str] | None:
        """`path::Class::test[param]` -> (`path`, `Class.test`). Verbatim from spans.span_for_nodeid."""
        parts = nodeid.split("::")
        if len(parts) < 2:
            return None
        return parts[0], ".".join(re.sub(r"\[.*\]$", "", p) for p in parts[1:])

    def test_name(self, line: str) -> str | None:
        """Verbatim chain._test_name."""
        s = line.strip()
        for prefix in ("async def ", "def "):
            if s.startswith(prefix + "test_"):
                return s[len(prefix) :].split("(", 1)[0]
        return None

    def nodeid(self, report_name: str, repo: str) -> str:
        """`tests.test_parser.TestX::test_y` (JUnit) -> `tests/test_parser.py::TestX::test_y`."""
        if "::" not in report_name:
            return ""
        classname, test = report_name.rsplit("::", 1)
        parts = classname.split(".")
        for i in range(len(parts), 0, -1):
            path = "/".join(parts[:i]) + ".py"
            if os.path.isfile(os.path.join(repo, path)):
                return "::".join([path, *parts[i:], test])
        return ""

    def frames(self, text: str, repo: str) -> list[tuple[str, int]]:
        """Traceback frames inside `repo`, outermost first, as (repo-relative path, line)."""
        root = os.path.abspath(repo)
        seen: list[tuple[str, int]] = []
        hits = [(m.start(), m.group(1), int(m.group(2))) for m in _FRAME_PY.finditer(text)]
        hits += [(m.start(), m.group(1), int(m.group(2))) for m in _FRAME_PYTEST.finditer(text)]
        for _, p, line in sorted(hits):
            rel = to_repo(p, root)
            if rel is not None and (rel, line) not in seen:
                seen.append((rel, line))
        return seen

    def import_error_modules(self, text: str) -> list[str]:
        """File paths (from `cannot import name`) and dotted module names an import error names.

        All `cannot import name` paths first, then the parent package of each dotted
        `No module named`, then each `module 'x' has no attribute`. Not deduplicated.
        """
        out = [m.group(3) for m in _CANNOT_IMPORT.finditer(text)]
        for m in _NO_MODULE.finditer(text):
            parts = m.group(1).split(".")
            if len(parts) > 1:  # the package a missing module would live in
                out.append(".".join(parts[:-1]))
        out += [m.group(1) for m in _NO_ATTR.finditer(text)]
        return out

    def module_files(self, dotted: str) -> list[str]:
        """pkg/mod/__init__.py and pkg/mod.py, without and then with src/."""
        base = dotted.replace(".", "/")
        return [f"{pre}{base}{suf}" for pre in ("", "src/") for suf in ("/__init__.py", ".py")]

    def suite_args(self, repo: str) -> list[str]:
        from pca.agent.env import suite_args  # lazy: pca.lang stays stdlib-only at import

        return suite_args(repo)


PYTHON = PythonAdapter()
register(PYTHON)
