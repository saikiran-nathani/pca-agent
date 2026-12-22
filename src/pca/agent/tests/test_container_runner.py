"""pca.agent.container_runner: the runner choice, the stamp check and build, the run, and the dry run against the script.

No Docker: every docker call goes to a fake. The dry-run comparisons run scripts/run-in-container.sh with
PCA_DRY_RUN=1, which runs nothing, so they need bash and skip on Windows only.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from pca import assets
from pca.agent import container_runner as CR
from pca.agent import env as py_env
from pca.agent.container_cmd import BASE_IMAGE, ContainerCommandError, argv_from_env
from pca.agent.tests.test_container_cmd import (
    CASES,
    CMD,
    EVERYTHING,
    REPO,
    SCRIPT,
    dry_run,
    needs_bash,
)

STAMP = CR.recipe_stamp(REPO)


class FakeDocker:
    """Answers `docker image inspect` with `label` (rc 1 when label is None), `docker build` with build_rc, and
    `docker run` with (0, "ran\\n", "docker-err\\n"). Records every argv."""

    def __init__(self, label: str | None, build_rc: int = 0) -> None:
        self.label, self.build_rc, self.calls = label, build_rc, []

    def __call__(self, argv, **kw):
        self.calls.append(list(argv))
        if argv[:3] == ["docker", "image", "inspect"]:
            if self.label is None:
                return subprocess.CompletedProcess(argv, 1, "", "Error: No such image\n")
            return subprocess.CompletedProcess(argv, 0, self.label + "\n", "")
        if argv[:2] == ["docker", "build"]:
            return subprocess.CompletedProcess(argv, self.build_rc, "sha256:abc\n", "build-err\n" if self.build_rc else "")
        return subprocess.CompletedProcess(argv, 0, "ran\n", "docker-err\n")


def named(argv: list[str]) -> list[str]:
    """argv as run() executes it: `--name pca-run-<uuid>` after `docker run` (CONTAINER-13); returns argv without it."""
    assert argv[2] == "--name" and argv[3].startswith("pca-run-")
    return [*argv[:2], *argv[4:]]


def build_argv() -> list[str]:
    root = REPO.resolve()
    return ["docker", "build", "-q", "-t", BASE_IMAGE, "--label", f"pca.stamp={STAMP}",
            "-f", str(root / "docker" / "Dockerfile"), str(root)]


@pytest.mark.parametrize(("env", "platform", "want"), [
    ({}, "win32", "python"),
    ({}, "darwin", "bash"),
    ({}, "linux", "bash"),
    ({"PCA_CONTAINER_RUNNER": ""}, "linux", "bash"),
    ({"PCA_CONTAINER_RUNNER": "python"}, "darwin", "python"),
    ({"PCA_CONTAINER_RUNNER": "bash"}, "win32", "bash"),
])
def test_runner_kind(env, platform, want):
    assert CR.runner_kind(env, platform=platform) == want


def test_a_bad_runner_value_is_refused_by_name():
    with pytest.raises(ContainerCommandError, match=r"^PCA_CONTAINER_RUNNER: 'zsh' is not python or bash$"):
        CR.runner_kind({"PCA_CONTAINER_RUNNER": "zsh"}, platform="linux")


def test_runner_argv_for_each_runner(monkeypatch):
    monkeypatch.setenv("PCA_CONTAINER_RUNNER", "bash")
    assert CR.runner_argv(CMD) == [str(assets.RUNNER), *CMD]
    assert CR.runner_argv(CMD, script=Path("/x/run.sh")) == [str(Path("/x/run.sh")), *CMD]  # a native rendering
    monkeypatch.setenv("PCA_CONTAINER_RUNNER", "python")
    assert CR.runner_argv(CMD, script=Path("/x/run.sh")) == [sys.executable, "-I", "-c", CR.LAUNCH, CR.IMPORT_ROOT, *CMD]
    assert CR.runner_argv(CMD, env={"PCA_CONTAINER_RUNNER": "bash"}, script="/x/run.sh") == ["/x/run.sh", *CMD]


def test_the_recipe_stamp_is_the_one_env_and_the_script_use():
    assert py_env.base_stamp(REPO) == STAMP
    assert len(STAMP) == 16


def test_a_current_image_is_not_rebuilt_and_docker_runs_the_argv():
    fake = FakeDocker(STAMP)
    p = CR.run(CMD, env={"PCA_IMAGE": "img:1"}, root=REPO, timeout=30, runner=fake)
    argv = argv_from_env(CMD, {"PCA_IMAGE": "img:1"}, root=REPO)
    assert fake.calls[:1] == [["docker", "image", "inspect", "-f", '{{index .Config.Labels "pca.stamp"}}', BASE_IMAGE]]
    assert len(fake.calls) == 2 and named(fake.calls[1]) == argv
    assert (p.returncode, p.stdout, p.stderr, named(p.args)) == (0, "ran\n", "docker-err\n", argv)


@pytest.mark.parametrize("label", [None, "0123456789abcdef"], ids=["absent", "stale"])
def test_an_absent_or_stale_image_is_built_first(label):
    fake = FakeDocker(label)
    p = CR.run(CMD, env={}, root=REPO, runner=fake)
    assert fake.calls[1] == build_argv()
    assert named(fake.calls[2]) == argv_from_env(CMD, {}, root=REPO)
    assert p.returncode == 0
    assert p.stderr == f"building {BASE_IMAGE} (recipe stamp {STAMP}) ...\ndocker-err\n"


def test_a_failed_build_returns_dockers_code_and_runs_nothing():
    fake = FakeDocker(None, build_rc=1)
    p = CR.run(CMD, env={}, root=REPO, runner=fake)
    assert len(fake.calls) == 2
    assert (p.returncode, p.stdout) == (1, "")
    assert p.stderr == f"building {BASE_IMAGE} (recipe stamp {STAMP}) ...\nbuild-err\n"


def test_no_build_refuses_a_stale_image_with_the_scripts_line():
    fake = FakeDocker("0123456789abcdef")
    p = CR.run(CMD, env={"PCA_NO_BUILD": "1"}, root=REPO, runner=fake)
    assert len(fake.calls) == 1  # the inspect, nothing else
    assert p.returncode == 2
    assert p.stderr == (f"run-in-container.sh: {BASE_IMAGE} is absent or stale (recipe stamp {STAMP}, image stamp "
                        "'0123456789abcdef'); PCA_NO_BUILD=1, so nothing is built: run `pca doctor --build`\n")


def test_a_refused_input_starts_no_docker_call():
    fake = FakeDocker(None)
    p = CR.run(CMD, env={"PCA_RW_DIRS": "/tmp:1m"}, root=REPO, runner=fake)
    assert fake.calls == []
    assert p.returncode == 2
    assert p.stderr == ("PCA_RW_DIRS: '/tmp' is not allowed (a . or .. component, or a mount this script already "
                        "makes)\n")


def test_the_gate_mode_is_refused():
    fake = FakeDocker(STAMP)
    p = CR.run([], env={}, root=REPO, runner=fake)
    assert (fake.calls, p.returncode, p.stdout, p.stderr) == ([], 2, "", CR.GATE_REFUSAL + "\n")


def test_a_timeout_propagates():
    def slow(argv, **kw):
        if argv[:3] == ["docker", "image", "inspect"]:
            return subprocess.CompletedProcess(argv, 0, STAMP + "\n", "")
        raise subprocess.TimeoutExpired(argv, kw["timeout"])

    with pytest.raises(subprocess.TimeoutExpired):
        CR.run(CMD, env={}, root=REPO, timeout=5, runner=slow)


@needs_bash
@pytest.mark.parametrize(("command", "env"), [c for c in CASES if c.values[0]])
def test_dry_run_is_the_scripts(command, env):
    # Gate-mode cases are left out: the Python runner refuses them (test_the_gate_mode_is_refused).
    want = dry_run(SCRIPT, command, env)
    fake = FakeDocker(None)
    got = CR.run(command, env={**env, "PCA_DRY_RUN": "1"}, root=REPO, runner=fake)
    assert fake.calls == []
    assert (got.returncode, got.stdout, got.stderr) == (want.returncode, want.stdout, want.stderr)


@needs_bash
def test_the_module_as_a_program_prints_the_scripts_dry_run():
    child = {k: v for k, v in os.environ.items() if not k.startswith("PCA_")}
    child.update(EVERYTHING, PCA_DRY_RUN="1", PYTHONPATH=str(REPO / "src"))
    p = subprocess.run([sys.executable, "-m", "pca.agent.container_runner", *CMD], env=child,
                       capture_output=True, text=True, timeout=60)
    want = dry_run(SCRIPT, CMD, EVERYTHING)
    assert (p.returncode, p.stdout, p.stderr) == (0, want.stdout, "")


def test_main_execs_docker_on_posix(monkeypatch):
    if os.name != "posix":
        pytest.skip("exec replaces the process on POSIX only")
    for key in [k for k in os.environ if k.startswith("PCA_")]:
        monkeypatch.delenv(key)
    monkeypatch.setattr(CR, "ensure_base", lambda env, **kw: (0, ""))
    seen: list = []

    def execvpe(file, args, env):
        seen.append((file, list(args), env.get("PCA_IMAGE")))
        raise SystemExit(0)

    monkeypatch.setattr(CR.os, "execvpe", execvpe)
    monkeypatch.setenv("PCA_IMAGE", "img:1")
    with pytest.raises(SystemExit):
        CR.main(CMD)
    argv = argv_from_env(CMD, {"PCA_IMAGE": "img:1"})
    assert seen == [("docker", argv, "img:1")]


def test_main_returns_a_refusal_without_running(monkeypatch, capsys):
    monkeypatch.setenv("PCA_RW_DIRS", "/in:1m")
    monkeypatch.setattr(CR.os, "execvpe", lambda *a: pytest.fail("docker ran"))
    assert CR.main(CMD) == 2
    assert "PCA_RW_DIRS: '/in' is not allowed" in capsys.readouterr().err
