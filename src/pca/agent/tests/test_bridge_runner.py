"""FX6: the bridge names a missing container runner instead of crashing on it. No Docker."""

from __future__ import annotations

import pytest

from pca.agent import bridge
from pca.agent.bridge import ContainerVerifier, VerifierUnavailable


def test_bridge_refuses_when_the_container_runner_is_missing(tmp_path, monkeypatch):
    # A broken install has no runner: say so and say how to repair it, never a FileNotFoundError later.
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "test_a.py").write_text("def test_a():\n    assert True\n")
    monkeypatch.setattr(bridge.shutil, "which", lambda name: "/usr/local/bin/docker")
    monkeypatch.setattr(bridge, "SCRIPT", tmp_path / "absent" / "run-in-container.sh")
    with pytest.raises(VerifierUnavailable, match=r"container runner .* is missing: reinstall PCA from its wheel"):
        ContainerVerifier(str(repo))
