"""The harvester: diff parsing, generated files, and a full harvest of a throwaway git repository."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from pca.eval import labelled as L
from pca.sandbox.verify import Failure, Report

DIFF = """\
diff --git a/src/pkg/mod.py b/src/pkg/mod.py
--- a/src/pkg/mod.py
+++ b/src/pkg/mod.py
@@ -2,4 +2,5 @@ def f(x):
     a = 1
-    b = 2
+    b = 3
+    c = 4
     return a + b
@@ -10,2 +11,3 @@ def g():
     return 0
+    # unreachable
"""


def test_parse_patch_finds_every_hunk_and_its_original_lines():
    hunks = L.parse_patch(DIFF)
    assert [(h.path, h.old_start, h.old_count) for h in hunks] == [("src/pkg/mod.py", 2, 4), ("src/pkg/mod.py", 10, 2)]
    deleted, inserted = hunks[0].ops()
    assert deleted == [3]  # "b = 2" is original line 3
    assert inserted == {3: ["    b = 3", "    c = 4"]}
    deleted, inserted = hunks[1].ops()
    assert deleted == [] and inserted == {10: ["    # unreachable"]}


@pytest.mark.parametrize("describe,want", [
    ("4.16.0-20-g14965a7", "4.16.1.dev20"),
    ("v1.2.3-0-gabcdef0", "1.2.4.dev0"),
    ("", "0.0.0.dev0"),
    ("nonsense", "0.0.0.dev0"),
])
def test_dev_version_follows_guess_next_dev(describe, want):
    assert L.dev_version(describe)[0] == want


# -- a throwaway repository with a real history -------------------------------------------------

BUGGY = "def double(x):\n    return x + x + 1\n"
FIXED = "def double(x):\n    return x + x\n"
OLD_TEST = "from pkg.mod import double\n\n\ndef test_zero_is_fine():\n    assert isinstance(double(0), int)\n"
NEW_TEST = OLD_TEST + "\n\ndef test_double():\n    assert double(2) == 4\n"
PYPROJECT = '[project]\nname = "pkg"\ndynamic = ["version"]\n[tool.hatch.build.hooks.vcs]\nversion-file = "src/pkg/_version.py"\n'


def sh(repo: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True).stdout


@pytest.fixture
def upstream(tmp_path, monkeypatch):
    for k, v in {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid",
                 "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid"}.items():
        monkeypatch.setenv(k, v)
    repo = tmp_path / "upstream"
    (repo / "src" / "pkg").mkdir(parents=True)
    (repo / "tests").mkdir()
    sh(tmp_path, "init", "-q", str(repo))
    (repo / "pyproject.toml").write_text(PYPROJECT)
    (repo / "src" / "pkg" / "__init__.py").write_text("")
    (repo / "src" / "pkg" / "mod.py").write_text(BUGGY)
    (repo / "tests" / "test_mod.py").write_text(OLD_TEST)
    sh(repo, "add", "-A")
    sh(repo, "commit", "-q", "-m", "start")
    sh(repo, "tag", "v1.0.0")
    (repo / "src" / "pkg" / "mod.py").write_text(FIXED)
    (repo / "tests" / "test_mod.py").write_text(NEW_TEST)
    sh(repo, "commit", "-q", "-am", "Fix double() adding one (#7)")
    (repo / "README.md").write_text("docs\n")
    (repo / "tests" / "test_mod.py").write_text(NEW_TEST + "\n# comment\n")
    sh(repo, "add", "-A")
    sh(repo, "commit", "-q", "-m", "Docs and a test comment")
    return repo


class FakeVerify:
    """Behaves like the sandbox for this repository: test_double fails unless the fix is applied."""

    def __init__(self, dest):
        self.dest = Path(dest)
        self.calls = []

    def __call__(self, patch, selector):
        self.calls.append((patch, selector))
        fixed = bool(patch) and "+    return x + x\n" in patch
        failing = [] if fixed else [Failure("tests.test_mod::test_double", "failure", "assert 5 == 4",
                                            "tests/test_mod.py:9: in test_double\nE   assert 5 == 4")]
        return Report(status="fail" if failing else "pass", applied=True, passed=2 - len(failing),
                      failed=len(failing), total=2, failures=failing)


def test_harvest_turns_a_fix_commit_into_a_validated_item(upstream, tmp_path):
    fix = sh(upstream, "rev-parse", "HEAD~1").strip()
    item = L.harvest(upstream, fix, tmp_path / "work", FakeVerify, repo="me/pkg", url="https://example.invalid/pkg",
                     licence="MIT")
    assert isinstance(item, L.Item), item
    assert item.id == f"pkg-{fix[:7]}" and item.title == "Fix double() adding one (#7)"
    assert item.src_files == ["src/pkg/mod.py"] and item.test_files == ["tests/test_mod.py"]
    assert item.fail_to_pass == ["tests.test_mod::test_double"]
    assert item.selector == ["tests/test_mod.py::test_double"]
    assert "+    return x + x" in item.src_patch and "test_double" in item.test_patch
    assert item.baseline_failures[0]["test"] == "tests.test_mod::test_double"
    # The checkout is the parent plus only the new test, with the generated file written.
    dest = tmp_path / "work" / item.id
    assert (dest / "src" / "pkg" / "mod.py").read_text() == BUGGY
    assert "def test_double" in (dest / "tests" / "test_mod.py").read_text()
    assert item.generated == ["src/pkg/_version.py"]
    assert "1.0.1.dev0" in (dest / "src" / "pkg" / "_version.py").read_text()


def test_a_commit_without_a_source_change_is_skipped_with_a_reason(upstream, tmp_path):
    head = sh(upstream, "rev-parse", "HEAD").strip()
    r = L.harvest(upstream, head, tmp_path / "work", FakeVerify, repo="me/pkg", url="u", licence="MIT")
    assert isinstance(r, L.Skip) and "source change" in r.reason


def test_tests_that_pass_before_the_fix_are_not_an_item(upstream, tmp_path):
    class AlwaysPass(FakeVerify):
        def __call__(self, patch, selector):
            return Report(status="pass", applied=True, passed=2, total=2)
    fix = sh(upstream, "rev-parse", "HEAD~1").strip()
    r = L.harvest(upstream, fix, tmp_path / "work", AlwaysPass, repo="me/pkg", url="u", licence="MIT")
    assert isinstance(r, L.Skip) and "do not fail before" in r.reason


def test_items_round_trip_through_their_files(upstream, tmp_path):
    fix = sh(upstream, "rev-parse", "HEAD~1").strip()
    item = L.harvest(upstream, fix, tmp_path / "work", FakeVerify, repo="me/pkg", url="u", licence="MIT")
    p = L.save(item, tmp_path / "data")
    assert L.Item.load(p) == item and L.load_all(tmp_path / "data", split="dev") == [item]
    # A missing checkout is re-created from the item file alone.
    dest = L.ensure_checkout(item, upstream, tmp_path / "again")
    assert (dest / "src" / "pkg" / "mod.py").read_text() == BUGGY


SRC = '''"""Module doc."""


def f(x):
    """Doc line one.

    Doc line three.
    """
    # a comment
    return x
'''


def test_docstring_lines_cover_module_and_function_docstrings():
    doc = L.docstring_lines(SRC)
    assert 1 in doc and {5, 6, 7, 8} <= doc and 10 not in doc


def test_required_changes_leave_out_docs_comments_and_blank_lines():
    doc = L.docstring_lines(SRC)
    # Change a doc line, a comment, a blank line -- and one real code line.
    h = L.Hunk("m.py", 5, 6, 5, 6, ["-    \"\"\"Doc line one.", "+    \"\"\"Doc line 1.", " ", " ", "     \"\"\"",
                                   "-    # a comment", "+    # a better comment", "-    return x", "+    return x + 1"])
    deleted, inserts = h.required(doc)
    assert deleted == [10] and inserts == [10]  # only `return x`, and its replacement
    only_docs = L.Hunk("m.py", 5, 1, 5, 1, ["-    \"\"\"Doc line one.", "+    \"\"\"Doc line 1."])
    assert only_docs.required(doc) == ([], [])


def test_a_docstring_is_optional_only_while_its_function_survives():
    src = 'def f():\n    """Doc."""\n    return 1\n\n\ndef g():\n    """Other."""\n    return 2\n'
    assert L.optional_doc_lines(src, src) == {2, 7}
    without_g = 'def f():\n    """Doc."""\n    return 1\n'
    assert L.optional_doc_lines(src, without_g) == {2}  # g is deleted: its docstring goes as code removal
    # A signature change deletes and re-inserts the def LINE, but the function survives (ffdf407):
    new_sig = src.replace("def g():", "def g(x=None):")
    assert L.optional_doc_lines(src, new_sig) == {2, 7}


def _hunk(path: str, added: str) -> L.Hunk:
    return L.Hunk(path, 1, 1, 1, 2, [" x", "+" + added])


def test_trivial_lines_follow_each_languages_comment_form():
    from pca.lang import for_name as get_adapter
    ts, rs, py = get_adapter("typescript"), get_adapter("rust"), get_adapter("python")
    assert _hunk("a.ts", "#count = 0;").required(set(), ts.line_comment)[1] == [1]
    assert _hunk("a.rs", "#[derive(Debug)]").required(set(), rs.line_comment)[1] == [1]
    assert _hunk("a.ts", "// note").required(set(), ts.line_comment) == ([], [])
    assert _hunk("a.rs", "/// note").required(set(), rs.line_comment) == ([], [])
    assert _hunk("a.py", "# note").required(set(), py.line_comment) == ([], [])
    assert _hunk("a.py", "# note").required(set()) == ([], [])
