"""Where PCA's own non-Python files are: the container runner and the Docker recipes.

In a checkout they are the repository's scripts/run-in-container.sh and docker/*, reached through two relative
links in pca/_assets/. In an installed package (a wheel) setuptools has copied the linked files, so pca/_assets/
holds them as real files. Everything that runs the runner or builds from a recipe takes its path from here
(phase 10). Stdlib only. At import: one resolve() of _assets/docker (it reads the link) plus path arithmetic.
"""

from __future__ import annotations

from pathlib import Path

PACKAGE = Path(__file__).resolve().parent
ASSETS = PACKAGE / "_assets"
# A checkout: _assets/docker links to the repository's docker/, so ROOT is the repository root.
# Installed: _assets/docker is a real directory, so ROOT is _assets itself.
ROOT = (ASSETS / "docker").resolve().parent
RUNNER = ROOT / "scripts" / "run-in-container.sh"
RECIPES = ("Dockerfile", "entrypoint.sh", "node.Dockerfile", "rust.Dockerfile")


def mode() -> str:
    """'checkout' when ROOT is the repository this package is imported from, else 'installed'."""
    return "checkout" if (ROOT / "src" / "pca").resolve() == PACKAGE else "installed"


def missing() -> list[str]:
    """The runner and the recipes that are not files, relative to ROOT, in a fixed order; [] when complete."""
    names = ["scripts/run-in-container.sh", *(f"docker/{name}" for name in RECIPES)]
    return [name for name in names if not (ROOT / name).is_file()]
