import json
import subprocess
from types import SimpleNamespace

import pytest

from pca.index import coverage as cm
from pca.index.coverage import CoverageMap, changed_lines, to_junit, wrongly_skipped
from pca.sandbox import coverage_cli as cli


@pytest.mark.parametrize(
    "nodeid,expected",
    [
        ("tests/test_x.py::test_y[p]", "tests.test_x::test_y[p]"),
        ("tests/test_x.py::TestA::test_y", "tests.test_x.TestA::test_y"),
        ("tests/unit/test_a.py::test_b", "tests.unit.test_a::test_b"),
        ("tests/test_x.py::TestA::test_y[1-2]", "tests.test_x.TestA::test_y[1-2]"),
    ],
)
def test_to_junit(nodeid, expected):
    assert to_junit(nodeid) == expected


def _diff(path, old_start, body, old_count, new_count):
    return f"--- a/{path}\n+++ b/{path}\n@@ -{old_start},{old_count} +{old_start or 1},{new_count} @@\n{body}"


def test_changed_lines_replace():
    d = _diff("m.py", 4, " a\n-b\n+B\n+C\n c\n", 3, 4)
    assert changed_lines(d) == {"m.py": {5, 6}}


def test_changed_lines_pure_insert():
    d = _diff("m.py", 1, " a\n b\n c\n+X\n d\n", 4, 5)
    assert changed_lines(d) == {"m.py": {3, 4}}


def test_changed_lines_insert_top():
    d = _diff("m.py", 1, "+X\n a\n b\n", 2, 3)
    assert changed_lines(d) == {"m.py": {1}}


def test_changed_lines_new_file():
    d = "--- /dev/null\n+++ b/n.py\n@@ -0,0 +1,2 @@\n+a\n+b\n"
    assert changed_lines(d) == {}


def _map():
    return CoverageMap("ok", tests=["tests/t.py::a", "tests/t.py::b"], lines={"src/m.py": {10: [0], 20: [1]}})


def test_select_and_roundtrip():
    m = _map()
    assert m.select({"src/m.py": {9, 10}}) == {"tests/t.py::a"}
    assert m.select({"src/m.py": {1}, "other.py": {10}}) == set()
    m2 = CoverageMap.from_json(m.to_json())
    assert m2 == m
    assert all(isinstance(k, int) for k in m2.lines["src/m.py"])


def _fake_run(stdout="", stderr="", seen=None):
    def run(argv, **kw):
        if seen is not None:
            seen.update(argv=argv, env=kw["env"])
        return SimpleNamespace(stdout=stdout, stderr=stderr, returncode=0)

    return run


def test_build_parses_marker(tmp_path):
    payload = {"status": "ok", "tests": ["t.py::a"], "files": {"m.py": {"3": [0]}}, "exit": 0}
    out = "noise\n" + cli.MARKER + json.dumps(payload) + "\n"
    seen = {}
    m = cm.build(str(tmp_path), image="img", run=_fake_run(out, seen=seen))
    assert m.status == "ok" and m.tests == ["t.py::a"] and m.lines == {"m.py": {3: [0]}}
    assert seen["env"]["PCA_IMAGE"] == "img" and seen["env"]["PCA_TARGET"] == str(tmp_path)
    assert seen["argv"][-4:] == ["python", "-m", "pca.sandbox.coverage_cli", "/target"]


def test_build_no_marker(tmp_path):
    m = cm.build(str(tmp_path), image="img", run=_fake_run("junk", "boom"))
    assert m.status == "error" and "boom" in m.detail


def test_build_timeout(tmp_path):
    def run(argv, **kw):
        raise subprocess.TimeoutExpired(argv, 1)

    assert cm.build(str(tmp_path), image="img", run=run, timeout_s=1).status == "error"


def test_build_no_image(tmp_path, monkeypatch):
    monkeypatch.setattr(cm, "image_for", lambda repo: (None, None))
    assert cm.build(str(tmp_path)).status == "unavailable"


def test_cached(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "a.py").write_text("x = 1\n")
    cache = tmp_path / "cache"
    calls = []

    def fn(r):
        calls.append(r)
        return _map()

    cm.cached(str(repo), build_fn=fn, cache_dir=cache)
    assert cm.cached(str(repo), build_fn=fn, cache_dir=cache) == _map()
    assert len(calls) == 1
    (repo / "a.py").write_text("x = 2\n")
    cm.cached(str(repo), build_fn=fn, cache_dir=cache)
    assert len(calls) == 2

    calls.clear()
    cache2 = tmp_path / "cache2"
    un = lambda r: (calls.append(r), CoverageMap("unavailable", "x"))[1]  # noqa: E731
    cm.cached(str(repo), build_fn=un, cache_dir=cache2)
    cm.cached(str(repo), build_fn=un, cache_dir=cache2)
    assert len(calls) == 2


def test_wrongly_skipped():
    patch = _diff("src/m.py", 9, " a\n-b\n+B\n c\n", 3, 3)
    assert wrongly_skipped(_map(), patch, set(), {"tests.t::a", "tests.t::b"}) == {"tests.t::b"}


def test_cli_unavailable(monkeypatch, tmp_path, capsys):
    import importlib.util as iu

    real = iu.find_spec
    monkeypatch.setattr(iu, "find_spec", lambda name, *a, **k: None if name == "coverage" else real(name, *a, **k))
    assert cli.collect(str(tmp_path), [])["status"] == "unavailable"
    proj = tmp_path / "proj"
    proj.mkdir()
    (proj / "a.py").write_text("x = 1\n")
    assert cli.main([str(proj)]) == 0
    lines = capsys.readouterr().out.strip().splitlines()
    assert len(lines) == 1 and lines[0].startswith(cli.MARKER)
    assert json.loads(lines[0][len(cli.MARKER):])["status"] == "unavailable"


@pytest.mark.parametrize(
    "nodeid,expected",
    [
        ("tests/test_a.py::test_y[a::b]", "tests.test_a::test_y[a::b]"),
        ("tests/test_a.py::test_y[a/b]", "tests.test_a::test_y[a/b]"),
        ("tests/test_a.py::TestC::test_y[a::b]", "tests.test_a.TestC::test_y[a::b]"),
    ],
)
def test_to_junit_brackets(nodeid, expected):
    assert to_junit(nodeid) == expected


def test_cached_key_covers_config_files_and_the_image(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "a.py").write_text("x = 1\n")
    (repo / "pyproject.toml").write_text("[a]\n")
    cache = tmp_path / "cache"
    calls = []

    def fn(r):
        calls.append(r)
        return _map()

    cm.cached(str(repo), build_fn=fn, cache_dir=cache, image="img1")
    cm.cached(str(repo), build_fn=fn, cache_dir=cache, image="img1")
    assert len(calls) == 1
    (repo / "pyproject.toml").write_text("[b]\n")
    cm.cached(str(repo), build_fn=fn, cache_dir=cache, image="img1")
    assert len(calls) == 2
    cm.cached(str(repo), build_fn=fn, cache_dir=cache, image="img2")
    assert len(calls) == 3


def test_node_id_keeps_a_pipe_inside_the_parameters():
    assert cli.node_id("t.py::test_x[a|b]|run") == "t.py::test_x[a|b]"
    assert cli.node_id("t.py::test_x|setup") == "t.py::test_x"
    assert cli.node_id("t.py::test_x[a|b]") == "t.py::test_x[a|b]"
    assert cli.node_id("") == ""


def test_to_map_and_the_zero_context_refusal():
    raw = cli.contexts_to_map({"pkg/a.py": {1: ["t.py::test_a|run", ""], 2: [""]}, "tests/t.py": {1: ["t.py::test_a|run"]}})
    assert raw["status"] == "ok" and raw["tests"] == ["t.py::test_a"] and raw["files"]["pkg/a.py"] == {"1": [0]}
    assert cli.contexts_to_map({})["status"] == "error"
    only_tests = cli.contexts_to_map({"tests/t.py": {1: ["t.py::test_a|run"]}})
    assert only_tests["status"] == "error" and "no test contexts" in only_tests["detail"]
