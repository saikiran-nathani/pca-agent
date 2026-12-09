"""The language adapter interface: what PCA must know to run and read one language's tests.

Stdlib-only at import time. `pca.sandbox.verify` imports this package inside the container, where
tree-sitter is not installed, so anything heavier is imported inside the method that needs it.
"""

from __future__ import annotations

import importlib
import os
from dataclasses import dataclass
from types import ModuleType

from pca.lang.junit import Failure


class UnsupportedLanguage(ValueError):
    """A repository's language, detected or named, has no registered adapter."""

    def __init__(self, name: str) -> None:
        super().__init__(f"no language adapter is registered for {name!r}")
        self.name = name


@dataclass(frozen=True)
class TestCommand:
    """One test run: its argv, its whole environment, and the path its report lands at.

    `from_stdout=True` means the runner has no report-file option (cargo test): verify writes the
    run's full, unclipped stdout to `report` before it calls `read_report(report)`.
    """

    __test__ = False  # a dataclass, not a pytest test class

    argv: list[str]
    env: dict[str, str]
    report: str
    from_stdout: bool = False


class Adapter:
    """One language. A subclass sets every attribute and overrides every method that raises here."""

    name: str = ""
    extensions: tuple[str, ...] = ()
    markers: tuple[str, ...] = ()  # root files that identify the language
    ignore: tuple[str, ...] = ()  # extra shutil.ignore_patterns patterns for the scratch copy
    syntax_module: str = ""  # dotted path, imported only by syntax()
    skip_marks: tuple[str, ...] = ()
    assert_starts: tuple[str, ...] = ()
    line_comment: tuple[str, ...] = ("#",)  # a line starting with one of these is a comment

    def is_source(self, rel: str) -> bool:
        return bool(self.extensions) and rel.endswith(self.extensions)

    def is_test_path(self, rel: str) -> bool:
        raise NotImplementedError

    def test_command(self, tree: str, home: str, selector: list[str], report_dir: str) -> TestCommand:
        raise NotImplementedError

    def prepare_tree(self, tree: str) -> None:
        return None

    def as_limit_mb(self, tree: str, default_mb: int) -> int:
        """The per-process RLIMIT_AS cap, in MiB, verify applies to this language's test command."""
        return default_mb

    def read_report(
        self, path: str, selector: list[str] | None = None, exit_code: int | None = None
    ) -> tuple[dict[str, int], list[Failure]]:
        raise NotImplementedError

    def nodeid(self, report_name: str, repo: str) -> str:
        raise NotImplementedError

    def span_ref(self, nodeid: str) -> tuple[str, str] | None:
        """The repo-relative file and the span name a node id points at; None if it names none."""
        raise NotImplementedError

    def test_name(self, line: str) -> str | None:
        """The name of a test defined on this source line, or None."""
        raise NotImplementedError

    def frames(self, text: str, repo: str) -> list[tuple[str, int]]:
        raise NotImplementedError

    def import_error_modules(self, text: str) -> list[str]:
        raise NotImplementedError

    def module_files(self, dotted: str) -> list[str]:
        raise NotImplementedError

    def suite_args(self, repo: str) -> list[str]:
        raise NotImplementedError

    def syntax(self) -> ModuleType:
        if not self.syntax_module:
            raise NotImplementedError(f"{type(self).__name__} has no syntax module")
        return importlib.import_module(self.syntax_module)


def to_repo(p: str, root: str) -> str | None:
    if "site-packages" in p or "dist-packages" in p:
        return None
    if not os.path.isabs(p):
        rel = os.path.normpath(p).replace(os.sep, "/")
        return None if rel.startswith("..") else rel
    ap = os.path.normpath(p)
    if ap.startswith(root + os.sep):
        return os.path.relpath(ap, root).replace(os.sep, "/")
    # A scratch copy: match the longest repo-relative suffix that exists in the repo.
    parts = ap.split(os.sep)
    for i in range(1, len(parts)):
        cand = os.path.join(root, *parts[i:])
        if os.path.isfile(cand):
            return "/".join(parts[i:])
    return None
