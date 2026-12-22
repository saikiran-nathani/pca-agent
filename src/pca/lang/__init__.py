"""Language adapters: detect a repository's language and hand back the adapter that runs it.

Stdlib-only at import time, because `pca.sandbox.verify` imports this inside the container, where
tree-sitter is not installed. Adapter modules are imported by name on first use, from `_MODULES`,
so a language whose module is missing never breaks `import pca.lang`.
"""

from __future__ import annotations

import configparser
import contextlib
import importlib
import os
import tomllib

from pca.lang.base import Adapter, TestCommand, UnsupportedLanguage, to_repo

__all__ = [
    "REGISTRY",
    "Adapter",
    "TestCommand",
    "UnsupportedLanguage",
    "detect",
    "for_name",
    "for_path",
    "for_repo",
    "is_test_path",
    "languages",
    "register",
    "to_repo",
]

REGISTRY: dict[str, Adapter] = {}

# name -> the module that defines and registers that language's adapter.
_MODULES: dict[str, str] = {
    "python": "pca.lang.python",
    "typescript": "pca.lang.typescript",
    "rust": "pca.lang.rust",
}

# Checked in this order; the first language with any marker at the repository root wins. Python
# comes first, so every repository PCA handled before phase 8 is still Python. A pyproject.toml is a
# Python marker only when it declares a project (see _python_project): a JavaScript or Rust repository
# that keeps one only for ruff, black or the like is not Python.
_DETECT: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("python", ("pyproject.toml", "setup.py", "setup.cfg")),
    ("rust", ("Cargo.toml",)),
    ("typescript", ("package.json",)),
)


def register(adapter: Adapter) -> Adapter:
    REGISTRY[adapter.name] = adapter
    return adapter


def _python_project(path: str) -> bool:
    """True when the pyproject.toml at `path` declares a Python project: a `[project]` table,
    `[tool.poetry]` or flit's older `[tool.flit.metadata]`. A file that cannot be read or parsed
    counts as a project, which is what detect answered before it looked inside."""
    try:
        with open(path, "rb") as fh:
            data = tomllib.load(fh)
    except (OSError, ValueError):  # tomllib.TOMLDecodeError is a ValueError
        return True
    tool = data.get("tool")
    tool = tool if isinstance(tool, dict) else {}
    flit = tool.get("flit")
    return (
        "project" in data
        or "poetry" in tool
        or (isinstance(flit, dict) and "metadata" in flit)
    )


def _python_setup_cfg(path: str) -> bool:
    """True when the setup.cfg at `path` declares a package ([metadata] or [options]); one holding only
    flake8 or isort config is not Python. An unreadable file counts as a project, as for pyproject.toml.
    (setup.py is executable packaging, so it stays a marker as it is.)"""
    parser = configparser.ConfigParser(interpolation=None, strict=False)
    try:
        parser.read(path, encoding="utf-8")
    except (OSError, UnicodeDecodeError, configparser.Error):
        return True
    return parser.has_section("metadata") or parser.has_section("options")


def _has_marker(repo: str, name: str, marker: str) -> bool:
    path = os.path.join(repo, marker)
    if not os.path.isfile(path):
        return False
    if name != "python":
        return True
    if marker == "pyproject.toml":
        return _python_project(path)
    return marker != "setup.cfg" or _python_setup_cfg(path)


def detect(repo: str) -> str:
    for name, markers in _DETECT:
        if any(_has_marker(repo, name, m) for m in markers):
            return name
    return "python"


def for_name(name: str) -> Adapter:
    if name not in REGISTRY and name in _MODULES:
        try:
            importlib.import_module(_MODULES[name])
        except ModuleNotFoundError as exc:
            if exc.name != _MODULES[name]:
                raise
            raise UnsupportedLanguage(name) from exc
    try:
        return REGISTRY[name]
    except KeyError:
        raise UnsupportedLanguage(name) from None


def for_repo(repo: str, override: str | None = None) -> Adapter:
    return for_name(override or detect(repo))


def languages() -> list[str]:
    """The name of every language whose adapter loads here: `_MODULES` order (python, typescript, rust), then
    any other registered adapter. Each is probed on its own: one whose module is missing, or whose own
    dependency is not installed, is left out and never stops the others from being listed."""
    names: list[str] = []
    for name in dict.fromkeys([*_MODULES, *REGISTRY]):
        try:
            names.append(for_name(name).name)
        except (UnsupportedLanguage, ImportError):
            continue
    return names


def is_test_path(rel: str, lang: str | Adapter) -> bool:
    """THE test-file rule (invariant 4): is repo-relative `rel` a test file in language `lang` (a name such
    as "typescript", or an Adapter)? Every component outside pca.sandbox that decides "test or source" calls
    this; none keeps a regex of its own (pinned by context/tests/test_one_rule.py's static test)."""
    adapter = lang if isinstance(lang, Adapter) else for_name(lang)
    return adapter.is_test_path(rel)


def for_path(path: str, prefer: Adapter | None = None) -> Adapter | None:
    """The registered adapter whose extensions claim `path`'s suffix, or None.

    `prefer` wins when it claims the path too; otherwise the first claimant in registration order.
    Every adapter in `_MODULES` is loaded first; one whose module is missing is skipped.
    """
    for name in _MODULES:
        if name not in REGISTRY:
            with contextlib.suppress(UnsupportedLanguage):
                for_name(name)
    if prefer is not None and prefer.is_source(path):
        return prefer
    for adapter in REGISTRY.values():
        if adapter.is_source(path):
            return adapter
    return None
