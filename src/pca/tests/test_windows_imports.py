"""The host modules a Windows user's runner path loads import without Unix-only modules.

A child Python with `resource`, `fcntl`, `pwd`, `grp`, `termios`, `pty`, `tty`, `syslog` and `crypt` made unimportable
(Windows has none of them) imports each module and prints "ok". No Docker.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from pca.board import rivals

REPO = Path(__file__).resolve().parents[3]  # src/pca/tests/test_windows_imports.py -> the repository root
BLOCKER = """
import importlib.abc, sys
UNIX_ONLY = {"resource", "fcntl", "pwd", "grp", "termios", "pty", "tty", "syslog", "crypt"}
class Block(importlib.abc.MetaPathFinder):
    def find_spec(self, name, path, target=None):
        if name in UNIX_ONLY:
            raise ModuleNotFoundError(f"No module named {name!r}")
sys.meta_path.insert(0, Block())
for name in UNIX_ONLY:
    sys.modules.pop(name, None)
import importlib
importlib.import_module(sys.argv[1])
print("ok")
"""


@pytest.mark.parametrize("module", ["pca.agent.container_cmd", "pca.agent.container_runner", "pca.agent.digest",
                                    "pca.doctor", "pca.board.rivals", "pca.cli", "pca.agent.bridge"])
def test_imports_without_unix_only_modules(module):
    env = {**os.environ, "PYTHONPATH": str(REPO / "src")}
    p = subprocess.run([sys.executable, "-c", BLOCKER, module], env=env, capture_output=True, text=True, timeout=60)
    assert (p.returncode, p.stdout) == (0, "ok\n"), p.stderr[-800:]


def test_rivals_reports_no_cpu_without_resource(monkeypatch):
    monkeypatch.setattr(rivals, "resource", None)
    assert rivals._cpu_now() is None


def test_rivals_measures_cpu_with_resource():
    if rivals.resource is None:
        pytest.skip("no resource module on this platform")
    assert isinstance(rivals._cpu_now(), float)
