"""Fresh tasks from real fix commits: the tests arrive, the answer does not.

A task is a real upstream fix commit turned into a working tree an agent can be given. The tree is the
fix's parent plus only the test files the fix added or modified, committed as one fresh `task base`
commit. The non-test part of the fix (the answer) is available to the scorer through `hidden_patch`
and is never written into the destination, nor does its history reach `dest/.git`.
"""

from __future__ import annotations

import io
import json
import os
import re
import shutil
import subprocess
import tarfile
from dataclasses import asdict, dataclass, field
from pathlib import Path, PurePosixPath
from typing import Literal

DEFAULT_TASKS_DIR = Path.home() / ".cache" / "pca" / "pathb" / "tasks"
_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
_SHA_RE = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")
_SCRUB = ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_OBJECT_DIRECTORY",
          "GIT_ALTERNATE_OBJECT_DIRECTORIES", "GIT_COMMON_DIR", "GIT_NAMESPACE")
_GIT_ENV = {"GIT_NO_LAZY_FETCH": "1", "GIT_TERMINAL_PROMPT": "0", "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_CONFIG_GLOBAL": os.devnull, "GIT_LITERAL_PATHSPECS": "1"}
_IDENTITY = {"GIT_AUTHOR_NAME": "pca", "GIT_AUTHOR_EMAIL": "pca@example.invalid",
             "GIT_AUTHOR_DATE": "2000-01-01T00:00:00+00:00",
             "GIT_COMMITTER_NAME": "pca", "GIT_COMMITTER_EMAIL": "pca@example.invalid",
             "GIT_COMMITTER_DATE": "2000-01-01T00:00:00+00:00"}
Kind = Literal["test", "source", "other"]


class SpecError(ValueError):
    """A task spec, or the fix it names, cannot become a task."""


def _git(cwd: Path, *args: str, check: bool = True,
         extra_env: dict[str, str] | None = None) -> subprocess.CompletedProcess[bytes]:
    env = {k: v for k, v in os.environ.items() if k not in _SCRUB}
    env.update(_GIT_ENV)
    env.update(extra_env or {})
    proc = subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, env=env, check=False)
    if check and proc.returncode != 0:
        err = proc.stderr.decode("utf-8", "replace").strip()
        raise SpecError(f"git {' '.join(args)} failed in {cwd}: {err}")
    return proc


def _text(b: bytes) -> str:
    return b.decode("utf-8", "surrogateescape")


@dataclass
class TaskSpec:
    id: str
    repo_dir: str          # local FULL clone of upstream_url (D28); never inside dest
    upstream_url: str      # provenance only; never fetched here
    fix_commit: str        # full 40- or 64-hex sha
    tests: list[str]       # pytest node ids that fail before the fix and pass after
    install: str | None    # the `pca env` install command run in the container
    visible_failure: str | None   # failure text shown in the prompt, or explicit None
    baseline: dict[str, str] = field(default_factory=dict)  # node id -> outcome, filled at curation
    prompt_inputs: dict[str, str | None] = field(default_factory=dict)  # extra named prompt fields


def save_spec(spec: TaskSpec, path: Path) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(asdict(spec), indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return path


def _is_str_list(v: object) -> bool:
    return isinstance(v, list) and all(isinstance(x, str) for x in v)


def _is_str_or_none(v: object) -> bool:
    return v is None or isinstance(v, str)


def load_spec(path: Path) -> TaskSpec:
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise SpecError(f"{path}: not valid JSON: {exc}") from exc
    if not isinstance(data, dict):
        raise SpecError(f"{path}: not a JSON object")
    names = ["id", "repo_dir", "upstream_url", "fix_commit", "tests", "install", "visible_failure",
             "baseline", "prompt_inputs"]
    for k in names:
        if k not in data:
            raise SpecError(f"{path}: missing key {k!r}")
    for k in sorted(data):
        if k not in names:
            raise SpecError(f"{path}: unknown key {k!r}")
    checks = {
        "id": lambda v: isinstance(v, str),
        "repo_dir": lambda v: isinstance(v, str),
        "upstream_url": lambda v: isinstance(v, str),
        "fix_commit": lambda v: isinstance(v, str),
        "tests": _is_str_list,
        "install": _is_str_or_none,
        "visible_failure": _is_str_or_none,
        "baseline": lambda v: isinstance(v, dict)
        and all(isinstance(a, str) and isinstance(b, str) for a, b in v.items()),
        "prompt_inputs": lambda v: isinstance(v, dict)
        and all(isinstance(a, str) and _is_str_or_none(b) for a, b in v.items()),
    }
    for k in names:
        if not checks[k](data[k]):
            raise SpecError(f"{path}: key {k!r} has the wrong type")
    return TaskSpec(**data)


def classify(path: str) -> Kind:
    p = PurePosixPath(path)
    dirs, name = p.parts[:-1], p.name
    if ("tests" in dirs or name == "conftest.py"
            or (name.endswith(".py") and (name.startswith("test_") or name.endswith("_test.py")))):
        return "test"
    if name.endswith(".py") and "docs" not in dirs and "doc" not in dirs:
        return "source"
    return "other"


def _is_test_entry(old: str, new: str) -> bool:
    return classify(old) == "test" or classify(new) == "test"


def _changes(spec: TaskSpec) -> list[tuple[str, str, str]]:
    repo = Path(spec.repo_dir)
    fix = spec.fix_commit
    if not _ID_RE.fullmatch(spec.id):
        raise SpecError(f"spec id {spec.id!r} must match [A-Za-z0-9][A-Za-z0-9._-]*")
    if not spec.tests:
        raise SpecError(f"{spec.id}: spec lists no tests")
    if not _SHA_RE.fullmatch(fix):
        raise SpecError(f"{spec.id}: fix_commit must be a full hex sha, got {fix!r}")
    if not repo.is_dir():
        raise SpecError(f"{spec.id}: repo_dir {repo} is not a directory")
    if _git(repo, "cat-file", "-e", f"{fix}^{{commit}}", check=False).returncode != 0:
        raise SpecError(f"{spec.id}: fix commit {fix} not found in {repo}")
    parents = _text(_git(repo, "rev-list", "--parents", "-n", "1", fix).stdout).split()[1:]
    if not parents:
        raise SpecError(f"{spec.id}: fix commit {fix} has no parent")
    if len(parents) > 1:
        raise SpecError(f"{spec.id}: fix commit {fix} is a merge commit")
    out = _git(repo, "diff", "--name-status", "-z", "-M", "--no-ext-diff", f"{fix}^", fix).stdout
    tokens = [t for t in _text(out).split("\0") if t]
    entries: list[tuple[str, str, str]] = []
    i = 0
    while i < len(tokens):
        s = tokens[i]
        if s[0] in "RC":
            old, new = tokens[i + 1], tokens[i + 2]
            i += 3
        else:
            old = new = tokens[i + 1]
            i += 2
        letter = s[0]
        shown = new if old == new else f"{old} -> {new}"
        if _is_test_entry(old, new):
            if letter not in "AM":
                raise SpecError(f"{spec.id}: test file {shown} has status {letter}; "
                                "only A and M are supported")
        elif letter not in "AMDR":
            raise SpecError(f"{spec.id}: {shown} has unsupported status {letter}")
        entries.append((letter, old, new))
    if not any(_is_test_entry(o, n) for _s, o, n in entries):
        raise SpecError(f"{spec.id}: fix {fix} changes no test file")
    if not any(classify(o) == "source" or classify(n) == "source" for _s, o, n in entries):
        raise SpecError(f"{spec.id}: fix {fix} changes no source file (.py outside tests and docs)")
    return entries


def validate(spec: TaskSpec) -> list[tuple[str, str]]:
    """Return (status, path) per changed file; raise SpecError with the messages above."""
    return [(s, new) for s, _old, new in _changes(spec)]


def test_overlay(spec: TaskSpec) -> dict[str, bytes]:
    """The trusted test files of the fix, as {path: bytes}."""
    repo, fix = Path(spec.repo_dir), spec.fix_commit
    out: dict[str, bytes] = {}
    for _s, _old, new in _changes(spec):
        if classify(new) == "test":
            out[new] = _git(repo, "cat-file", "blob", f"{fix}:{new}").stdout
    return out


def hidden_patch(spec: TaskSpec) -> str:
    """The fix's non-test diff, for scoring. Never written to a file."""
    repo, fix = Path(spec.repo_dir), spec.fix_commit
    paths: set[str] = set()
    for _s, old, new in _changes(spec):
        if not _is_test_entry(old, new):
            paths.update((old, new))
    out = _git(repo, "diff", "--binary", "-M", "--no-color", "--no-ext-diff", "--no-textconv",
               "--src-prefix=a/", "--dst-prefix=b/", f"{fix}^", fix, "--", *sorted(paths)).stdout
    patch = _text(out)
    if not patch.strip():
        raise SpecError(f"{spec.id}: hidden patch is empty")
    return patch


def materialise(spec: TaskSpec, dest: Path) -> Path:
    dest = Path(dest)
    repo, fix = Path(spec.repo_dir), spec.fix_commit
    changes = _changes(spec)
    hidden_patch(spec)
    overlay = test_overlay(spec)
    d, r = dest.resolve(), repo.resolve()
    if d == r or d.is_relative_to(r) or r.is_relative_to(d):
        raise SpecError(f"{spec.id}: dest {dest} overlaps the curation clone {spec.repo_dir}")
    if os.path.lexists(dest):
        raise SpecError(f"{spec.id}: {dest} already exists")
    dest.mkdir(parents=True)
    try:
        data = _git(repo, "archive", "--format=tar", f"{fix}^").stdout
        try:
            with tarfile.open(fileobj=io.BytesIO(data), mode="r:") as tar:
                tar.extractall(dest, filter="data")
        except tarfile.TarError as exc:
            raise SpecError(f"{spec.id}: archive of {fix}^ cannot be extracted safely: {exc}") from exc
        listing = _git(repo, "ls-tree", "-r", "-z", "--name-only", f"{fix}^").stdout
        names = [n for n in _text(listing).split("\0") if n]
        missing = [n for n in names if not os.path.lexists(dest / n)]
        if missing:
            raise SpecError(f"{spec.id}: git archive of {fix}^ left out {len(missing)} "
                            f"tracked files, first {missing[0]}")
        for path, blob in overlay.items():
            target = dest / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(blob)
        for _s, old, new in changes:
            if _is_test_entry(old, new):
                continue
            for p in {old, new}:
                if _git(repo, "cat-file", "-e", f"{fix}^:{p}", check=False).returncode == 0:
                    want = _git(repo, "cat-file", "blob", f"{fix}^:{p}").stdout
                    fp = dest / p
                    if fp.is_symlink():
                        got: bytes | None = os.readlink(fp).encode()
                    elif fp.exists():
                        got = fp.read_bytes()
                    else:
                        got = None
                    ok = got == want
                else:
                    ok = not os.path.lexists(dest / p)
                if not ok:
                    raise SpecError(f"{spec.id}: {p} in {dest} does not match {fix}^; "
                                    "the fix would leak")
        _git(dest, "init", "-q", "--initial-branch=main")
        _git(dest, "add", "-A", "-f")
        _git(dest, "commit", "-q", "--no-verify", "--no-gpg-sign", "-m", "task base",
             extra_env=_IDENTITY)
        return dest
    except BaseException:
        shutil.rmtree(dest, ignore_errors=True)
        raise
