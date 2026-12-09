"""In-file tests are protected like test files: pca.check.infile, the bridge's verify and the fix loop."""

from __future__ import annotations

import difflib
import hashlib
import json
import subprocess
from types import SimpleNamespace

import pytest

from pca.agent import loop
from pca.agent.bridge import ContainerVerifier
from pca.agent.edits import PatchResult
from pca.check import infile
from pca.check.chain import tamper_findings
from pca.lang import for_path
from pca.lang.rust_syntax import test_ranges as rust_test_ranges  # renamed: pytest collects test_*
from pca.sandbox.verify import Report

LIB = (
    "pub fn f() -> i32 {\n"         # 1
    "    1\n"                        # 2
    "}\n"                            # 3
    "\n"                             # 4
    "pub fn g() -> i32 {\n"         # 5
    "    10\n"                       # 6
    "}\n"                            # 7
    "\n"                             # 8
    "#[cfg(test)]\n"                 # 9
    "mod tests {\n"                  # 10
    "    use super::*;\n"            # 11
    "\n"                             # 12
    "    #[test]\n"                  # 13
    "    fn t() {\n"                 # 14
    "        assert_eq!(f(), 1);\n"  # 15
    "    }\n"                        # 16
    "}\n"                            # 17
)
FIXED = LIB.replace("    10\n", "    11\n")
H_FN = "}\n\npub fn h() -> i32 {\n    3\n}\n\n#[cfg(test)]"
NEW_TEST = "    }\n\n    #[test]\n    fn t2() {\n        assert!(true);\n    }\n}\n"


def _diff(path, old, new):
    return "".join(difflib.unified_diff(old.splitlines(True), new.splitlines(True), f"a/{path}", f"b/{path}"))


def _sha(text):
    return hashlib.sha256(text.encode()).hexdigest()


@pytest.fixture
def rust_repo(tmp_path):
    (tmp_path / "Cargo.toml").write_text('[package]\nname = "x"\nversion = "0.1.0"\n')
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "lib.rs").write_text(LIB)
    return tmp_path


def _apply(repo, patch, rel="src/lib.rs"):
    subprocess.run(["git", "apply", "-p1", "-"], input=patch, text=True, cwd=repo, check=True)
    return (repo / rel).read_text()


def test_the_fixture_has_one_test_module():
    assert rust_test_ranges(LIB) == [(9, 17)]


def test_adjacent_fix_and_test_edits_in_one_hunk_keep_only_the_fix(rust_repo):
    new = (FIXED.replace("}\n\n#[cfg(test)]", H_FN)
           .replace("    use super::*;\n", "    // gone\n")
           .replace("        assert_eq!(f(), 1);\n", ""))
    patch = _diff("src/lib.rs", LIB, new)
    assert sum(ln.startswith("@@") for ln in patch.splitlines()) == 1
    out, found = infile.protect(str(rust_repo), patch, for_path)
    assert found == [
        "protected in-file tests in src/lib.rs: lines 9-17 kept as in the repository",
        "protected in-file tests in src/lib.rs: test code at lines 13-20 of the patched file removed",
    ]
    assert _apply(rust_repo, out) == FIXED.replace("}\n\n#[cfg(test)]", H_FN)


def test_a_new_test_fn_inside_mod_tests_is_removed(rust_repo):
    new = LIB.replace("    1\n", "    2\n", 1).replace("    }\n}\n", NEW_TEST)
    out, found = infile.protect(str(rust_repo), _diff("src/lib.rs", LIB, new), for_path)
    assert out == _diff("src/lib.rs", LIB, LIB.replace("    1\n", "    2\n", 1))
    assert found and all(f.startswith("protected in-file tests in src/lib.rs: ") for f in found)


def test_a_new_top_level_test_fn_is_removed(rust_repo):
    new = LIB.replace("pub fn g()", "#[test]\nfn extra() {}\n\npub fn g()")
    out, found = infile.protect(str(rust_repo), _diff("src/lib.rs", LIB, new), for_path)
    assert found == ["protected in-file tests in src/lib.rs: test code at lines 5-6 of the patched file removed"]
    got = _apply(rust_repo, out)
    assert "fn extra" not in got and got.replace("\n\n\n", "\n\n") == LIB


def test_a_patch_of_only_test_code_becomes_empty(rust_repo):
    patch = _diff("src/lib.rs", LIB, LIB.replace("assert_eq!(f(), 1)", "assert_eq!(f(), 2)"))
    out, found = infile.protect(str(rust_repo), patch, for_path)
    assert out == "" and found == ["protected in-file tests in src/lib.rs: lines 9-17 kept as in the repository",
                                   "protected in-file tests in src/lib.rs: test code at lines 9-17 of the patched file removed"]


def test_a_rust_patch_outside_tests_is_byte_identical(rust_repo):
    patch = _diff("src/lib.rs", LIB, FIXED)
    assert infile.protect(str(rust_repo), patch, for_path) == (patch, [])


def test_a_python_patch_is_byte_identical(tmp_path):
    (tmp_path / "pkg").mkdir()
    (tmp_path / "pyproject.toml").write_text("")
    src = "def f():\n    return 1\n\n\ndef test_f():\n    assert f() == 1\n"
    (tmp_path / "pkg" / "m.py").write_text(src)
    patch = _diff("pkg/m.py", src, src.replace("== 1", "== 2"))
    assert infile.protect(str(tmp_path), patch, for_path) == (patch, [])


def test_an_empty_patch_and_other_files_pass_through(rust_repo):
    assert infile.protect(str(rust_repo), "", for_path) == ("", [])
    other = _diff("README.md", "a\n", "b\n")
    rust = _diff("src/lib.rs", LIB, LIB.replace("    }\n}\n", NEW_TEST))
    out, found = infile.protect(str(rust_repo), other + rust, for_path)
    assert out == other and found


def test_protect_is_idempotent(rust_repo):
    for new in (FIXED.replace("}\n\n#[cfg(test)]", H_FN).replace("        assert_eq!(f(), 1);\n", ""),
                LIB.replace("    1\n", "    2\n", 1).replace("    }\n}\n", NEW_TEST)):
        once, _ = infile.protect(str(rust_repo), _diff("src/lib.rs", LIB, new), for_path)
        assert infile.protect(str(rust_repo), once, for_path) == (once, [])


def test_parent_plus_fix_plus_tests_reconstructs_the_commit(rust_repo):
    new = (FIXED.replace("}\n\n#[cfg(test)]", H_FN).replace("    use super::*;\n", "")
           .replace("assert_eq!(f(), 1)", "assert_eq!(f(), 7)"))
    fix, tests = infile.split_tests(str(rust_repo), _diff("src/lib.rs", LIB, new), for_path)
    assert _apply(rust_repo, fix) == FIXED.replace("}\n\n#[cfg(test)]", H_FN)
    assert _apply(rust_repo, tests) == new


def test_a_new_file_keeps_its_code_and_loses_its_tests(rust_repo):
    body = "pub fn k() -> i32 {\n    1\n}\n\n#[cfg(test)]\nmod tests {\n    #[test]\n    fn a() {}\n}\n"
    patch = "".join(difflib.unified_diff([], body.splitlines(True), "/dev/null", "b/src/k.rs"))
    out, found = infile.protect(str(rust_repo), patch, for_path)
    assert found
    assert _apply(rust_repo, out, "src/k.rs") == "pub fn k() -> i32 {\n    1\n}\n\n"


def test_tamper_findings_reports_in_file_tests_only_with_the_repo(rust_repo):
    patch = _diff("src/lib.rs", LIB, LIB.replace("    }\n}\n", NEW_TEST))
    assert tamper_findings(patch) == []
    assert tamper_findings(patch, repo=str(rust_repo)) == infile.protect(str(rust_repo), patch, for_path)[1]


def _bridge(repo, monkeypatch):
    v = ContainerVerifier.__new__(ContainerVerifier)  # no docker: _run is replaced below
    v.repo = str(repo)
    sent: dict = {}

    def fake_run(module, args, files, marker):
        sent.update(files)
        return {"status": "pass", "applied": True, "passed": 1, "total": 1, "touched": ["src/lib.rs"]}

    monkeypatch.setattr(v, "_run", fake_run)
    return v, sent


def test_the_bridge_measures_the_protected_patch(rust_repo, monkeypatch):
    v, sent = _bridge(rust_repo, monkeypatch)
    patch = _diff("src/lib.rs", LIB, FIXED.replace("    }\n}\n", NEW_TEST))
    want, found = infile.protect(str(rust_repo), patch, for_path)
    r = v(patch, ["t"])
    assert sent["patch.diff"] == want == _diff("src/lib.rs", LIB, FIXED)
    assert r.touched_tests == ["src/lib.rs"] and r.tests_restored
    assert v.last_measured == {"patch_sha256": _sha(want), "protected": found}
    assert v.protect(patch) == (want, found)


def test_the_bridge_sends_an_unprotected_patch_unchanged(rust_repo, monkeypatch):
    v, sent = _bridge(rust_repo, monkeypatch)
    patch = _diff("src/lib.rs", LIB, FIXED)
    r = v(patch, ["t"])
    assert sent["patch.diff"] == patch and r.touched_tests == [] and not r.tests_restored
    assert v.last_measured == {"patch_sha256": _sha(patch), "protected": []}


def test_the_bridge_check_gets_the_protected_patch(rust_repo, monkeypatch):
    v = ContainerVerifier.__new__(ContainerVerifier)  # no docker: _run is replaced below
    v.repo = str(rust_repo)
    sent: dict = {}

    def fake_run(module, args, files, marker):
        sent.update(files, module=module)
        return {"status": "pass", "checks": [], "detail": ""}

    monkeypatch.setattr(v, "_run", fake_run)
    patch = _diff("src/lib.rs", LIB, FIXED.replace("    }\n}\n", NEW_TEST))
    want, found = infile.protect(str(rust_repo), patch, for_path)
    assert v.check(patch)["status"] == "pass"
    assert sent["module"] == "pca.sandbox.check_cli"
    assert sent["patch.diff"] == want == _diff("src/lib.rs", LIB, FIXED)
    assert v.last_measured == {"patch_sha256": _sha(want), "protected": found}


class _Verifier:
    def __init__(self):
        self.calls: list[str | None] = []

    def __call__(self, patch, selector):
        self.calls.append(patch)
        if patch:
            return Report(status="pass", applied=True, passed=1, total=1, fraction=1.0)
        return Report(status="fail", applied=True, failed=1, total=1)


def _scripted_loop(monkeypatch, patch, after):
    ctx = SimpleNamespace(seeded=True, chosen=[], text="", tokens=0, detail="", to_dict=dict)
    monkeypatch.setattr(loop, "enabled", lambda name: False)
    monkeypatch.setattr(loop, "index", lambda repo, overlay: None)
    monkeypatch.setattr(loop, "build_context", lambda *a, **k: ctx)
    monkeypatch.setattr(loop, "build_patch", lambda *a, **k: PatchResult(
        ok=True, patch=patch, files=["src/lib.rs"], spans=[1], preimages={"src/lib.rs": _sha(LIB)},
        after={"src/lib.rs": after}))


def test_the_loop_verifies_stores_and_promotes_the_protected_patch(rust_repo, tmp_path, monkeypatch):
    new = FIXED.replace("    }\n}\n", NEW_TEST)
    patch = _diff("src/lib.rs", LIB, new)
    want, found = infile.protect(str(rust_repo), patch, for_path)
    _scripted_loop(monkeypatch, patch, new)
    v, run = _Verifier(), tmp_path / "run"
    r = loop.fix(str(rust_repo), ["t"], lambda prompt, n: "answer", v, str(run), max_attempts=1)
    assert r.status == "fixed" and r.final_patch == want
    assert v.calls == [None, want]
    assert (run / "final.diff").read_text() == want
    assert json.loads((run / "final.json").read_text())["patch_sha256"] == _sha(want)
    assert (run / "attempt-01" / "patch.diff").read_text() == want
    assert r.attempts[0].protected == found and r.attempts[0].patch_sha == _sha(want)[:16]


def test_the_loop_refuses_a_patch_of_only_test_code(rust_repo, tmp_path, monkeypatch):
    new = LIB.replace("assert_eq!(f(), 1)", "assert_eq!(f(), 2)")
    _scripted_loop(monkeypatch, _diff("src/lib.rs", LIB, new), new)
    v = _Verifier()
    r = loop.fix(str(rust_repo), ["t"], lambda prompt, n: "answer", v, str(tmp_path / "run"), max_attempts=1)
    assert r.status == "exhausted" and v.calls == [None]
    assert r.attempts[0].status == "refused" and r.attempts[0].detail.startswith("the patch changed only test code")
    assert r.attempts[0].protected


P34_ORIG = ("fn a() -> i32 {\n    1\n}\n#[cfg(test)]\nmod tests {\n    #[test]\n"
            "    fn t() { assert_eq!(super::b(), 4); }\n}\nfn b() -> i32 {\n    3\n}\n")


def _lib_repo(tmp_path, text):
    (tmp_path / "Cargo.toml").write_text('[package]\nname = "x"\nversion = "0.1.0"\n')
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "lib.rs").write_text(text)
    return tmp_path


def test_a_production_line_after_a_deleted_test_module_keeps_its_change_in_place(tmp_path):
    """P34: one changed group deletes the test module and changes the next line, fn b's signature. The
    module comes back in place and the new signature follows it; before, the signature line vanished."""
    repo = _lib_repo(tmp_path, P34_ORIG)
    assert rust_test_ranges(P34_ORIG) == [(4, 8)]
    want = P34_ORIG.replace("fn b() -> i32 {", "fn b() -> i64 {")
    got = infile.protect_texts(str(repo), _diff("src/lib.rs", P34_ORIG, "fn a() -> i32 {\n    1\n}\nfn b() -> i64 {\n"
                                                "    3\n}\n"), for_path)
    assert got.findings == ["protected in-file tests in src/lib.rs: lines 4-8 kept as in the repository"]
    assert got.texts["src/lib.rs"] == want
    assert _apply(repo, got.patch) == want


def test_a_kept_line_that_switches_the_restored_tests_off_keeps_the_group_as_in_the_repository(tmp_path):
    """P34's guard: replacing `#[cfg(test)]` by `#[cfg(not(test))]` would leave both attributes on the
    restored module, which then never compiles under test. The protected file must hold every original
    test range line for line, so that group stays as in the repository."""
    repo = _lib_repo(tmp_path, P34_ORIG)
    new = P34_ORIG.replace("#[cfg(test)]\n", "#[cfg(not(test))]\n")
    got = infile.protect_texts(str(repo), _diff("src/lib.rs", P34_ORIG, new), for_path)
    assert got.findings == ["protected in-file tests in src/lib.rs: lines 4-8 kept as in the repository"]
    assert got.texts["src/lib.rs"] == P34_ORIG and "not(test)" not in got.patch


def test_a_form_feed_in_an_added_line_keeps_the_test_protection_on(tmp_path):
    """P35: git splits a patch on "\\n" only, str.splitlines also at a form feed. The hunks then stopped
    matching, and the section, its test edit included, went through unprotected."""
    orig = ("pub fn b() -> i32 {\n    3\n}\n#[cfg(test)]\nmod tests {\n    #[test]\n"
            "    fn t() { assert_eq!(super::b(), 4); }\n}\n")
    repo = _lib_repo(tmp_path, orig)
    patch = ("--- a/src/lib.rs\n+++ b/src/lib.rs\n@@ -1,8 +1,8 @@\n"
             " pub fn b() -> i32 {\n-    3\n+    4 // \x0c page\n }\n #[cfg(test)]\n mod tests {\n     #[test]\n"
             "-    fn t() { assert_eq!(super::b(), 4); }\n+    fn t() { assert_eq!(super::b(), 999); }\n }\n")
    out, findings = infile.protect(str(repo), patch, for_path)
    assert findings and "999" not in out
    assert _apply(repo, out) == orig.replace("    3\n", "    4 // \x0c page\n")
