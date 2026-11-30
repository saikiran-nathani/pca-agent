import difflib
from types import SimpleNamespace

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
