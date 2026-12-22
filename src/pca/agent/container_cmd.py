"""The `docker run` argv PCA runs model-written code with, built in Python rather than in bash.

It is byte for byte the argv scripts/run-in-container.sh prints under PCA_DRY_RUN=1 for the same inputs:
src/pca/agent/tests/test_container_cmd.py runs the script over a table of inputs and compares. The script stays
the default runner on macOS and Linux; pca.agent.container_runner runs this argv where PCA_CONTAINER_RUNNER says
python (the default on Windows), which is what lets PCA launch the container without bash.

Scope: the `docker run` argv only; the stamp check, `docker build` and the run itself are container_runner's.
Nothing here runs a process. Stdlib only. A host path in a --mount goes through docker_path: unchanged on POSIX,
C:\\x\\y -> C:/x/y on Windows (Docker Desktop, WSL2 backend).

Where this refuses more than the script (design review CONTAINER-7, 9, 10, 15): an image that is not an image
reference, a non-canonical PCA_RW_DIRS path, a size above MAX_RW_MB, and a comma in a mount source. The script
would hand each of them to Docker; this refuses them before any docker call. An input the script refuses, this
refuses with the same message.

THE FLAGS ARE THE POINT. Every hardening flag below is the script's, in the script's order. The runner's uid
1000 comes from the image (docker/Dockerfile: `USER runner`), not from a --user flag, so there is none here.
"""

from __future__ import annotations

import os
import re
from collections.abc import Mapping, Sequence
from fnmatch import fnmatchcase
from pathlib import Path

from pca import assets

BASE_IMAGE = "pca-sandbox:dev"
BASE_MEMORY_MB = 2048
# The script's RW_PATH_RE and RW_SIZE_RE. Used with fullmatch: bash's =~ anchors ^ and $ on the whole string,
# and a Python `$` would also match before a trailing newline.
RW_PATH_RE = re.compile(r"/[A-Za-z0-9._/-]+")
RW_SIZE_RE = re.compile(r"[1-9][0-9]*[mg]")
# The script's `case` patterns, in its order. In a bash case pattern `*` matches any string, `/` included,
# which is what fnmatchcase's `*` does.
RW_REFUSED = (
    "*/.", "*/./*", "*/..", "*/../*", "/tmp", "/tmp/*", "/home/runner", "/home/runner/*",
    "/repo", "/repo/*", "/target", "/target/*", "/in", "/in/*", "/src-ro", "/src-ro/*",
)
# Design review CONTAINER-10: a bounded domain. The script's size grammar has no upper bound, and its bash arithmetic
# wraps at 2**63 where Python's integers do not. Each size and their sum stay at or under 1 TiB, far below any wrap.
MAX_RW_MB = 1024 * 1024
MAX_SIZE_DIGITS = 8  # a size longer than this is over MAX_RW_MB whatever its unit; int() never sees 4,300 digits
# Design review CONTAINER-7: what may stand in the image position of `docker run`. It starts with a letter or digit,
# so Docker cannot read it as an option, and has no space or control character.
IMAGE_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/@+-]*")
RW_OPTS = "rw,exec,nosuid,size={size},uid=1000,gid=1000,mode=0755"
# Read at call time by docker_path, so a test can set it.
WINDOWS = os.name == "nt"
DRIVE_PATH_RE = re.compile(r"[A-Za-z]:[\\/].*", re.S)


class ContainerCommandError(ValueError):
    """An input the script refuses with exit 2. The message is the script's stderr line, word for word."""


def _hardening(memory: str) -> list[str]:
    """The script's DOCKER_FLAGS before any mount (scripts/run-in-container.sh:128-139), in its order."""
    return [
        "--rm",
        "--network", "none",
        "--read-only",
        "--tmpfs", "/tmp:rw,size=512m",
        "--tmpfs", "/home/runner:rw,size=64m",
        "--tmpfs", "/repo:rw,size=256m,mode=1777",
        "--memory", memory, "--memory-swap", memory,
        "--pids-limit", "512",
        "--cap-drop", "ALL",
        "--security-opt", "no-new-privileges",
    ]


def docker_path(path: str, *, windows: bool | None = None) -> str:
    """path as a `--mount src=` value. windows defaults to WINDOWS (os.name == "nt").

    POSIX: path unchanged, byte for byte. Windows: a drive path (C:\\x\\y or C:/x/y) with every backslash made a
    forward slash (C:/x/y), the form Docker Desktop binds; any other path is returned unchanged. Raises
    ContainerCommandError for a UNC path (\\\\server\\share or //server/share): Docker Desktop cannot bind one.
    """
    if not (WINDOWS if windows is None else windows):
        return path
    if path.startswith(("\\\\", "//")):
        raise ContainerCommandError(
            f"run-in-container: {path} is a network (UNC) path, which Docker Desktop cannot bind-mount; "
            "use a path on a local drive"
        )
    if DRIVE_PATH_RE.fullmatch(path):
        return path.replace("\\", "/")
    return path


def _mount_src(path: str) -> str:
    """docker_path(path), refused when it holds a comma: --mount reads its value as comma-separated fields, so a
    comma in a path would split it (design review CONTAINER-15). Refused here, before any build or run."""
    src = docker_path(path)
    if "," in src:
        raise ContainerCommandError(
            f"run-in-container: {src} contains a comma, which docker's --mount syntax cannot carry; "
            "use a path without one"
        )
    return src


def layout_mounts(root: Path | str | None = None) -> tuple[str, list[str]]:
    """("checkout" or "installed", that layout's code mounts) for root, the script's REPO.

    A checkout mounts src, conftest.py and pyproject.toml; an installed package mounts its own directory.
    root defaults to pca.assets.ROOT and is resolved first, as the script's `pwd -P` does. Raises
    ContainerCommandError when root is neither layout (scripts/run-in-container.sh:31-39).
    """
    repo = Path(assets.ROOT if root is None else root).resolve()
    if (repo / "src" / "pca").is_dir():
        src = _mount_src(str(repo))
        return "checkout", [
            "--mount", f"type=bind,src={src}/src,dst=/src-ro/src,readonly",
            "--mount", f"type=bind,src={src}/conftest.py,dst=/src-ro/conftest.py,readonly",
            "--mount", f"type=bind,src={src}/pyproject.toml,dst=/src-ro/pyproject.toml,readonly",
        ]
    if repo.name == "_assets" and (repo.parent / "__init__.py").is_file():
        pkg = _mount_src(str(repo.parent.resolve()))
        return "installed", ["--mount", f"type=bind,src={pkg},dst=/src-ro/src/pca,readonly"]
    raise ContainerCommandError(
        f"run-in-container.sh: {repo} is neither a PCA checkout (no src/pca) nor an installed pca/_assets"
    )


def rw_flags(rw_dirs: str) -> tuple[list[str], str]:
    """(the --tmpfs flags, the --memory value) for a PCA_RW_DIRS value (scripts/run-in-container.sh:91-126).

    "" gives ([], "2g"), exactly the argv before phase 8. Otherwise each PATH:SIZE entry is one sized tmpfs and
    the memory is 2048 MB plus the summed sizes, written "<N>m". Raises ContainerCommandError on the first entry
    the script refuses, with the script's message.
    """
    if not rw_dirs:
        return [], "2g"
    flags: list[str] = []
    seen: set[str] = set()
    total_mb = 0
    # The script appends "," and peels one entry per pass: the same entries as split(","), empty ones included.
    for entry in rw_dirs.split(","):
        path, sep, size = entry.rpartition(":")
        if not sep or not RW_PATH_RE.fullmatch(path) or not RW_SIZE_RE.fullmatch(size):
            raise ContainerCommandError(
                f"PCA_RW_DIRS: bad entry '{entry}'; want /ABSOLUTE/PATH:SIZE, SIZE like 512m or 2g"
            )
        if "//" in path or path.endswith("/"):
            raise ContainerCommandError(
                f"PCA_RW_DIRS: '{path}' is not a canonical path (no repeated or trailing '/')"
            )
        if any(fnmatchcase(path, pattern) for pattern in RW_REFUSED):
            raise ContainerCommandError(
                f"PCA_RW_DIRS: '{path}' is not allowed (a . or .. component, or a mount this script already makes)"
            )
        if path in seen:
            raise ContainerCommandError(f"PCA_RW_DIRS: '{path}' is listed twice")
        seen.add(path)
        if len(size) - 1 > MAX_SIZE_DIGITS:
            raise ContainerCommandError(f"PCA_RW_DIRS: '{entry}' is too large; the sizes together stay under 1 TiB")
        number = int(size[:-1])
        total_mb += number * 1024 if size.endswith("g") else number
        if total_mb > MAX_RW_MB:
            raise ContainerCommandError(
                f"PCA_RW_DIRS: the sizes add up to more than {MAX_RW_MB}m (1 TiB) at '{entry}'; use less"
            )
        flags += ["--tmpfs", f"{path}:{RW_OPTS.format(size=size)}"]
    return flags, f"{BASE_MEMORY_MB + total_mb}m"


def docker_run_argv(
    command: Sequence[str] = (),
    *,
    root: Path | str | None = None,
    image: str = "",
    target: str = "",
    inbox: str = "",
    rw_dirs: str = "",
) -> list[str]:
    """The full argv, "docker" first, that the script would exec for these inputs.

    command: the script's arguments; empty is the phase 1 suite (gate) mode, which always runs BASE_IMAGE.
    root: the script's REPO (default pca.assets.ROOT). image, target, inbox, rw_dirs: the values of PCA_IMAGE,
    PCA_TARGET, PCA_INPUT and PCA_RW_DIRS, where "" means unset, as the script's `-n` and `:-` tests treat it.
    Raises ContainerCommandError where the script exits 2, checking in the script's order.
    """
    layout, mounts = layout_mounts(root)
    if layout == "installed" and not command:
        raise ContainerCommandError(
            "run-in-container.sh: the phase 1 suite (no command) runs from a PCA checkout, not an installed package"
        )
    if image and not IMAGE_RE.fullmatch(image):
        raise ContainerCommandError(f"PCA_IMAGE: '{image}' is not an image reference")
    tmpfs, memory = rw_flags(rw_dirs)
    argv = ["docker", "run", *_hardening(memory), *mounts]
    if target:
        argv += ["--mount", f"type=bind,src={_mount_src(target)},dst=/target,readonly"]
    if inbox:
        argv += ["--mount", f"type=bind,src={_mount_src(inbox)},dst=/in,readonly"]
    argv += tmpfs
    if command:
        return [*argv, image or BASE_IMAGE, *command]
    return [*argv, BASE_IMAGE]


def argv_from_env(command: Sequence[str], env: Mapping[str, str], *, root: Path | str | None = None) -> list[str]:
    """docker_run_argv with PCA_IMAGE, PCA_TARGET, PCA_INPUT and PCA_RW_DIRS read from env, absent meaning "".

    Every other key is ignored, PCA_DRY_RUN and PCA_NO_BUILD included: this builds an argv and runs nothing.
    """
    return docker_run_argv(
        command,
        root=root,
        image=env.get("PCA_IMAGE", ""),
        target=env.get("PCA_TARGET", ""),
        inbox=env.get("PCA_INPUT", ""),
        rw_dirs=env.get("PCA_RW_DIRS", ""),
    )
