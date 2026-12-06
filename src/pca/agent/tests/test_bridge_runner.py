"""FX6: the bridge names a missing container runner instead of crashing on it. No Docker."""

from __future__ import annotations

import pytest

from pca.agent import bridge
from pca.agent.bridge import ContainerVerifier, VerifierUnavailable


def test_bridge_refuses_when_the_container_runner_is_missing(tmp_path, monkeypatch):
    # An installed PCA has no scripts/run-in-container.sh: say so, never a FileNotFoundError later.
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "test_a.py").write_text("def test_a():\n    assert True\n")
    monkeypatch.setattr(bridge.shutil, "which", lambda name: "/usr/local/bin/docker")
    monkeypatch.setattr(bridge, "SCRIPT", tmp_path / "absent" / "run-in-container.sh")
    with pytest.raises(VerifierUnavailable, match=r"container runner .* is missing"):
        ContainerVerifier(str(repo))
