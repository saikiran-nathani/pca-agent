"""FX6 (3a): a clean install declares what the code imports and installs the `pca` command."""

from __future__ import annotations

import re
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[4]
SRC = ROOT / "src" / "pca"
# import name -> distribution name, for every third-party module the host-side code imports.
# pca.sandbox runs only inside the container image (its own pytest and coverage), so it is excluded.
DISTRIBUTIONS = {
    "httpx": "httpx",
    "tree_sitter": "tree-sitter",
    "tree_sitter_python": "tree-sitter-python",
    "tree_sitter_javascript": "tree-sitter-javascript",
    "tree_sitter_typescript": "tree-sitter-typescript",
    "tree_sitter_rust": "tree-sitter-rust",
}
_IMPORT = re.compile(r"^\s*(?:import|from)\s+(httpx|tree_sitter\w*)\b", re.M)


def _project() -> dict:
    return tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]


def _names(lines: list[str]) -> dict[str, str]:
    """{distribution name: requirement} for each requirement line, comments and blanks dropped."""
    out = {}
    for line in lines:
        req = line.split("#", 1)[0].strip()
        if req:
            out[re.split(r"[<>=!~ ]", req, maxsplit=1)[0]] = req.replace(" ", "")
    return out


def test_every_third_party_import_is_a_declared_dependency():
    imported = set()
    for path in SRC.rglob("*.py"):
        rel = path.relative_to(SRC).parts
        if rel[0] == "sandbox" or "tests" in rel:
            continue
        imported |= set(_IMPORT.findall(path.read_text(encoding="utf-8")))
    assert imported == set(DISTRIBUTIONS)  # a new import must be added to the table and the pins
    declared = _names(_project()["dependencies"])
    assert sorted(declared) == sorted(DISTRIBUTIONS.values())


def test_pyproject_dependencies_match_requirements_agent_txt():
    pinned = _names((ROOT / "requirements" / "agent.txt").read_text().splitlines())
    assert _names(_project()["dependencies"]) == pinned


def test_the_pca_console_script_is_the_cli_main():
    assert _project()["scripts"] == {"pca": "pca.cli:main"}
