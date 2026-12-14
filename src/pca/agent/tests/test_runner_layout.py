"""Phase 10 T2: the runner's checkout and installed layouts, its links and PCA_NO_BUILD. No Docker: dry runs and
a stub docker only."""

import hashlib
import os
import shutil
import subprocess
from pathlib import Path

REPO = Path(__file__).resolve().parents[4]  # src/pca/agent/tests/test_runner_layout.py -> the repository root
REAL = REPO / "scripts" / "run-in-container.sh"
STALE = "0000000000000000"
CMD = ["python", "-c", "pass"]


def stamp() -> str:
    """The recipe stamp the script computes: sha256 of docker/Dockerfile then docker/entrypoint.sh, 16 hex."""
    data = (REPO / "docker" / "Dockerfile").read_bytes() + (REPO / "docker" / "entrypoint.sh").read_bytes()
    return hashlib.sha256(data).hexdigest()[:16]


def run(script: Path, args: list[str], *, stub_bin: Path | None = None,
        **extra: str) -> subprocess.CompletedProcess:
    """The script with no PCA_* variable inherited; stub_bin first on PATH makes `docker` the stub."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("PCA_")}
    if stub_bin is not None:
        env["PATH"] = f"{stub_bin}{os.pathsep}{env.get('PATH', '')}"
    env.update(extra)
    return subprocess.run([str(script), *args], env=env, capture_output=True, text=True, timeout=60)


def installed(tmp_path: Path) -> Path:
    """SITE/pca as a wheel installs it: __init__.py, the runner (0755), the two base recipes. Resolved."""
    pkg = tmp_path / "site" / "pca"
    (pkg / "_assets" / "scripts").mkdir(parents=True)
    (pkg / "_assets" / "docker").mkdir()
    (pkg / "__init__.py").write_text("")
    runner = pkg / "_assets" / "scripts" / "run-in-container.sh"
    shutil.copyfile(REAL, runner)
    runner.chmod(0o755)
    for name in ("Dockerfile", "entrypoint.sh"):
        shutil.copyfile(REPO / "docker" / name, pkg / "_assets" / "docker" / name)
    return pkg.resolve()


def runner_of(pkg: Path) -> Path:
    return pkg / "_assets" / "scripts" / "run-in-container.sh"


def stub_docker(tmp_path: Path, label: str) -> tuple[Path, Path]:
    """A `docker` that logs each call's arguments as one line and answers `image inspect` with label."""
    bin_dir = tmp_path / "stub-bin"
    bin_dir.mkdir()
    log = tmp_path / "docker.log"
    docker = bin_dir / "docker"
    docker.write_text(
        "#!/bin/sh\n"
        f"printf '%s\\n' \"$*\" >> '{log}'\n"
        f"if [ \"$1\" = image ] && [ \"$2\" = inspect ]; then printf '%s\\n' '{label}'; fi\n"
        "exit 0\n"
    )
    docker.chmod(0o755)
    return bin_dir, log


def hardening(memory: str = "2g") -> list[str]:
    """`docker run` and the hardening flags, in the script's order, before any mount."""
    return ["docker", "run", "--rm", "--network", "none", "--read-only",
            "--tmpfs", "/tmp:rw,size=512m", "--tmpfs", "/home/runner:rw,size=64m",
            "--tmpfs", "/repo:rw,size=256m,mode=1777",
            "--memory", memory, "--memory-swap", memory, "--pids-limit", "512",
            "--cap-drop", "ALL", "--security-opt", "no-new-privileges"]


def checkout_mounts(root: Path) -> list[str]:
    return ["--mount", f"type=bind,src={root}/src,dst=/src-ro/src,readonly",
            "--mount", f"type=bind,src={root}/conftest.py,dst=/src-ro/conftest.py,readonly",
            "--mount", f"type=bind,src={root}/pyproject.toml,dst=/src-ro/pyproject.toml,readonly"]


def package_mount(pkg: Path) -> list[str]:
    return ["--mount", f"type=bind,src={pkg},dst=/src-ro/src/pca,readonly"]


TARGET_INPUT = ["--mount", "type=bind,src=/t/repo,dst=/target,readonly",
                "--mount", "type=bind,src=/t/in,dst=/in,readonly"]


def test_checkout_argv_is_todays():
    r = run(REAL, CMD, PCA_DRY_RUN="1", PCA_TARGET="/t/repo", PCA_INPUT="/t/in", PCA_IMAGE="img:1")
    assert r.returncode == 0, r.stderr
    assert r.stdout.splitlines() == [*hardening(), *checkout_mounts(REPO), *TARGET_INPUT, "img:1", *CMD]


def test_checkout_through_a_link_is_the_same_argv(tmp_path):
    link = tmp_path / "links dir" / "run.sh"
    link.parent.mkdir()
    os.symlink(REAL, link)
    a = run(REAL, CMD, PCA_DRY_RUN="1")
    b = run(link, CMD, PCA_DRY_RUN="1")
    assert a.returncode == 0, a.stderr
    assert b.returncode == 0, b.stderr
    assert b.stdout == a.stdout


def test_installed_argv_has_one_package_mount(tmp_path):
    pkg = installed(tmp_path)
    r = run(runner_of(pkg), CMD, PCA_DRY_RUN="1")
    assert r.returncode == 0, r.stderr
    assert r.stdout.splitlines() == [*hardening(), *package_mount(pkg), "pca-sandbox:dev", *CMD]
    assert not any("conftest.py" in x or "pyproject.toml" in x for x in r.stdout.splitlines())


def test_installed_through_a_relative_link_elsewhere_is_the_same_argv(tmp_path):
    pkg = installed(tmp_path)
    link = tmp_path / "bin dir" / "pca-runner"
    link.parent.mkdir()
    os.symlink(os.path.relpath(runner_of(pkg), link.parent), link)
    a = run(runner_of(pkg), CMD, PCA_DRY_RUN="1")
    b = run(link, CMD, PCA_DRY_RUN="1")
    assert a.returncode == 0, a.stderr
    assert b.returncode == 0, b.stderr
    assert a.stdout == b.stdout


def test_installed_keeps_target_input_and_rw_dirs_in_order(tmp_path):
    pkg = installed(tmp_path)
    r = run(runner_of(pkg), CMD, PCA_DRY_RUN="1", PCA_TARGET="/t/repo", PCA_INPUT="/t/in",
            PCA_RW_DIRS="/deps/target:2g")
    assert r.returncode == 0, r.stderr
    assert r.stdout.splitlines() == [
        *hardening("4096m"), *package_mount(pkg), *TARGET_INPUT,
        "--tmpfs", "/deps/target:rw,exec,nosuid,size=2g,uid=1000,gid=1000,mode=0755",
        "pca-sandbox:dev", *CMD]


def test_installed_refuses_the_phase1_suite(tmp_path):
    pkg = installed(tmp_path)
    r = run(runner_of(pkg), [], PCA_DRY_RUN="1")
    assert r.returncode == 2
    assert r.stdout == ""
    assert "checkout" in r.stderr


def test_a_lone_copy_is_refused(tmp_path):
    lone = tmp_path / "x" / "scripts" / "run-in-container.sh"
    lone.parent.mkdir(parents=True)
    shutil.copyfile(REAL, lone)
    lone.chmod(0o755)
    r = run(lone, CMD, PCA_DRY_RUN="1")
    assert r.returncode == 2
    assert r.stdout == ""
    assert str((tmp_path / "x").resolve()) in r.stderr


def test_dry_run_never_calls_docker(tmp_path):
    pkg = installed(tmp_path)
    bin_dir, log = stub_docker(tmp_path, STALE)
    r = run(runner_of(pkg), CMD, stub_bin=bin_dir, PCA_DRY_RUN="1")
    assert r.returncode == 0, r.stderr
    assert not log.exists()


def test_no_build_refuses_a_stale_image(tmp_path):
    pkg = installed(tmp_path)
    bin_dir, log = stub_docker(tmp_path, STALE)
    r = run(runner_of(pkg), CMD, stub_bin=bin_dir, PCA_NO_BUILD="1")
    assert r.returncode == 2
    assert "pca doctor --build" in r.stderr
    lines = log.read_text().splitlines()
    assert len(lines) == 1
    assert lines[0].startswith("image inspect ")
    assert lines[0].endswith(" pca-sandbox:dev")


def test_no_build_refuses_in_a_checkout_too(tmp_path):
    bin_dir, log = stub_docker(tmp_path, STALE)
    r = run(REAL, CMD, stub_bin=bin_dir, PCA_NO_BUILD="1")
    assert r.returncode == 2
    assert "pca doctor --build" in r.stderr
    lines = log.read_text().splitlines()
    assert len(lines) == 1
    assert lines[0].startswith("image inspect ")


def test_a_stale_image_builds_from_the_package(tmp_path):
    pkg = installed(tmp_path)
    bin_dir, log = stub_docker(tmp_path, STALE)
    r = run(runner_of(pkg), CMD, stub_bin=bin_dir)
    assert r.returncode == 0, r.stderr
    lines = log.read_text().splitlines()
    assert len(lines) == 3
    assert lines[0].startswith("image inspect ")
    assert lines[1] == (f"build -q -t pca-sandbox:dev --label pca.stamp={stamp()} "
                        f"-f {pkg}/_assets/docker/Dockerfile {pkg}/_assets")
    assert lines[2].startswith("run --rm --network none ")
    assert lines[2].endswith(" pca-sandbox:dev python -c pass")


def test_no_build_runs_a_current_image(tmp_path):
    pkg = installed(tmp_path)
    bin_dir, log = stub_docker(tmp_path, stamp())
    r = run(runner_of(pkg), CMD, stub_bin=bin_dir, PCA_NO_BUILD="1")
    assert r.returncode == 0, r.stderr
    lines = log.read_text().splitlines()
    assert len(lines) == 2
    assert lines[0].startswith("image inspect ")
    assert lines[1].startswith("run --rm ")
    assert not any(x.startswith("build") for x in lines)
