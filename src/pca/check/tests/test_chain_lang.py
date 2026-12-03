"""The edit path and the check chain through the language adapter, with a fake TypeScript adapter."""

import difflib
import re
import sys
import types

import pytest

import pca.lang
from pca.agent import edits
from pca.agent.edits import build_patch
from pca.check import chain
from pca.check.chain import Issue, run_static, tamper_findings
from pca.context.spans import Chosen, Span
from pca.lang import Adapter, UnsupportedLanguage

SPEC = 'it("adds", () => {\n  expect(add(1, 2)).toBe(3);\n});\n'


class FakeTS(Adapter):
    name = "typescript"
    extensions = (".ts",)
    skip_marks = ("it.skip(", "test.skip(")
    assert_starts = ("expect(",)

    def is_test_path(self, rel: str) -> bool:
        return rel.endswith((".test.ts", ".spec.ts"))

    def test_name(self, line: str) -> str | None:
        m = re.match(r'\s*(?:it|test)\("([^"]+)"', line)
        return m.group(1) if m else None


class FakeTSWithSyntax(FakeTS):
    syntax_module = "pca_fake_ts_syntax"


@pytest.fixture
def fake_ts(monkeypatch):
    """Registers FakeTS as "typescript"; package.json at a repo root then makes it the repo's adapter."""
    a = FakeTS()
    monkeypatch.setitem(pca.lang.REGISTRY, "typescript", a)
    return a


@pytest.fixture
def fake_ts_syntax(monkeypatch):
    """FakeTSWithSyntax plus its stub syntax module; `calls` records each syntax_error (src, path)."""
    calls = []
    mod = types.ModuleType("pca_fake_ts_syntax")
    mod.syntax_error = lambda src, path="": (calls.append((src, path)), "line 2" if "bad" in src else "")[1]
    mod.defined_name = lambda code, path="": ""
    mod.defines = lambda code, name, path="": False
    mod.restore_docstring = lambda code, original, path="": None
    monkeypatch.setitem(sys.modules, "pca_fake_ts_syntax", mod)
    monkeypatch.setitem(pca.lang.REGISTRY, "typescript", FakeTSWithSyntax())
    return calls


def _diff(path, old, new):
    return "".join(difflib.unified_diff(old.splitlines(True), new.splitlines(True), f"a/{path}", f"b/{path}"))


def _repo(root, files):
    for rel, text in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
    return str(root)


def _chosen(path, text):
    n = text.count("\n")
    span = Span(path=path, kind="function", name="f", start=1, end=n, text=text)
    return Chosen(span=span, score=1, why="test", text=text, start=1, end=n, tokens=1)


def test_python_skip_mark_unchanged():
    d = _diff("tests/test_m.py", "def test_a():\n    pass\n", "def test_a():\n    pass\n@pytest.mark.skip\n")
    assert tamper_findings(d) == ["added skip/xfail in tests/test_m.py: @pytest.mark.skip"]


def test_ts_skip_mark_from_adapter(fake_ts):
    d = _diff("a.test.ts", SPEC, SPEC + 'it.skip("subtracts", () => {});\n')
    assert tamper_findings(d) == ['added skip/xfail in a.test.ts: it.skip("subtracts", () => {});']


def test_marks_follow_the_file_language(fake_ts):
    assert tamper_findings(_diff("a.test.ts", SPEC, SPEC + "@pytest.mark.skip\n")) == []
    assert tamper_findings(_diff("tests/test_m.py", "x = 1\n", 'x = 1\nit.skip("a", () => {});\n')) == []


def test_ts_deleted_test_named_by_adapter(fake_ts):
    assert tamper_findings(_diff("src/a.spec.ts", SPEC, "")) == [
        "removed assertion in src/a.spec.ts: expect(add(1, 2)).toBe(3);",
        "deleted test adds in src/a.spec.ts",
    ]


def test_ts_non_test_file_ignored(fake_ts):
    assert tamper_findings(_diff("src/a.ts", "x\n", 'x\nit.skip("a", () => {});\n')) == []


def test_unclaimed_test_path_judged_as_python():
    assert tamper_findings(_diff("tests/fixtures/data.txt", "assert x == 1\n", "")) == [
        "removed assertion in tests/fixtures/data.txt: assert x == 1"
    ]
    d = "--- a/tests/data.json\n+++ /dev/null\n@@ -1 +0,0 @@\n-{}\n"
    assert tamper_findings(d) == ["deleted test file tests/data.json"]


def test_run_static_parse_line_unchanged():
    r = run_static({"a.py": "x = 1\n\ndef f(:\n"})
    assert r.issues == [Issue("a.py", 3, "parse", "syntax error")]
    assert not r.ok


def test_run_static_unclaimed_file_skipped():
    r = run_static({"notes.xyz": "def f(:\n"})
    assert r.ok
    assert r.issues == []
    assert "notes.xyz: no language adapter claims it; static checks skipped" in r.notes


def test_run_static_other_language_no_python_checks(fake_ts, monkeypatch):
    def boom(*a, **k):
        raise AssertionError("python-only check ran")

    monkeypatch.setattr(chain, "_ruff_issues", boom)
    monkeypatch.setattr(chain, "type_issues", boom)
    r = run_static({"a.ts": "def f(:\n"}, before={"a.ts": ""}, types=True)
    assert r.ok
    assert r.issues == []


def test_run_static_parse_via_adapter_syntax(fake_ts_syntax):
    r = run_static({"a.ts": "ok\nbad\n"})
    assert r.issues == [Issue("a.ts", 2, "parse", "syntax error")]
    assert fake_ts_syntax == [("ok\nbad\n", "a.ts")]


def test_unknown_extension_no_syntax_check(tmp_path):
    repo = _repo(tmp_path, {"notes/a.xyz": "hello\n"})
    pr = build_patch(repo, [_chosen("notes/a.xyz", "hello\n")], [(1, "def f(:")])
    assert pr.ok
    assert pr.files == ["notes/a.xyz"]
    assert pr.after["notes/a.xyz"] == "def f(:\n"


def test_python_file_still_checked(tmp_path):
    repo = _repo(tmp_path, {"notes/a.py": "x = 1\n"})
    pr = build_patch(repo, [_chosen("notes/a.py", "x = 1\n")], [(1, "def f(:")])
    assert not pr.ok
    assert "the edited notes/a.py does not parse (line " in pr.detail
    assert pr.detail.endswith("keeping valid Python.")


def test_spec_ts_edit_refused_as_test(fake_ts, tmp_path):
    repo = _repo(tmp_path, {"package.json": "{}", "src/a.spec.ts": SPEC})
    pr = build_patch(repo, [_chosen("src/a.spec.ts", SPEC)], [(1, 'it("adds", () => {});')])
    assert not pr.ok
    assert pr.detail == "EDIT 1: span [01] is in a test file. Tests are the oracle; fix the code under test."


def test_other_language_syntax_through_adapter(fake_ts_syntax, tmp_path):
    repo = _repo(tmp_path, {"package.json": "{}", "src/a.ts": "ok\n"})
    pr = build_patch(repo, [_chosen("src/a.ts", "ok\n")], [(1, "ok\nbad")])
    assert not pr.ok
    assert pr.detail == (
        "the edited src/a.ts does not parse (line 2). Rewrite the whole span, keeping valid typescript syntax."
    )
    assert ("ok\nbad\n", "src/a.ts") in fake_ts_syntax


def test_create_follows_repo_language(fake_ts, tmp_path):
    repo = _repo(tmp_path, {"package.json": "{}"})
    pr = build_patch(repo, [], [], creates=[("src/b.ts", "export const b = 1;")])
    assert pr.ok
    assert pr.files == ["src/b.ts"]
    assert pr.after["src/b.ts"] == "export const b = 1;\n"
    pr = build_patch(repo, [], [], creates=[("notes.md", "# notes")])
    assert not pr.ok
    assert pr.detail == "CREATE notes.md: must be a typescript source file."


def test_unsupported_repo_edits_by_python_rules(monkeypatch, tmp_path):
    def raiser(repo, override=None):
        raise UnsupportedLanguage("rust")

    monkeypatch.setattr(edits, "for_repo", raiser)
    repo = _repo(tmp_path, {"tests/test_m.py": "x = 1\n"})
    pr = build_patch(repo, [_chosen("tests/test_m.py", "x = 1\n")], [(1, "x = 2")])
    assert not pr.ok
    assert "is in a test file" in pr.detail
