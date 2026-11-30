"""Host side of the coverage map: which tests run which lines."""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

from pca.agent.env import image_for
from pca.eval.labelled import parse_patch
from pca.sandbox import verify
from pca.sandbox.coverage_cli import MARKER

SCRIPT = Path(__file__).resolve().parents[3] / "scripts" / "run-in-container.sh"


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
    argv = [str(SCRIPT), "python", "-m", "pca.sandbox.coverage_cli", "/target"]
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


def cached(repo: str, *, build_fn=None, cache_dir: Path | None = None, image: str | None = None) -> CoverageMap:
    base = cache_dir or Path.home() / ".cache" / "pca" / "coverage"
    if image is None:
        image = image_for(repo)[1]
    key = f"{_sha16(os.path.abspath(repo).encode())}-{_content_hash(repo)}-{_sha16((image or '').encode())}.json"
    path = base / key
    if path.exists():
        try:
            return CoverageMap.from_json(path.read_text())
        except (ValueError, KeyError):
            pass
    cov = (build_fn or build)(repo)
    if cov.status == "ok":
        base.mkdir(parents=True, exist_ok=True)
        path.write_text(cov.to_json())
    return cov


def wrongly_skipped(cov: CoverageMap, patch: str, failing_before: set[str], failing_after: set[str]) -> set[str]:
    selected = {to_junit(t) for t in cov.select(changed_lines(patch))}
    return (failing_after - failing_before) - selected
