"""The loop, the plan step and the engine CLI ask the language adapter, and change nothing for Python."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path

from pca import engine_cli as E
from pca.agent.loop import nodeid_from_junit
from pca.lang.python import PYTHON
from pca.plan.loopstep import snapshot_preimages
from pca.sandbox.verify import IGNORE

SRC = ["pkg/__init__.py", "pkg/mod.py", "tests/test_parser.py"]


def _today_preimages(repo: str) -> dict[str, str]:
    """snapshot_preimages' walk as it was before phase 8: the '.py' rule, written out by hand."""
    out: dict[str, str] = {}
    for dirpath, dirnames, filenames in os.walk(repo):
        ignored = IGNORE(dirpath, dirnames + filenames)
        dirnames[:] = sorted(d for d in dirnames if d not in ignored)
        for f in filenames:
            if f.endswith(".py") and f not in ignored:
                p = os.path.join(dirpath, f)
                rel = os.path.relpath(p, repo).replace(os.sep, "/")
                out[rel] = hashlib.sha256(Path(p).read_bytes()).hexdigest()
    return out


def _pyrepo(root: Path) -> Path:
    """A small Python repository with non-source files beside the sources, and an ignored cache."""
    for rel, text in {
        "pyproject.toml": "[project]\nname = 'demo'\n",
        "pkg/__init__.py": "",
        "pkg/mod.py": "def f():\n    return 1\n",
        "tests/test_parser.py": "class TestX:\n    def test_y(self):\n        pass\n",
        "README.md": "# demo\n",
        "data.json": "{}\n",
        "web/app.ts": "export const x = 1;\n",
        "package.json": "{}\n",
        "pkg/__pycache__/mod.cpython-312.pyc": "junk",
    }.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
    return root


def test_nodeid_class_method(tmp_path):
    repo = str(_pyrepo(tmp_path))
    n = "tests.test_parser.TestX::test_y"
    assert nodeid_from_junit(n, repo) == "tests/test_parser.py::TestX::test_y"
    assert nodeid_from_junit(n, repo) == PYTHON.nodeid(n, repo)


def test_nodeid_module_function(tmp_path):
    repo = str(_pyrepo(tmp_path))
    assert nodeid_from_junit("tests.test_parser::test_z", repo) == "tests/test_parser.py::test_z"


def test_nodeid_unknown_file_is_empty(tmp_path):
    repo = str(_pyrepo(tmp_path))
    assert nodeid_from_junit("nowhere::test", repo) == ""


def test_nodeid_bare_name_is_empty(tmp_path):
    repo = str(_pyrepo(tmp_path))
    assert nodeid_from_junit("test_bare", repo) == ""
    assert PYTHON.nodeid("test_bare", repo) == ""


def test_nodeid_no_marker_repo_is_python(tmp_path):
    assert nodeid_from_junit("tests.test_parser::test_z", str(tmp_path)) == ""


def test_fingerprint_matches_today(tmp_path):
    repo = _pyrepo(tmp_path)
    run = tmp_path / "run"
    run.mkdir()
    got = snapshot_preimages(str(repo), str(run))
    assert got == _today_preimages(str(repo))
    assert sorted(got) == SRC
    assert json.loads((run / "preimages-start.json").read_text()) == got


def test_fingerprint_empty_repo(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "pyproject.toml").write_text("[project]\nname = 'demo'\n")
    run = tmp_path / "run"
    run.mkdir()
    assert snapshot_preimages(str(repo), str(run)) == {} == _today_preimages(str(repo))


def test_fingerprint_resume_reads_saved(tmp_path):
    repo = _pyrepo(tmp_path)
    run = tmp_path / "run"
    run.mkdir()
    first = snapshot_preimages(str(repo), str(run))
    (repo / "pkg" / "extra.py").write_text("x = 1\n")
    second = snapshot_preimages(str(repo), str(run))
    assert second == first and "pkg/extra.py" not in second


def test_python_files_matches_today(tmp_path):
    repo = _pyrepo(tmp_path)
    got = E._python_files(str(repo))
    assert list(got) == SRC
    assert got["pkg/mod.py"] == "def f():\n    return 1\n"


def test_check_refuses_non_source_files(tmp_path):
    repo = _pyrepo(tmp_path)
    out = E.cmd_check(argparse.Namespace(files=["README.md", "web/app.ts"], repo=str(repo)), None, None)
    assert out == ({"error": "nothing to check: no Python files were given",
                    "notes": ["README.md: not a Python file", "web/app.ts: not a Python file"]}, 2)
