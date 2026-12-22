#!/usr/bin/env python3
"""Build a PCA release: one pure-Python pca wheel, the pinned dependency wheels for each target, a manifest.

AI Workspace installs a pinned standalone Python and then this wheel set offline, checking every file against
dist/manifest.json by SHA-256 (decision D6). PCA's own wheel is py3-none-any: no compiled code, the five
container assets are data. tree-sitter and its grammars are compiled, so their wheels are downloaded once per
target, for CPython TARGET_PYTHON, with the exact pins in requirements/release.txt (the whole closure, so the
download uses --no-deps and pip's host-evaluated markers never decide what ships).

Layout written under --out (default dist/):
  pca-VERSION-py3-none-any.whl
  deps/<target>/*.whl           one directory per target in TARGETS
  manifest.json                 {"version", "python", "files": [{"name", "platform", "sha256", "size"}]}

Usage:
  build_release.py [--out DIR] [--tag TAG] [--offline]   build, download, write and verify the manifest
  build_release.py --dry-run                              print the plan; run nothing, write nothing
  build_release.py --verify DIR                           re-hash DIR against DIR/manifest.json
  build_release.py --check-capabilities FILE [--version V]   check `pca capabilities --json` output

Exit codes: 0 ok, 1 a check failed (verification, capabilities), 2 a usage or environment error.
Downloads only when building (uv build, pip download); --dry-run, --verify and --check-capabilities never do.
Stdlib only; never imports pca. Needs uv on PATH and pip in the Python that runs it.
"""

from __future__ import annotations

import argparse
import ast
import hashlib
import json
import re
import shutil
import subprocess
import sys
import tomllib
from collections.abc import Callable
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PINS = ROOT / "requirements" / "release.txt"
TARGET_PYTHON = "3.12"   # the minor AI Workspace's standalone Python must be; tree-sitter 0.26.1 wheels are cp312
# target name -> the pip platform tags its wheels may carry. Exactly these three (D6).
TARGETS: dict[str, tuple[str, ...]] = {
    "macos-arm64": ("macosx_11_0_arm64",),
    "windows-x64": ("win_amd64",),
    "linux-x64": ("manylinux_2_28_x86_64", "manylinux_2_17_x86_64", "manylinux2014_x86_64",
                  "manylinux1_x86_64"),
}
ANY = "any"              # the platform of the pca wheel itself
MANIFEST = "manifest.json"
_PIN = re.compile(r"^([A-Za-z0-9][A-Za-z0-9._-]*)==([0-9][0-9A-Za-z.+-]*)$")
_DEP = re.compile(r"^([A-Za-z0-9][A-Za-z0-9._-]*)\s*(==|>=)\s*([0-9][0-9A-Za-z.+-]*)$")
_PCA_WHEEL = re.compile(r"^pca-([0-9][^-]*)-py3-none-any\.whl$")


# ---------------------------------------------------------------------------- pure functions


def norm(name: str) -> str:
    """PEP 503 name normalisation: lower case, runs of -, _ and . become one -."""
    return re.sub(r"[-_.]+", "-", name).lower()


def project_version(root: Path) -> str:
    """`__version__` from ROOT/src/pca/_version.py, read without importing it (H4: the one source)."""
    for node in ast.parse((root / "src" / "pca" / "_version.py").read_text()).body:
        if isinstance(node, ast.Assign) and any(getattr(t, "id", None) == "__version__" for t in node.targets):
            return str(ast.literal_eval(node.value))
    raise ValueError(f"no __version__ in {root / 'src' / 'pca' / '_version.py'}")


def read_pins(text: str) -> dict[str, str]:
    """requirements/release.txt -> {normalised name: version}. Every non-comment line is NAME==VERSION."""
    pins: dict[str, str] = {}
    for raw in text.splitlines():
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        m = _PIN.match(line)
        if m is None:
            raise ValueError(f"not an exact pin (NAME==VERSION): {raw.strip()!r}")
        name = norm(m.group(1))
        if name in pins:
            raise ValueError(f"pinned twice: {m.group(1)}")
        pins[name] = m.group(2)
    return pins


def _numbers(version: str) -> tuple[int, ...]:
    return tuple(int(part) for part in re.findall(r"\d+", version.split("+")[0])[:4])


def pin_problems(pins: dict[str, str], dependencies: list[str]) -> list[str]:
    """Each pyproject dependency is pinned in `pins` at a version it allows (== exact, >= by number)."""
    problems: list[str] = []
    for dep in dependencies:
        m = _DEP.match(dep.strip())
        if m is None:
            problems.append(f"dependency {dep!r} uses a specifier this script does not check (== or >= only)")
            continue
        name, op, want = norm(m.group(1)), m.group(2), m.group(3)
        have = pins.get(name)
        if have is None:
            problems.append(f"{m.group(1)} is not pinned in requirements/release.txt")
        elif op == "==" and have != want:
            problems.append(f"{m.group(1)} is {want} in pyproject.toml but {have} in requirements/release.txt")
        elif op == ">=" and _numbers(have) < _numbers(want):
            problems.append(f"{m.group(1)}=={have} does not satisfy pyproject.toml's {dep}")
    return problems


def build_cmd(uv: str, root: Path, out: Path, *, offline: bool) -> list[str]:
    return [uv, "build", "--wheel", *(["--offline"] if offline else []), "--out-dir", str(out), str(root)]


def download_cmd(python: str, pins_file: Path, dest: Path, tags: tuple[str, ...]) -> list[str]:
    platforms = [arg for tag in tags for arg in ("--platform", tag)]
    abi = "cp" + TARGET_PYTHON.replace(".", "")
    return [python, "-m", "pip", "download", "--disable-pip-version-check", "--no-deps",
            "--only-binary=:all:", *platforms, "--python-version", TARGET_PYTHON, "--implementation", "cp",
            "--abi", abi, "--abi", "abi3", "--abi", "none", "--dest", str(dest), "-r", str(pins_file)]


def plan(uv: str, python: str, root: Path, out: Path, *, offline: bool) -> list[tuple[str, list[str]]]:
    """(label, argv) for every command a build runs, in order: the pca wheel, then one download per target."""
    steps = [("build pca wheel", build_cmd(uv, root, out, offline=offline))]
    for target, tags in TARGETS.items():
        steps.append((f"download {target}", download_cmd(python, root / "requirements" / "release.txt",
                                                         out / "deps" / target, tags)))
    return steps


def sha256_of(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def file_entry(dist: Path, path: Path, platform: str) -> dict:
    return {"name": path.relative_to(dist).as_posix(), "platform": platform, "sha256": sha256_of(path),
            "size": path.stat().st_size}


def collect(dist: Path) -> list[dict]:
    """A manifest entry for the pca wheel (platform "any") and every wheel under deps/<target>/, by name."""
    entries = [file_entry(dist, p, ANY) for p in sorted(dist.glob("pca-*.whl"))]
    for target in TARGETS:
        entries += [file_entry(dist, p, target) for p in sorted((dist / "deps" / target).glob("*.whl"))]
    return sorted(entries, key=lambda e: e["name"])


def write_manifest(dist: Path, version: str, entries: list[dict]) -> Path:
    path = dist / MANIFEST
    body = {"version": version, "python": TARGET_PYTHON, "files": entries}
    path.write_text(json.dumps(body, indent=2, sort_keys=True) + "\n")
    return path


def verify(dist: Path) -> list[str]:
    """Re-hash DIST against DIST/manifest.json. [] when every listed file is there with its size and SHA-256,
    every .whl under DIST is listed, the platforms are "any" plus exactly TARGETS, and there is one pca wheel
    whose version is the manifest's."""
    path = dist / MANIFEST
    if not path.is_file():
        return [f"{MANIFEST} missing in {dist}"]
    try:
        body = json.loads(path.read_text())
    except (ValueError, UnicodeDecodeError) as e:
        return [f"{MANIFEST} is not JSON: {e}"]
    if not isinstance(body, dict) or not isinstance(body.get("files"), list):
        return [f"{MANIFEST} has no files list"]
    problems: list[str] = []
    version = body.get("version")
    if body.get("python") != TARGET_PYTHON:
        problems.append(f"manifest python is {body.get('python')!r}, want {TARGET_PYTHON!r}")
    listed: set[str] = set()
    platforms: set[str] = set()
    pca_versions: list[str] = []
    for entry in body["files"]:
        if not isinstance(entry, dict) or set(entry) != {"name", "platform", "sha256", "size"}:
            problems.append(f"bad manifest entry: {entry!r}")
            continue
        name = str(entry["name"])
        if name.startswith("/") or "\\" in name or ".." in name.split("/"):
            problems.append(f"{name}: not a plain relative path")
            continue
        listed.add(name)
        platforms.add(str(entry["platform"]))
        m = _PCA_WHEEL.match(name)
        if m is not None:
            pca_versions.append(m.group(1))
            if entry["platform"] != ANY:
                problems.append(f"{name}: platform {entry['platform']!r}, want {ANY!r}")
        file = dist / name
        if not file.is_file():
            problems.append(f"{name}: missing")
            continue
        if file.stat().st_size != entry["size"]:
            problems.append(f"{name}: size {file.stat().st_size}, manifest says {entry['size']}")
        if sha256_of(file) != entry["sha256"]:
            problems.append(f"{name}: sha256 does not match the manifest")
    for wheel in sorted(dist.rglob("*.whl")):
        rel = wheel.relative_to(dist).as_posix()
        if rel not in listed:
            problems.append(f"{rel}: on disk but not in the manifest")
    if pca_versions != [version]:
        problems.append(f"want exactly one pca wheel of version {version!r}, found {pca_versions}")
    if platforms != {ANY, *TARGETS}:
        problems.append(f"platforms {sorted(platforms)} != {sorted({ANY, *TARGETS})}")
    return problems


def capabilities_problems(caps: object, version: str) -> list[str]:
    """What is wrong with `pca capabilities --json` output from an installed release of `version`."""
    if not isinstance(caps, dict):
        return ["capabilities output is not a JSON object"]
    problems: list[str] = []
    if caps.get("protocol") != 1:
        problems.append(f"protocol is {caps.get('protocol')!r}, want 1")
    if caps.get("pca_version") != version:
        problems.append(f"pca_version is {caps.get('pca_version')!r}, want {version!r}")
    if not str(caps.get("python", "")).startswith(TARGET_PYTHON + "."):
        problems.append(f"python is {caps.get('python')!r}, want {TARGET_PYTHON}.x")
    if "python" not in (caps.get("languages") or []):
        problems.append(f"languages {caps.get('languages')!r} lacks python (the grammar wheels did not load)")
    if "verify-patch" not in (caps.get("features") or []):
        problems.append(f"features {caps.get('features')!r} lacks verify-patch")
    return problems


# ---------------------------------------------------------------------------- the build


def build(root: Path, out: Path, *, uv: str, python: str, offline: bool,
          run: Callable[..., subprocess.CompletedProcess] = subprocess.run, emit=print) -> list[str]:
    """Run plan(...), write the manifest and verify it. Returns the problems ([] on success)."""
    version = project_version(root)
    try:
        pins = read_pins((root / "requirements" / "release.txt").read_text())
    except (OSError, ValueError) as e:
        return [f"requirements/release.txt: {e}"]
    problems = pin_problems(pins, dependencies(root))
    if problems:
        return problems
    out.mkdir(parents=True, exist_ok=True)
    for label, argv in plan(uv, python, root, out, offline=offline):
        emit(f"RUN   {label}: {' '.join(argv)}")
        cp = run(argv, capture_output=True, text=True)
        if cp.returncode != 0:
            return [f"{label} exited {cp.returncode}: {(cp.stderr or cp.stdout or '').strip()[-2000:]}"]
    wheels = sorted(out.glob("pca-*.whl"))
    if [w.name for w in wheels] != [f"pca-{version}-py3-none-any.whl"]:
        return [f"want pca-{version}-py3-none-any.whl in {out}, found {[w.name for w in wheels]}"]
    write_manifest(out, version, collect(out))
    return verify(out)


def dependencies(root: Path) -> list[str]:
    return tomllib.loads((root / "pyproject.toml").read_text())["project"]["dependencies"]


def main(argv: list[str] | None = None, *, out=None,
         run: Callable[..., subprocess.CompletedProcess] = subprocess.run) -> int:
    out = out or sys.stdout
    p = argparse.ArgumentParser(prog="build_release.py", description=__doc__.splitlines()[0])
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="print the plan; run nothing")
    mode.add_argument("--verify", metavar="DIR", help="re-hash DIR against DIR/manifest.json")
    mode.add_argument("--check-capabilities", metavar="FILE", help="check `pca capabilities --json` output")
    p.add_argument("--out", default=str(ROOT / "dist"), metavar="DIR")
    p.add_argument("--tag", default=None, help="the git tag being released; must be v<version>")
    p.add_argument("--version", default=None, help="for --check-capabilities: default the checkout's version")
    p.add_argument("--offline", action="store_true", help="uv build --offline (the downloads still need network)")
    args = p.parse_args(argv)
    version = project_version(ROOT)

    def say(line: str) -> None:
        print(line, file=out, flush=True)

    if args.tag is not None and args.tag != f"v{version}":
        say(f"ERROR  tag {args.tag!r} is not v{version} (src/pca/_version.py)")
        return 2
    if args.verify is not None:
        problems = verify(Path(args.verify))
        for problem in problems:
            say(f"FAIL  {problem}")
        say("manifest: FAILED" if problems else f"manifest: ok ({args.verify})")
        return 1 if problems else 0
    if args.check_capabilities is not None:
        try:
            caps = json.loads(Path(args.check_capabilities).read_text())
        except (OSError, ValueError) as e:
            say(f"FAIL  cannot read capabilities JSON: {e}")
            return 1
        problems = capabilities_problems(caps, args.version or version)
        for problem in problems:
            say(f"FAIL  {problem}")
        say("capabilities: FAILED" if problems else "capabilities: ok")
        return 1 if problems else 0

    dist = Path(args.out)
    uv = shutil.which("uv") or "uv"
    if args.dry_run:
        say(f"release {version} for CPython {TARGET_PYTHON}: targets {', '.join(TARGETS)}; pins {PINS}")
        for label, argv_ in plan(uv, sys.executable, ROOT, dist, offline=args.offline):
            say(f"PLAN  {label}: {' '.join(argv_)}")
        say(f"PLAN  write {dist / MANIFEST} and verify it")
        return 0
    if shutil.which("uv") is None:
        say("ERROR  uv not found on PATH")
        return 2
    if run([sys.executable, "-m", "pip", "--version"], capture_output=True, text=True).returncode != 0:
        say(f"ERROR  no pip in {sys.executable}: run this script with a Python that has pip")
        return 2
    if dist.exists() and any(dist.iterdir()):
        say(f"ERROR  {dist} is not empty: remove it first, so no stale file ships")
        return 2
    problems = build(ROOT, dist, uv=uv, python=sys.executable, offline=args.offline, run=run, emit=say)
    for problem in problems:
        say(f"FAIL  {problem}")
    say("release: FAILED" if problems else f"release: ok ({dist / MANIFEST})")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
