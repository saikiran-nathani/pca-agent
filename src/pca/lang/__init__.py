"""Language adapters: detect a repository's language and hand back the adapter that runs it.

Stdlib-only at import time, because `pca.sandbox.verify` imports this inside the container, where
tree-sitter is not installed. Adapter modules are imported by name on first use, from `_MODULES`,
so a language whose module is missing never breaks `import pca.lang`.
"""

from __future__ import annotations

import contextlib
import importlib
import os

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
# comes first, so every repository PCA handled before phase 8 is still Python.
_DETECT: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("python", ("pyproject.toml", "setup.py", "setup.cfg")),
    ("rust", ("Cargo.toml",)),
    ("typescript", ("package.json",)),
)


def register(adapter: Adapter) -> Adapter:
    REGISTRY[adapter.name] = adapter
    return adapter


def detect(repo: str) -> str:
    for name, markers in _DETECT:
        if any(os.path.isfile(os.path.join(repo, m)) for m in markers):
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
