"""The bridge's own failures, named instead of hidden. No Docker.

FX6: a missing container runner. CI 2026-12-14 (run 49228581063): the inbox the bridge mounts at /in.
"""

from __future__ import annotations

import contextlib
import io
import os
import stat
import subprocess

import pytest

from pca.agent import bridge
from pca.agent.bridge import ContainerVerifier, VerifierUnavailable
from pca.sandbox import check_cli, verify_cli

PATCH = "--- a/calc.py\n+++ b/calc.py\n@@ -1,2 +1,2 @@\n def add(a, b):\n-    return a - b\n+    return a + b\n"


def test_bridge_refuses_when_the_container_runner_is_missing(tmp_path, monkeypatch):
    # A broken install has no runner: say so and say how to repair it, never a FileNotFoundError later.
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "test_a.py").write_text("def test_a():\n    assert True\n")
    monkeypatch.setattr(bridge.shutil, "which", lambda name: "/usr/local/bin/docker")
    monkeypatch.setattr(bridge, "SCRIPT", tmp_path / "absent" / "run-in-container.sh")
    with pytest.raises(VerifierUnavailable, match=r"container runner .* is missing: reinstall PCA from its wheel"):
        ContainerVerifier(str(repo))


def _verifier(repo: str) -> ContainerVerifier:
    """A verifier without __init__'s Docker and language checks: `_run` reads only these fields."""
    v = ContainerVerifier.__new__(ContainerVerifier)
    v.repo, v.lang, v.image, v.timeout_s, v.rw_dirs = repo, "python", "pca-sandbox:dev", 60, []
    return v


def _not_root() -> None:
    if os.geteuid() == 0:
        pytest.skip("root reads a mode-0 folder, so it cannot stand in for the container's uid 1000")


def test_the_inbox_is_readable_by_any_container_user(tmp_path, monkeypatch):
    # The CI failure: mkdtemp left the inbox 0700, owned by the GitHub runner's uid 1001. The container reads /in as
    # uid 1000 (docker/Dockerfile), saw no patch, and tested the unpatched code, so the right fix read as wrong.
    monkeypatch.setenv("HOME", str(tmp_path))  # the inbox goes under ~/.cache/pca
    modes: dict[str, int] = {}

    def container(argv, *, env, **kw):
        inbox = env["PCA_INPUT"]
        modes["inbox"] = stat.S_IMODE(os.stat(inbox).st_mode)
        for name in sorted(os.listdir(inbox)):
            modes[name] = stat.S_IMODE(os.stat(os.path.join(inbox, name)).st_mode)
        return subprocess.CompletedProcess(argv, 0, bridge.MARKER + "{}\n", "")

    monkeypatch.setattr(bridge.subprocess, "run", container)
    old = os.umask(0o077)  # the strictest usual umask: the modes must not depend on it
    try:
        got = _verifier(str(tmp_path))._run("pca.sandbox.verify_cli", ["/target"],
                                            {"patch.diff": PATCH, "tests.diff": "t"}, bridge.MARKER)
    finally:
        os.umask(old)
    assert got == {}
    assert modes == {"inbox": 0o755, "patch.diff": 0o644, "tests.diff": 0o644}


@pytest.mark.parametrize("cli, runs", [(verify_cli, "verify"), (check_cli, "check")], ids=["verify_cli", "check_cli"])
def test_an_unreadable_inbox_stops_the_cli_instead_of_running_without_the_patch(cli, runs, tmp_path, monkeypatch,
                                                                                  capsys):
    # os.path.exists answers False for "not there" and for "not allowed to look": the patch the container could not
    # read was run as no patch at all. Unreadable is a harness failure: no report line, exit 3, the reason on stderr.
    _not_root()
    inbox = tmp_path / "in"
    inbox.mkdir()
    (inbox / "patch.diff").write_text(PATCH)
    ran: list = []
    monkeypatch.setattr(cli, runs, lambda *a, **k: ran.append(a))
    monkeypatch.setattr(cli, "PATCH_FILE", str(inbox / "patch.diff"))
    if cli is verify_cli:
        monkeypatch.setattr(cli, "TESTS_FILE", str(inbox / "tests.diff"))
    inbox.chmod(0)
    try:
        rc = cli.main(["--lang", "python", "/target"])
    finally:
        inbox.chmod(0o755)  # so pytest can remove it
    out, err = capsys.readouterr()
    assert (rc, out, ran) == (3, "", [])
    assert "patch.diff" in err and "Permission denied" in err


def test_a_missing_patch_file_is_still_no_patch(tmp_path, monkeypatch, capsys):
    # Only a file that is not there means "no patch"; that case keeps working as before.
    seen: list = []

    def fake_verify(patch, repo, selector, **kw):
        seen.append(patch)
        return verify_cli.Report(status="fail", applied=False)

    monkeypatch.setattr(verify_cli, "verify", fake_verify)
    monkeypatch.setattr(verify_cli, "PATCH_FILE", str(tmp_path / "none.diff"))
    monkeypatch.setattr(verify_cli, "TESTS_FILE", str(tmp_path / "none-tests.diff"))
    assert verify_cli.main(["--lang", "python", "/target"]) == 0
    assert seen == [None]
    assert capsys.readouterr().out.startswith(verify_cli.MARKER)


def test_the_bridge_names_an_unreadable_inbox_instead_of_returning_a_result(tmp_path, monkeypatch):
    # The same failure end to end: bridge -> container -> verify_cli. The run must stop with the reason, never come
    # back as a test result on the unpatched code.
    _not_root()
    monkeypatch.setenv("HOME", str(tmp_path))

    def verify(*a, **k):
        pytest.fail("verify ran although the inbox could not be read")

    monkeypatch.setattr(verify_cli, "verify", verify)

    def container(argv, *, env, **kw):
        inbox = env["PCA_INPUT"]
        monkeypatch.setattr(verify_cli, "PATCH_FILE", os.path.join(inbox, "patch.diff"))
        monkeypatch.setattr(verify_cli, "TESTS_FILE", os.path.join(inbox, "tests.diff"))
        out, err = io.StringIO(), io.StringIO()
        os.chmod(inbox, 0)  # what the runner's 0700 inbox was to the container's uid 1000
        try:
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                rc = verify_cli.main(argv[4:])
        finally:
            os.chmod(inbox, 0o700)  # so the bridge can remove it
        return subprocess.CompletedProcess(argv, rc, out.getvalue(), err.getvalue())

    monkeypatch.setattr(bridge.subprocess, "run", container)
    with pytest.raises(VerifierUnavailable,
                       match=r"no report from the container \(exit 3\): cannot read the inbox .*Permission denied"):
        _verifier(str(tmp_path))._run("pca.sandbox.verify_cli", ["/target"], {"patch.diff": PATCH}, bridge.MARKER)


def test_the_python_runner_gets_the_command_and_the_mounts(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("PCA_CONTAINER_RUNNER", "python")
    seen: dict = {}

    def fake_run(command, *, env, timeout):
        with open(os.path.join(env["PCA_INPUT"], "patch.diff")) as fh:
            patch = fh.read()
        seen.update(command=list(command), target=env["PCA_TARGET"], image=env["PCA_IMAGE"], timeout=timeout,
                    patch=patch)
        return subprocess.CompletedProcess(command, 0, bridge.MARKER + '{"a": 1}\n', "")

    monkeypatch.setattr(bridge.container_runner, "run", fake_run)
    monkeypatch.setattr(bridge.subprocess, "run", lambda *a, **k: pytest.fail("the bash runner ran"))
    got = _verifier(str(tmp_path / "repo"))._run("pca.sandbox.verify_cli", ["/target"], {"patch.diff": PATCH},
                                                 bridge.MARKER)
    assert got == {"a": 1}
    assert seen == {"command": ["python", "-m", "pca.sandbox.verify_cli", "--lang", "python", "/target"],
                    "target": str(tmp_path / "repo"), "image": "pca-sandbox:dev", "timeout": 60, "patch": PATCH}


def test_the_bash_runner_argv_is_unchanged(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("PCA_CONTAINER_RUNNER", "bash")
    seen: list = []

    def fake_subprocess_run(argv, *, env, capture_output, text, timeout):
        seen.append(list(argv))
        return subprocess.CompletedProcess(argv, 0, bridge.MARKER + "{}\n", "")

    monkeypatch.setattr(bridge.subprocess, "run", fake_subprocess_run)
    monkeypatch.setattr(bridge.container_runner, "run", lambda *a, **k: pytest.fail("the python runner ran"))
    _verifier(str(tmp_path))._run("pca.sandbox.check_cli", ["/target"], {"patch.diff": PATCH}, bridge.MARKER)
    assert seen == [[str(bridge.SCRIPT), "python", "-m", "pca.sandbox.check_cli", "--lang", "python", "/target"]]


def test_a_bad_runner_value_is_verifier_unavailable(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("PCA_CONTAINER_RUNNER", "zsh")
    with pytest.raises(VerifierUnavailable, match="PCA_CONTAINER_RUNNER: 'zsh' is not python or bash"):
        _verifier(str(tmp_path))._run("pca.sandbox.verify_cli", ["/target"], {"patch.diff": PATCH}, bridge.MARKER)


def test_the_python_runner_does_not_need_the_script(tmp_path, monkeypatch):
    # Windows has no bash: a missing script is not a broken install there, a missing recipe is.
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "test_a.py").write_text("def test_a():\n    assert True\n")
    monkeypatch.setenv("PCA_CONTAINER_RUNNER", "python")
    monkeypatch.setattr(bridge.shutil, "which", lambda name: "/usr/local/bin/docker")
    monkeypatch.setattr(bridge, "SCRIPT", tmp_path / "absent" / "run-in-container.sh")
    monkeypatch.setattr(bridge, "ROOT", tmp_path / "absent")
    with pytest.raises(VerifierUnavailable, match=r"container recipe .*Dockerfile is missing"):
        ContainerVerifier(str(repo))
