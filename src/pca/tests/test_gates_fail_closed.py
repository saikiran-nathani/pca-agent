"""H4 (review C2, invariant 6): every gate fails closed. A count, a summary line or a report read from a
command that FAILED is not evidence: each gate below is driven with a failing exit and a sufficient count,
and must fail. The cross-path test at the bottom drives every gate through that same check."""

from __future__ import annotations

import importlib.util
import os
import re
import stat
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

from pca.lang.python import PythonAdapter

REPO = Path(__file__).resolve().parents[3]


def _load(name: str, rel: str):
    spec = importlib.util.spec_from_file_location(name, REPO / rel)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


check_env = _load("check_env_h4", "scripts/check_env.py")
release_gate = _load("release_gate_h4", "scripts/release_gate.py")
RUNNER = REPO / "scripts" / "run-in-container.sh"
EXPECTED_RAN = int(re.search(r"^EXPECTED_RAN=(\d+)$", RUNNER.read_text(), re.MULTILINE).group(1))
JUNIT_ONE_PASS = ('<?xml version="1.0" encoding="utf-8"?><testsuites><testsuite name="pytest" errors="0" '
                  'failures="0" skipped="0" tests="1"><testcase classname="tests.test_a" name="test_one" '
                  'time="0.001"/></testsuite></testsuites>')
JUNIT_EMPTY = ('<?xml version="1.0" encoding="utf-8"?><testsuites><testsuite name="pytest" errors="0" '
               'failures="0" skipped="0" tests="0"></testsuite></testsuites>')


def _fake_run(monkeypatch, rc: int, stdout: str):
    monkeypatch.setattr(check_env, "_run",
                        lambda *a, **k: subprocess.CompletedProcess(a, rc, stdout=stdout, stderr=""))


# ---------------------------------------------------------------- one gate at a time

def collection_gate(monkeypatch, tmp_path, rc: int) -> bool:
    n = check_env.MIN_COLLECTED_TESTS
    _fake_run(monkeypatch, rc, f"src/pca/x/tests/test_a.py::test_one\n{n} tests collected, 1 error in 3.21s\n")
    return check_env.check_collected_test_count().ok


def timeout_plugin_gate(monkeypatch, tmp_path, rc: int) -> bool:
    _fake_run(monkeypatch, rc, "pytest 9.0.0\n  registered third-party plugins:\n    pytest-timeout-2.4.0\n")
    return check_env.check_pytest_timeout_is_active().ok


def container_gate(monkeypatch, tmp_path, rc: int) -> bool:
    """scripts/run-in-container.sh with no command (the phase 1 suite), against a fake `docker` on PATH
    whose `run` prints a clean summary of exactly EXPECTED_RAN passed tests and exits `rc`."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    fake = bin_dir / "docker"
    fake.write_text('#!/bin/sh\ncase "$1" in run) printf \'%s\\n\' "$FAKE_OUT"; exit "$FAKE_RC";; '
                    '*) exit 0;; esac\n')
    fake.chmod(fake.stat().st_mode | stat.S_IXUSR)
    env = {**os.environ, "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
           "FAKE_OUT": f"{EXPECTED_RAN} passed in 1.00s", "FAKE_RC": str(rc)}
    for k in ("PCA_DRY_RUN", "PCA_NO_BUILD", "PCA_IMAGE", "PCA_RW_DIRS", "PCA_TARGET", "PCA_INPUT"):
        env.pop(k, None)
    p = subprocess.run(["bash", str(RUNNER)], env=env, capture_output=True, text=True, timeout=60)
    return p.returncode == 0


def python_verifier_gate(monkeypatch, tmp_path, rc: int) -> bool:
    report = tmp_path / "report.xml"
    report.write_text(JUNIT_ONE_PASS)
    try:
        counts, _ = PythonAdapter().read_report(str(report), exit_code=rc)
    except ValueError:
        return False
    return counts["passed"] == counts["total"] == 1


def release_gate_version(monkeypatch, tmp_path, rc: int) -> bool:
    """The wheel the build produced names the version the build ran from; `rc` 0 stands for a wheel that
    does, nonzero for one that carries the placeholder (the build's version step failed)."""
    version = "0.10.0"
    built = version if rc == 0 else "0.0.0"
    wheel = tmp_path / f"pca-{built}-py3-none-any.whl"
    with zipfile.ZipFile(wheel, "w") as zf:
        zf.writestr(f"pca-{built}.dist-info/METADATA", f"Metadata-Version: 2.4\nName: pca\nVersion: {built}\n")
        zf.writestr("pca/_version.py", f'__version__ = "{built}"\n')
    with zipfile.ZipFile(wheel) as zf:
        return release_gate.version_problems(wheel, zf, version) == []


GATES = {
    "check_env collection count": collection_gate,
    "check_env pytest-timeout plugin": timeout_plugin_gate,
    "container gate (run-in-container.sh)": container_gate,
    "Python verifier report": python_verifier_gate,
    "release gate wheel version": release_gate_version,
}


@pytest.mark.parametrize("name", list(GATES))
def test_every_gate_fails_on_a_failing_exit_with_a_sufficient_count(name, monkeypatch, tmp_path):
    """The cross-path test: one failing exit, one count that would pass, every gate. Add a gate, add it here."""
    assert GATES[name](monkeypatch, tmp_path, 2) is False


@pytest.mark.parametrize("name", list(GATES))
def test_every_gate_passes_a_clean_exit_with_a_sufficient_count(name, monkeypatch, tmp_path):
    assert GATES[name](monkeypatch, tmp_path, 0) is True


def test_collection_gate_names_the_exit_in_its_detail(monkeypatch):
    n = check_env.MIN_COLLECTED_TESTS
    _fake_run(monkeypatch, 2, f"{n} tests collected, 1 error in 3.21s\n")
    res = check_env.check_collected_test_count()
    assert res.ok is False and "exited 2" in res.detail and f"{n} collected" in res.detail


def test_collection_gate_reads_the_exit_before_the_output(monkeypatch):
    """H4 (design review D14): a collector that exited 2 with output nothing parses fails naming the exit."""
    _fake_run(monkeypatch, 2, "ImportError while importing test module 'src/pca/x/tests/test_a.py'.\n")
    res = check_env.check_collected_test_count()
    assert res.ok is False and "exited 2" in res.detail


def test_container_gate_says_why_on_a_failing_exit(tmp_path, monkeypatch):
    assert container_gate(monkeypatch, tmp_path, 1) is False
    p = subprocess.run(["grep", "-c", "whatever its summary line says", str(RUNNER)], capture_output=True, text=True)
    assert p.stdout.strip() == "1"


def test_python_verifier_keeps_explained_exits(tmp_path):
    """Exit 1 with a failed case, and exit 5 with nothing collected, are explained: no crash."""
    failing = tmp_path / "f.xml"
    failing.write_text(JUNIT_ONE_PASS.replace('failures="0"', 'failures="1"').replace(
        'time="0.001"/>', 'time="0.001"><failure message="boom">boom</failure></testcase>'))
    counts, _ = PythonAdapter().read_report(str(failing), exit_code=1)
    assert counts["failed"] == 1
    empty = tmp_path / "e.xml"
    empty.write_text(JUNIT_EMPTY)
    counts, _ = PythonAdapter().read_report(str(empty), exit_code=5)
    assert counts["total"] == 0
    passing = tmp_path / "p.xml"
    passing.write_text(JUNIT_ONE_PASS)
    with pytest.raises(ValueError, match="exited 5"):  # exit 5 with a test that ran is not "collected nothing"
        PythonAdapter().read_report(str(passing), exit_code=5)


def test_python_verifier_reads_a_selector_that_matched_nothing_as_no_tests(tmp_path):
    """Exit 4 with a selector and nothing collected is pytest's "not found" for a node id or path that
    matches nothing: explained, so verify reports no_tests (the container suite's
    test_a_selector_that_matches_nothing_is_not_a_pass). Exit 4 with no selector is a usage error in the
    harness's own command line, and exit 4 after a test ran is unexplained: both stay crashes."""
    empty = tmp_path / "e.xml"
    empty.write_text(JUNIT_EMPTY)
    counts, _ = PythonAdapter().read_report(
        str(empty), selector=["test_mathy.py::test_that_does_not_exist"], exit_code=4)
    assert counts["total"] == 0
    with pytest.raises(ValueError, match="exited 4"):
        PythonAdapter().read_report(str(empty), selector=None, exit_code=4)
    passing = tmp_path / "p.xml"
    passing.write_text(JUNIT_ONE_PASS)
    with pytest.raises(ValueError, match="exited 4"):
        PythonAdapter().read_report(str(passing), selector=["test_mathy.py::test_one"], exit_code=4)
