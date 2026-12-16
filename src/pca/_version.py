"""PCA's version: the one place it is written (H4, review C1). pyproject.toml reads it
(`[tool.setuptools.dynamic]`), `pca --version` and `pca doctor` print it, and scripts/release_gate.py
asserts the built wheel carries it. 0.10.0: phases 0 to 10."""

from __future__ import annotations

__version__ = "0.10.0"


def build_commit() -> str | None:
    """The commit this code was built from, when it is known: in a checkout, `git rev-parse` (with
    -dirty), or PCA_COMMIT when set. An installed package does not know it: None, never a guess (git
    run from site-packages could answer for some other repository)."""
    import os

    if os.environ.get("PCA_COMMIT"):
        return os.environ["PCA_COMMIT"]
    from pca import assets
    if assets.mode() != "checkout":
        return None
    from pca.eval.store import pca_commit
    commit = pca_commit()
    return None if commit == "unknown" else commit


def describe() -> str:
    """`pca 0.10.0 (commit abc1234)`, or `(commit unknown)` when build_commit() has none."""
    return f"pca {__version__} (commit {build_commit() or 'unknown'})"
