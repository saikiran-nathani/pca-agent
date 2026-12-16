"""H4 (review C1): one version, written in src/pca/_version.py, read by pyproject, `pca --version`,
`pca doctor` and the release gate; plus the build's commit when it is known."""

from __future__ import annotations

import importlib.metadata
import tomllib
from pathlib import Path

from pca import _version, assets, cli, doctor

REPO = Path(__file__).resolve().parents[3]


def test_pyproject_reads_the_one_version():
    p = tomllib.loads((REPO / "pyproject.toml").read_text())
    assert "version" not in p["project"] and "version" in p["project"]["dynamic"]
    assert p["tool"]["setuptools"]["dynamic"]["version"] == {"attr": "pca._version.__version__"}


def test_the_version_is_real():
    assert _version.__version__ == "0.10.0"


def test_pca_version_prints_version_and_commit(capsys, monkeypatch):
    monkeypatch.setenv("PCA_COMMIT", "abc1234")
    assert cli.main(["--version"]) == 0
    assert capsys.readouterr().out.strip() == "pca 0.10.0 (commit abc1234)"


def test_an_installed_package_does_not_guess_its_commit(monkeypatch):
    monkeypatch.delenv("PCA_COMMIT", raising=False)
    monkeypatch.setattr(assets, "mode", lambda: "installed")
    assert _version.build_commit() is None
    assert _version.describe() == "pca 0.10.0 (commit unknown)"


def test_doctor_reports_the_version_and_flags_other_metadata(monkeypatch):
    monkeypatch.setenv("PCA_COMMIT", "abc1234")
    monkeypatch.setattr(assets, "mode", lambda: "installed")
    monkeypatch.setattr(importlib.metadata, "version", lambda name: "0.10.0")
    c = doctor.check_pca()
    assert c["ok"] is True and c["data"]["version"] == "0.10.0" and c["data"]["commit"] == "abc1234"
    assert "pca 0.10.0 (commit abc1234)" in c["detail"]
    monkeypatch.setattr(importlib.metadata, "version", lambda name: "0.0.0")
    c = doctor.check_pca()
    assert c["ok"] is False and "installed metadata says 0.0.0" in c["detail"]
