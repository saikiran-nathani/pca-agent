"""Fresh tasks from fix commits: the tests arrive, the answer does not."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from pca.abtest import tasks as T

BUGGY = "def double(x):\n    return x + 1\n"
FIXED = "def double(x):\n    return x + x\n"
OLD_TEST = "from m import double\n\n\ndef test_one():\n    assert double(0) == 1 or True\n"
NEW_TEST = "from m import double\n\n\ndef test_double():\n    assert double(2) == 4\n"
EXTRA_TEST = "def test_extra():\n    assert True\n"


def sh(repo: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True).stdout


def raw(repo: Path, *args: str) -> bytes:
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True).stdout


def commit(repo: Path, files: dict[str, str | None], msg: str) -> str:
    """Write (or delete, for None) each file, commit everything, return the new sha."""
    for rel, text in files.items():
        p = repo / rel
        if text is None:
            p.unlink()
        else:
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(text)
    sh(repo, "add", "-A")
    sh(repo, "commit", "-q", "-m", msg)
    return sh(repo, "rev-parse", "HEAD").strip()


def spec_for(repo: Path, fix: str, **over) -> T.TaskSpec:
    base = {"id": "demo-1", "repo_dir": str(repo), "upstream_url": "https://example.invalid/demo.git",
            "fix_commit": fix, "tests": ["tests/test_m.py::test_double"],
            "install": "pip install -e .", "visible_failure": None}
    base.update(over)
    return T.TaskSpec(**base)


@pytest.fixture
def repo(tmp_path, monkeypatch):
    """Upstream with a base commit only: src/m.py (buggy), tests/test_m.py (old), README.md."""
    for k, v in {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid",
                 "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid",
                 "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_NOSYSTEM": "1"}.items():
        monkeypatch.setenv(k, v)
    r = tmp_path / "upstream"
    r.mkdir()
    sh(r, "init", "-q", "--initial-branch=main")
    commit(r, {"src/m.py": BUGGY, "tests/test_m.py": OLD_TEST, "README.md": "readme\n"}, "base")
    return r


@pytest.fixture
def fixed(repo):
    """The standard fix: src/m.py fixed, tests/test_m.py modified, tests/test_new.py added."""
    fix = commit(repo, {"src/m.py": FIXED, "tests/test_m.py": NEW_TEST,
                        "tests/test_new.py": EXTRA_TEST}, "Fix double")
    return repo, fix


def test_materialise_has_new_tests_and_old_source(fixed, tmp_path):
    repo, fix = fixed
    dest = tmp_path / "task"
    assert T.materialise(spec_for(repo, fix), dest) == dest
    assert (dest / "tests/test_m.py").read_text() == NEW_TEST
    assert (dest / "tests/test_new.py").read_text() == EXTRA_TEST
    assert (dest / "src/m.py").read_text() == BUGGY
    assert (dest / "README.md").read_text() == "readme\n"


def test_hidden_patch_holds_only_the_source_change(fixed, tmp_path):
    repo, fix = fixed
    patch = T.hidden_patch(spec_for(repo, fix))
    assert "diff --git a/src/m.py b/src/m.py" in patch
    assert "-    return x + 1" in patch
    assert "+    return x + x" in patch
    assert "tests/" not in patch
    assert sorted(p.name for p in tmp_path.iterdir()) == ["upstream"]


def test_dest_differs_from_parent_only_in_test_files(fixed, tmp_path):
    repo, fix = fixed
    dest = tmp_path / "task"
    T.materialise(spec_for(repo, fix), dest)
    got = {p.relative_to(dest).as_posix() for p in dest.rglob("*")
           if p.is_file() and ".git" not in p.relative_to(dest).parts}
    assert got == set(sh(repo, "ls-tree", "-r", "--name-only", f"{fix}^").split()) | {"tests/test_new.py"}
    for p in got:
        rev = f"{fix}:{p}" if T.classify(p) == "test" else f"{fix}^:{p}"
        assert (dest / p).read_bytes() == raw(repo, "cat-file", "blob", rev)


def test_dest_git_holds_no_upstream_object(fixed, tmp_path):
    repo, fix = fixed
    dest = tmp_path / "task"
    T.materialise(spec_for(repo, fix), dest)
    for x in (fix, sh(repo, "rev-parse", f"{fix}^").strip(), sh(repo, "rev-parse", f"{fix}:src/m.py").strip()):
        assert subprocess.run(["git", "-C", str(dest), "cat-file", "-e", x],
                              capture_output=True).returncode != 0
    assert sh(dest, "log", "--format=%s") == "task base\n"
    assert sh(dest, "status", "--porcelain") == ""


def test_materialise_is_deterministic(fixed, tmp_path):
    repo, fix = fixed
    a, b = tmp_path / "a", tmp_path / "b"
    T.materialise(spec_for(repo, fix), a)
    T.materialise(spec_for(repo, fix), b)
    assert sh(a, "rev-parse", "HEAD") == sh(b, "rev-parse", "HEAD")
    assert (sh(a, "log", "-1", "--format=%an <%ae> %ad", "--date=iso-strict")
            == "pca <pca@example.invalid> 2000-01-01T00:00:00Z\n")


def test_validate_lists_status_and_path(fixed):
    repo, fix = fixed
    assert T.validate(spec_for(repo, fix)) == [("M", "src/m.py"), ("M", "tests/test_m.py"),
                                               ("A", "tests/test_new.py")]


def test_test_overlay_is_the_new_test_bytes(fixed):
    repo, fix = fixed
    assert T.test_overlay(spec_for(repo, fix)) == {"tests/test_m.py": NEW_TEST.encode(),
                                                   "tests/test_new.py": EXTRA_TEST.encode()}


def test_fix_touching_only_tests_raises(repo):
    fix = commit(repo, {"tests/test_m.py": NEW_TEST}, "t")
    with pytest.raises(T.SpecError, match="changes no source file"):
        T.validate(spec_for(repo, fix))


def test_readme_and_test_only_raises(repo):
    fix = commit(repo, {"README.md": "changed\n", "tests/test_m.py": NEW_TEST}, "t")
    with pytest.raises(T.SpecError, match="changes no source file"):
        T.validate(spec_for(repo, fix))


def test_docs_conf_and_test_only_raises(repo):
    fix = commit(repo, {"docs/conf.py": "x = 1\n", "tests/test_m.py": NEW_TEST}, "t")
    with pytest.raises(T.SpecError, match="changes no source file"):
        T.validate(spec_for(repo, fix))


def test_fix_touching_no_test_raises(repo):
    fix = commit(repo, {"src/m.py": FIXED}, "t")
    with pytest.raises(T.SpecError, match="changes no test file"):
        T.validate(spec_for(repo, fix))


def test_renamed_test_raises(repo, tmp_path):
    sh(repo, "mv", "tests/test_m.py", "tests/test_mm.py")
    fix = commit(repo, {"src/m.py": FIXED}, "r")
    spec = spec_for(repo, fix)
    with pytest.raises(T.SpecError, match="only A and M are supported"):
        T.validate(spec)
    dest = tmp_path / "task"
    with pytest.raises(T.SpecError, match="only A and M are supported"):
        T.materialise(spec, dest)
    assert not dest.exists()


def test_deleted_test_raises(repo):
    commit(repo, {"tests/test_old.py": EXTRA_TEST}, "more")
    fix = commit(repo, {"src/m.py": FIXED, "tests/test_m.py": NEW_TEST, "tests/test_old.py": None}, "d")
    with pytest.raises(T.SpecError, match="only A and M are supported"):
        T.validate(spec_for(repo, fix))


def test_source_rename_stays_on_the_old_side(repo, tmp_path):
    content = "".join(f"v{i} = {i}\n" for i in range(20))
    commit(repo, {"src/old.py": content}, "old")
    sh(repo, "mv", "src/old.py", "src/new.py")
    fix = commit(repo, {"tests/test_m.py": NEW_TEST}, "rename")
    spec = spec_for(repo, fix)
    assert ("R", "src/new.py") in T.validate(spec)
    dest = tmp_path / "task"
    T.materialise(spec, dest)
    assert (dest / "src/old.py").read_text() == content
    assert not (dest / "src/new.py").exists()
    assert "rename from src/old.py" in T.hidden_patch(spec)


def test_root_commit_raises(repo):
    fix = sh(repo, "rev-parse", "HEAD").strip()
    with pytest.raises(T.SpecError, match="has no parent"):
        T.validate(spec_for(repo, fix))


def test_short_sha_raises(fixed):
    repo, fix = fixed
    with pytest.raises(T.SpecError, match="must be a full hex sha"):
        T.validate(spec_for(repo, fix[:7]))


def test_empty_tests_raises(fixed):
    repo, fix = fixed
    with pytest.raises(T.SpecError, match="lists no tests"):
        T.validate(spec_for(repo, fix, tests=[]))


def test_bad_id_raises(fixed):
    repo, fix = fixed
    with pytest.raises(T.SpecError, match="must match"):
        T.validate(spec_for(repo, fix, id="../x"))


def test_dest_inside_clone_raises(fixed):
    repo, fix = fixed
    with pytest.raises(T.SpecError, match="overlaps the curation clone"):
        T.materialise(spec_for(repo, fix), repo / "task")
    assert not (repo / "task").exists()


def test_existing_dest_raises(fixed, tmp_path):
    repo, fix = fixed
    dest = tmp_path / "task"
    dest.mkdir()
    with pytest.raises(T.SpecError, match="already exists"):
        T.materialise(spec_for(repo, fix), dest)
    assert dest.exists()
    assert list(dest.iterdir()) == []


def test_export_ignore_is_refused(repo, tmp_path):
    commit(repo, {".gitattributes": "README.md export-ignore\n"}, "attrs")
    fix = commit(repo, {"src/m.py": FIXED, "tests/test_m.py": NEW_TEST,
                        "tests/test_new.py": EXTRA_TEST}, "Fix double")
    dest = tmp_path / "task"
    with pytest.raises(T.SpecError, match="left out"):
        T.materialise(spec_for(repo, fix), dest)
    assert not dest.exists()


def test_every_git_call_is_offline_argv(fixed, tmp_path, monkeypatch):
    repo, fix = fixed
    spec = spec_for(repo, fix)
    real = subprocess.run
    calls: list = []

    def spy(argv, **kw):
        calls.append((argv, kw.get("env") or {}))
        return real(argv, **kw)

    monkeypatch.setattr(T.subprocess, "run", spy)
    T.materialise(spec, tmp_path / "task")
    assert calls
    for argv, env in calls:
        assert isinstance(argv, list)
        assert argv[0] == "git"
        assert env["GIT_NO_LAZY_FETCH"] == "1"
        assert env["GIT_CONFIG_GLOBAL"] == "/dev/null"
        assert not {"fetch", "clone", "pull", "worktree"} & set(argv)


FIELDS = ["baseline", "fix_commit", "id", "install", "prompt_inputs", "repo_dir", "tests",
          "upstream_url", "visible_failure"]


def _saved(tmp_path):
    spec = spec_for(tmp_path / "upstream", "a" * 40,
                    baseline={"tests/test_m.py::test_double": "failed"}, prompt_inputs={"issue": None})
    return spec, T.save_spec(spec, tmp_path / "tasks" / "demo-1.json")


def test_spec_round_trips(tmp_path):
    spec, path = _saved(tmp_path)
    first = path.read_bytes()
    T.save_spec(spec, path)
    assert path.read_bytes() == first
    assert T.load_spec(path) == spec
    text = path.read_text()
    assert text.endswith("\n")
    assert sorted(json.loads(text)) == FIELDS


def test_load_rejects_missing_and_unknown_keys(tmp_path):
    _spec, path = _saved(tmp_path)
    data = json.loads(path.read_text())
    bad = dict(data)
    del bad["install"]
    path.write_text(json.dumps(bad))
    with pytest.raises(T.SpecError, match="missing key 'install'"):
        T.load_spec(path)
    path.write_text(json.dumps({**data, "answer": "x"}))
    with pytest.raises(T.SpecError, match="unknown key 'answer'"):
        T.load_spec(path)


def test_load_rejects_wrong_types(tmp_path):
    _spec, path = _saved(tmp_path)
    data = json.loads(path.read_text())
    data["tests"] = "tests/test_m.py"
    path.write_text(json.dumps(data))
    with pytest.raises(T.SpecError, match="has the wrong type"):
        T.load_spec(path)


@pytest.mark.parametrize(("path", "kind"), [
    ("tests/test_m.py", "test"), ("src/pkg/tests/helpers.py", "test"), ("tests/data/x.json", "test"),
    ("test_x.py", "test"), ("pkg/foo_test.py", "test"), ("conftest.py", "test"),
    ("src/m.py", "source"), ("setup.py", "source"), ("src/testing.py", "source"),
    ("docs/conf.py", "other"), ("README.md", "other"), ("pyproject.toml", "other"),
])
def test_classify(path, kind):
    assert T.classify(path) == kind
