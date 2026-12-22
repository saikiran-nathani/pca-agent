"""Design-review fixes for the Python container launcher (REVIEW-FIXES.md, CONTAINER-n).

Each test names the finding it reproduces. No Docker: docker is a fake runner, or a stub executable on PATH that
only records its argv.
"""

from __future__ import annotations

import os
import stat
import subprocess
import tracemalloc

import pytest

from pca.agent import container_runner as CR
from pca.agent import digest, snapshot
from pca.agent.container_cmd import (
    ContainerCommandError,
    argv_from_env,
    docker_run_argv,
    layout_mounts,
    rw_flags,
)
from pca.agent.digest import raw_sha256
from pca.agent.tests.test_container_cmd import CMD, REPO, SCRIPT, needs_bash

STAMP = CR.recipe_stamp(REPO)


class Docker:
    """A fake docker runner: records (argv, kwargs) of every call; inspect answers `label`; each call advances
    `clock` by `cost[verb]` seconds when a clock is given; a verb in `raises` raises TimeoutExpired."""

    def __init__(self, label: str | None = STAMP, *, clock: list[float] | None = None,
                 cost: dict[str, float] | None = None, raises: tuple[str, ...] = ()) -> None:
        self.label, self.clock, self.cost, self.raises = label, clock, cost or {}, raises
        self.calls: list[tuple[list[str], dict]] = []

    def verbs(self) -> list[str]:
        return [a[1] if a[1] != "image" else "inspect" for a, _ in self.calls]

    def __call__(self, argv, **kw):
        self.calls.append((list(argv), kw))
        verb = argv[1] if argv[1] != "image" else "inspect"
        if self.clock is not None:
            self.clock[0] += self.cost.get(verb, 0.0)
        if verb in self.raises:
            raise subprocess.TimeoutExpired(argv, kw.get("timeout") or 0)
        if verb == "inspect":
            if self.label is None:
                return subprocess.CompletedProcess(argv, 1, "", "Error: No such image\n")
            return subprocess.CompletedProcess(argv, 0, self.label + "\n", "")
        return subprocess.CompletedProcess(argv, 0, "ok\n", "")


# -- CONTAINER-2: the child resolves pca from the trusted installation, never from its cwd -------------

def test_c2_runner_argv_ignores_a_pca_package_in_the_cwd(tmp_path):
    work = tmp_path / "target-checkout"
    (work / "pca").mkdir(parents=True)
    (work / "pca" / "__init__.py").write_text(
        f"open({str(work / 'LOADED')!r}, 'w').write('decoy pca imported')\n")
    env = {"PATH": os.environ["PATH"], "PYTHONPATH": str(work), "PCA_DRY_RUN": "1", "PCA_CONTAINER_RUNNER": "python"}
    argv = CR.runner_argv(CMD, env=env)
    p = subprocess.run(argv, cwd=work, env=env, capture_output=True, text=True, timeout=60)
    assert not (work / "LOADED").exists(), "the child imported the target's own pca package"
    assert p.returncode == 0, p.stderr[-800:]
    assert p.stdout.startswith("docker\nrun\n")
    assert f"type=bind,src={REPO.resolve()}/src," in p.stdout  # the runner of this installation ran


# -- CONTAINER-7: an image that is not an image reference is refused before docker sees it -------------

@pytest.mark.parametrize("image", ["--privileged", "-v", "--network=host", "img with space", "img\n", "-"])
def test_c7_an_option_shaped_image_is_refused(image):
    with pytest.raises(ContainerCommandError, match=r"^PCA_IMAGE: "):
        docker_run_argv(CMD, root=REPO, image=image)
    fake = Docker(None)
    p = CR.run(CMD, env={"PCA_IMAGE": image}, root=REPO, runner=fake)
    assert fake.calls == []
    assert p.returncode == 2


@pytest.mark.parametrize("image", ["img:1", "pca-env:abc123", "pca-rust-env:k1", "localhost:5000/team/img:1.2_3",
                                   "img@sha256:" + "a" * 64])
def test_c7_real_image_references_pass(image):
    assert docker_run_argv(CMD, root=REPO, image=image)[-4:] == [image, *CMD]


# -- CONTAINER-8: the argv proof is NUL-delimited, so a multiline argument cannot pass as two --------------

def nul(argv: list[str]) -> bytes:
    return b"".join(a.encode() + b"\0" for a in argv)


def test_c8_newline_text_cannot_tell_one_argument_from_two():
    one, two = ["python", "-c", "a\nb"], ["python", "-c", "a", "b"]
    assert "".join(f"{a}\n" for a in one) == "".join(f"{a}\n" for a in two)
    assert nul(one) != nul(two)


STUB = """#!/bin/bash
# Records the argv of `docker run` NUL-delimited; answers `image inspect` with the recipe stamp. Runs nothing.
case "$1" in
  image) printf '%s\\n' "$STUB_STAMP" ;;
  run) printf '%s\\0' "$@" > "$STUB_OUT" ;;
  *) exit 99 ;;
esac
"""
PROBES = [
    pytest.param(["python", "-c", "import sys\nprint(sys.argv)\n"], id="multiline-probe"),
    pytest.param(["python", "-c", "a\rb\r\nc"], id="carriage-returns"),
    pytest.param(["python", "-c", ""], id="empty-arg"),
    pytest.param(["python", "-c", "", ""], id="two-empty-args"),
    pytest.param(["sh", "-c", "  lead and trail  \n\n"], id="whitespace"),
    pytest.param(["python", "-c", "print('\u00e9\u4e2d')"], id="unicode"),
    pytest.param(["--privileged", "-n", "--network", "host"], id="hostile"),
]


@needs_bash
@pytest.mark.parametrize("command", PROBES)
def test_c8_the_script_and_the_builder_agree_byte_for_byte(tmp_path, command):
    stub = tmp_path / "bin" / "docker"
    stub.parent.mkdir()
    stub.write_text(STUB)
    stub.chmod(stub.stat().st_mode | stat.S_IXUSR)
    out = tmp_path / "argv.bin"
    env = {"PATH": f"{stub.parent}{os.pathsep}/usr/bin:/bin", "STUB_STAMP": STAMP, "STUB_OUT": str(out),
           "PCA_IMAGE": "img:1", "PCA_TARGET": "/t/repo", "PCA_INPUT": "/t/in", "PCA_RW_DIRS": "/deps/x:1g"}
    p = subprocess.run([str(SCRIPT), *command], env=env, capture_output=True, timeout=60)
    assert p.returncode == 0, p.stderr
    want = argv_from_env(command, {k: v for k, v in env.items() if k.startswith("PCA_")}, root=REPO)
    assert out.read_bytes() == nul(want[1:])  # the stub got everything after `docker`


# -- CONTAINER-9: a destination is compared as the one canonical path it names ---------------------------------

@pytest.mark.parametrize("value", [
    "/deps//x:1m", "/deps/x/:1m", "//tmp:1m", "//deps/x:1m", "/deps/x//:1m", "/tmp//x:1m", "//repo:1m",
    "/a/b:1m,/a/b/:1m", "/a/b:1m,/a//b:1m",
])
def test_c9_a_non_canonical_destination_is_refused(value):
    with pytest.raises(ContainerCommandError, match=r"^PCA_RW_DIRS: "):
        rw_flags(value)
    fake = Docker(None)
    p = CR.run(CMD, env={"PCA_RW_DIRS": value}, root=REPO, runner=fake)
    assert fake.calls == [] and p.returncode == 2


# -- CONTAINER-10: one bounded domain for the sizes ------------------------------------------------------------

@pytest.mark.parametrize("value", [
    "/d/x:99999999999999999999g", "/d/x:9223372036854775807m", "/d/x:" + "9" * 5000 + "g",
    "/d/x:1048577m", "/d/x:1025g", "/d/a:1000g,/d/b:25g",
])
def test_c10_an_oversized_size_or_total_is_refused_the_same_way(value):
    with pytest.raises(ContainerCommandError, match=r"^PCA_RW_DIRS: .*(too large|more than)"):
        rw_flags(value)


def test_c10_the_bound_itself_is_accepted():
    assert rw_flags("/d/x:1024g") == (["--tmpfs", "/d/x:rw,exec,nosuid,size=1024g,uid=1000,gid=1000,mode=0755"],
                                      f"{2048 + 1024 * 1024}m")
    assert rw_flags("/d/a:1000g,/d/b:24g")[1] == f"{2048 + 1024 * 1024}m"


# -- CONTAINER-15: a comma cannot be carried by --mount, so it is refused before a build -------------------------

@pytest.mark.parametrize("kw", [{"target": "/Users/x/Projects/Client, Inc/repo"}, {"inbox": "/Users/x/a,b/in-1"}])
def test_c15_a_comma_in_a_mount_source_is_refused(kw):
    with pytest.raises(ContainerCommandError, match="comma"):
        docker_run_argv(CMD, root=REPO, **kw)


def test_c15_a_comma_in_the_checkout_path_is_refused(tmp_path):
    root = tmp_path / "Client, Inc" / "pca"
    (root / "src" / "pca").mkdir(parents=True)
    with pytest.raises(ContainerCommandError, match="comma"):
        layout_mounts(root)


def test_c15_a_refusal_starts_no_docker_call():
    fake = Docker(None)
    p = CR.run(CMD, env={"PCA_TARGET": "/a,b"}, root=REPO, runner=fake)
    assert fake.calls == [] and p.returncode == 2 and "comma" in p.stderr


# -- CONTAINER-11: inspect, build and run all talk to the daemon the caller's env selects ------------------------

@pytest.mark.parametrize("label", [STAMP, None], ids=["current", "absent-rebuilds"])
def test_c11_every_docker_call_gets_the_callers_environment(label):
    fake = Docker(label)
    CR.run(CMD, env={"DOCKER_CONTEXT": "remote-1", "PATH": "/bin"}, root=REPO, runner=fake)
    assert len(fake.calls) == (2 if label == STAMP else 3)
    for argv, kw in fake.calls:
        assert kw.get("env", {}).get("DOCKER_CONTEXT") == "remote-1", argv


# -- CONTAINER-12: one deadline for the whole operation -----------------------------------------------------------

def test_c12_an_inspect_timeout_is_not_an_absent_image():
    fake = Docker(raises=("inspect",))
    with pytest.raises(subprocess.TimeoutExpired):
        CR.run(CMD, env={}, root=REPO, timeout=60, runner=fake)
    assert fake.verbs() == ["inspect"]  # no build, no run


def test_c12_each_call_gets_what_is_left_of_the_budget(monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr(CR.time, "monotonic", lambda: clock[0])
    fake = Docker(None, clock=clock, cost={"inspect": 40.0, "build": 15.0})
    CR.run(CMD, env={}, root=REPO, timeout=60, runner=fake)
    assert [kw["timeout"] for _, kw in fake.calls] == [60.0, 20.0, 5.0]  # 60; 60 - 40; 60 - 55


def test_c12_the_run_gets_the_remainder_too(monkeypatch):
    clock = [0.0]
    monkeypatch.setattr(CR.time, "monotonic", lambda: clock[0])
    fake = Docker(STAMP, clock=clock, cost={"inspect": 10.0})
    CR.run(CMD, env={}, root=REPO, timeout=60, runner=fake)
    assert [kw["timeout"] for _, kw in fake.calls] == [60.0, 50.0]


def test_c12_an_exhausted_budget_after_the_build_runs_nothing(monkeypatch):
    clock = [0.0]
    monkeypatch.setattr(CR.time, "monotonic", lambda: clock[0])
    fake = Docker(None, clock=clock, cost={"build": 61.0})
    with pytest.raises(subprocess.TimeoutExpired):
        CR.run(CMD, env={}, root=REPO, timeout=60, runner=fake)
    assert fake.verbs() == ["inspect", "build"]


# -- CONTAINER-13: a run that times out is stopped, not just abandoned ---------------------------------------------

def test_c13_a_timed_out_run_removes_its_named_container():
    fake = Docker(STAMP, raises=("run",))
    with pytest.raises(subprocess.TimeoutExpired):
        CR.run(CMD, env={}, root=REPO, timeout=5, runner=fake)
    run_argv = next(a for a, _ in fake.calls if a[1] == "run")
    name = run_argv[run_argv.index("--name") + 1]
    assert name.startswith("pca-run-") and run_argv.index("--name") == 2
    assert fake.calls[-1][0] == ["docker", "rm", "-f", name]


def test_c13_names_differ_between_runs_and_the_flags_are_otherwise_the_builders():
    fake = Docker(STAMP)
    CR.run(CMD, env={}, root=REPO, runner=fake)
    CR.run(CMD, env={}, root=REPO, runner=fake)
    runs = [a for a, _ in fake.calls if a[1] == "run"]
    assert runs[0][3] != runs[1][3]
    assert [*runs[0][:2], *runs[0][4:]] == argv_from_env(CMD, {}, root=REPO)


def test_c13_a_failed_removal_does_not_hide_the_timeout():
    class Broken(Docker):
        def __call__(self, argv, **kw):
            if argv[1] == "rm":
                raise OSError("docker went away")
            return super().__call__(argv, **kw)

    with pytest.raises(subprocess.TimeoutExpired):
        CR.run(CMD, env={}, root=REPO, timeout=5, runner=Broken(STAMP, raises=("run",)))


# -- CONTAINER-17: an exact-size-independent digest of a file streams it -------------------------------------------

@pytest.mark.parametrize("chunk", range(1, 9))
@pytest.mark.parametrize("data", [b"a\r\nb\r\n", b"\r\n", b"\r\r\n\n", b"x\r", b"\r", b"", b"a\rb\r\n\r\nc\r", b"\r\n\r\n\r\n"])
def test_c17_a_crlf_pair_split_across_chunks_digests_like_the_whole(tmp_path, data, chunk):
    path = tmp_path / "f"
    path.write_bytes(data)
    assert digest.raw_sha256_file(str(path), chunk=chunk) == raw_sha256(data)


def test_c17_the_start_manifest_hashes_a_large_file_without_holding_it(tmp_path):
    path = tmp_path / "big.bin"
    with open(path, "wb") as fh:
        for _ in range(48):
            fh.write((b"x" * 1023 + b"\r\n") * 1024)  # 48 MiB, a CRLF pair every 1 KiB
    tracemalloc.start()
    try:
        got = snapshot._sha(str(path))
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert got == raw_sha256(path.read_bytes())
    assert peak < 8 * (1 << 20), f"hashing a 48 MiB file peaked at {peak >> 20} MiB"
