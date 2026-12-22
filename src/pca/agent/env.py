"""Per-project environments — phase 2.6. Dependencies installed once, with the network; tests
run afterwards with it off.

    detect(repo) -> EnvSpec          what the project depends on, read from its own files
    env_key(spec) -> str             content hash: requirements + the base image's recipe
    build(spec)                      `docker build` FROM pca-sandbox:dev — the ONE step with network
    image_for(repo) -> str | None    the built image for this repo's current requirements, if any

**Why this exists.** `verify()` runs with `--network none`, so a test suite that imports
anything outside the standard library dies at import, and the loop would then try to "fix" an
ImportError. Building the environment is therefore a separate, visible command (`pca env`) that is
allowed the network; every task afterwards runs offline against the frozen image.

**Never the project itself.** Only its dependencies are installed. If the package under test were
in site-packages, a patch applied to the scratch copy would never be the code that runs, and every
verify would score the unpatched package without an error. `verify()` puts the copy (and its
`src/`) first on PYTHONPATH instead. Lines that would install the project — `-e .`, `.`, a path
into the repo, or the project's own name — are dropped and reported.

**Sources, in order:** `uv.lock` (exported with uv, frozen) · `requirements*.txt` files ·
`pyproject.toml` (`[project].dependencies`, the `test`/`tests`/`dev` extras, and PEP 735
`[dependency-groups]`). The first source found wins; what was read is recorded in the spec.

**The key covers the base image too.** A change to `docker/Dockerfile` changes the key, so an env
image built FROM an older base is never used — the lookup returns None and the bridge refuses with
an instruction, rather than running tests against a stale stack.

**Other languages (phase 8).** `image_for`, `build` and `rw_dirs` dispatch on the repository's
language adapter (`pca.lang.for_repo`): Python runs the code below unchanged; TypeScript goes to
`pca.lang.node_env` and Rust to `pca.lang.cargo_env`, each imported on first use (node_env imports
this module, so a top-level import would be circular). A language with no env module is
`UnsupportedLanguage`.
"""

from __future__ import annotations

import hashlib
import importlib
import re
import shutil
import subprocess
import tomllib
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from types import ModuleType
from typing import Any

from pca import assets
from pca.lang import UnsupportedLanguage, for_repo

ROOT = assets.ROOT
BASE_IMAGE = "pca-sandbox:dev"
IMAGE_PYTHON = (3, 12)  # docker/Dockerfile: FROM python:3.12-slim
REQ_FILES = ("requirements.txt", "requirements-dev.txt", "requirements-test.txt", "dev-requirements.txt",
             "test-requirements.txt", "requirements/dev.txt", "requirements/test.txt", "requirements/base.txt")
TEST_EXTRAS = ("test", "tests", "testing", "dev")
# Dependency groups the suite needs, most specific first. Docs, benchmark or tooling groups are left out:
# they can lack wheels (packaging's `asv`) or bring pytest plugins that break the run (click's docs-auto
# group pulls anyio, whose plugin trips filterwarnings=error).
TEST_GROUPS = (("test", "tests", "testing"), ("dev",))


def _test_groups(data: dict) -> list[str] | None:
    """The dependency groups to install, or None for all of them (no test or dev group exists)."""
    groups = data.get("dependency-groups", {}) if data else {}
    if not isinstance(groups, dict):
        return None
    for names in TEST_GROUPS:
        chosen = [n for n in names if n in groups]
        if chosen:
            return chosen
    return None


def _group_lines(groups: dict, name: str, seen: set[str]) -> list[str]:
    """A group's requirement strings, with {include-group = ...} tables expanded (cycles cut)."""
    if name in seen or not isinstance(groups.get(name), list):
        return []
    seen.add(name)
    out: list[str] = []
    for g in groups[name]:
        if isinstance(g, str):
            out.append(g)
        elif isinstance(g, dict) and isinstance(g.get("include-group"), str):
            out += _group_lines(groups, g["include-group"], seen)
    return out

# Non-Python languages: the module that builds and finds their environment images, imported on
# first use. Each defines detect(repo), image_for(repo, *, run), build(spec, *, run, cache) and,
# when a run must write inside its prebuilt dependency tree, rw_dirs(spec) -> ["PATH:SIZE", ...].
ENV_MODULES: dict[str, str] = {"typescript": "pca.lang.node_env", "rust": "pca.lang.cargo_env"}

Runner = Callable[..., subprocess.CompletedProcess]


@dataclass
class EnvSpec:
    repo: str
    requirements: list[str]               # one pip requirement per entry, the project itself excluded
    sources: list[str]                    # which files were read
    dropped: list[str] = field(default_factory=list)   # lines that would have installed the project
    warnings: list[str] = field(default_factory=list)

    @property
    def needed(self) -> bool:
        return bool(self.requirements)


def base_stamp(root: Path = ROOT) -> str:
    """The same recipe stamp `run-in-container.sh` labels the base image with."""
    h = hashlib.sha256()
    h.update((root / "docker" / "Dockerfile").read_bytes())
    h.update((root / "docker" / "entrypoint.sh").read_bytes())
    return h.hexdigest()[:16]


def _norm(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def _req_name(line: str) -> str:
    m = re.match(r"\s*([A-Za-z0-9][A-Za-z0-9._-]*)", line)
    return _norm(m.group(1)) if m else ""


def _is_self(line: str, project: str) -> bool:
    s = line.strip()
    if s in (".", "-e .", "-e.", "--editable .") or s.startswith(("-e ./", "./", "file:", "-e file:")):
        return True
    return bool(project) and _req_name(s) == project


def _read_req_file(path: Path, seen: set[Path]) -> list[str]:
    """requirements.txt lines, following `-r other.txt` includes, comments and options dropped."""
    if path in seen or not path.is_file():
        return []
    seen.add(path)
    out = []
    for raw in path.read_text().splitlines():
        line = raw.split(" #", 1)[0].strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith(("-r ", "--requirement ")):
            out += _read_req_file(path.parent / line.split(None, 1)[1], seen)
        elif line.startswith(("-c ", "--constraint ", "--index-url", "--extra-index-url", "-i ", "--find-links", "-f ")):
            continue  # an index or constraint line is not a requirement; offline builds use PyPI's default
        else:
            out.append(line)
    return out


def _pyproject(repo: Path) -> tuple[dict, str]:
    p = repo / "pyproject.toml"
    if not p.is_file():
        return {}, ""
    try:
        data = tomllib.loads(p.read_text())
    except tomllib.TOMLDecodeError:
        return {}, ""
    return data, _norm(data.get("project", {}).get("name", ""))


def _python_warning(data: dict) -> list[str]:
    spec = data.get("project", {}).get("requires-python", "")
    m = re.search(r">=\s*3\.(\d+)", spec)
    if m and int(m.group(1)) > IMAGE_PYTHON[1]:
        return [f"requires-python is {spec!r} but the sandbox image is Python {IMAGE_PYTHON[0]}.{IMAGE_PYTHON[1]}"]
    return []


def _generated_files(data: dict) -> list[str]:
    """Files the project's build writes into the source tree, by tool configuration.

    hatch-vcs and setuptools-scm generate a `_version.py` at install time, git-ignore it, and
    import it from `__init__.py`. A developer's checkout has it; a fresh clone does not, and since
    PCA never installs the project, nothing creates it -- every test then dies at import, and the
    loop would try to "fix" that by inventing the file. Found on humanize, 2026-11-28.
    """
    tool = data.get("tool", {})
    paths = [
        tool.get("hatch", {}).get("build", {}).get("hooks", {}).get("vcs", {}).get("version-file"),
        tool.get("setuptools_scm", {}).get("version_file"),
        tool.get("setuptools_scm", {}).get("write_to"),
    ]
    return [p for p in paths if isinstance(p, str)]


def detect(repo: str, *, run: Runner = subprocess.run) -> EnvSpec:
    root = Path(repo).resolve()
    data, project = _pyproject(root)
    lines: list[str] = []
    sources: list[str] = []

    if (root / "uv.lock").is_file() and shutil.which("uv"):
        # Frozen: the lockfile is the answer, never re-resolved. --no-emit-project keeps the project
        # itself out; the test groups bring in what the suite needs (all groups when none is named so).
        chosen = _test_groups(data)
        groups = (["--no-default-groups", *(a for g in chosen for a in ("--group", g))]
                  if chosen else ["--all-groups"])
        r = run(["uv", "export", "--frozen", "--no-hashes", "--no-emit-project", *groups,
                 "--no-header", "--no-annotate"], cwd=root, capture_output=True, text=True, timeout=120)
        if r.returncode == 0:
            lines = [ln.strip() for ln in r.stdout.splitlines() if ln.strip() and not ln.lstrip().startswith("#")]
            sources = ["uv.lock"]
    if not sources:
        seen: set[Path] = set()
        for rel in REQ_FILES:
            got = _read_req_file(root / rel, seen)
            if got:
                lines += got
                sources.append(rel)
    if not sources and data:
        proj = data.get("project", {})
        lines += list(proj.get("dependencies", []))
        for extra in TEST_EXTRAS:
            lines += list(proj.get("optional-dependencies", {}).get(extra, []))
        all_groups = data.get("dependency-groups", {})
        if isinstance(all_groups, dict):
            seen_groups: set[str] = set()
            for name in _test_groups(data) or list(all_groups):
                lines += _group_lines(all_groups, name, seen_groups)
        if lines:
            sources = ["pyproject.toml"]

    kept, dropped, seen_lines = [], [], set()
    for ln in lines:
        if _is_self(ln, project):
            dropped.append(ln)
        elif ln not in seen_lines:
            seen_lines.add(ln)
            kept.append(ln)
    # pytest is in the base image; listing it again would let a project pin a version that
    # breaks verify()'s junit parsing. Kept out, and said so.
    pinned_pytest = [ln for ln in kept if _req_name(ln) in ("pytest", "pytest-timeout")]
    kept = [ln for ln in kept if ln not in pinned_pytest]
    warnings = _python_warning(data)
    for rel in _generated_files(data):
        if not (root / rel).exists():
            warnings.append(f"{rel} is generated by the project's build and is missing; create it once "
                            f"(e.g. `pip install -e .` in your own environment) before `pca fix`, or "
                            f"every test fails at import")
    if pinned_pytest:
        warnings.append(f"kept the sandbox's own pytest; ignored {pinned_pytest}")
    if not sources:
        warnings.append("no dependency file found; tests run with the standard library and pytest only")
    return EnvSpec(str(root), kept, sources, dropped, warnings)


def env_key(spec: EnvSpec, stamp: str | None = None) -> str:
    h = hashlib.sha256()
    h.update((stamp or base_stamp()).encode())
    h.update("\n".join(sorted(spec.requirements)).encode())
    return h.hexdigest()[:16]


def image_tag(spec: EnvSpec, stamp: str | None = None) -> str:
    return f"pca-env:{env_key(spec, stamp)}"


def dockerfile(key: str) -> str:
    return (
        f"FROM {BASE_IMAGE}\n"
        "USER root\n"
        "COPY requirements.txt /tmp/pca-requirements.txt\n"
        # --only-binary keeps the install free of compilers and build scripts the image lacks;
        # a dependency with no wheel fails here, visibly, instead of half-installing.
        "RUN pip install --no-cache-dir --root-user-action=ignore --only-binary=:all: "
        "-r /tmp/pca-requirements.txt && rm /tmp/pca-requirements.txt\n"
        "USER runner\n"
        f'LABEL pca.env="{key}"\n'
    )


def image_exists(tag: str, *, run: Runner = subprocess.run) -> bool:
    r = run(["docker", "image", "inspect", tag], capture_output=True, text=True)
    return r.returncode == 0


def language(repo: str) -> str:
    """The name of the repository's language adapter: 'python', 'typescript' or 'rust'."""
    return for_repo(repo).name


def env_module(name: str) -> ModuleType:
    """The env module of a non-Python language. UnsupportedLanguage when there is none, or when
    its module is not installed (Rust before pca.lang.cargo_env exists)."""
    if name not in ENV_MODULES:
        raise UnsupportedLanguage(name)
    try:
        return importlib.import_module(ENV_MODULES[name])
    except ModuleNotFoundError as exc:
        if exc.name != ENV_MODULES[name]:
            raise
        raise UnsupportedLanguage(name) from exc


def rw_dirs(repo: str) -> list[str]:
    """'PATH:SIZE' entries: the directories a run of this repo may write, each a sized tmpfs
    (scripts/run-in-container.sh, PCA_RW_DIRS). [] for Python and for an env module without
    rw_dirs(spec). The spec comes from the module's image_for, which carries the sizes measured in the
    built image (D47: cargo_env sizes the tmpfs from the prebuilt target; the bare detected spec has
    none, measured on servo/rust-smallvec in T22), and only when the module defines rw_dirs."""
    name = language(repo)
    if name == "python":
        return []
    mod = env_module(name)
    fn = getattr(mod, "rw_dirs", None)
    if fn is None:
        return []
    spec, _tag = mod.image_for(repo)
    return list(fn(spec))


def image_for(repo: str, *, run: Runner = subprocess.run) -> tuple[Any, str | None]:
    """(spec, tag) — tag is None when the repo needs an environment that has not been built.
    Python: this module's EnvSpec and tag; another language: its env module's spec and tag."""
    name = language(repo)
    if name != "python":
        return env_module(name).image_for(repo, run=run)
    spec = detect(repo, run=run)
    if not spec.needed:
        return spec, BASE_IMAGE
    tag = image_tag(spec)
    return spec, tag if image_exists(tag, run=run) else None


@dataclass
class BuildResult:
    ok: bool
    image: str
    key: str
    detail: str = ""
    log_tail: str = ""


def build(spec: Any, *, run: Runner = subprocess.run, cache: Path | None = None) -> BuildResult:
    name = language(spec.repo)
    if name != "python":
        mod = env_module(name)
        if isinstance(spec, EnvSpec):  # `pca env` detected with this module: build the language's own
            spec = mod.detect(spec.repo)
        return mod.build(spec, run=run, cache=cache)
    if not spec.needed:
        return BuildResult(True, BASE_IMAGE, "", "no dependencies to install; the base image is used")
    # The base must exist and be current first; the gate script owns that rebuild.
    r = run([str(ROOT / "scripts" / "run-in-container.sh"), "python", "-c", "pass"],
            capture_output=True, text=True, timeout=900)
    if r.returncode != 0:
        return BuildResult(False, "", "", "the base sandbox image could not be built or run", (r.stderr or r.stdout)[-1500:])
    key = env_key(spec)
    tag = f"pca-env:{key}"
    ctx = (cache or Path.home() / ".cache" / "pca" / "env") / key
    ctx.mkdir(parents=True, exist_ok=True)
    (ctx / "requirements.txt").write_text("\n".join(spec.requirements) + "\n")
    (ctx / "Dockerfile").write_text(dockerfile(key))
    # The network is allowed HERE and nowhere else: `docker build` uses the default build network.
    r = run(["docker", "build", "-q", "-t", tag, str(ctx)], capture_output=True, text=True, timeout=1800)
    if r.returncode != 0:
        return BuildResult(False, tag, key, "dependency install failed", (r.stderr or r.stdout)[-1500:])
    return BuildResult(True, tag, key, f"{len(spec.requirements)} requirement(s) installed")


def _addopts(repo: Path) -> str:
    """The project's own pytest addopts, from wherever pytest would read them."""
    data, _ = _pyproject(repo)
    for table in (data.get("tool", {}).get("pytest", {}).get("ini_options", {}), data.get("tool", {}).get("pytest", {})):
        opts = table.get("addopts") if isinstance(table, dict) else None
        if opts:
            return " ".join(opts) if isinstance(opts, list) else str(opts)
    import configparser
    for name, section in (("pytest.ini", "pytest"), ("tox.ini", "pytest"), ("setup.cfg", "tool:pytest")):
        f = repo / name
        if f.is_file():
            cp = configparser.ConfigParser(interpolation=None)
            try:
                cp.read(f)
            except configparser.Error:
                continue
            if cp.has_option(section, "addopts"):
                return cp.get(section, "addopts")
    return ""


def suite_args(repo: str) -> list[str]:
    """pytest arguments for running the project's WHOLE suite the way the project runs it.

    `verify()` overrides the project's addopts (`-o addopts=`) because they may carry -x, -q or
    coverage flags that break its JUnit parsing. Doctests are the one addopt that changes WHICH
    tests exist, so it is carried over: humanize runs `--doctest-modules`, and a model's patch on
    #392 broke `intcomma`'s own docstring example as well as a unit test (results/11).
    """
    return ["--doctest-modules"] if "--doctest-modules" in _addopts(Path(repo)) else []


def describe(spec: EnvSpec) -> dict:
    return {"repo": spec.repo, "sources": spec.sources, "requirements": spec.requirements,
            "dropped": spec.dropped, "warnings": spec.warnings, "needed": spec.needed}

