"""A small broken repository, and the failure pytest REALLY reports for it.

The failure is produced by running pytest with --junitxml on the fixture and parsing it with
verify()'s own parser, so the loop under test sees byte-for-byte what the container would send.
The fixture is our code, not a model's, so running it on the host is fine.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys

import pytest

from pca.sandbox.verify import Report, _parse_junit

CALC = '''\
from dataclasses import dataclass


@dataclass
class Item:
    name: str
    price: int


def total(items):
    """Sum of item prices."""
    return sum(i.price for i in items) - 1


def describe(items):
    return f"{len(items)} items, {total(items)} total"
'''

TEST = '''\
from pkg.calc import Item, total


def test_total():
    assert total([Item("a", 2), Item("b", 3)]) == 5
'''

SELECTOR = ["tests/test_calc.py::test_total"]
FIXED_LINE = "    return sum(i.price for i in items)\n"


@pytest.fixture
def repo(tmp_path):
    root = tmp_path / "calc_repo"
    for rel, src in {"pkg/__init__.py": "", "pkg/calc.py": CALC, "tests/test_calc.py": TEST}.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(src)
    return str(root)


@pytest.fixture
def baseline(repo, tmp_path) -> Report:
    xml = str(tmp_path / "r.xml")
    subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "--junitxml", xml, *SELECTOR],
                   cwd=repo, capture_output=True, text=True, timeout=60,
                   env={**os.environ, "PYTHONPATH": repo, "PYTHONDONTWRITEBYTECODE": "1"})
    counts, failures = _parse_junit(xml)
    assert counts["failed"] == 1, "the fixture must really fail"
    return Report(status="fail", applied=True, passed=0, failed=1, total=1, failures=failures)


@pytest.fixture
def apply_check(tmp_path):
    """Apply a diff to a copy with real `git apply` and return the patched text of one file."""
    def run(repo: str, patch: str, rel: str) -> str:
        copy = tmp_path / "applied"
        shutil.copytree(repo, copy)
        r = subprocess.run(["git", "apply", "-"], input=patch, cwd=copy, capture_output=True, text=True)
        assert r.returncode == 0, r.stderr
        return (copy / rel).read_text()
    return run
