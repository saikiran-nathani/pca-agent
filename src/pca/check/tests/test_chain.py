import difflib
import json
from types import SimpleNamespace

import pytest

from pca.check import chain
from pca.check.chain import find_flaky, run_static, tamper_findings, validate_new_tests


def test_static_stages():
    r = run_static({"a.py": "def f(:\n"})
    assert [i.code for i in r.issues] == ["parse"] and not r.ok
    r = run_static({"a.py": "x = 1\nreturn x\n"})
    assert r.issues[0].code == "compile" and "'return' outside function" in r.issues[0].message
    r = run_static({"a.py": "def f():\n    return undefined_name\n"})
    assert any(i.code == "F821" for i in r.issues)
    r = run_static({"a.py": "def f():\n    return 1\n"})
    assert r.ok and r.issues == [] and r.notes == []


def test_static_without_ruff(monkeypatch):
    monkeypatch.setattr(chain, "_find_ruff", lambda: None)
    r = run_static({"a.py": "x = 1\n"})
    assert r.ok and any("ruff unavailable" in n for n in r.notes)


def _diff(path, old, new):
    return "".join(
        difflib.unified_diff(
            old.splitlines(True), new.splitlines(True), f"a/{path}", f"b/{path}"
        )
    )


def test_tamper():
    t = "tests/test_m.py"
    d = _diff(t, "def test_a():\n    assert f(2) == 4\n", "def test_a():\n    assert f(2) == 5\n")
    f = tamper_findings(d)
    assert len(f) == 1 and f[0].startswith("changed expected value")
    d = _diff(t, "def test_a():\n    pass\n", "def test_a():\n    pass\n@pytest.mark.skip\n")
    assert any(x.startswith("added skip/xfail") for x in tamper_findings(d))
    d = _diff(t, "def test_x():\n    pass\n", "")
    assert "deleted test test_x in tests/test_m.py" in tamper_findings(d)
    d = _diff(t, "    assert f(2) == 4\n", "")
    assert tamper_findings(d)[0].startswith("removed assertion")
    p = "pkg/mod.py"
    for old, new in [
        ("assert f(2) == 4\n", "assert f(2) == 5\n"),
        ("x\n", "@pytest.mark.skip\n"),
        ("def test_x():\n    pass\n", ""),
    ]:
        assert tamper_findings(_diff(p, old, new)) == []


def _rep(status, failed=()):
    return SimpleNamespace(
        status=status, ok=status == "pass", failures=[SimpleNamespace(test=t) for t in failed]
    )


def test_find_flaky():
    # the card's scenario: re-run still fails a, so b is flaky
    calls = iter([_rep("fail", ["a"])])
    assert find_flaky(lambda p, s: next(calls), None, ["a", "b"]) == {"b"}
    assert find_flaky(lambda p, s: _rep("timeout"), None, ["a"]) == set()


def test_validate_new_tests():
    def mk(before, after):
        return lambda patch, sel: _rep(after if "SRC" in patch else before)

    v = validate_new_tests(mk("fail", "pass"), "TEST", "SRC", None)
    assert v.ok and v.fails_before and v.passes_after
    v = validate_new_tests(mk("pass", "pass"), "TEST", "SRC", None)
    assert not v.ok and "already pass" in v.detail
    v = validate_new_tests(mk("fail", "fail"), "TEST", "SRC", None)
    assert not v.ok and "do not pass" in v.detail


def test_deleted_test_file_is_flagged():
    d = (
        "diff --git a/tests/test_x.py b/tests/test_x.py\ndeleted file mode 100644\n"
        "--- a/tests/test_x.py\n+++ /dev/null\n@@ -1,2 +0,0 @@\n-def test_a():\n-    assert f() == 1\n"
    )
    f = tamper_findings(d)
    assert "deleted test file tests/test_x.py" in f
    assert any(x.startswith("removed assertion") for x in f)


def test_removed_self_assert_raises_and_unittest_skip():
    d = "--- a/tests/test_m.py\n+++ b/tests/test_m.py\n@@ -1,3 +1,3 @@\n-    self.assertEqual(f(), 1)\n-    with pytest.raises(ValueError):\n+    pass\n"
    f = tamper_findings(d)
    assert sum(x.startswith("removed assertion") for x in f) == 2
    for mark in ("unittest.skip(", "@unittest.skip", "self.skipTest("):
        d = f"--- a/tests/test_m.py\n+++ b/tests/test_m.py\n@@ -1 +1 @@\n+    {mark}'x')\n"
        assert any(x.startswith("added skip/xfail") for x in tamper_findings(d)), mark


def test_type_issues_introduced_only():
    issues, notes = chain.type_issues({"a.py": "x: int = 1\n"}, {"a.py": 'x: int = "a"\n'})
    assert notes == [] and [i.code for i in issues] == ["mypy-assignment"]
    same = 'y: int = "b"\nz = 1\n'
    issues, _ = chain.type_issues({"a.py": same}, {"a.py": 'y: int = "b"\nz = 2\n'})
    assert issues == []
    issues, _ = chain.type_issues({"n.py": None}, {"n.py": 'q: int = "c"\n'})
    assert [i.path for i in issues] == ["n.py"]


def test_type_issues_without_mypy(monkeypatch):
    monkeypatch.setattr(chain, "_find_mypy", lambda: None)
    issues, notes = chain.type_issues({}, {"a.py": 'x: int = "a"\n'})
    assert issues == [] and notes == ["mypy unavailable: type step skipped"]


def test_find_mypy_none(monkeypatch):
    monkeypatch.setattr(chain.shutil, "which", lambda _n: None)
    monkeypatch.setattr(chain.sys, "executable", "/nonexistent/bin/python")
    assert chain._find_mypy() is None


def _record_runs(monkeypatch):
    calls = []
    real = chain.subprocess.run

    def fake(cmd, *a, **k):
        calls.append(cmd)
        return real(cmd, *a, **k)

    monkeypatch.setattr(chain.subprocess, "run", fake)
    return calls


def test_run_static_types(monkeypatch):
    calls = _record_runs(monkeypatch)
    r = run_static({"a.py": 'x: int = "a"\n'})
    assert r.ok and not any("mypy" in str(c[0]) for c in calls)
    r = run_static({"a.py": 'x: int = "a"\n'}, before={"a.py": "x: int = 1\n"}, types=True)
    assert [i.code for i in r.issues] == ["mypy-assignment"]


def test_check_cache_avoids_subprocess(monkeypatch, tmp_path):
    cache = chain.CheckCache(tmp_path / "c.sqlite")
    files = {"a.py": 'def f():\n    return undefined_name\nx: int = "a"\n'}
    kw: dict = {"before": {"a.py": "x: int = 1\n"}, "types": True, "cache": cache}
    first = run_static(files, **kw)
    calls = _record_runs(monkeypatch)
    second = run_static(files, **kw)
    assert calls == [] and second.issues == first.issues and first.issues


def test_baseline_with_flaky():
    reports = [_rep("fail", ["t::a"]), _rep("pass")]
    calls = []

    def verifier(patch, sel):
        calls.append(patch)
        return reports[len(calls) - 1]

    report, flaky = chain.baseline_with_flaky(verifier, None)
    assert report is reports[0] and flaky == {"t::a"}
    report, flaky = chain.baseline_with_flaky(lambda p, s: _rep("pass"), None)
    assert flaky == set()


def test_quarantine(tmp_path):
    q = chain.Quarantine(tmp_path / "q.json")
    q.add({"t::a"})
    q.add({"t::a", "t::b"})
    q2 = chain.Quarantine(tmp_path / "q.json")
    assert "t::a" in q2 and "t::c" not in q2
    assert q2.list()["t::a"]["flips"] == 1 and q2.list()["t::b"]["flips"] == 0


def test_type_issues_moved_error_with_line_number_not_reported():
    old = "def f(): ...\ndef f(): ...\n"
    issues, notes = chain.type_issues({"a.py": old}, {"a.py": "import os\n" + old})
    assert notes == [] and issues == []


def test_type_issues_relative_import_package_file():
    before = {"pkg/m.py": "from . import other\nx: int = 1\n"}
    after = {"pkg/m.py": 'from . import other\nx: int = "a"\n'}
    issues, notes = chain.type_issues(before, after)
    assert notes == []
    assert [i.code for i in issues] == ["mypy-assignment"]


# -- FX7: the check cache knows the tool's version; a broken quarantine file is an error ----------

F821 = [{"code": "F821", "message": "Undefined name `y`", "location": {"row": 1}}]


def _fake_ruff(path, version, issues, log=None):
    """A ruff stand-in: `--version` prints `version` (or exits 1 when it is None); a check prints `issues`."""
    head = "exit 1" if version is None else f"echo 'ruff {version}'; exit 0"
    count = f"echo run >> '{log}'\n" if log else ""
    path.write_text(f"#!/bin/sh\nif [ \"$1\" = --version ]; then {head}; fi\n{count}cat >/dev/null\n"
                    f"echo '{json.dumps(issues)}'\nexit {1 if issues else 0}\n")
    path.chmod(0o755)
    return str(path)


def test_a_cached_ruff_verdict_does_not_survive_a_ruff_upgrade(monkeypatch, tmp_path):
    cache = chain.CheckCache(tmp_path / "c.sqlite")
    files = {"a.py": "x = y\n"}
    old = _fake_ruff(tmp_path / "ruff-old", "0.1.0", [])
    monkeypatch.setattr(chain, "_find_ruff", lambda: old)
    assert run_static(files, cache=cache).ok
    new = _fake_ruff(tmp_path / "ruff-new", "0.2.0", F821)
    monkeypatch.setattr(chain, "_find_ruff", lambda: new)
    assert [i.code for i in run_static(files, cache=cache).issues] == ["F821"]
    # The key is the version, not the path: another binary of the same version reuses the verdict.
    same = _fake_ruff(tmp_path / "ruff-same", "0.2.0", [])
    monkeypatch.setattr(chain, "_find_ruff", lambda: same)
    assert [i.code for i in run_static(files, cache=cache).issues] == ["F821"]


def test_a_ruff_that_cannot_say_its_version_is_never_cached(monkeypatch, tmp_path):
    cache = chain.CheckCache(tmp_path / "c.sqlite")
    log = tmp_path / "runs.log"
    mute = _fake_ruff(tmp_path / "ruff-mute", None, [], log=log)
    monkeypatch.setattr(chain, "_find_ruff", lambda: mute)
    run_static({"a.py": "x = 1\n"}, cache=cache)
    run_static({"a.py": "x = 1\n"}, cache=cache)
    assert log.read_text().count("run") == 2


def test_the_mypy_cache_key_moves_with_the_mypy_version(monkeypatch, tmp_path):
    cache = chain.CheckCache(tmp_path / "c.sqlite")
    monkeypatch.setattr(chain, "_find_ruff", lambda: None)
    versions = {"/fake/mypy-old": "mypy 1.0.0", "/fake/mypy-new": "mypy 2.0.0"}
    monkeypatch.setattr(chain, "_tool_version", lambda binary: versions.get(binary or "", ""))
    found = {"/fake/mypy-old": [], "/fake/mypy-new": [chain.Issue("a.py", 1, "mypy-assignment", "m")]}
    kw: dict = {"before": {"a.py": "x: int = 1\n"}, "types": True, "cache": cache}
    for binary in found:
        monkeypatch.setattr(chain, "_find_mypy", lambda b=binary: b)
        monkeypatch.setattr(chain, "type_issues", lambda before, after, b=binary: (found[b], []))
        assert run_static({"a.py": "x: int = 2\n"}, **kw).issues == found[binary]


def test_an_unreadable_quarantine_file_is_an_error_not_an_empty_list(tmp_path):
    p = tmp_path / "q.json"
    p.write_text("{not json")
    q = chain.Quarantine(p)
    with pytest.raises(chain.QuarantineCorrupt, match=r"q\.json"):
        q.list()
    with pytest.raises(chain.QuarantineCorrupt):
        q.add({"t::a"})
    assert p.read_text() == "{not json"  # nothing was overwritten
    p.write_text("[1, 2]")
    with pytest.raises(chain.QuarantineCorrupt, match="not a JSON object"):
        _ = "t::a" in q
    assert chain.Quarantine(tmp_path / "absent.json").list() == {}
