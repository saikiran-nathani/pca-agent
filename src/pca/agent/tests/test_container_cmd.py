"""pca.agent.container_cmd: the security flags pinned one by one, then the argv against the script's.

The first half runs no process. The second half runs scripts/run-in-container.sh with PCA_DRY_RUN=1, which prints
the docker argv one argument per line and runs nothing (no Docker, no build), and asserts the module's argv is
the same bytes. It needs bash, so it skips on Windows only.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from pca import assets
from pca.agent.container_cmd import (
    BASE_IMAGE,
    ContainerCommandError,
    argv_from_env,
    docker_path,
    docker_run_argv,
    layout_mounts,
    rw_flags,
)

REPO = Path(__file__).resolve().parents[4]  # src/pca/agent/tests/test_container_cmd.py -> the repository root
SCRIPT = REPO / "scripts" / "run-in-container.sh"
CMD = ["python", "-c", "pass"]
RW_OPTS = "rw,exec,nosuid,size={size},uid=1000,gid=1000,mode=0755"
needs_bash = pytest.mark.skipif(sys.platform == "win32", reason="runs scripts/run-in-container.sh, which needs bash")
EVERYTHING = {"PCA_IMAGE": "pca-env:abc", "PCA_TARGET": "/t/repo", "PCA_INPUT": "/t/in",
              "PCA_RW_DIRS": "/deps/target:2g,/deps/cargo:512m"}


def hardening(memory: str = "2g") -> list[str]:
    """`docker run` and the hardening flags, in the script's order, before any mount."""
    return ["docker", "run", "--rm", "--network", "none", "--read-only",
            "--tmpfs", "/tmp:rw,size=512m", "--tmpfs", "/home/runner:rw,size=64m",
            "--tmpfs", "/repo:rw,size=256m,mode=1777",
            "--memory", memory, "--memory-swap", memory, "--pids-limit", "512",
            "--cap-drop", "ALL", "--security-opt", "no-new-privileges"]


def checkout_mounts(root: Path) -> list[str]:
    """The checkout's three code mounts. Written with forward slashes, the form Docker takes on every host, so
    the expectation is the same on native Windows (C:/x) and POSIX (design review CONTAINER-14)."""
    root = root.as_posix()
    return ["--mount", f"type=bind,src={root}/src,dst=/src-ro/src,readonly",
            "--mount", f"type=bind,src={root}/conftest.py,dst=/src-ro/conftest.py,readonly",
            "--mount", f"type=bind,src={root}/pyproject.toml,dst=/src-ro/pyproject.toml,readonly"]


def installed(tmp_path: Path) -> Path:
    """SITE/pca as a wheel installs it: __init__.py, the runner (0755), the two base recipes. Resolved."""
    pkg = tmp_path / "site" / "pca"
    (pkg / "_assets" / "scripts").mkdir(parents=True)
    (pkg / "_assets" / "docker").mkdir()
    (pkg / "__init__.py").write_text("")
    runner = pkg / "_assets" / "scripts" / "run-in-container.sh"
    shutil.copyfile(SCRIPT, runner)
    runner.chmod(0o755)
    for name in ("Dockerfile", "entrypoint.sh"):
        shutil.copyfile(REPO / "docker" / name, pkg / "_assets" / "docker" / name)
    return pkg.resolve()


def flags_before_image(argv: list[str], image: str) -> list[str]:
    """argv up to (not including) the first `image`: what docker reads as its own flags."""
    return argv[:argv.index(image)]


def values_after(flags: list[str], flag: str) -> list[str]:
    """Every value that follows `flag` in flags, in order."""
    return [flags[i + 1] for i, x in enumerate(flags) if x == flag]


# -- the security flags, one by one (no process) ----------------------------------------------------

@pytest.mark.parametrize(("command", "env"), [([], {}), (CMD, {}), (CMD, EVERYTHING), ([], EVERYTHING)])
def test_security_flags_hold_for_every_input(command, env):
    argv = argv_from_env(command, env, root=REPO)
    image = (env.get("PCA_IMAGE") or BASE_IMAGE) if command else BASE_IMAGE
    flags = flags_before_image(argv, image)
    assert flags[:2] == ["docker", "run"]
    assert values_after(flags, "--network") == ["none"]
    assert flags.count("--read-only") == 1
    assert values_after(flags, "--cap-drop") == ["ALL"]
    assert values_after(flags, "--security-opt") == ["no-new-privileges"]
    assert values_after(flags, "--pids-limit") == ["512"]
    assert "--rm" in flags
    assert values_after(flags, "--memory") == values_after(flags, "--memory-swap")
    for absent in ("--privileged", "--user", "-u", "--cap-add", "--volume", "-v", "--pid", "--ipc",
                   "--userns", "--device", "--net", "--network=host"):
        assert absent not in flags
    assert all(m.endswith(",readonly") for m in values_after(flags, "--mount"))


def test_tmp_stays_noexec_and_rw_dirs_belong_to_uid_1000():
    argv = argv_from_env(CMD, {"PCA_RW_DIRS": "/deps/target:2g"}, root=REPO)
    tmpfs = values_after(flags_before_image(argv, BASE_IMAGE), "--tmpfs")
    assert tmpfs[:3] == ["/tmp:rw,size=512m", "/home/runner:rw,size=64m", "/repo:rw,size=256m,mode=1777"]
    assert all("exec" not in t for t in tmpfs[:3])  # docker's tmpfs default is noexec
    assert tmpfs[3] == "/deps/target:rw,exec,nosuid,size=2g,uid=1000,gid=1000,mode=0755"


def test_a_hostile_command_is_the_containers_argument_not_dockers():
    argv = docker_run_argv(["--privileged", "--network", "host"], root=REPO, image="img:1")
    i = argv.index("img:1")
    assert argv[i + 1:] == ["--privileged", "--network", "host"]
    assert "--privileged" not in argv[:i]
    assert values_after(argv[:i], "--network") == ["none"]


# -- the argv itself (no process) ---------------------------------------------------------------------

def test_gate_mode_is_the_base_image_whatever_pca_image_says():
    assert docker_run_argv(root=REPO, image="img:1") == [*hardening(), *checkout_mounts(REPO), BASE_IMAGE]


def test_bridge_argv_order():
    cmd = ["python", "-m", "pca.sandbox.verify_cli", "--lang", "python", "/target", "test_a.py::test_a"]
    argv = docker_run_argv(cmd, root=REPO, image="pca-env:abc", target="/t/repo", inbox="/t/in")
    assert argv == [*hardening(), *checkout_mounts(REPO),
                    "--mount", "type=bind,src=/t/repo,dst=/target,readonly",
                    "--mount", "type=bind,src=/t/in,dst=/in,readonly",
                    "pca-env:abc", *cmd]


def test_an_empty_image_is_the_base_image():
    assert docker_run_argv(CMD, root=REPO, image="")[-4:] == [BASE_IMAGE, *CMD]


def test_two_rw_dirs_add_their_sizes():
    assert rw_flags("/deps/target:1g,/deps/cargo:512m") == (
        ["--tmpfs", "/deps/target:" + RW_OPTS.format(size="1g"),
         "--tmpfs", "/deps/cargo:" + RW_OPTS.format(size="512m")], "3584m")
    assert rw_flags("") == ([], "2g")


@pytest.mark.parametrize("value", [
    "deps/x:1g", "/deps/x", "/deps/x:2t", "/deps/x:0m", "/deps/x:01g", "/deps/x:1G", "/deps/x:1g,",
    "/deps/x:1g,/deps/x:1m", "/deps x:1g", "/deps/../etc:1g", "/tmp/x:1g", "/repo:1g",
    "/home/runner/.cargo:1g", "/in:1m", "/target/x:1g", "/src-ro:1m", "/a/.:1m", "/x:1:1g", ",",
    "/deps/x:1g\n", "/d\u00e9ps:1g",
])
def test_a_bad_rw_dirs_entry_is_refused(value):
    with pytest.raises(ContainerCommandError, match=r"^PCA_RW_DIRS: "):
        rw_flags(value)


def test_argv_from_env_ignores_every_other_key():
    env = {"PCA_DRY_RUN": "1", "PCA_NO_BUILD": "1", "PCA_X": "y", "PATH": "/bin"}
    assert argv_from_env(CMD, env, root=REPO) == docker_run_argv(CMD, root=REPO)


def test_root_defaults_to_the_assets_root():
    assert docker_run_argv(CMD) == docker_run_argv(CMD, root=assets.ROOT)


def test_installed_layout_has_one_package_mount_and_refuses_the_gate(tmp_path):
    pkg = installed(tmp_path)
    mount = ["--mount", f"type=bind,src={pkg.as_posix()},dst=/src-ro/src/pca,readonly"]
    assert layout_mounts(pkg / "_assets") == ("installed", mount)
    with pytest.raises(ContainerCommandError, match="phase 1 suite"):
        docker_run_argv(root=pkg / "_assets")


def test_a_root_that_is_neither_layout_is_refused(tmp_path):
    with pytest.raises(ContainerCommandError, match="is neither a PCA checkout"):
        docker_run_argv(CMD, root=tmp_path)


# -- the same bytes as the script's dry run (bash) -----------------------------------------------

def dry_run(script: Path, command: list[str], env: dict[str, str]) -> subprocess.CompletedProcess:
    """The script under PCA_DRY_RUN=1 with no other PCA_* variable inherited, then env."""
    child = {k: v for k, v in os.environ.items() if not k.startswith("PCA_")}
    child.update(env)
    child["PCA_DRY_RUN"] = "1"
    return subprocess.run([str(script), *command], env=child, capture_output=True, text=True, timeout=60)


def assert_same(script: Path, root: Path, command: list[str], env: dict[str, str]) -> None:
    """The script prints argv_from_env's argv, one argument per line, byte for byte; or both refuse alike."""
    p = dry_run(script, command, env)
    try:
        argv = argv_from_env(command, env, root=root)
    except ContainerCommandError as e:
        assert p.returncode == 2, (p.returncode, p.stdout, p.stderr)
        assert p.stdout == ""
        assert p.stderr == f"{e}\n"
        return
    assert p.returncode == 0, p.stderr
    assert p.stdout == "".join(f"{a}\n" for a in argv)


VERIFY = ["python", "-m", "pca.sandbox.verify_cli", "--lang", "python", "/target", "test_a.py::test_a"]
CHECK = ["python", "-m", "pca.sandbox.check_cli", "--lang", "rust", "/target"]
CASES = [
    pytest.param([], {}, id="gate"),
    pytest.param([], {"PCA_IMAGE": "img:1"}, id="gate-ignores-image"),
    pytest.param([], EVERYTHING, id="gate-everything"),
    pytest.param(CMD, {}, id="pca-env-base-check"),
    pytest.param(CMD, {"PCA_IMAGE": ""}, id="empty-image"),
    pytest.param(CMD, {"PCA_TARGET": "", "PCA_INPUT": "", "PCA_RW_DIRS": ""}, id="all-empty"),
    pytest.param(VERIFY, {"PCA_TARGET": "/t/repo", "PCA_INPUT": "/t/in", "PCA_IMAGE": "pca-env:abc"},
                 id="bridge-verify"),
    pytest.param(CHECK, {**EVERYTHING, "PCA_IMAGE": "pca-rust-env:k1"}, id="bridge-check-rust"),
    pytest.param(CMD, {"PCA_TARGET": "/t/repo"}, id="target-only"),
    pytest.param(CMD, {"PCA_INPUT": "/t/in"}, id="input-only"),
    pytest.param(CMD, {"PCA_TARGET": "/t/my repo", "PCA_INPUT": "/Users/x/.cache/pca/in-ab_12"}, id="spaces"),
    pytest.param(CMD, {"PCA_RW_DIRS": "/deps/target:2g"}, id="rw-one"),
    pytest.param(CMD, {"PCA_RW_DIRS": "/a:1m,/b/c:2g,/d.e_f-g:10m"}, id="rw-three"),
    pytest.param(["--privileged", "--network", "host"], {"PCA_IMAGE": "img:1"}, id="hostile-command"),
    pytest.param(["python", "-c", ""], {}, id="empty-arg"),
    pytest.param(["sh", "-c", "echo 'a b' \"$HOME\" * ;"], {}, id="shell-metachars"),
    pytest.param(CMD, {"PCA_RW_DIRS": "deps/x:1g"}, id="rw-relative"),
    pytest.param(CMD, {"PCA_RW_DIRS": "/deps/x"}, id="rw-no-size"),
    pytest.param(CMD, {"PCA_RW_DIRS": "/deps/x:2t"}, id="rw-bad-unit"),
    pytest.param(CMD, {"PCA_RW_DIRS": "/deps/x:0m"}, id="rw-zero"),
    pytest.param(CMD, {"PCA_RW_DIRS": "/deps/x:01g"}, id="rw-leading-zero"),
    pytest.param(CMD, {"PCA_RW_DIRS": "/deps/x:1G"}, id="rw-upper-unit"),
    pytest.param(CMD, {"PCA_RW_DIRS": "/deps/x:1g,"}, id="rw-trailing-comma"),
    pytest.param(CMD, {"PCA_RW_DIRS": ","}, id="rw-comma-only"),
    pytest.param(CMD, {"PCA_RW_DIRS": "/deps/x:1g,/deps/x:1m"}, id="rw-twice"),
    pytest.param(CMD, {"PCA_RW_DIRS": "/deps x:1g"}, id="rw-space"),
    pytest.param(CMD, {"PCA_RW_DIRS": "/x:1:1g"}, id="rw-two-colons"),
    pytest.param(CMD, {"PCA_RW_DIRS": "/deps/../etc:1g"}, id="rw-dotdot"),
    pytest.param(CMD, {"PCA_RW_DIRS": "/a/.:1m"}, id="rw-dot"),
    pytest.param(CMD, {"PCA_RW_DIRS": "/tmp/x:1g"}, id="rw-tmp"),
    pytest.param(CMD, {"PCA_RW_DIRS": "/repo:1g"}, id="rw-repo"),
    pytest.param(CMD, {"PCA_RW_DIRS": "/home/runner/.cargo:1g"}, id="rw-home"),
    pytest.param(CMD, {"PCA_RW_DIRS": "/in:1m"}, id="rw-in"),
    pytest.param(CMD, {"PCA_RW_DIRS": "/target/x:1g"}, id="rw-target"),
    pytest.param(CMD, {"PCA_RW_DIRS": "/src-ro:1m"}, id="rw-src-ro"),
    pytest.param(CMD, {"PCA_RW_DIRS": "/ok:1m,/tmp:1m"}, id="rw-second-refused"),
]


@needs_bash
@pytest.mark.parametrize(("command", "env"), CASES)
def test_checkout_argv_is_the_scripts(command, env):
    assert_same(SCRIPT, REPO, command, env)


@needs_bash
@pytest.mark.parametrize(("command", "env"), [
    pytest.param(CMD, {}, id="cmd"),
    pytest.param(VERIFY, EVERYTHING, id="everything"),
    pytest.param([], {}, id="gate-refused"),
    pytest.param([], {"PCA_RW_DIRS": "/tmp:1m"}, id="gate-refused-before-rw"),
    pytest.param(CMD, {"PCA_RW_DIRS": "/in:1m"}, id="rw-refused"),
])
def test_installed_argv_is_the_scripts(tmp_path, command, env):
    pkg = installed(tmp_path)
    assert_same(pkg / "_assets" / "scripts" / "run-in-container.sh", pkg / "_assets", command, env)


@needs_bash
def test_a_lone_copy_is_refused_alike(tmp_path):
    lone = tmp_path / "x" / "scripts" / "run-in-container.sh"
    lone.parent.mkdir(parents=True)
    shutil.copyfile(SCRIPT, lone)
    lone.chmod(0o755)
    assert_same(lone, tmp_path / "x", CMD, {})


@pytest.mark.parametrize(("path", "want"), [
    ("C:\\x\\y", "C:/x/y"),
    ("c:\\Users\\sk\\my repo", "c:/Users/sk/my repo"),
    ("C:/x/y", "C:/x/y"),
    ("D:\\", "D:/"),
    ("C:\\Users\\sk\\.cache\\pca\\in-ab_12", "C:/Users/sk/.cache/pca/in-ab_12"),
    ("/t/repo", "/t/repo"),
    ("relative\\dir", "relative\\dir"),
])
def test_docker_path_on_windows(path, want):
    assert docker_path(path, windows=True) == want


@pytest.mark.parametrize("path", ["\\\\server\\share\\repo", "//server/share/repo"])
def test_docker_path_refuses_a_unc_path_on_windows(path):
    with pytest.raises(ContainerCommandError, match="network \\(UNC\\) path"):
        docker_path(path, windows=True)


@pytest.mark.parametrize("path", ["/t/repo", "/t/my repo", "/t/a\\b", "C:\\x", "//server/share", ""])
def test_docker_path_keeps_posix_paths_byte_for_byte(path):
    assert docker_path(path, windows=False) == path


def test_windows_target_and_inbox_mounts(monkeypatch):
    monkeypatch.setattr("pca.agent.container_cmd.WINDOWS", True)
    argv = docker_run_argv(CMD, root=REPO, target="C:\\Users\\sk\\repo", inbox="C:\\Users\\sk\\.cache\\pca\\in-1")
    assert values_after(argv, "--mount")[3:] == ["type=bind,src=C:/Users/sk/repo,dst=/target,readonly",
                                                 "type=bind,src=C:/Users/sk/.cache/pca/in-1,dst=/in,readonly"]
    assert values_after(argv, "--mount")[:3] == checkout_mounts(REPO.resolve())[1::2]  # the root's own drive path, forward slashes
