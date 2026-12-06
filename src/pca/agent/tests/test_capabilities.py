"""Decision D20: Python-only features refuse other languages with a message naming the boundary."""

from __future__ import annotations

import argparse
from pathlib import Path
from types import SimpleNamespace

import pytest

from pca import engine_cli as E

BOUNDARY = "is Python-only in phase 8; this repository is"


def ns(**kw):
    return argparse.Namespace(**kw)


def no_model():
    def make_client(model, url):
        raise AssertionError("the guard must refuse before any model client is made")
    return SimpleNamespace(make_verifier=None, make_client=make_client)


@pytest.fixture
def ts_repo(tmp_path):
    r = tmp_path / "ts"
    (r / "src").mkdir(parents=True)
    (r / "package.json").write_text('{"name": "x"}\n')
    (r / "src" / "a.ts").write_text("export function f(x: number) {\n  return \n}\n")
    return r


@pytest.fixture
def rust_repo(tmp_path):
    r = tmp_path / "rs"
    (r / "src").mkdir(parents=True)
    (r / "Cargo.toml").write_text('[package]\nname = "x"\n')
    (r / "src" / "lib.rs").write_text("pub fn f(x: i32) -> i32 {\n    \n}\n")
    return r


def refused(res, lang, feature):
    out, code = res
    assert code == 2
    assert out == {"error": f"{feature} is Python-only in phase 8; this repository is {lang}"}


def home(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))


def test_rename_refuses_typescript(ts_repo, tmp_path, monkeypatch):
    home(monkeypatch, tmp_path)
    before = (ts_repo / "src" / "a.ts").read_text()
    res = E.cmd_rename(ns(old="f", new="g", repo=str(ts_repo), defined_in=None), None, None)
    refused(res, "typescript", "rename (a pure refactor)")
    assert (ts_repo / "src" / "a.ts").read_text() == before


def test_rename_refuses_rust_with_no_adapter(rust_repo, tmp_path, monkeypatch):
    home(monkeypatch, tmp_path)
    res = E.cmd_rename(ns(old="f", new="g", repo=str(rust_repo), defined_in=None), None, None)
    refused(res, "rust", "rename (a pure refactor)")


def test_do_refuses_typescript_before_the_model(ts_repo, tmp_path, monkeypatch):
    home(monkeypatch, tmp_path)
    res = E.cmd_do(ns(requirement="Rename f to g", repo=str(ts_repo), model="m", run=False),
                   no_model(), None)
    refused(res, "typescript", "do (pure refactors)")
    assert not (tmp_path / "home" / ".cache").exists()


def test_do_refuses_rust(rust_repo, tmp_path, monkeypatch):
    home(monkeypatch, tmp_path)
    res = E.cmd_do(ns(requirement="Rename f to g", repo=str(rust_repo), model="m", run=False),
                   no_model(), None)
    refused(res, "rust", "do (pure refactors)")


def test_explain_refuses_typescript_before_indexing(ts_repo, tmp_path, monkeypatch):
    home(monkeypatch, tmp_path)
    res = E.cmd_explain(ns(requirement="the f function", repo=str(ts_repo), model="m",
                           offline=True, k=3), no_model(), None)
    refused(res, "typescript", "explain")
    assert not (tmp_path / "home" / ".cache").exists()


def test_explain_refuses_typescript_online_too(ts_repo, tmp_path, monkeypatch):
    home(monkeypatch, tmp_path)
    res = E.cmd_explain(ns(requirement="the f function", repo=str(ts_repo), model="m",
                           offline=False, k=3), no_model(), None)
    refused(res, "typescript", "explain")


def test_explain_refuses_rust(rust_repo, tmp_path, monkeypatch):
    home(monkeypatch, tmp_path)
    res = E.cmd_explain(ns(requirement="the f function", repo=str(rust_repo), model="m",
                           offline=True, k=3), no_model(), None)
    refused(res, "rust", "explain")


def test_complete_refuses_a_file_in_a_typescript_repo(ts_repo, tmp_path, monkeypatch):
    home(monkeypatch, tmp_path)
    res = E.cmd_complete(ns(file=str(ts_repo / "src" / "a.ts"), line=2, col=9, model="fim",
                            max_tokens=64), no_model(), None)
    refused(res, "typescript", "complete (fill-in-the-middle)")


def test_complete_refuses_a_python_file_inside_a_typescript_repo(ts_repo, tmp_path, monkeypatch):
    home(monkeypatch, tmp_path)
    f = ts_repo / "src" / "m.py"
    f.write_text("def f(x):\n    return \n")
    res = E.cmd_complete(ns(file=str(f), line=2, col=11, model="fim", max_tokens=64),
                         no_model(), None)
    refused(res, "typescript", "complete (fill-in-the-middle)")


def test_complete_refuses_rust(rust_repo, tmp_path, monkeypatch):
    home(monkeypatch, tmp_path)
    res = E.cmd_complete(ns(file=str(rust_repo / "src" / "lib.rs"), line=2, col=5, model="fim",
                            max_tokens=64), no_model(), None)
    refused(res, "rust", "complete (fill-in-the-middle)")


def test_python_repositories_pass_the_guard(tmp_path):
    py = tmp_path / "py"
    bare = tmp_path / "bare"
    both = tmp_path / "both"
    for d in (py, bare, both):
        d.mkdir()
    (py / "pyproject.toml").write_text("")
    (both / "pyproject.toml").write_text('[project]\nname = "p"\n')  # declares a project (FX2)
    (both / "package.json").write_text("{}")
    for d in (py, bare, both):
        assert E._python_only(str(d), "x") is None


def test_guard_message_names_feature_phase_and_language(ts_repo, rust_repo):
    assert E._python_only(str(ts_repo), "explain") == {
        "error": "explain is Python-only in phase 8; this repository is typescript"}
    assert E._python_only(str(rust_repo), "explain") == {
        "error": "explain is Python-only in phase 8; this repository is rust"}


def test_root_of_walks_up_to_the_nearest_marker(ts_repo, tmp_path):
    assert E._root_of(str(ts_repo / "src" / "a.ts")) == str(ts_repo.resolve())
    loose = tmp_path / "loose"
    loose.mkdir()
    (loose / "m.py").write_text("x = 1\n")
    p = loose.resolve()
    assert Path(E._root_of(str(loose / "m.py"))) in (p, *p.parents)
