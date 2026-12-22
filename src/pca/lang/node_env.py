"""Per-project Node environments: the counterpart of `pca.agent.env` for JavaScript and TypeScript.
Dependencies are installed once, with the network; tests run afterwards with it off.

    detect(repo) -> NodeEnvSpec          what the project depends on, from package.json and its lockfile
    env_key(spec) -> str                 content hash: node recipe stamp + package.json + every source,
                                         plus the install command for pnpm and Yarn Berry, and npm's --legacy-peer-deps
    dockerfile(spec, key) -> str         the project image recipe, FROM pca-node:dev
    build_base() / build(spec)           bring pca-sandbox:dev and pca-node:dev current, then
                                         `docker build` the project image: the ONE step with network
    image_for(repo) -> (spec, tag|None)  the built image for this repo's current lockfile, if any

**Managers.** npm (package-lock.json or npm-shrinkwrap.json) and classic Yarn (a yarn.lock with the
'# yarn lockfile v1' header) are in the Node image. pnpm and Yarn 3+ are fetched once into the project
image by the image's corepack, at the exact version package.json's `packageManager` pins
(NAME@MAJOR.MINOR.PATCH, an optional -prerelease and +algo.hash), from the npm registry: an allowed
download, at build time only, kept in /opt/corepack. A pnpm pin installs from pnpm-lock.yaml and a
Yarn 3+ pin from a Berry yarn.lock, whatever other lockfiles exist. Both install a flat node_modules
in /deps (pnpm's hoisted linker, Yarn's node-modules linker), as npm does, and no package manager runs
at test time. Their sources are the lockfile, the .npmrc, .yarnrc.yml and pnpm-workspace.yaml present,
and every file under .yarn/patches and patches.

**No project code at install time** (measured: .orchestrate/phase8/corepack-measure.md, "Project code
at install time"). pnpm loads .pnpmfile.cjs, or any file an .npmrc `pnpmfile=` line names, even with
--ignore-scripts, so it always runs with --ignore-pnpmfile; a pnpm-pinned project with a root
.pnpmfile.cjs is refused, because its lockfile records pnpmfileChecksum and a frozen install without the
hooks fails. Yarn runs a committed `yarnPath` file in place of itself, so it always runs with
YARN_IGNORE_PATH=1 and the manager corepack fetched is the one that runs; it loads and runs every plugin
.yarnrc.yml lists and no setting stops that, so a Yarn 3+ project whose .yarnrc.yml has a top-level
`plugins:` key is refused. .pnpmfile.cjs, .yarn/releases and .yarn/plugins are not inputs. Neither rule
touches npm or classic Yarn. For npm, the ROOT .npmrc is read for one key only, legacy-peer-deps: when
it is true the install is `npm ci --legacy-peer-deps --ignore-scripts` and the key records it. The
.npmrc itself is never copied into an npm build context and no other key in it is honoured.

**Refusals.** Not installed, and said so: workspaces, in package.json or as a top-level `packages:`
key in pnpm-workspace.yaml (a workspace package would be installed as a link to the unpatched copy in
/deps, so verify would test the wrong code); a `packageManager` field that is not an exact pin, and a
pnpm-lock.yaml or Berry yarn.lock without a pnpm or Yarn 3+ pin (no version for corepack to fetch); a
pnpm or Yarn 3+ pin without its lockfile (not reproducible); a pnpm-pinned .pnpmfile.cjs and a Yarn 3+
.yarnrc.yml `plugins:` key (project code at install time, above); Yarn 2 (it cannot skip the root
project's build scripts); Bun (not in the Node image); dependencies with no lockfile (not
reproducible) and unparseable JSON.

**Install scripts.** Installs run with `--ignore-scripts` (Yarn 3+: `--mode=skip-build` and
YARN_ENABLE_SCRIPTS=false), the counterpart of pip's `--only-binary`. Anything a script would generate
is absent, so `install_scripts` lists the root preinstall, install, postinstall and prepare scripts and
every package-lock.json entry with `hasInstallScript` that is installable on linux. A non-empty list
adds one warning; it is not a refusal.

**vitest's build-info file.** vitest's typecheck runs tsc with `--tsBuildInfoFile` inside vitest's own
dist directory, and /deps is read-only at test time, so every run of a suite that declares vitest
ended `error` (TS5033, EROFS). When the root package.json lists vitest in dependencies or
devDependencies, the image links that file to /tmp, which every container mounts as a writable
tmpfs: one RUN right after the install, as root, so a rebuild reuses the install layer. The key
records it, so such a project gets a new image; every other key and recipe is unchanged.

**The key covers both recipes.** It starts from the node recipe stamp, which hashes the sandbox
recipe stamp and `docker/node.Dockerfile`, so an image built FROM an older base is never used.
"""

from __future__ import annotations

import hashlib
import json
import re
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

from pca.agent import env as py_env
from pca.agent.container_runner import runner_argv
from pca.agent.env import ROOT, BuildResult, Runner, image_exists

NODE_IMAGE = "pca-node:dev"
ENV_REPO = "pca-node-env"
NODE_DOCKERFILE = Path("docker") / "node.Dockerfile"
NPM_INSTALL = "npm ci --ignore-scripts"
NPM_INSTALL_LEGACY = "npm ci --legacy-peer-deps --ignore-scripts"
NPMRC_MAX_BYTES = 64 * 1024
# `legacy-peer-deps = value` on one stripped .npmrc line (npm's ini syntax).
LEGACY_PEER_DEPS_RE = re.compile(r"legacy-peer-deps[ \t]*=[ \t]*(?P<value>.*)")
YARN_INSTALL = "yarn install --frozen-lockfile --ignore-scripts"
COREPACK = "node /usr/local/lib/node_modules/corepack/dist/corepack.js"
COREPACK_ENV = (
    "CI=true COREPACK_HOME=/opt/corepack COREPACK_ENABLE_DOWNLOAD_PROMPT=0 COREPACK_ENABLE_AUTO_PIN=0"
)
PNPM_INSTALL = (
    f"{COREPACK_ENV} {COREPACK} pnpm install --frozen-lockfile --ignore-scripts "
    "--config.node-linker=hoisted --store-dir /tmp/pnpm-store --ignore-pnpmfile"
)
YARN_BERRY_INSTALL = (
    f"{COREPACK_ENV} YARN_NODE_LINKER=node-modules YARN_ENABLE_SCRIPTS=false "
    "YARN_ENABLE_GLOBAL_CACHE=false YARN_ENABLE_TELEMETRY=false YARN_IGNORE_PATH=1 "
    f"{COREPACK} yarn install --immutable --mode=skip-build"
)
COREPACK_INSTALLS = (PNPM_INSTALL, YARN_BERRY_INSTALL)
COREPACK_CLEAN = (
    "rm -rf /tmp/pnpm-store /deps/.yarn/cache /root/.npm /root/.cache /root/.yarn /usr/local/share/.cache"
)
PM_CONFIG_FILES = (".npmrc", ".yarnrc.yml", "pnpm-workspace.yaml")
PM_INPUT_DIRS = (".yarn/patches", "patches")
# NAME@MAJOR.MINOR.PATCH, optional -prerelease, optional +algo.hex: an exact version corepack can fetch.
PIN_RE = re.compile(
    r"(?P<name>[a-z][a-z0-9-]*)@(?P<major>0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)"
    r"(?:-[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?(?:\+[a-z0-9]+\.[0-9a-fA-F]+)?"
)
# A top-level `packages:` key in pnpm-workspace.yaml (column 0, optionally quoted) declares workspaces.
WORKSPACE_PACKAGES_RE = re.compile(r"""^["']?packages["']?[ \t]*:""", re.MULTILINE)
# A top-level `plugins:` key in .yarnrc.yml: Yarn loads and runs every plugin it lists, whatever the settings.
PLUGINS_RE = re.compile(r"""^["']?plugins["']?[ \t]*:""", re.MULTILINE)
ROOT_INSTALL_SCRIPTS = ("preinstall", "install", "postinstall", "prepare")
STAMP_FORMAT = '{{index .Config.Labels "pca.stamp"}}'
# vitest 5 typechecks with `--tsBuildInfoFile <vitest>/dist/tsconfig.tmp.tsbuildinfo`; /deps is read-only
# at test time and /tmp is a writable tmpfs in every container, so the file is a link into /tmp. A layout
# without that directory builds unchanged.
VITEST_TSBUILDINFO_RUN = (
    "RUN if [ -d /deps/node_modules/vitest/dist ]; then ln -sf /tmp/vitest-tsconfig.tmp.tsbuildinfo"
    " /deps/node_modules/vitest/dist/tsconfig.tmp.tsbuildinfo; fi\n"
)


@dataclass
class NodeEnvSpec:
    repo: str
    manager: str                 # "npm" | "yarn" | "pnpm" when installable; the refused manager's name, or ""
    sources: list[str]           # the lockfile first, then (pnpm, Yarn Berry) the other inputs; [] when none
    install: str                 # the command run in /deps; "" when nothing is installed
    refusal: str = ""            # non-empty: these dependencies are not installed here, and why
    install_scripts: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    legacy_peer_deps: bool = False  # npm only: the root .npmrc sets legacy-peer-deps=true
    vitest: bool = False  # installable, and the root package.json declares vitest (VITEST_TSBUILDINFO_RUN)

    @property
    def needed(self) -> bool:
        return bool(self.install) and not self.refusal


def base_stamp(root: Path = ROOT) -> str:
    h = hashlib.sha256()
    h.update(py_env.base_stamp(root).encode())
    h.update((root / NODE_DOCKERFILE).read_bytes())
    return h.hexdigest()[:16]


def _spec(repo: str, manager: str, sources: list[str], install: str, scripts: list[str],
          skipped_by: str = "--ignore-scripts") -> NodeEnvSpec:
    warnings = []
    if scripts:
        warnings.append(
            f"install scripts are skipped ({skipped_by}): {', '.join(scripts)}; anything they "
            "generate is missing in the image, and tests that need it fail"
        )
    return NodeEnvSpec(repo, manager, sources, install, install_scripts=scripts, warnings=warnings)


def _parse_pin(value: object) -> tuple[str, int] | None:
    """(name, major) of a strict packageManager pin; None when it is not one."""
    if not isinstance(value, str):
        return None
    m = PIN_RE.fullmatch(value)
    return (m["name"], int(m["major"])) if m else None


def _pm_sources(root: Path, lockfile: str) -> list[str]:
    """The lockfile, the config files present (in PM_CONFIG_FILES order), then every file under
    PM_INPUT_DIRS as one sorted list of POSIX relative paths."""
    present = [name for name in PM_CONFIG_FILES if (root / name).is_file()]
    extra = sorted(
        p.relative_to(root).as_posix()
        for d in PM_INPUT_DIRS if (root / d).is_dir()
        for p in (root / d).rglob("*") if p.is_file()
    )
    return [lockfile, *present, *extra]


def _legacy_peer_deps(root: Path) -> bool:
    """True when the ROOT .npmrc sets legacy-peer-deps=true (case-insensitive; the last such line
    wins). Only that key is read: the file can carry registry, auth and script settings, so it is never
    copied into an npm build context. Missing, a symlink, unreadable or over NPMRC_MAX_BYTES: False."""
    path = root / ".npmrc"
    try:
        if path.is_symlink() or not path.is_file() or path.stat().st_size > NPMRC_MAX_BYTES:
            return False
        text = path.read_bytes().decode("utf-8", errors="replace")
    except OSError:
        return False
    on = False
    for raw in text.splitlines():
        line = raw.strip()
        if line.startswith("["):
            break  # keys after a [section] header are not top-level settings
        if not line or line.startswith(("#", ";")):
            continue
        m = LEGACY_PEER_DEPS_RE.fullmatch(line)
        if m:
            on = m["value"].strip().lower() == "true"
    return on


def _declares_vitest(pkg_file: Path) -> bool:
    """The package.json lists vitest in dependencies or devDependencies."""
    pkg = json.loads(pkg_file.read_text())
    return isinstance(pkg, dict) and any(
        isinstance(pkg.get(k), dict) and "vitest" in pkg[k] for k in ("dependencies", "devDependencies"))


def detect(repo: str) -> NodeEnvSpec:
    """What the project depends on; for an installable one, also whether it declares vitest."""
    spec = _detect(repo)
    if spec.needed:
        spec.vitest = _declares_vitest(Path(spec.repo) / "package.json")
    return spec


def _detect(repo: str) -> NodeEnvSpec:
    root = Path(repo).resolve()
    r = str(root)
    pkg_file = root / "package.json"
    if not pkg_file.is_file():
        return NodeEnvSpec(r, "", [], "", warnings=["no package.json; tests run with Node and no dependencies"])
    try:
        pkg = json.loads(pkg_file.read_text())
    except ValueError as exc:
        return NodeEnvSpec(r, "", [], "", refusal=f"package.json is not valid JSON: {exc}")
    if not isinstance(pkg, dict):
        return NodeEnvSpec(r, "", [], "", refusal="package.json is not a JSON object")
    if pkg.get("workspaces"):
        return NodeEnvSpec(
            r, "", [], "",
            refusal="package.json declares workspaces; a workspace package would be installed as a link "
                    "to the unpatched copy in /deps, so verify would test the wrong code. Workspaces are "
                    "not supported.",
        )
    workspace_file = root / "pnpm-workspace.yaml"
    if workspace_file.is_file() and WORKSPACE_PACKAGES_RE.search(
            workspace_file.read_text(encoding="utf-8", errors="replace")):
        return NodeEnvSpec(
            r, "", [], "",
            refusal="pnpm-workspace.yaml declares workspaces (a top-level packages: key); a workspace "
                    "package would be installed as a link to the unpatched copy in /deps, so verify "
                    "would test the wrong code. Workspaces are not supported.",
        )
    root_scripts = [f"package.json {s}" for s in ROOT_INSTALL_SCRIPTS if s in (pkg.get("scripts") or {})]

    name, major = "", 0
    if "packageManager" in pkg:
        pin = _parse_pin(pkg["packageManager"])
        if pin is None:
            return NodeEnvSpec(
                r, "", [], "",
                refusal=f"package.json's packageManager field is {json.dumps(pkg['packageManager'])}, "
                        "which is not an exact pin NAME@MAJOR.MINOR.PATCH (an optional -prerelease and "
                        "+algo.hash are allowed, e.g. \"pnpm@9.15.9\"); a range, a tag or a URL gives "
                        "corepack no version to fetch, so nothing is installed. Pin an exact version.",
            )
        name, major = pin
    pinned = pkg.get("packageManager", "")
    if name == "pnpm":
        if not (root / "pnpm-lock.yaml").is_file():
            return NodeEnvSpec(
                r, "pnpm", [], "",
                refusal=f"packageManager pins {pinned}, but there is no pnpm-lock.yaml; an install "
                        "without it is not reproducible. Commit pnpm-lock.yaml first.",
            )
        if (root / ".pnpmfile.cjs").is_file():
            return NodeEnvSpec(
                r, "pnpm", [], "",
                refusal=".pnpmfile.cjs: pnpm runs its hooks during install even with --ignore-scripts, "
                        "and PCA runs no project code at install time; without them the frozen install "
                        "fails on the lockfile's pnpmfileChecksum, so this project is refused",
            )
        return _spec(r, "pnpm", _pm_sources(root, "pnpm-lock.yaml"), PNPM_INSTALL, root_scripts)
    if name == "yarn" and major == 2:
        return NodeEnvSpec(
            r, "yarn", [], "",
            refusal=f"packageManager pins {pinned}, which is Yarn 2: Yarn 2 cannot skip the root "
                    "project's build scripts (--mode=skip-build arrived in Yarn 3), and install scripts "
                    "never run here. Yarn 2 projects are not supported; pin Yarn 3 or later.",
        )
    if name == "yarn" and major >= 3:
        yarn_lock = root / "yarn.lock"
        if not yarn_lock.is_file():
            return NodeEnvSpec(
                r, "yarn", [], "",
                refusal=f"packageManager pins {pinned}, but there is no yarn.lock; an install without "
                        "it is not reproducible. Commit the yarn.lock that Yarn wrote first.",
            )
        if b"# yarn lockfile v1" in yarn_lock.read_bytes()[:512]:
            return NodeEnvSpec(
                r, "yarn", ["yarn.lock"], "",
                refusal=f"packageManager pins {pinned}, but yarn.lock is a classic (v1) lockfile; "
                        "that Yarn would rewrite it, which --immutable forbids. Run yarn install with "
                        f"{pinned} once and commit the yarn.lock it writes.",
            )
        yarnrc = root / ".yarnrc.yml"
        if yarnrc.is_file() and PLUGINS_RE.search(yarnrc.read_text(encoding="utf-8", errors="replace")):
            return NodeEnvSpec(
                r, "yarn", [], "",
                refusal=".yarnrc.yml lists plugins: Yarn loads and runs every plugin during install and "
                        "no setting turns that off; PCA runs no project code at install time, so this "
                        "project is refused",
            )
        return _spec(r, "yarn", _pm_sources(root, "yarn.lock"), YARN_BERRY_INSTALL, root_scripts,
                     skipped_by="--mode=skip-build")

    for name in ("npm-shrinkwrap.json", "package-lock.json"):
        if (root / name).is_file():
            try:
                lock = json.loads((root / name).read_text())
            except ValueError as exc:
                return NodeEnvSpec(r, "npm", [name], "", refusal=f"{name} is not valid JSON: {exc}")
            packages = lock.get("packages") or {} if isinstance(lock, dict) else {}
            deps = sorted(
                key.rsplit("node_modules/", 1)[-1]
                for key, entry in packages.items()
                if isinstance(entry, dict) and entry.get("hasInstallScript")
                and ("os" not in entry or "linux" in entry["os"])
            )
            legacy = _legacy_peer_deps(root)
            spec = _spec(r, "npm", [name], NPM_INSTALL_LEGACY if legacy else NPM_INSTALL,
                         root_scripts + deps)
            spec.legacy_peer_deps = legacy
            return spec

    if (root / "yarn.lock").is_file():
        head = (root / "yarn.lock").read_bytes()[:512]
        if b"# yarn lockfile v1" in head:
            return _spec(r, "yarn", ["yarn.lock"], YARN_INSTALL, root_scripts)
        return NodeEnvSpec(
            r, "yarn", ["yarn.lock"], "",
            refusal="yarn.lock has no '# yarn lockfile v1' header, so it is Yarn Berry (2+), and "
                    "package.json's packageManager field pins no Yarn 3+ version (e.g. "
                    "\"packageManager\": \"yarn@4.9.2\"), so the project pins no version for corepack to "
                    "fetch. Add the field with the Yarn version that wrote the lockfile.",
        )
    if (root / "pnpm-lock.yaml").is_file():
        return NodeEnvSpec(
            r, "pnpm", ["pnpm-lock.yaml"], "",
            refusal="pnpm-lock.yaml: package.json's packageManager field pins no pnpm version (e.g. "
                    "\"packageManager\": \"pnpm@9.15.9\"), so the project pins no version for corepack "
                    "to fetch, and pnpm is not in the Node image. Add the field with the pnpm version "
                    "that wrote the lockfile.",
        )
    for name in ("bun.lock", "bun.lockb"):
        if (root / name).is_file():
            return NodeEnvSpec(
                r, "bun", [name], "",
                refusal=f"{name}: Bun is not in the Node image. Bun projects are not supported.",
            )
    if pkg.get("dependencies") or pkg.get("devDependencies"):
        return NodeEnvSpec(
            r, "", [], "",
            refusal="package.json lists dependencies but there is no lockfile (package-lock.json, "
                    "npm-shrinkwrap.json, a classic yarn.lock, or a pnpm-lock.yaml or Yarn Berry "
                    "yarn.lock with a packageManager pin); an install without one is not "
                    "reproducible. Commit a lockfile first.",
        )
    return NodeEnvSpec(
        r, "", [], "", install_scripts=root_scripts,
        warnings=["package.json lists no dependencies; the node base image is used"],
    )


def env_key(spec: NodeEnvSpec, stamp: str | None = None) -> str:
    h = hashlib.sha256()
    h.update((stamp or base_stamp()).encode())
    root = Path(spec.repo)
    for name in ["package.json", *spec.sources]:
        h.update(name.encode() + b"\0")
        h.update((root / name).read_bytes())
    if spec.install in COREPACK_INSTALLS:
        h.update(b"install\0" + spec.install.encode())
    if spec.legacy_peer_deps:  # only when on, so every key without it is unchanged
        h.update(b"npm\0--legacy-peer-deps")
    if spec.vitest:  # likewise: only a project that declares vitest gets a new key
        h.update(b"vitest\0" + VITEST_TSBUILDINFO_RUN.encode())
    return h.hexdigest()[:16]


def image_tag(spec: NodeEnvSpec, stamp: str | None = None) -> str:
    return f"{ENV_REPO}:{env_key(spec, stamp)}"


def dockerfile(spec: NodeEnvSpec, key: str) -> str:
    if spec.install in COREPACK_INSTALLS:
        copies = "".join(
            f"COPY {json.dumps([name, '/deps/' + name])}\n" for name in ["package.json", *spec.sources]
        )
        return (
            f"FROM {NODE_IMAGE}\n"
            "USER root\n"
            "WORKDIR /deps\n"
            f"{copies}"
            # Install scripts never run, and the manager stays in /opt/corepack: see the module docstring.
            f"RUN {spec.install} && {COREPACK_CLEAN}\n"
            f"{VITEST_TSBUILDINFO_RUN if spec.vitest else ''}"
            "USER runner\n"
            "WORKDIR /repo\n"
            f'LABEL pca.env="{key}"\n'
        )
    lock = spec.sources[0]
    return (
        f"FROM {NODE_IMAGE}\n"
        "USER root\n"
        "WORKDIR /deps\n"
        f"COPY package.json {lock} /deps/\n"
        # Install scripts never run: see the module docstring and spec.install_scripts.
        f"RUN {spec.install} && rm -rf /root/.npm /root/.cache /usr/local/share/.cache\n"
        f"{VITEST_TSBUILDINFO_RUN if spec.vitest else ''}"
        "USER runner\n"
        "WORKDIR /repo\n"
        f'LABEL pca.env="{key}"\n'
    )


def _tail(r: subprocess.CompletedProcess) -> str:
    # Plain progress puts the failing step's own output in the log; long RUN lines are clipped so
    # the tool's last lines survive the cap.
    lines = [ln[:300] for ln in (r.stderr or r.stdout or "").splitlines()]
    return "\n".join(lines[-40:])[-3000:]


def base_current(stamp: str, *, run: Runner = subprocess.run) -> bool:
    r = run(["docker", "image", "inspect", "-f", STAMP_FORMAT, NODE_IMAGE], capture_output=True, text=True)
    return r.returncode == 0 and (r.stdout or "").strip() == stamp


def build_base(*, run: Runner = subprocess.run) -> BuildResult:
    r = run(runner_argv(["python", "-c", "pass"], script=ROOT / "scripts" / "run-in-container.sh"),
            capture_output=True, text=True, timeout=900)
    if r.returncode != 0:
        return BuildResult(False, "", "", "the base sandbox image could not be built or run", _tail(r))
    stamp = base_stamp()
    if base_current(stamp, run=run):
        return BuildResult(True, NODE_IMAGE, "", "the node base image is current")
    r = run(["docker", "build", "--progress=plain", "-t", NODE_IMAGE, "--label", f"pca.stamp={stamp}",
             "-f", str(ROOT / NODE_DOCKERFILE), str(ROOT / "docker")],
            capture_output=True, text=True, timeout=1800)
    if r.returncode != 0:
        return BuildResult(False, NODE_IMAGE, "", "the node base image could not be built", _tail(r))
    return BuildResult(True, NODE_IMAGE, "", f"built {NODE_IMAGE} (recipe stamp {stamp})")


def build(spec: NodeEnvSpec, *, run: Runner = subprocess.run, cache: Path | None = None) -> BuildResult:
    if spec.refusal:
        return BuildResult(False, "", "", spec.refusal)
    base = build_base(run=run)
    if not base.ok or not spec.needed:
        return base
    key = env_key(spec)
    tag = f"{ENV_REPO}:{key}"
    ctx = (cache or Path.home() / ".cache" / "pca" / "node-env") / key
    ctx.mkdir(parents=True, exist_ok=True)
    root = Path(spec.repo)
    for name in ["package.json", *spec.sources]:
        (ctx / name).parent.mkdir(parents=True, exist_ok=True)
        (ctx / name).write_bytes((root / name).read_bytes())
    (ctx / "Dockerfile").write_text(dockerfile(spec, key))
    # The network is allowed HERE and nowhere else: `docker build` uses the default build network.
    r = run(["docker", "build", "--progress=plain", "-t", tag, str(ctx)], capture_output=True, text=True, timeout=1800)
    if r.returncode != 0:
        return BuildResult(False, tag, key, "dependency install failed", _tail(r))
    return BuildResult(True, tag, key, f"installed with {spec.install}")


def image_for(repo: str, *, run: Runner = subprocess.run) -> tuple[NodeEnvSpec, str | None]:
    """(spec, tag): tag is None when the project is refused or its image has not been built."""
    spec = detect(repo)
    if spec.refusal:
        return spec, None
    if not spec.needed:
        return spec, NODE_IMAGE if base_current(base_stamp(), run=run) else None
    tag = image_tag(spec)
    return spec, tag if image_exists(tag, run=run) else None
