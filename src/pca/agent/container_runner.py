"""The container runner in Python: what scripts/run-in-container.sh does for a command, without bash.

`run(command, env=...)` is the script's command mode as a function: it checks the base image's recipe stamp,
builds the image when it is absent or stale (never under PCA_NO_BUILD=1), then runs `docker run` with the argv
from pca.agent.container_cmd as an argument list (no shell) and returns a CompletedProcess with the exit code,
stdout and stderr the script's callers read. PCA_DRY_RUN=1 returns the argv one argument per line on stdout and
runs nothing, exactly as the script prints it. `python -m pca.agent.container_runner CMD...` is the same as a
program, for callers that launch the runner as a process.

Which runner a caller uses is `runner_kind()`: PCA_CONTAINER_RUNNER=python|bash, unset meaning python on Windows
and bash everywhere else, so nothing changes on macOS or Linux until the container gate passes with python.

Not here: the phase 1 suite (the script with no command), which stays in the script with its count gate.
Stdlib only, and importable on Windows: no `resource`, no `fcntl`, no POSIX signal.
"""

from __future__ import annotations

import contextlib
import hashlib
import os
import subprocess
import sys
import time
import uuid
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from pca import assets
from pca.agent import container_cmd as C

RUNNER_ENV = "PCA_CONTAINER_RUNNER"
MODULE = "pca.agent.container_runner"
KINDS = ("python", "bash")
GATE_REFUSAL = ("container_runner: the phase 1 suite (no command) runs from scripts/run-in-container.sh; "
                "the Python runner runs a command")


def runner_kind(env: Mapping[str, str] | None = None, *, platform: str | None = None) -> str:
    """"python" or "bash": PCA_CONTAINER_RUNNER from env (default os.environ), else python on Windows, else bash.

    Raises ContainerCommandError for any other non-empty value, naming it.
    """
    value = (os.environ if env is None else env).get(RUNNER_ENV, "")
    if value in KINDS:
        return value
    if value:
        raise C.ContainerCommandError(f"{RUNNER_ENV}: '{value}' is not python or bash")
    return "python" if (sys.platform if platform is None else platform) == "win32" else "bash"


# Design review CONTAINER-2: the child must import THIS installation's pca, not a `pca` that the caller's cwd or
# PYTHONPATH holds (a project under repair may well have one), so the launch is isolated (-I: no cwd, no PYTHON*
# variables, no user site) and puts the parent's own import root first on sys.path.
IMPORT_ROOT = str(Path(__file__).resolve().parents[2])  # .../site-packages, or the checkout's src/
LAUNCH = ("import sys; sys.path.insert(0, sys.argv[1]); from pca.agent.container_runner import main; "
          "sys.exit(main(sys.argv[2:]))")


def runner_argv(command: Sequence[str], *, script: Path | str | None = None,
                env: Mapping[str, str] | None = None) -> list[str]:
    """The argv that launches the runner with command: [script, *command] for bash (script defaults to
    pca.assets.RUNNER), [sys.executable, "-I", "-c", LAUNCH, IMPORT_ROOT, *command] for python: the same as
    `python -m MODULE command`, with the import root pinned."""
    if runner_kind(env) == "python":
        return [sys.executable, "-I", "-c", LAUNCH, IMPORT_ROOT, *command]
    return [str(assets.RUNNER if script is None else script), *command]


def recipe_stamp(root: Path | str | None = None) -> str:
    """The script's STAMP: the first 16 hex digits of sha256(docker/Dockerfile bytes + docker/entrypoint.sh bytes)."""
    repo = Path(assets.ROOT if root is None else root).resolve()
    h = hashlib.sha256()
    h.update((repo / "docker" / "Dockerfile").read_bytes())
    h.update((repo / "docker" / "entrypoint.sh").read_bytes())
    return h.hexdigest()[:16]


def _left(deadline: float | None, timeout: float | None, argv: Sequence[str]) -> float | None:
    """The timeout for one docker call: what is left until `deadline` (a time.monotonic() value), else `timeout`.
    Raises TimeoutExpired when nothing is left (design review CONTAINER-12: one deadline for the whole operation)."""
    if deadline is None:
        return timeout
    left = deadline - time.monotonic()
    if left <= 0:
        raise subprocess.TimeoutExpired(list(argv), 0)
    return left


def image_stamp(image: str, *, run: Callable[..., Any] = subprocess.run, timeout: float | None = None,
                env: Mapping[str, str] | None = None, deadline: float | None = None) -> str:
    """The image's pca.stamp label, "" when the image is absent or docker fails (the script's `|| true`).

    A timeout is not "absent": subprocess.TimeoutExpired propagates, so a slow daemon never starts a build.
    env is the docker client's environment (None: this process's)."""
    argv = ["docker", "image", "inspect", "-f", '{{index .Config.Labels "pca.stamp"}}', image]
    try:
        p = run(argv, capture_output=True, text=True, timeout=_left(deadline, timeout, argv),
                **({} if env is None else {"env": dict(env)}))
    except OSError:
        return ""
    return p.stdout.rstrip("\n") if p.returncode == 0 else ""


def ensure_base(env: Mapping[str, str], *, root: Path | str | None = None, run: Callable[..., Any] = subprocess.run,
                timeout: float | None = None, deadline: float | None = None) -> tuple[int, str]:
    """(exit code, stderr text) of the script's stamp check and build (scripts/run-in-container.sh:62-81).

    (0, "") when the base image carries the recipe's stamp, or under PCA_DRY_RUN=1, which builds nothing.
    Under PCA_NO_BUILD=1 a stale or absent image is (2, the script's refusal line). Otherwise it builds the
    image with `docker build -q`, its stdout discarded as the script's >/dev/null does, and returns docker's
    exit code with "building ..." and docker's stderr.
    """
    if env.get("PCA_DRY_RUN") == "1":
        return 0, ""
    repo = Path(assets.ROOT if root is None else root).resolve()
    stamp = recipe_stamp(repo)
    built = image_stamp(C.BASE_IMAGE, run=run, timeout=timeout, env=env, deadline=deadline)
    if stamp == built:
        return 0, ""
    if env.get("PCA_NO_BUILD") == "1":
        return 2, (f"run-in-container.sh: {C.BASE_IMAGE} is absent or stale (recipe stamp {stamp}, image stamp "
                   f"'{built}'); PCA_NO_BUILD=1, so nothing is built: run `pca doctor --build`\n")
    note = f"building {C.BASE_IMAGE} (recipe stamp {stamp}) ...\n"
    argv = ["docker", "build", "-q", "-t", C.BASE_IMAGE, "--label", f"pca.stamp={stamp}",
            "-f", str(repo / "docker" / "Dockerfile"), str(repo)]
    p = run(argv, env=dict(env), capture_output=True, text=True, timeout=_left(deadline, timeout, argv))
    return p.returncode, note + (p.stderr or "")


@dataclass
class Prepared:
    """What run() and main() do next: argv is the `docker run` argv to execute, or None when the answer is
    already returncode, stdout and stderr (a refusal, a dry run, or a failed build)."""
    returncode: int
    argv: list[str] | None
    stdout: str = ""
    stderr: str = ""


def prepare(command: Sequence[str], env: Mapping[str, str], *, root: Path | str | None = None,
            run: Callable[..., Any] = subprocess.run, timeout: float | None = None,
            deadline: float | None = None) -> Prepared:
    """Everything before `docker run`: the argv (refusals exit 2 with the script's message), the dry run, the base.

    The argv is checked before the build, so an input the script refuses never starts one (the script builds
    first and refuses a bad PCA_RW_DIRS after).
    """
    if not command:
        return Prepared(2, None, "", GATE_REFUSAL + "\n")
    try:
        argv = C.argv_from_env(command, env, root=root)
    except C.ContainerCommandError as e:
        return Prepared(2, None, "", f"{e}\n")
    if env.get("PCA_DRY_RUN") == "1":
        return Prepared(0, None, "".join(f"{a}\n" for a in argv), "")
    rc, note = ensure_base(env, root=root, run=run, timeout=timeout, deadline=deadline)
    if rc != 0:
        return Prepared(rc, None, "", note)
    return Prepared(0, argv, "", note)


def run(command: Sequence[str], *, env: Mapping[str, str] | None = None, root: Path | str | None = None,
        timeout: float | None = None, runner: Callable[..., Any] = subprocess.run) -> subprocess.CompletedProcess:
    """The script's command mode: CompletedProcess(argv, exit code, stdout, stderr), text, all output captured.

    env defaults to os.environ and is the docker client's environment, as the script's `exec` passes it on.
    The runner's own lines ("building ...", a refusal) come first in stderr, then docker's. timeout is one budget
    for the whole call (inspect, build and run share it; each gets what is left), and every docker call gets
    env. subprocess.TimeoutExpired propagates, as subprocess.run's does for the script; before it does, the run's
    container, named `pca-run-<uuid>` for this, is removed (`docker rm -f`), since killing the docker client
    leaves the container running (design review CONTAINER-13).
    """
    env = dict(os.environ if env is None else env)
    deadline = None if timeout is None else time.monotonic() + timeout
    prep = prepare(command, env, root=root, run=runner, timeout=timeout, deadline=deadline)
    if prep.argv is None:
        return subprocess.CompletedProcess(list(command), prep.returncode, prep.stdout, prep.stderr)
    name = f"pca-run-{uuid.uuid4().hex}"
    argv = [*prep.argv[:2], "--name", name, *prep.argv[2:]]
    left = _left(deadline, timeout, argv)  # nothing left: raised before docker starts anything
    try:
        p = runner(argv, env=env, capture_output=True, text=True, timeout=left)
    except subprocess.TimeoutExpired:
        # best effort: the timeout is the answer, and --rm still removes the container when it exits
        with contextlib.suppress(OSError, subprocess.SubprocessError):
            runner(["docker", "rm", "-f", name], env=env, capture_output=True, text=True, timeout=30)
        raise
    return subprocess.CompletedProcess(argv, p.returncode, p.stdout or "", prep.stderr + (p.stderr or ""))


def main(argv: Sequence[str] | None = None) -> int:
    """`python -m pca.agent.container_runner CMD...`: the script's command mode as a program.

    POSIX: `docker run` replaces this process (os.execvpe), as the script's `exec` does, so a caller's timeout
    kills docker itself. Windows has no real exec: docker runs as a child with this process's stdio, and its
    exit code is returned.
    """
    command = list(sys.argv[1:] if argv is None else argv)
    env = dict(os.environ)
    prep = prepare(command, env)
    sys.stdout.write(prep.stdout)
    sys.stderr.write(prep.stderr)
    sys.stdout.flush()
    sys.stderr.flush()
    if prep.argv is None:
        return prep.returncode
    if os.name == "posix":
        os.execvpe(prep.argv[0], prep.argv, env)
    return subprocess.run(prep.argv, env=env).returncode


if __name__ == "__main__":
    sys.exit(main())
