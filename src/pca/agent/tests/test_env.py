"""Environment detection and build, with fake docker/uv runners: no network, no Docker."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from pca.agent import env
from pca.agent.bridge import ContainerVerifier, VerifierUnavailable


def write(root: Path, files: dict[str, str]) -> str:
    for rel, text in files.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text)
    return str(root)


def done(rc=0, out="", err=""):
    return subprocess.CompletedProcess([], rc, out, err)


class FakeRun:
    """Records every command; answers docker/uv the way the test says."""

    def __init__(self, answers: dict[str, subprocess.CompletedProcess] | None = None):
        self.calls: list[list[str]] = []
        self.answers = answers or {}

    def __call__(self, argv, **kw):
        self.calls.append([str(a) for a in argv])
        for prefix, ans in self.answers.items():
            if " ".join(map(str, argv)).find(prefix) >= 0:
                return ans
        return done()


# -- detection ---------------------------------------------------------------------------------

def test_requirements_files_and_includes(tmp_path):
    repo = write(tmp_path, {
        "requirements.txt": "attrs==23.2.0  # pinned\n-r requirements/extra.txt\n--index-url https://x\n\n",
        "requirements/extra.txt": "httpx>=0.27\n",
    })
    spec = env.detect(repo, run=FakeRun())
    assert spec.requirements == ["attrs==23.2.0", "httpx>=0.27"] and spec.sources == ["requirements.txt"]


def test_the_project_itself_is_never_installed(tmp_path):
    repo = write(tmp_path, {
        "pyproject.toml": '[project]\nname = "My_Pkg"\n',
        "requirements.txt": "-e .\nmy-pkg\n./vendor/thing\nrequests\n",
    })
    spec = env.detect(repo, run=FakeRun())
    assert spec.requirements == ["requests"]
    assert spec.dropped == ["-e .", "my-pkg", "./vendor/thing"]


def test_pyproject_dependencies_extras_and_groups(tmp_path):
    repo = write(tmp_path, {"pyproject.toml": """
[project]
name = "calc"
requires-python = ">=3.10"
dependencies = ["attrs>=23"]
[project.optional-dependencies]
test = ["hypothesis"]
docs = ["sphinx"]
[dependency-groups]
dev = ["freezegun", {include-group = "lint"}]
"""})
    spec = env.detect(repo, run=FakeRun())
    assert spec.requirements == ["attrs>=23", "hypothesis", "freezegun"]  # docs extra not needed for tests
    assert spec.sources == ["pyproject.toml"] and spec.warnings == []


def test_uv_lock_is_exported_frozen_without_the_project(tmp_path, monkeypatch):
    repo = write(tmp_path, {"uv.lock": "version = 1\n", "requirements.txt": "ignored\n"})
    monkeypatch.setattr(env.shutil, "which", lambda name: "/usr/bin/uv")
    run = FakeRun({"uv export": done(out="# header\nattrs==23.2.0\nidna==3.7\n")})
    spec = env.detect(repo, run=run)
    assert spec.requirements == ["attrs==23.2.0", "idna==3.7"] and spec.sources == ["uv.lock"]
    uv = next(c for c in run.calls if c[0] == "uv")
    assert {"--frozen", "--no-emit-project", "--all-groups"} <= set(uv)  # no pyproject: no test group


def test_uv_lock_exports_only_the_test_groups(tmp_path, monkeypatch):
    repo = write(tmp_path, {"uv.lock": "version = 1\n", "pyproject.toml": """
[project]
name = "p"
[dependency-groups]
tests = ["pytest"]
docs = ["sphinx-autobuild"]
dev = ["ruff"]
"""})
    monkeypatch.setattr(env.shutil, "which", lambda name: "/usr/bin/uv")
    run = FakeRun({"uv export": done(out="attrs==23.2.0\n")})
    env.detect(repo, run=run)
    uv = next(c for c in run.calls if c[0] == "uv")
    assert "--all-groups" not in uv and "--no-default-groups" in uv
    assert [uv[i + 1] for i, a in enumerate(uv) if a == "--group"] == ["tests"]


def test_pyproject_test_group_expands_includes_and_skips_docs(tmp_path):
    repo = write(tmp_path, {"pyproject.toml": """
[project]
name = "p"
[dependency-groups]
test = ["hypothesis", {include-group = "base"}]
base = ["attrs"]
docs = ["furo"]
benchmark = ["asv"]
dev = [{include-group = "test"}, {include-group = "benchmark"}]
"""})
    spec = env.detect(repo, run=FakeRun())
    assert spec.requirements == ["hypothesis", "attrs"]


def test_no_test_or_dev_group_keeps_every_group(tmp_path):
    repo = write(tmp_path, {"pyproject.toml": """
[project]
name = "p"
[dependency-groups]
a = ["x"]
b = ["y", {include-group = "b"}]
"""})
    assert env.detect(repo, run=FakeRun()).requirements == ["x", "y"]


def test_pytest_pins_are_kept_out_and_reported(tmp_path):
    repo = write(tmp_path, {"requirements.txt": "pytest==7.0\nattrs\n"})
    spec = env.detect(repo, run=FakeRun())
    assert spec.requirements == ["attrs"] and "pytest==7.0" in spec.warnings[0]


def test_a_newer_python_requirement_is_warned(tmp_path):
    repo = write(tmp_path, {"pyproject.toml": '[project]\nname="x"\nrequires-python=">=3.13"\ndependencies=["a"]\n'})
    assert "3.12" in env.detect(repo, run=FakeRun()).warnings[0]


def test_no_dependency_file_means_the_base_image(tmp_path):
    repo = write(tmp_path, {"mod.py": "x = 1\n"})
    spec, image = env.image_for(repo, run=FakeRun())
    assert not spec.needed and image == env.BASE_IMAGE
    assert "no dependency file" in spec.warnings[0]


# -- the key and the image ---------------------------------------------------------------------

def test_key_changes_with_requirements_and_with_the_base_recipe():
    a = env.EnvSpec("/r", ["attrs==1"], ["requirements.txt"])
    b = env.EnvSpec("/r", ["attrs==2"], ["requirements.txt"])
    assert env.env_key(a, "s1") != env.env_key(b, "s1")
    assert env.env_key(a, "s1") != env.env_key(a, "s2")  # a new base never reuses an old env image
    assert env.env_key(a, "s1") == env.env_key(env.EnvSpec("/other", ["attrs==1"], []), "s1")


def test_dockerfile_installs_wheels_only_and_returns_to_the_runner_user():
    text = env.dockerfile("abc")
    assert text.startswith(f"FROM {env.BASE_IMAGE}\n")
    assert "--only-binary=:all:" in text and text.rstrip().splitlines()[-2] == "USER runner"


def test_built_image_is_found_and_a_missing_one_is_none(tmp_path):
    repo = write(tmp_path, {"requirements.txt": "attrs\n"})
    spec, tag = env.image_for(repo, run=FakeRun())  # FakeRun answers inspect with rc 0
    assert tag == env.image_tag(spec)
    _, tag = env.image_for(repo, run=FakeRun({"image inspect": done(rc=1)}))
    assert tag is None


def test_build_writes_the_context_and_runs_docker_build(tmp_path):
    spec = env.EnvSpec(str(tmp_path), ["attrs==23.2.0"], ["requirements.txt"])
    run = FakeRun()
    r = env.build(spec, run=run, cache=tmp_path / "cache")
    assert r.ok and r.image == f"pca-env:{r.key}"
    ctx = tmp_path / "cache" / r.key
    assert (ctx / "requirements.txt").read_text() == "attrs==23.2.0\n"
    assert any(c[:2] == ["docker", "build"] and c[-1] == str(ctx) for c in run.calls)
    assert run.calls[0][0].endswith("run-in-container.sh")  # the base image is ensured first


def test_a_failed_install_is_reported_with_its_log(tmp_path):
    spec = env.EnvSpec(str(tmp_path), ["nonexistent-pkg-xyz"], ["requirements.txt"])
    r = env.build(spec, run=FakeRun({"docker build": done(rc=1, err="No matching distribution")}), cache=tmp_path)
    assert not r.ok and "No matching distribution" in r.log_tail


# -- the bridge --------------------------------------------------------------------------------

def test_bridge_refuses_a_repo_whose_environment_is_not_built(tmp_path, monkeypatch):
    repo = write(tmp_path, {"requirements.txt": "attrs\n"})
    monkeypatch.setattr(env, "image_exists", lambda tag, run=None: False)
    with pytest.raises(VerifierUnavailable, match="pca env --repo"):
        ContainerVerifier(repo)


def test_bridge_uses_the_env_image_when_built(tmp_path, monkeypatch):
    repo = write(tmp_path, {"requirements.txt": "attrs\n"})
    monkeypatch.setattr(env, "image_exists", lambda tag, run=None: True)
    v = ContainerVerifier(repo)
    assert v.image.startswith("pca-env:")


@pytest.mark.parametrize("config", [
    '[tool.hatch.build.hooks.vcs]\nversion-file = "src/pkg/_version.py"\n',
    '[tool.setuptools_scm]\nversion_file = "src/pkg/_version.py"\n',
    '[tool.setuptools_scm]\nwrite_to = "src/pkg/_version.py"\n',
])
def test_a_missing_build_generated_file_is_warned_and_a_present_one_is_not(tmp_path, config):
    repo = write(tmp_path, {"pyproject.toml": '[project]\nname = "pkg"\ndependencies = ["a"]\n' + config})
    assert any("_version.py is generated" in w for w in env.detect(repo, run=FakeRun()).warnings)
    write(tmp_path, {"src/pkg/_version.py": "__version__ = '1'\n"})
    assert not any("generated" in w for w in env.detect(repo, run=FakeRun()).warnings)


@pytest.mark.parametrize("files", [
    {"pyproject.toml": '[tool.pytest.ini_options]\naddopts = "-q --doctest-modules"\n'},
    {"pyproject.toml": '[tool.pytest]\naddopts = ["--doctest-modules", "--color=yes"]\n'},
    {"pytest.ini": "[pytest]\naddopts = --doctest-modules\n"},
    {"setup.cfg": "[tool:pytest]\naddopts = --doctest-modules -x\n"},
])
def test_doctests_are_part_of_the_suite_when_the_project_says_so(tmp_path, files):
    assert env.suite_args(write(tmp_path, files)) == ["--doctest-modules"]


def test_a_project_without_doctests_runs_its_plain_suite(tmp_path):
    assert env.suite_args(write(tmp_path, {"pyproject.toml": '[tool.pytest]\naddopts = ["--color=yes"]\n'})) == []
    assert env.suite_args(str(tmp_path / "empty")) == []
