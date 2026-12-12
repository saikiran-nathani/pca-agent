"""Phase 10 T1: pca.assets finds the runner and the recipes in a checkout and in an installed layout. No Docker."""

from __future__ import annotations

import ast
import importlib.util
import os
import shutil
import tomllib
from pathlib import Path
from types import ModuleType

from pca import assets
from pca.agent import bridge, env
from pca.index import coverage
from pca.lang import cargo_env, node_env

REPO = Path(__file__).resolve().parents[3]  # src/pca/tests/test_assets.py -> the repository root
FIVE = ["scripts/run-in-container.sh", "docker/Dockerfile", "docker/entrypoint.sh",
        "docker/node.Dockerfile", "docker/rust.Dockerfile"]


def installed(tmp_path: Path, *, files: bool = True) -> Path:
    """SITE/pca as a wheel installs it: __init__.py, assets.py, and (files=True) the five real files."""
    pkg = tmp_path / "site" / "pca"
    pkg.mkdir(parents=True)
    (pkg / "__init__.py").write_text("")
    shutil.copyfile(Path(assets.__file__), pkg / "assets.py")
    if files:
        for rel in FIVE:
            (pkg / "_assets" / rel).parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(REPO / rel, pkg / "_assets" / rel)
    return pkg


def load(pkg: Path) -> ModuleType:
    """pkg/assets.py loaded by path, so its __file__ is inside the fake installed layout."""
    spec = importlib.util.spec_from_file_location(f"installed_assets_{id(pkg)}", pkg / "assets.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _pyproject() -> dict:
    return tomllib.loads((REPO / "pyproject.toml").read_text())


def test_a_checkout_finds_the_repository():
    assert assets.ROOT == REPO == Path(env.__file__).resolve().parents[3]
    assert assets.RUNNER == REPO / "scripts" / "run-in-container.sh"
    assert assets.mode() == "checkout"
    assert assets.missing() == []


def test_the_links_point_at_the_checkouts_files():
    assert os.readlink(assets.ASSETS / "docker") == "../../../docker"
    runner = assets.ASSETS / "scripts" / "run-in-container.sh"
    assert os.readlink(runner) == "../../../../scripts/run-in-container.sh"
    for name in assets.RECIPES:
        assert (assets.ASSETS / "docker" / name).resolve() == REPO / "docker" / name
    assert runner.resolve() == REPO / "scripts" / "run-in-container.sh"


def test_the_modules_take_their_paths_from_assets():
    assert bridge.ROOT == env.ROOT == node_env.ROOT == cargo_env.ROOT == assets.ROOT
    assert bridge.SCRIPT == coverage.SCRIPT == assets.RUNNER


def test_an_installed_layout_finds_its_own_files(tmp_path):
    pkg = installed(tmp_path)
    mod = load(pkg)
    assert (pkg / "_assets").resolve() == mod.ROOT
    assert mod.RUNNER == mod.ROOT / "scripts" / "run-in-container.sh"
    assert mod.mode() == "installed"
    assert mod.missing() == []


def test_an_installed_layout_names_a_missing_recipe(tmp_path):
    pkg = installed(tmp_path)
    (pkg / "_assets" / "docker" / "rust.Dockerfile").unlink()
    assert load(pkg).missing() == ["docker/rust.Dockerfile"]


def test_an_empty_installed_layout_misses_all_five(tmp_path):
    pkg = installed(tmp_path, files=False)
    mod = load(pkg)
    assert mod.mode() == "installed"
    assert (pkg / "_assets").resolve() == mod.ROOT
    assert mod.missing() == FIVE


def test_package_data_names_the_runner_and_the_four_recipes():
    assert _pyproject()["tool"]["setuptools"]["package-data"] == {"pca": [
        "_assets/scripts/run-in-container.sh", "_assets/docker/Dockerfile",
        "_assets/docker/entrypoint.sh", "_assets/docker/node.Dockerfile",
        "_assets/docker/rust.Dockerfile"]}


def test_tree_sitter_and_the_grammars_are_pinned_exactly():
    assert _pyproject()["project"]["dependencies"] == [
        "httpx>=0.27", "tree-sitter==0.26.1", "tree-sitter-python==0.25.0",
        "tree-sitter-javascript==0.25.0", "tree-sitter-typescript==0.23.2",
        "tree-sitter-rust==0.24.2"]


def test_the_base_stamp_is_unchanged():
    # The recipe bytes are shared with phase 9's images: a deliberate recipe change updates this literal.
    assert env.base_stamp() == env.base_stamp(assets.ASSETS) == "7f31e439f6ee6558"


def test_assets_imports_only_the_standard_library():
    tree = ast.parse(Path(assets.__file__).read_text())
    names = set()
    for node in tree.body:
        if isinstance(node, ast.Import):
            names |= {a.name.split(".")[0] for a in node.names}
        elif isinstance(node, ast.ImportFrom) and node.module:
            names.add(node.module.split(".")[0])
    assert names <= {"__future__", "pathlib"}
