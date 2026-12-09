"""Phase 8 T12: env dispatch by language, the bridge's --lang and PCA_RW_DIRS, and the container's
sized run-writable tmpfs directories. Docker runs only in the @needs_docker tests."""

from __future__ import annotations

import contextlib
import io
import json
import os
import shutil
import statistics
import subprocess
import sys
import types
from pathlib import Path

import pytest

from pca.agent import bridge, env
from pca.agent.bridge import ContainerVerifier, VerifierUnavailable
from pca.lang import UnsupportedLanguage, node_env
from pca.sandbox import verify_cli
from pca.sandbox.verify import Report

REAL_RUN = subprocess.run  # captured before any test patches subprocess.run
SCRIPT = bridge.SCRIPT
ROOT = bridge.ROOT
RW_OPTS = "rw,exec,nosuid,size={size},uid=1000,gid=1000,mode=0755"
PATCH = "--- a/m.py\n+++ b/m.py\n@@ -1 +1 @@\n-x = 1\n+x = 2\n"
PY_FILES = {"pyproject.toml": '[project]\nname = "demo"\n', "test_a.py": "def test_a():\n    assert True\n"}
NPM_FILES = {
    "package.json": '{"name": "demo", "devDependencies": {"vitest": "1.6.0"}}\n',
    "package-lock.json": '{"name": "demo", "lockfileVersion": 3, "packages": {"": {"name": "demo"}}}\n',
    "src/a.ts": "export const a = 1;\n",
}


def write(root: Path, files: dict[str, str]) -> str:
    for rel, text in files.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text)
    return str(root)


def done(rc=0, out="", err=""):
    return subprocess.CompletedProcess([], rc, out, err)


class FakeRun:
    """Records every command; answers docker the way the test says (rc 0 by default)."""

    def __init__(self, answers: dict[str, subprocess.CompletedProcess] | None = None):
        self.calls: list[list[str]] = []
        self.answers = answers or {}

    def __call__(self, argv, **kw):
        self.calls.append([str(a) for a in argv])
        for prefix, ans in self.answers.items():
            if " ".join(map(str, argv)).find(prefix) >= 0:
                return ans
        return done()


def as_rust(monkeypatch, module):
    """Detect every repo as Rust; `module` stands in for pca.lang.cargo_env (None = not installed)."""
    monkeypatch.setattr(env, "for_repo", lambda repo, override=None: types.SimpleNamespace(name="rust"))
    monkeypatch.setitem(sys.modules, "pca.lang.cargo_env", module)


def fake_cargo_env(rw=("/deps/target:1g", "/deps/cargo:512m")):
    mod = types.ModuleType("pca.lang.cargo_env")
    mod.detected = []

    def detect(repo):
        mod.detected.append(repo)
        return types.SimpleNamespace(repo=repo, refusal="", sources=["Cargo.lock"])
    mod.detect = detect
    mod.image_for = lambda repo, *, run=None: (detect(repo), "pca-cargo-env:abc")
    mod.rw_dirs = lambda spec: list(rw)
    return mod


class BridgeRun:
    """Stands in for subprocess.run inside the bridge: records argv and env, answers one report."""

    def __init__(self):
        self.argv: list[str] | None = None
        self.env: dict[str, str] | None = None

    def __call__(self, argv, *, env, **kw):
        self.argv, self.env = list(argv), dict(env)
        report = Report(status="pass", applied=True, passed=1, total=1, fraction=1.0)
        return subprocess.CompletedProcess(argv, 0, verify_cli.MARKER + json.dumps(report.to_dict()) + "\n", "")


@pytest.fixture
def bridge_run(monkeypatch, tmp_path):
    monkeypatch.setattr(bridge.shutil, "which", lambda name: "/usr/local/bin/docker")
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    run = BridgeRun()
    monkeypatch.setattr(bridge.subprocess, "run", run)
    return run


def todays_docker_argv(*, memory="2g", target=None, inbox=None) -> list[str]:
    """`docker run` and every flag the script passed before phase 8, in order; no image, no command."""
    argv = ["docker", "run", "--rm", "--network", "none", "--read-only",
            "--tmpfs", "/tmp:rw,size=512m", "--tmpfs", "/home/runner:rw,size=64m",
            "--tmpfs", "/repo:rw,size=256m,mode=1777",
            "--memory", memory, "--memory-swap", memory, "--pids-limit", "512",
            "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
            "--mount", f"type=bind,src={ROOT}/src,dst=/src-ro/src,readonly",
            "--mount", f"type=bind,src={ROOT}/conftest.py,dst=/src-ro/conftest.py,readonly",
            "--mount", f"type=bind,src={ROOT}/pyproject.toml,dst=/src-ro/pyproject.toml,readonly"]
    if target:
        argv += ["--mount", f"type=bind,src={target},dst=/target,readonly"]
    if inbox:
        argv += ["--mount", f"type=bind,src={inbox},dst=/in,readonly"]
    return argv


def run_script(cmd: list[str], timeout: int = 240, **extra: str) -> subprocess.CompletedProcess:
    """The real script, with no PCA_* variable inherited from the test process."""
    child = {k: v for k, v in os.environ.items() if not k.startswith("PCA_")}
    child.update(extra)
    return REAL_RUN([str(SCRIPT), *cmd], env=child, capture_output=True, text=True, timeout=timeout)


def _docker_running() -> bool:
    if shutil.which("docker") is None:
        return False
    try:
        return REAL_RUN(["docker", "info"], capture_output=True, timeout=20).returncode == 0
    except subprocess.TimeoutExpired:
        return False


needs_docker = pytest.mark.skipif(not _docker_running(), reason="no running Docker daemon")

PROBE = """
import errno, json, os, subprocess
st = os.stat("/deps/rw")
out = {"uid": os.getuid(), "owner": [st.st_uid, st.st_gid], "mode": oct(st.st_mode & 0o777),
       "entries": sorted(os.listdir("/deps/rw"))}
with open("/deps/rw/small", "wb") as fh:
    fh.write(b"0" * 4 * 2**20)
try:
    with open("/deps/rw/big", "wb") as fh:
        fh.write(b"0" * 16 * 2**20)
    out["bound"] = "none"
except OSError as e:
    out["bound"] = errno.errorcode[e.errno]
if os.path.exists("/deps/rw/big"):
    os.remove("/deps/rw/big")
for d in ("/deps/rw", "/tmp"):
    p = d + "/run.sh"
    with open(p, "w") as fh:
        fh.write("#!/bin/sh\\necho ran\\n")
    os.chmod(p, 0o755)
    try:
        out[d] = subprocess.run([p], capture_output=True, text=True).stdout.strip()
    except PermissionError:
        out[d] = "noexec"
with open("/sys/fs/cgroup/memory.max") as fh:
    out["memory_max"] = fh.read().strip()
print(json.dumps(out))
"""

FILL = """
import os, sys, time
files, total = int(sys.argv[1]), int(sys.argv[2])
blob = b"x" * (total // files)
start = time.perf_counter()
for i in range(files):
    d = f"/deps/fill/{i // 1000}"
    if i % 1000 == 0:
        os.makedirs(d)
    with open(f"{d}/{i}", "wb") as fh:
        fh.write(blob)
print(time.perf_counter() - start)
"""
BYTES_PER_FILE = 2**30 // 100_000  # the admission limit: 100,000 files, 1 GiB (D47)


# -- dispatch ----------------------------------------------------------------------------------

def test_language_python_typescript_and_python_first(tmp_path):
    py = write(tmp_path / "py", PY_FILES)
    ts = write(tmp_path / "ts", NPM_FILES)
    both = write(tmp_path / "both", {"pyproject.toml": '[project]\nname = "p"\n', "package.json": "{}"})
    assert [env.language(py), env.language(ts), env.language(both)] == ["python", "typescript", "python"]


def test_python_image_for_is_unchanged(tmp_path):
    repo = write(tmp_path / "repo", {"requirements.txt": "attrs\n"})
    spec, tag = env.image_for(repo, run=FakeRun())
    assert isinstance(spec, env.EnvSpec)
    assert tag == env.image_tag(env.detect(repo, run=FakeRun())) and tag.startswith("pca-env:")
    assert env.image_for(repo, run=FakeRun({"image inspect": done(rc=1)}))[1] is None


def test_python_without_dependencies_is_the_base_image(tmp_path):
    repo = write(tmp_path / "repo", PY_FILES)
    spec, tag = env.image_for(repo, run=FakeRun())
    assert (spec.needed, tag) == (False, env.BASE_IMAGE)


def test_typescript_image_for_comes_from_node_env(tmp_path):
    repo = write(tmp_path / "repo", NPM_FILES)
    spec, tag = env.image_for(repo, run=FakeRun())
    assert isinstance(spec, node_env.NodeEnvSpec)
    assert tag == node_env.image_tag(spec)
    assert tag.startswith("pca-node-env:")
    assert env.image_for(repo, run=FakeRun({"image inspect": done(rc=1)}))[1] is None


def test_typescript_build_goes_to_node_env(tmp_path):
    repo = write(tmp_path / "repo", NPM_FILES)
    run = FakeRun()
    r = env.build(node_env.detect(repo), run=run, cache=tmp_path / "cache")
    assert r.ok
    assert r.image == node_env.image_tag(node_env.detect(repo))
    assert (tmp_path / "cache" / r.key / "package-lock.json").is_file()
    assert ["docker", "build", "--progress=plain", "-t", r.image, str(tmp_path / "cache" / r.key)] in run.calls


def test_build_redetects_a_python_spec_for_a_typescript_repo(tmp_path):
    repo = write(tmp_path / "repo", NPM_FILES)
    r = env.build(env.EnvSpec(repo, [], []), run=FakeRun(), cache=tmp_path / "cache")
    assert r.ok and r.image == node_env.image_tag(node_env.detect(repo))


def test_python_build_is_unchanged(tmp_path):
    run = FakeRun()
    spec = env.EnvSpec(str(tmp_path), ["attrs==23.2.0"], ["requirements.txt"])
    r = env.build(spec, run=run, cache=tmp_path / "cache")
    assert r.ok
    assert r.image == f"pca-env:{r.key}"
    assert run.calls[0][0].endswith("run-in-container.sh")
    assert (tmp_path / "cache" / r.key / "requirements.txt").read_text() == "attrs==23.2.0\n"


def test_rw_dirs_are_empty_for_python_and_node(tmp_path):
    py = write(tmp_path / "py", PY_FILES)
    npm = write(tmp_path / "npm", NPM_FILES)
    assert env.rw_dirs(py) == []
    assert env.rw_dirs(npm) == []
    assert not hasattr(node_env, "rw_dirs")


def test_an_env_modules_rw_dirs_are_used(tmp_path, monkeypatch):
    mod = fake_cargo_env()
    as_rust(monkeypatch, mod)
    repo = str(tmp_path)
    assert env.rw_dirs(repo) == ["/deps/target:1g", "/deps/cargo:512m"]
    assert mod.detected == [repo]
    assert env.image_for(repo)[1] == "pca-cargo-env:abc"


def test_rw_dirs_get_the_measured_spec_from_image_for(tmp_path, monkeypatch):
    """T22, on servo/rust-smallvec 92b30da374: cargo_env.rw_dirs sizes the tmpfs from the prebuilt target that
    image_for measures (D47). Handed the bare detected spec, it raised "the prebuilt target /deps/target-ro has
    not been measured", so every ContainerVerifier on a Rust repo failed in its constructor."""
    mod = types.ModuleType("pca.lang.cargo_env")

    def detect(repo):
        return types.SimpleNamespace(repo=repo, refusal="", sources=["Cargo.lock"], target_bytes=0)

    def image_for(repo, *, run=None):
        spec = detect(repo)
        spec.target_bytes = 316012039                    # the measured smallvec target
        return spec, "pca-rust-env:940e594dd38bdd45"

    def rw_dirs(spec):
        if spec.target_bytes <= 0:
            raise ValueError("the prebuilt target /deps/target-ro has not been measured")
        return [f"/deps/target:{spec.target_bytes}"]
    mod.detect, mod.image_for, mod.rw_dirs = detect, image_for, rw_dirs
    as_rust(monkeypatch, mod)
    assert env.rw_dirs(str(tmp_path)) == ["/deps/target:316012039"]


def test_missing_cargo_env_is_unsupported(tmp_path, monkeypatch):
    as_rust(monkeypatch, None)
    repo = str(tmp_path)
    for call in (lambda: env.image_for(repo), lambda: env.build(types.SimpleNamespace(repo=repo)),
                 lambda: env.rw_dirs(repo)):
        with pytest.raises(UnsupportedLanguage) as ei:
            call()
        assert ei.value.name == "rust"


def test_unknown_language_is_unsupported(tmp_path, monkeypatch):
    monkeypatch.setattr(env, "for_repo", lambda repo, override=None: types.SimpleNamespace(name="cobol"))
    with pytest.raises(UnsupportedLanguage) as ei:
        env.env_module("cobol")
    assert ei.value.name == "cobol"
    with pytest.raises(UnsupportedLanguage) as ei:
        env.image_for(str(tmp_path))
    assert ei.value.name == "cobol"


# -- the bridge --------------------------------------------------------------------------------

def test_bridge_python_argv_is_todays_plus_lang(tmp_path, bridge_run):
    repo = write(tmp_path / "repo", PY_FILES)
    report = ContainerVerifier(repo)(None, ["test_a.py::test_a"])
    assert report.status == "pass"
    assert bridge_run.argv == [str(SCRIPT), "python", "-m", "pca.sandbox.verify_cli", "--lang", "python",
                               "/target", "test_a.py::test_a"]
    assert bridge_run.env["PCA_IMAGE"] == env.BASE_IMAGE
    assert bridge_run.env["PCA_TARGET"] == os.path.abspath(repo)
    assert "PCA_RW_DIRS" not in bridge_run.env


def test_bridge_never_passes_an_inherited_rw_dirs_to_python(tmp_path, bridge_run, monkeypatch):
    repo = write(tmp_path / "repo", PY_FILES)
    monkeypatch.setenv("PCA_RW_DIRS", "/etc:1g")
    monkeypatch.setenv("PCA_DRY_RUN", "1")
    ContainerVerifier(repo)(None)
    assert "PCA_RW_DIRS" not in bridge_run.env
    assert "PCA_DRY_RUN" not in bridge_run.env
    assert bridge_run.argv[-3:] == ["--lang", "python", "/target"]


def test_bridge_docker_argv_for_python_is_todays(tmp_path, bridge_run, monkeypatch):
    repo = write(tmp_path / "repo", PY_FILES)
    seen: list = []

    def dry(argv, *, env, **kw):
        out = REAL_RUN(argv, env={**env, "PCA_DRY_RUN": "1"}, capture_output=True, text=True, timeout=60)
        seen.append((out.stdout.splitlines(), env["PCA_INPUT"]))
        return BridgeRun()(argv, env=env)

    monkeypatch.setattr(bridge.subprocess, "run", dry)
    ContainerVerifier(repo)(None, ["test_a.py::test_a"])
    lines, recorded_input = seen[0]
    assert lines == [*todays_docker_argv(target=os.path.abspath(repo), inbox=recorded_input),
                     env.BASE_IMAGE, "python", "-m", "pca.sandbox.verify_cli", "--lang", "python",
                     "/target", "test_a.py::test_a"]


def test_bridge_typescript_uses_node_env(tmp_path, bridge_run, monkeypatch):
    repo = write(tmp_path / "repo", NPM_FILES)
    monkeypatch.setattr(node_env, "image_exists", lambda tag, run=None: True)
    v = ContainerVerifier(repo)
    v(None)
    assert v.lang == "typescript"
    assert v.image == node_env.image_tag(node_env.detect(repo))
    assert bridge_run.argv[-3:] == ["--lang", "typescript", "/target"]
    assert bridge_run.env["PCA_IMAGE"] == v.image
    assert "PCA_RW_DIRS" not in bridge_run.env


def test_bridge_sets_rw_dirs_from_the_env_module(tmp_path, bridge_run, monkeypatch):
    as_rust(monkeypatch, fake_cargo_env())
    monkeypatch.setenv("PCA_RW_DIRS", "/etc:1g")
    repo = write(tmp_path / "repo", {"Cargo.toml": "[package]\n"})
    ContainerVerifier(repo)(None)
    assert bridge_run.env["PCA_RW_DIRS"] == "/deps/target:1g,/deps/cargo:512m"
    assert bridge_run.env["PCA_IMAGE"] == "pca-cargo-env:abc"
    assert bridge_run.argv[-3:] == ["--lang", "rust", "/target"]


def test_bridge_unsupported_language_is_unavailable(tmp_path, bridge_run, monkeypatch):
    as_rust(monkeypatch, None)
    repo = write(tmp_path / "repo", PY_FILES)
    with pytest.raises(VerifierUnavailable, match="no language adapter is registered for 'rust'"):
        ContainerVerifier(repo)
    with pytest.raises(VerifierUnavailable, match="no language adapter is registered for 'rust'"):
        ContainerVerifier(repo, image="pca-sandbox:dev")


def test_bridge_reports_a_node_refusal(tmp_path, bridge_run):
    repo = write(tmp_path / "repo", {"package.json": '{"name": "demo", "workspaces": ["a"]}\n'})
    with pytest.raises(VerifierUnavailable, match="workspaces"):
        ContainerVerifier(repo)


def test_bridge_argv_reaches_verify_through_the_cli(tmp_path, bridge_run, monkeypatch):
    repo = write(tmp_path / "repo", PY_FILES)
    calls: list = []

    def rec(patch, repo, selector, **kw):
        calls.append((patch, repo, selector, kw))
        return Report(status="pass", applied=True, passed=1, total=1, fraction=1.0)

    monkeypatch.setattr(verify_cli, "verify", rec)

    def fake(argv, *, env, **kw):
        assert argv[:4] == [str(SCRIPT), "python", "-m", "pca.sandbox.verify_cli"]
        monkeypatch.setattr(verify_cli, "PATCH_FILE", os.path.join(env["PCA_INPUT"], "patch.diff"))
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = verify_cli.main(argv[4:])
        return subprocess.CompletedProcess(argv, rc, buf.getvalue(), "")

    monkeypatch.setattr(bridge.subprocess, "run", fake)
    report = ContainerVerifier(repo)(PATCH, ["test_a.py::test_a"])
    assert report.status == "pass" and report.passed == 1
    assert calls == [(PATCH, "/target", ["test_a.py::test_a"], {"lang": "python"})]


# -- the script, dry run -----------------------------------------------------------------------

def test_dry_run_without_rw_dirs_is_todays_argv():
    for extra in ({}, {"PCA_RW_DIRS": ""}):
        p = run_script(["python", "-c", "pass"], PCA_DRY_RUN="1", PCA_TARGET="/t/repo", PCA_INPUT="/t/in",
                       PCA_IMAGE="img:1", **extra)
        assert p.returncode == 0
        assert p.stdout.splitlines() == [*todays_docker_argv(target="/t/repo", inbox="/t/in"),
                                         "img:1", "python", "-c", "pass"]


def test_dry_run_gate_mode_is_todays_argv():
    p = run_script([], PCA_DRY_RUN="1", PCA_IMAGE="img:1")
    assert p.returncode == 0
    assert p.stdout.splitlines() == [*todays_docker_argv(), "pca-sandbox:dev"]


def test_one_rw_dir_is_one_sized_tmpfs_and_more_memory():
    p = run_script(["python", "-c", "pass"], PCA_DRY_RUN="1", PCA_RW_DIRS="/deps/target:2g")
    assert p.returncode == 0
    lines = p.stdout.splitlines()
    assert lines == [*todays_docker_argv(memory="4096m"), "--tmpfs",
                     "/deps/target:" + RW_OPTS.format(size="2g"), "pca-sandbox:dev", "python", "-c", "pass"]
    assert lines.count("--tmpfs") == 4
    assert len([x for x in lines if x.startswith("/deps/target:")]) == 1


def test_two_rw_dirs_add_their_sizes():
    p = run_script(["python", "-c", "pass"], PCA_DRY_RUN="1", PCA_RW_DIRS="/deps/target:1g,/deps/cargo:512m")
    assert p.returncode == 0
    assert p.stdout.splitlines() == [
        *todays_docker_argv(memory="3584m"),
        "--tmpfs", "/deps/target:" + RW_OPTS.format(size="1g"),
        "--tmpfs", "/deps/cargo:" + RW_OPTS.format(size="512m"),
        "pca-sandbox:dev", "python", "-c", "pass"]


@pytest.mark.parametrize("value", [
    "deps/x:1g", "/deps/x", "/deps/x:2t", "/deps/x:0m", "/deps/x:01g", "/deps/x:1G", "/deps/x:1g,",
    "/deps/x:1g,/deps/x:1m", "/deps x:1g", "/deps/../etc:1g", "/tmp/x:1g", "/repo:1g",
    "/home/runner/.cargo:1g", "/in:1m",
])
def test_a_bad_rw_dirs_entry_is_refused(value):
    p = run_script(["python", "-c", "pass"], PCA_DRY_RUN="1", PCA_RW_DIRS=value)
    assert p.returncode == 2
    assert p.stdout == ""
    assert "PCA_RW_DIRS" in p.stderr


# -- the script, real Docker -------------------------------------------------------------------

@needs_docker
def test_rw_dir_is_runner_owned_bounded_and_executable():
    p = run_script(["python", "-c", PROBE], PCA_RW_DIRS="/deps/rw:8m")
    assert p.returncode == 0, p.stderr[-800:]
    out = json.loads(p.stdout.strip().splitlines()[-1])
    assert out["uid"] == 1000
    assert out["owner"] == [1000, 1000]
    assert out["mode"] == "0o755"
    assert out["entries"] == []
    assert out["bound"] == "ENOSPC"
    assert out["/deps/rw"] == "ran"
    assert out["/tmp"] == "noexec"
    assert out["memory_max"] == str((2048 + 8) * 2**20)


@needs_docker
def test_rw_dir_starts_empty_in_every_run():
    a = run_script(["python", "-c", "import os; open('/deps/rw/marker', 'w').write('1'); "
                    "print(sorted(os.listdir('/deps/rw')))"], PCA_RW_DIRS="/deps/rw:8m")
    b = run_script(["python", "-c", "import os; print(sorted(os.listdir('/deps/rw')))"],
                   PCA_RW_DIRS="/deps/rw:8m")
    assert a.returncode == 0 and b.returncode == 0
    assert a.stdout.strip().splitlines()[-1] == "['marker']"
    assert b.stdout.strip().splitlines()[-1] == "[]"


def growth_in_container(measure, n, k=8, repeats=3):
    """t(k*n) / t(n) and t(k*n), each the median of `repeats` runs of measure(m) -> seconds."""
    def t(m):
        return statistics.median(measure(m) for _ in range(repeats))
    small, large = t(n), t(k * n)
    return large / small, large


def fill_seconds(files: int) -> float:
    p = run_script(["python", "-c", FILL, str(files), str(files * BYTES_PER_FILE)],
                   PCA_RW_DIRS="/deps/fill:1536m")
    assert p.returncode == 0, p.stderr[-800:]
    return float(p.stdout.strip().splitlines()[-1])


@needs_docker
def test_scaling_fill_rw_dir():
    ratio, full = growth_in_container(fill_seconds, n=12_500)
    print(f"SCALING fill_rw_dir ratio={ratio:.1f} full_s={full:.2f}")  # the phase-end review reads this
    assert ratio < 20  # O(files + bytes) gives about 8 to 10; a quadratic accident gives about 64
    assert full < 10.0  # the op's budget: under 10 s per run at 100,000 files and 1 GiB
