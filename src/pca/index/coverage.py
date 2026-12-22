"""Host side of the coverage map: which tests run which lines."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

from pca import assets
from pca.agent.container_runner import runner_argv
from pca.agent.env import image_for
from pca.eval.labelled import parse_patch
from pca.sandbox import verify
from pca.sandbox.coverage_cli import MARKER

SCRIPT = assets.RUNNER

# The one coverage.py SK approved (2026-11-30), pinned by content: a project whose own test dependencies
# lack coverage.py gets it from this file, installed offline in a layer used only to build the map.
COVERAGE_WHEEL = ("coverage-7.18.0-cp312-cp312-manylinux2014_aarch64.manylinux_2_17_aarch64."
                  "manylinux_2_28_aarch64.whl",
                  "9a63d93b51d8c9b39c202a6a6efe783cbc44264191471e02a50f1a978fbe9cc4")
COVERAGE_WHEEL_ARCH = "arm64"  # Docker's name for the wheel's only platform (manylinux aarch64)
WHEELS_DIR = Path(os.environ.get("PCA_WHEELS_DIR", str(Path.home() / ".cache" / "pca" / "wheels")))


@dataclass
class CoverageMap:
    status: str
    detail: str = ""
    tests: list[str] = field(default_factory=list)
    lines: dict[str, dict[int, list[int]]] = field(default_factory=dict)

    def select(self, changed: dict[str, set[int]]) -> set[str]:
        out: set[str] = set()
        for path, nums in changed.items():
            per = self.lines.get(path, {})
            for n in nums:
                out.update(self.tests[i] for i in per.get(n, []))
        return out

    def to_json(self) -> str:
        return json.dumps({"status": self.status, "detail": self.detail, "tests": self.tests, "lines": self.lines})

    @classmethod
    def from_json(cls, text: str) -> CoverageMap:
        d = json.loads(text)
        lines = {p: {int(k): v for k, v in per.items()} for p, per in d.get("lines", {}).items()}
        return cls(d["status"], d.get("detail", ""), list(d.get("tests", [])), lines)


def to_junit(nodeid: str) -> str:
    path, _, rest = nodeid.partition("::")
    mod = re.sub(r"\.py$", "", path).replace("/", ".")
    head, sep, params = rest.partition("[")  # like pytest's mangle_test_address: "::" inside [...] is data
    parts = head.split("::") if head else []
    if parts:
        parts[-1] += sep + params
    if not parts:
        return mod
    func = parts[-1]
    classes = parts[:-1]
    return ".".join([mod, *classes]) + "::" + func


def changed_lines(patch: str) -> dict[str, set[int]]:
    out: dict[str, set[int]] = {}
    for h in parse_patch(patch):
        deleted, inserted = h.ops()
        if h.old_start == 0 and not deleted:
            continue
        s = out.setdefault(h.path, set())
        s.update(deleted)
        for k in inserted:
            s.add(k + 1)
            if k >= 1:
                s.add(k)
    return {p: s for p, s in out.items() if s}


def build(repo: str, *, image: str | None = None, run=subprocess.run, timeout_s: int = 1200) -> CoverageMap:
    if image is None:
        image = image_for(repo)[1]
    if image is None:
        return CoverageMap("unavailable", "no environment image for this repository: run `pca env`")
    env = {k: v for k, v in os.environ.items() if k != "PCA_INPUT"}
    env.update({"PCA_TARGET": os.path.abspath(repo), "PCA_IMAGE": image})
    argv = runner_argv(["python", "-m", "pca.sandbox.coverage_cli", "/target"], script=SCRIPT)
    try:
        proc = run(argv, env=env, capture_output=True, text=True, timeout=timeout_s)
    except subprocess.TimeoutExpired:
        return CoverageMap("error", f"the coverage run did not return within {timeout_s}s")
    payload = None
    for line in (proc.stdout or "").splitlines():
        if line.startswith(MARKER):
            payload = line[len(MARKER):]
    if payload is None:
        tail = (proc.stderr or proc.stdout or "")[-400:]
        return CoverageMap("error", "no coverage report from the container: " + tail)
    try:
        d = json.loads(payload)
    except ValueError as e:
        return CoverageMap("error", f"unreadable coverage report: {e}")
    if d.get("status") != "ok":
        return CoverageMap(d.get("status", "error"), d.get("detail", ""))
    lines = {p: {int(k): v for k, v in per.items()} for p, per in d.get("files", {}).items()}
    return CoverageMap("ok", "", list(d.get("tests", [])), lines)


CONFIG_FILES = ("pyproject.toml", "pytest.ini", "setup.cfg", "tox.ini", ".coveragerc")


def _sha16(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()[:16]


def _content_hash(repo: str) -> str:
    h = hashlib.sha256()
    root = Path(repo)
    items: list[tuple[str, Path]] = []
    for dirpath, dirnames, filenames in os.walk(root):
        ignored = verify.IGNORE(dirpath, dirnames + filenames)
        dirnames[:] = sorted(d for d in dirnames if d not in ignored)
        for f in filenames:
            if (f.endswith(".py") or f in CONFIG_FILES) and f not in ignored:
                p = Path(dirpath) / f
                items.append((p.relative_to(root).as_posix(), p))
    for rel, p in sorted(items):
        try:
            data = p.read_bytes()
        except OSError:
            continue
        h.update(rel.encode() + b"\0" + data)
    return h.hexdigest()[:16]


def coverage_image(image: str, *, run=subprocess.run) -> tuple[str | None, str]:
    """(an image whose Python imports coverage.py, or None; why). The project's own image when it already
    has coverage.py. Otherwise a layer on top of it holding the pinned wheel, installed with no network and
    no index. The sandbox image `verify()` runs in never gets it: that stays pytest-only."""
    probe = run(["docker", "run", "--rm", "--network", "none", "--entrypoint", "python", image, "-c",
                 "import coverage"], capture_output=True, text=True)
    if probe.returncode == 0:
        return image, "the project's image has coverage.py"
    # pip installs a platform wheel only on its platform, so in an image of another architecture (an
    # amd64 image on the TUF, say) the layer could never build: refuse, rather than fetch another wheel.
    arch = run(["docker", "image", "inspect", "--format", "{{.Architecture}}", image], capture_output=True,
               text=True).stdout.strip()
    if not arch:
        return None, f"coverage.py is not in {image}, and its architecture could not be read"
    if arch != COVERAGE_WHEEL_ARCH:
        return None, (f"coverage.py is not in {image}, and its pinned wheel is for {COVERAGE_WHEEL_ARCH} but "
                      f"{image} is {arch}: no coverage layer on this architecture")
    name, sha = COVERAGE_WHEEL
    wheel = WHEELS_DIR / name
    if not wheel.is_file():
        return None, f"coverage.py is not in {image}, and its pinned wheel is not at {wheel}"
    if hashlib.sha256(wheel.read_bytes()).hexdigest() != sha:
        return None, f"{wheel} does not match its pinned sha256: not installed"
    image_id = run(["docker", "image", "inspect", "--format", "{{.Id}}", image], capture_output=True,
                   text=True).stdout.strip()
    tag = f"pca-cov:{_sha16((image_id + sha).encode())}"
    if run(["docker", "image", "inspect", tag], capture_output=True, text=True).returncode == 0:
        return tag, f"{tag}, built before"
    with tempfile.TemporaryDirectory(prefix="pca-cov-") as ctx:
        shutil.copy(wheel, Path(ctx) / name)
        (Path(ctx) / "Dockerfile").write_text(
            f"FROM {image}\nUSER root\nCOPY {name} /tmp/{name}\n"
            f"RUN pip install --no-index --no-deps --no-cache-dir --root-user-action=ignore /tmp/{name}"
            f" && rm /tmp/{name}\nUSER runner\n")
        built = run(["docker", "build", "--network", "none", "-q", "-t", tag, ctx], capture_output=True,
                    text=True)
    if built.returncode != 0:
        return None, f"building {tag} failed: {(built.stderr or built.stdout)[-300:]}"
    return tag, f"{tag}, built from {image} with {name}"


def cached(repo: str, *, build_fn=None, cache_dir: Path | None = None, image: str | None = None,
           layer=coverage_image) -> CoverageMap:
    base = cache_dir or Path.home() / ".cache" / "pca" / "coverage"
    if image is None:
        image = image_for(repo)[1]
    # Keyed by the project's own image: whether a coverage layer goes on top follows from it, so a map
    # cached before can be read without asking Docker anything (it may not be running).
    key = f"{_sha16(os.path.abspath(repo).encode())}-{_content_hash(repo)}-{_sha16((image or '').encode())}.json"
    path = base / key
    if path.exists():
        try:
            return CoverageMap.from_json(path.read_text())
        except (ValueError, KeyError):
            pass
    if build_fn is None and image is not None:  # a real build: make sure its image has coverage.py
        try:
            image, detail = layer(image)
        except OSError as e:  # docker missing from PATH, or its socket gone
            return CoverageMap("unavailable", f"docker is not available: {e}")
        if image is None:
            return CoverageMap("unavailable", detail)
    cov = build_fn(repo) if build_fn else build(repo, image=image)
    if cov.status == "ok":
        base.mkdir(parents=True, exist_ok=True)
        path.write_text(cov.to_json())
    return cov


def wrongly_skipped(cov: CoverageMap, patch: str, failing_before: set[str], failing_after: set[str]) -> set[str]:
    selected = {to_junit(t) for t in cov.select(changed_lines(patch))}
    return (failing_after - failing_before) - selected
