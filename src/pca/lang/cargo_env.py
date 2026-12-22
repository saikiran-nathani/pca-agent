"""Per-project Rust environments: the counterpart of pca.agent.env and pca.lang.node_env for cargo.

    detect(repo) -> CargoEnvSpec       the workspace's manifests, lockfile and config, read from its files
    env_key(spec) -> str               content hash: the rust recipe stamp, the project recipe (the text of
                                       dockerfile()) and each keyed file's path and bytes
    build(spec)                        `docker build` FROM pca-rust:dev; `cargo fetch --locked` is the ONE
                                       step with network, the dependency prebuild runs with --network=none
    image_for(repo) -> (spec, tag)     the built image for the workspace's current manifests, if any
    rw_dirs(spec) -> list[str]         the PCA_RW_DIRS entry for the run-time target directory

**Refusals.** No Cargo.toml; a Cargo.toml that is not TOML or has neither [package] nor [workspace]; no
Cargo.lock (tests run --locked and offline, and cargo cannot create a lockfile there); a target path that
leaves the repository; a prebuilt tree above the admission limit.

**The key** hashes the rust recipe stamp, then the path and bytes of every Cargo.toml in the repository
(walked, skipping target/, node_modules/ and dot directories, so workspace members and local path
dependencies are all in it), Cargo.lock, rust-toolchain(.toml) and .cargo/config(.toml). A source change
does not move it; a member-only manifest change does.

**The image** holds the manifests with stub targets in /deps/src, the registry in /deps/cargo-home and the
compiled dependencies in /deps/target-ro, all owned by runner; the workspace's own path packages are deleted
from it after the prebuild (CLEAN_LOCAL), so they always compile from the real sources. At run time
/deps/target-ro stays read-only;
the Rust adapter copies it into a tmpfs at /deps/target sized by rw_dirs(), and the admission rule refuses
a prebuilt tree whose copy would need more than 2 GiB, or whose target and cargo home exceed 2 GiB together.

**A pinned toolchain** (rust-toolchain or rust-toolchain.toml at the root) is overridden, not installed: the
image has one toolchain and downloads no other (RUSTUP_AUTO_INSTALL=0), so the project image sets
RUSTUP_TOOLCHAIN to the image's own (PIN_OVERRIDE) before `cargo fetch`, and the Rust adapter carries it into
every cargo run. Only pinned projects get the line, so every other key is unchanged.
"""

from __future__ import annotations

import hashlib
import os
import posixpath
import shlex
import shutil
import subprocess
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

from pca.agent import env as py_env
from pca.agent.container_runner import runner_argv
from pca.agent.env import ROOT, BuildResult, Runner, image_exists

RUST_IMAGE = "pca-rust:dev"
ENV_REPO = "pca-rust-env"
RUST_DOCKERFILE = Path("docker") / "rust.Dockerfile"
ENTRYPOINT = Path("docker") / "entrypoint.sh"
RUST_VERSION = "1.100.1"
MANIFEST = "Cargo.toml"
LOCKFILE = "Cargo.lock"
CONFIG_FILES = ("rust-toolchain", "rust-toolchain.toml", ".cargo/config", ".cargo/config.toml")
TOOLCHAIN_FILES = ("rust-toolchain", "rust-toolchain.toml")
# RUSTUP_TOOLCHAIN overrides a rust-toolchain(.toml). RUST_VERSION is the official rust image's own ENV, the
# name of its one installed toolchain (measured 2026-12-02 in pca-rust:dev: RUST_VERSION=1.100.1, toolchain
# 1.100.1-aarch64-unknown-linux-gnu; with a 1.95.0 pin, `RUSTUP_TOOLCHAIN=$RUST_VERSION cargo --version`
# printed cargo 1.100.1 where plain `cargo --version` failed: toolchain '1.95.0-...' is not installed).
PIN_OVERRIDE = "ENV RUSTUP_TOOLCHAIN=$RUST_VERSION"
SKIP_DIRS = frozenset({"target", "node_modules"})
CARGO_HOME = "/deps/cargo-home"
TARGET_RO = "/deps/target-ro"
TARGET_DIR = "/deps/target"
GIB = 1 << 30
MAX_GIB = 2
MAIN_STUB = "fn main() {}"
# Run right after the prebuild. The prebuild compiles the workspace's own packages too, from their stub
# targets, and cargo judges a path package fresh by mtime: a checkout older than the image linked the stub
# library (measured in T22 on servo/rust-smallvec: error[E0432], no `SmallVec` in the root). This deletes
# every path package (source null in `cargo metadata`: workspace members and local path dependencies) from
# /deps/target-ro and keeps the registry and git dependencies. With no path package it cleans nothing,
# because a bare `cargo clean` would delete the whole prebuild. Double quotes only: it is single-quoted in
# the Dockerfile.
CLEAN_LOCAL = (
    'import json, subprocess as sp; '
    'm = json.loads(sp.run(["cargo", "metadata", "--offline", "--locked", "--format-version", "1"], '
    'check=True, capture_output=True, text=True).stdout); '
    's = [p["name"] + "@" + p["version"] for p in m["packages"] if p["source"] is None]; '
    'a = [x for v in s for x in ("-p", v)]; '
    'a and sp.run(["cargo", "clean", "--offline", "--locked", *a], check=True); '
    'print("path packages removed from the prebuild:", *s)'
)
STAMP_FORMAT = '{{index .Config.Labels "pca.stamp"}}'


@dataclass
class CargoEnvSpec:
    repo: str
    sources: list[str]                                   # ["Cargo.lock"] when installable, else []
    manifests: list[str] = field(default_factory=list)   # "Cargo.toml" first, then the others, sorted
    config: list[str] = field(default_factory=list)      # the CONFIG_FILES present, in that order
    lib_stubs: list[str] = field(default_factory=list)   # empty files made in /deps/src, sorted
    main_stubs: list[str] = field(default_factory=list)  # files holding MAIN_STUB, sorted
    refusal: str = ""                                    # non-empty: not built here, and why
    warnings: list[str] = field(default_factory=list)
    target_bytes: int = 0                                # du -sb /deps/target-ro; 0 = not measured
    home_bytes: int = 0                                  # du -sb /deps/cargo-home

    @property
    def needed(self) -> bool:
        return bool(self.sources) and not self.refusal


def base_stamp(root: Path = ROOT) -> str:
    h = hashlib.sha256()
    h.update(py_env.base_stamp(root).encode())
    h.update((root / RUST_DOCKERFILE).read_bytes())
    h.update((root / ENTRYPOINT).read_bytes())
    return h.hexdigest()[:16]


def _manifests(root: Path) -> list[str]:
    """Every Cargo.toml under root, repo-relative POSIX paths: "Cargo.toml" first, the rest sorted."""
    found: list[str] = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS and not d.startswith("."))
        if MANIFEST in filenames:
            found.append(Path(dirpath, MANIFEST).relative_to(root).as_posix())
    return [MANIFEST, *sorted(m for m in found if m != MANIFEST)]


def _stubs(rel: str, data: dict) -> tuple[list[str], list[str]]:
    """(lib stubs, main stubs) for one parsed manifest, as normalised repo-relative paths."""
    pkg = data.get("package")
    if not isinstance(pkg, dict):
        return [], []
    lib = data.get("lib") if isinstance(data.get("lib"), dict) else {}
    libs = [lib.get("path") or "src/lib.rs"]
    mains: list[str] = []
    for b in data.get("bin") or []:
        if isinstance(b, dict) and (b.get("path") or b.get("name")):
            name = b.get("name")
            mains.append(b.get("path") or ("src/main.rs" if name == pkg.get("name") else f"src/bin/{name}.rs"))
    for table, folder in (("test", "tests"), ("bench", "benches"), ("example", "examples")):
        for t in data.get(table) or []:
            if isinstance(t, dict) and (t.get("path") or t.get("name")):
                mains.append(t.get("path") or f"{folder}/{t['name']}.rs")
    build = pkg.get("build")
    if build is True:
        mains.append("build.rs")
    elif isinstance(build, str):
        mains.append(build)
    here = posixpath.dirname(rel)
    return ([posixpath.normpath(posixpath.join(here, p)) for p in libs],
            [posixpath.normpath(posixpath.join(here, p)) for p in mains])


def detect(repo: str) -> CargoEnvSpec:
    root = Path(repo).resolve()
    r = str(root)
    if not (root / MANIFEST).is_file():
        return CargoEnvSpec(r, [], refusal="no Cargo.toml at the repository root; cargo has nothing to build")
    try:
        top = tomllib.loads((root / MANIFEST).read_text(encoding="utf-8"))
    except (tomllib.TOMLDecodeError, UnicodeDecodeError) as exc:
        return CargoEnvSpec(r, [], refusal=f"Cargo.toml is not valid TOML: {exc}")
    if "package" not in top and "workspace" not in top:
        return CargoEnvSpec(r, [], refusal="Cargo.toml has neither [package] nor [workspace]")
    if not (root / LOCKFILE).is_file():
        return CargoEnvSpec(r, [], refusal="no Cargo.lock; tests run --locked and offline, and cargo cannot "
                                           "create the lockfile there. Commit Cargo.lock first.")
    manifests = _manifests(root)
    config = [c for c in CONFIG_FILES if (root / c).is_file()]
    libs: set[str] = set()
    mains: set[str] = set()
    warnings: list[str] = []
    for rel in manifests:
        if rel == MANIFEST:
            data = top
        else:
            try:
                data = tomllib.loads((root / rel).read_text(encoding="utf-8"))
            except (tomllib.TOMLDecodeError, UnicodeDecodeError):
                warnings.append(f"{rel} is not valid TOML; it is hashed and copied, but gets no stub targets")
                continue
        lib_paths, main_paths = _stubs(rel, data)
        for p in (*lib_paths, *main_paths):
            if p == ".." or p.startswith(("../", "/")):
                return CargoEnvSpec(r, [], manifests=manifests, config=config,
                                    refusal=f"{rel} names a target outside the repository: {p}")
        libs.update(lib_paths)
        mains.update(main_paths)
    for name in config:
        if name.startswith("rust-toolchain"):
            warnings.append(f"{name} pins a toolchain; the image has only Rust {RUST_VERSION} and installs no "
                            f"other, so the pin is overridden (RUSTUP_TOOLCHAIN): the build and every run "
                            f"use Rust {RUST_VERSION}")
    return CargoEnvSpec(r, [LOCKFILE], manifests=manifests, config=config,
                        lib_stubs=sorted(libs - mains), main_stubs=sorted(mains), warnings=warnings)


def env_key(spec: CargoEnvSpec, stamp: str | None = None) -> str:
    h = hashlib.sha256()
    h.update((stamp or base_stamp()).encode())
    # The project recipe itself, so changing it rebuilds every project image (T22: images built before
    # CLEAN_LOCAL kept the stub library and would otherwise have been reused).
    h.update(dockerfile(spec, "").encode())
    root = Path(spec.repo)
    for name in [*spec.manifests, *spec.sources, *spec.config]:
        data = (root / name).read_bytes()
        h.update(f"\0{name}\0{len(data)}\0".encode())
        h.update(data)
    return h.hexdigest()[:16]


def image_tag(spec: CargoEnvSpec, stamp: str | None = None) -> str:
    return f"{ENV_REPO}:{env_key(spec, stamp)}"


def _stub_command(spec: CargoEnvSpec) -> str:
    dirs = sorted({posixpath.dirname(p) for p in (*spec.lib_stubs, *spec.main_stubs)} - {""})
    parts: list[str] = []
    if dirs:
        parts.append("mkdir -p " + " ".join(shlex.quote(d) for d in dirs))
    if spec.lib_stubs:
        parts.append("touch " + " ".join(shlex.quote(p) for p in spec.lib_stubs))
    if spec.main_stubs:
        files = " ".join(shlex.quote(p) for p in spec.main_stubs)
        parts.append(f"for f in {files}; do printf '{MAIN_STUB}\\n' > \"$f\"; done")
    return " && ".join(parts)


def dockerfile(spec: CargoEnvSpec, key: str) -> str:
    lines = [
        f"FROM {RUST_IMAGE}",
        "USER root",
        "RUN --network=none mkdir /deps && chown runner /deps",
        "USER runner",
        "COPY --chown=runner src/ /deps/src/",
        "WORKDIR /deps/src",
    ]
    stubs = _stub_command(spec)
    if stubs:
        lines.append(f"RUN --network=none {stubs}")
    if any(name in TOOLCHAIN_FILES for name in spec.config):  # only then, so other keys do not move
        lines.append(PIN_OVERRIDE)
    lines += [
        # The one networked step (D39).
        f"RUN CARGO_HOME={CARGO_HOME} cargo fetch --locked",
        f"RUN --network=none CARGO_HOME={CARGO_HOME} CARGO_TARGET_DIR={TARGET_RO} "
        "cargo test --no-run --offline --locked",
        f"RUN --network=none CARGO_HOME={CARGO_HOME} CARGO_TARGET_DIR={TARGET_RO} "
        "python3 -c " + shlex.quote(CLEAN_LOCAL),
        f"ENV CARGO_HOME={CARGO_HOME}",
        "WORKDIR /repo",
        f'LABEL pca.env="{key}"',
    ]
    return "\n".join(lines) + "\n"


def _tail(r: subprocess.CompletedProcess) -> str:
    # Plain progress puts the failing step's own output in the log; long RUN lines are clipped so
    # the tool's last lines survive the cap.
    lines = [ln[:300] for ln in (r.stderr or r.stdout or "").splitlines()]
    return "\n".join(lines[-40:])[-3000:]


def _rw_gib(target_bytes: int) -> int:
    """1.5 x the prebuilt target, rounded up to a whole GiB, at least 1."""
    return max(1, -(-(target_bytes * 3) // (2 * GIB)))


def admission(spec: CargoEnvSpec) -> str:
    """"" when the measured prebuilt tree may run here; otherwise why not (D47)."""
    if spec.target_bytes <= 0:
        return f"the prebuilt target {TARGET_RO} has not been measured"
    total = spec.target_bytes + spec.home_bytes
    if total > MAX_GIB * GIB:
        return (f"the prebuilt target ({spec.target_bytes} bytes) and cargo home ({spec.home_bytes} bytes) "
                f"are {total} bytes together, above the {MAX_GIB} GiB admission limit")
    gib = _rw_gib(spec.target_bytes)
    if gib > MAX_GIB:
        return (f"the run-time copy of the prebuilt target needs {gib} GiB of tmpfs (1.5 x "
                f"{spec.target_bytes} bytes, rounded up), above the {MAX_GIB} GiB admission limit")
    return ""


def rw_dirs(spec: CargoEnvSpec) -> list[str]:
    """The PCA_RW_DIRS entries for a run: the writable target directory and its tmpfs size."""
    why = admission(spec)
    if why:
        raise ValueError(why)
    return [f"{TARGET_DIR}:{_rw_gib(spec.target_bytes)}g"]


def measure(tag: str, *, run: Runner = subprocess.run) -> tuple[int, int] | None:
    """(target bytes, cargo home bytes) in a built image, or None when du fails or prints neither."""
    # --entrypoint: the image's entrypoint copies /src-ro, which is not mounted here (measured: without it
    # the run exits with "cp: cannot stat '/src-ro/.'").
    r = run(["docker", "run", "--rm", "--network", "none", "--entrypoint", "du", tag, "-sb", TARGET_RO,
             CARGO_HOME], capture_output=True, text=True, timeout=300)
    if r.returncode != 0:
        return None
    sizes: dict[str, int] = {}
    for line in (r.stdout or "").splitlines():
        size, _, path = line.partition("\t")
        if size.isdigit():
            sizes[path.strip()] = int(size)
    if TARGET_RO not in sizes or CARGO_HOME not in sizes:
        return None
    return sizes[TARGET_RO], sizes[CARGO_HOME]


def base_current(stamp: str, *, run: Runner = subprocess.run) -> bool:
    r = run(["docker", "image", "inspect", "-f", STAMP_FORMAT, RUST_IMAGE], capture_output=True, text=True)
    return r.returncode == 0 and (r.stdout or "").strip() == stamp


def build_base(*, run: Runner = subprocess.run) -> BuildResult:
    r = run(runner_argv(["python", "-c", "pass"], script=ROOT / "scripts" / "run-in-container.sh"),
            capture_output=True, text=True, timeout=900)
    if r.returncode != 0:
        return BuildResult(False, "", "", "the base sandbox image could not be built or run", _tail(r))
    stamp = base_stamp()
    if base_current(stamp, run=run):
        return BuildResult(True, RUST_IMAGE, "", "the rust base image is current")
    # The context is the repository root: the recipe copies docker/entrypoint.sh, as docker/Dockerfile does.
    r = run(["docker", "build", "--progress=plain", "-t", RUST_IMAGE, "--label", f"pca.stamp={stamp}",
             "-f", str(ROOT / RUST_DOCKERFILE), str(ROOT)],
            capture_output=True, text=True, timeout=1800)
    if r.returncode != 0:
        return BuildResult(False, RUST_IMAGE, "", "the rust base image could not be built", _tail(r))
    return BuildResult(True, RUST_IMAGE, "", f"built {RUST_IMAGE} (recipe stamp {stamp})")


def _cache(cache: Path | None) -> Path:
    return cache or Path.home() / ".cache" / "pca" / "rust-env"


def build(spec: CargoEnvSpec, *, run: Runner = subprocess.run, cache: Path | None = None) -> BuildResult:
    if spec.refusal:
        return BuildResult(False, "", "", spec.refusal)
    base = build_base(run=run)
    if not base.ok:
        return base
    key = env_key(spec)
    tag = f"{ENV_REPO}:{key}"
    ctx = _cache(cache) / key
    shutil.rmtree(ctx / "src", ignore_errors=True)
    ctx.mkdir(parents=True, exist_ok=True)
    root = Path(spec.repo)
    for name in [*spec.manifests, *spec.sources, *spec.config]:
        dst = ctx / "src" / name
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_bytes((root / name).read_bytes())
    (ctx / "Dockerfile").write_text(dockerfile(spec, key))
    # The network is allowed in this build's `cargo fetch --locked` step and nowhere else.
    r = run(["docker", "build", "--progress=plain", "-t", tag, str(ctx)], capture_output=True, text=True, timeout=3600)
    if r.returncode != 0:
        return BuildResult(False, tag, key, "dependency fetch or prebuild failed", _tail(r))
    sizes = measure(tag, run=run)
    if sizes is None:
        return BuildResult(False, tag, key, f"could not measure {TARGET_RO} and {CARGO_HOME} in {tag}")
    spec.target_bytes, spec.home_bytes = sizes
    (ctx / "sizes").write_text(f"{sizes[0]} {sizes[1]}\n")
    why = admission(spec)
    if why:
        return BuildResult(False, tag, key, why)
    return BuildResult(True, tag, key, f"prebuilt dependencies: target {sizes[0]} bytes, cargo home "
                                       f"{sizes[1]} bytes; run-time {rw_dirs(spec)[0]}")


def image_for(repo: str, *, run: Runner = subprocess.run,
              cache: Path | None = None) -> tuple[CargoEnvSpec, str | None]:
    """(spec, tag): tag is None when the project is refused, unbuilt, unmeasurable or not admitted."""
    spec = detect(repo)
    if spec.refusal:
        return spec, None
    key = env_key(spec)
    tag = f"{ENV_REPO}:{key}"
    if not image_exists(tag, run=run):
        return spec, None
    sizes_file = _cache(cache) / key / "sizes"
    try:
        target, home = (int(x) for x in sizes_file.read_text().split())
    except (OSError, ValueError):
        got = measure(tag, run=run)
        if got is None:
            return spec, None
        target, home = got
        sizes_file.parent.mkdir(parents=True, exist_ok=True)
        sizes_file.write_text(f"{target} {home}\n")
    spec.target_bytes, spec.home_bytes = target, home
    why = admission(spec)
    if why:
        spec.refusal = why
        return spec, None
    return spec, tag
