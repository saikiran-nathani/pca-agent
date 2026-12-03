"""T20: harvesting any adapter's fix commits into a labelled set (D5, D42, D45, D46)."""

from __future__ import annotations

import argparse
import json
import subprocess
from dataclasses import asdict
from pathlib import Path
from typing import ClassVar

import pytest

from pca.eval import commands as C
from pca.eval import labelled as L
from pca.lang import Adapter, for_name
from pca.sandbox.verify import Failure, Report

GIT_ENV = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid",
           "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid"}


def sh(repo: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True).stdout


def commit_files(repo: Path, msg: str, files: dict[str, str]) -> str:
    for rel, text in files.items():
        (repo / rel).parent.mkdir(parents=True, exist_ok=True)
        (repo / rel).write_text(text)
    sh(repo, "add", "-A")
    sh(repo, "commit", "-q", "-m", msg)
    return sh(repo, "rev-parse", "HEAD").strip()


def new_repo(tmp_path: Path, monkeypatch, name: str) -> Path:
    for k, v in GIT_ENV.items():
        monkeypatch.setenv(k, v)
    repo = tmp_path / name
    repo.mkdir()
    sh(tmp_path, "init", "-q", "-b", "main", str(repo))
    return repo


class FakeLang(Adapter):
    name = "fake"
    extensions = (".fk",)

    def is_test_path(self, rel):
        return rel.startswith("tests/")

    def nodeid(self, report_name, repo):
        return report_name


class RustLike(FakeLang):
    name = "rust"
    extensions = (".rs",)
    syntax_module = "pca.lang.rust_syntax"  # the real tree-sitter-rust test_ranges


def fake_report(rows: list[tuple[str, bool]], skipped: int = 0) -> Report:
    failing = [Failure(t, "failure", "assertion failed", f"{t} failed") for t, ok in rows if not ok]
    passed = len(rows) - len(failing)
    status = "fail" if failing else ("pass" if rows or skipped else "no_tests")
    return Report(status=status, applied=True, passed=passed, failed=len(failing), skipped=skipped,
                  total=len(rows) + skipped, failures=failing)


# ---------------------------------------------------------------------------- the fake language

class CalcRun:
    def __init__(self, dest):
        self.dest = Path(dest)

    def __call__(self, patch, selector):
        src = (self.dest / "src" / "calc.fk").read_text()
        for ln in (patch or "").splitlines():
            if ln.startswith("-") and not ln.startswith("---"):
                src = src.replace(ln[1:] + "\n", "", 1)
            elif ln.startswith("+") and not ln.startswith("+++"):
                src += ln[1:] + "\n"
        rows = []
        for ln in (self.dest / "tests" / "calc_test.fk").read_text().splitlines():
            _, name, _, token = ln.split(" ", 3)
            tid = f"tests/calc_test.fk::{name}"
            if not selector or tid in selector or "tests/calc_test.fk" in selector:
                rows.append((tid, token in src))
        return fake_report(rows)


@pytest.fixture
def calc(tmp_path, monkeypatch):
    repo = new_repo(tmp_path, monkeypatch, "calc")
    t1 = "test zero needs add\ntest add needs exact\n"
    t2 = t1 + "test still needs exact\n"
    t3 = t2 + "test sub needs never\n"
    commit_files(repo, "start", {"src/calc.fk": "add = plus_one\n", "tests/calc_test.fk": "test zero needs add\n"})
    c1 = commit_files(repo, "Fix add", {"src/calc.fk": "add = exact\n", "tests/calc_test.fk": t1})
    c2 = commit_files(repo, "Refactor", {"src/calc.fk": "add = exact\n# tidy\n", "tests/calc_test.fk": t2})
    c3 = commit_files(repo, "Broken feature",
                      {"src/calc.fk": "add = exact\n# tidy\nsub = minus\n", "tests/calc_test.fk": t3})
    commit_files(repo, "Docs", {"README.md": "docs\n"})
    return repo, c1, c2, c3


def _calc_run(calc, tmp_path, monkeypatch):
    repo = calc[0]
    monkeypatch.setattr(L, "for_repo", lambda repo, override=None: FakeLang())
    monkeypatch.setattr(L, "dependency_key", lambda dest, lang: "")
    monkeypatch.setattr(C, "_verifier_factory", lambda build_env: CalcRun)
    monkeypatch.setattr(L, "DATA_ROOT", tmp_path / "data")
    ns = argparse.Namespace(commits=[], upstream=str(repo), repo="me/calc", url="", licence="MIT",
                            since="2000-01-01", split="dev", build_env=False, workdir=str(tmp_path / "work"),
                            set="v2-fake")
    return C.cmd_harvest(ns, print)


def test_fake_adapter_harvest_keeps_only_the_fail_to_pass_commit(calc, tmp_path, monkeypatch):
    _repo, c1, c2, c3 = calc
    d, code = _calc_run(calc, tmp_path, monkeypatch)
    assert code == 0
    assert [i["id"] for i in d["items"]] == [f"calc-{c1[:7]}"]
    assert d["scanned"] == 5 and d["candidates"] == 3 and d["tried"] == 3
    reasons = {s["commit"]: s["reason"] for s in d["skips"]}
    assert "no test goes from failing to passing" in reasons[c3[:7]]
    assert "do not fail before" in reasons[c2[:7]]
    assert d["set"] == "v2-fake"
    assert d["data_dir"] == str(tmp_path / "data" / "v2-fake")
    assert isinstance(d["scan_s"], float) and d["verify_s"] >= 0
    text = C.render({**d, "eval_command": "harvest"})
    assert "timing" in text and "set v2-fake" in text


def test_items_carry_lang_and_load_by_set(calc, tmp_path, monkeypatch):
    _repo, c1, _c2, _c3 = calc
    _calc_run(calc, tmp_path, monkeypatch)
    items = L.load_all(set="v2-fake")
    assert len(items) == 1
    it = items[0]
    assert it.lang == "fake" and it.env_key == "" and it.dataset == "v2-fake"
    assert it.selector == ["tests/calc_test.fk::add"] and it.fail_to_pass == ["tests/calc_test.fk::add"]
    assert (tmp_path / "data" / "v2-fake" / f"calc-{c1[:7]}.json").is_file()


# ---------------------------------------------------------------------------- the python fixture

BUGGY = "def double(x):\n    return x + x + 1\n"
FIXED = "def double(x):\n    return x + x\n"
OLD_TEST = "from pkg.mod import double\n\n\ndef test_zero_is_fine():\n    assert isinstance(double(0), int)\n"
NEW_TEST = OLD_TEST + "\n\ndef test_double():\n    assert double(2) == 4\n"
PYPROJECT = ('[project]\nname = "pkg"\ndynamic = ["version"]\n[tool.hatch.build.hooks.vcs]\n'
             'version-file = "src/pkg/_version.py"\n')


@pytest.fixture
def pkg_upstream(tmp_path, monkeypatch):
    repo = new_repo(tmp_path, monkeypatch, "upstream")
    commit_files(repo, "start", {"pyproject.toml": PYPROJECT, "src/pkg/__init__.py": "",
                                 "src/pkg/mod.py": BUGGY, "tests/test_mod.py": OLD_TEST})
    commit_files(repo, "Fix double() adding one (#7)", {"src/pkg/mod.py": FIXED, "tests/test_mod.py": NEW_TEST})
    commit_files(repo, "Docs and a test comment", {"README.md": "docs\n", "tests/test_mod.py": NEW_TEST + "\n# c\n"})
    return repo


class FakeVerify:
    def __init__(self, dest):
        self.dest = Path(dest)

    def __call__(self, patch, selector):
        fixed = bool(patch) and "+    return x + x\n" in patch
        failing = [] if fixed else [Failure("tests.test_mod::test_double", "failure", "assert 5 == 4",
                                            "tests/test_mod.py:9: in test_double\nE   assert 5 == 4")]
        return Report(status="fail" if failing else "pass", applied=True, passed=2 - len(failing),
                      failed=len(failing), total=2, failures=failing)


class SuiteFake:
    """{junit id: (file, outcome on the parent, outcome on the fix)}; outcomes pass | fail | skip."""
    CASES: ClassVar[dict[str, tuple[str, str, str]]] = {
        "tests.test_mod::test_zero_is_fine": ("tests/test_mod.py", "pass", "pass"),
        "tests.test_mod::test_double": ("tests/test_mod.py", "fail", "pass"),
        "tests.test_mod::test_later": ("tests/test_mod.py", "skip", "skip"),
        "tests.test_other::test_other": ("tests/test_other.py", "pass", "pass"),
    }
    ghost: tuple[str, ...] = ()
    extra_skip = 0

    def __init__(self, dest):
        self.dest = Path(dest)

    def __call__(self, patch, selector):
        fixed = bool(patch)
        rows, skipped = [], 0
        for tid, (file, par, fix) in self.CASES.items():
            func = f"{file}::{tid.split('::', 1)[1]}"
            if selector and file not in selector and func not in selector:
                continue
            outcome = fix if fixed else par
            if outcome == "skip":
                skipped += 1
            else:
                rows.append((tid, outcome == "pass"))
        if any("::" in s for s in selector):
            rows += [(g, fixed) for g in self.ghost]
            skipped += self.extra_skip
        return fake_report(rows, skipped)


def _pkg(repo, tmp_path, verifier, **kw):
    fix = sh(repo, "rev-parse", "HEAD~1").strip()
    return L.harvest(repo, kw.pop("commit", fix), tmp_path / "work", verifier, repo="me/pkg", url="u",
                     licence="MIT", **kw)


def test_load_all_without_a_set_reads_v1(pkg_upstream, tmp_path, monkeypatch):
    assert L.DATA_DIR == L.DATA_ROOT / "v1" and str(L.DATA_DIR).endswith("data/labelled/v1")
    monkeypatch.setattr(L, "DATA_DIR", tmp_path / "v1")
    item = _pkg(pkg_upstream, tmp_path, FakeVerify)
    assert isinstance(item, L.Item), item
    p = L.save(item)
    assert p.parent == tmp_path / "v1"
    assert L.load_all() == [item]
    assert L.load_all(set="v1") == [item]
    assert item.lang == "python"


def test_set_names_are_validated():
    for n in ("../x", "", "a/b", ".hidden"):
        with pytest.raises(ValueError):
            L.set_dir(n)
    assert L.set_dir("v2-ts") == L.DATA_ROOT / "v2-ts"


def test_load_all_reads_the_named_set_dir(pkg_upstream, tmp_path, monkeypatch):
    item = _pkg(pkg_upstream, tmp_path, FakeVerify)
    assert isinstance(item, L.Item), item
    (tmp_path / "v2-ts").mkdir()
    (tmp_path / "v2-ts" / "x.json").write_text(item.to_json())
    monkeypatch.setattr(L, "DATA_ROOT", tmp_path)
    assert L.load_all(set="v2-ts") == [item]


def test_old_items_load_as_python_without_a_key(pkg_upstream, tmp_path):
    item = _pkg(pkg_upstream, tmp_path, FakeVerify)
    assert isinstance(item, L.Item), item
    raw = asdict(item)
    for k in ("lang", "env_key", "infile_tests"):
        del raw[k]
    p = tmp_path / "old.json"
    p.write_text(json.dumps(raw))
    old = L.Item.load(p)
    assert old.lang == "python" and old.env_key is None and old.infile_tests == []


def test_python_harvest_is_unchanged(pkg_upstream, tmp_path):
    fix = sh(pkg_upstream, "rev-parse", "HEAD~1").strip()
    parent = sh(pkg_upstream, "rev-parse", "HEAD~2").strip()
    item = _pkg(pkg_upstream, tmp_path, FakeVerify)
    assert isinstance(item, L.Item), item
    assert item.src_files == ["src/pkg/mod.py"] and item.test_files == ["tests/test_mod.py"]
    assert item.selector == ["tests/test_mod.py::test_double"]
    assert item.src_patch == sh(pkg_upstream, "diff", parent, fix, "--", "src/pkg/mod.py")
    assert item.test_patch == sh(pkg_upstream, "diff", parent, fix, "--", "tests/test_mod.py")
    assert item.infile_tests == [] and item.env_key == ""


def test_a_skipped_target_beside_a_passing_sibling_is_rejected(pkg_upstream, tmp_path):
    class SkipsOnFix(SuiteFake):
        CASES: ClassVar[dict[str, tuple[str, str, str]]] = {**SuiteFake.CASES, "tests.test_mod::test_double": ("tests/test_mod.py", "fail", "skip")}

    r = _pkg(pkg_upstream, tmp_path, SkipsOnFix)
    assert isinstance(r, L.Skip), r
    assert r.reason.startswith("target tests/test_mod.py::test_double")


def test_parity_with_sibling_skip_and_excluded_test_admits_the_item(pkg_upstream, tmp_path):
    r = _pkg(pkg_upstream, tmp_path, SuiteFake)
    assert isinstance(r, L.Item), r
    assert r.fail_to_pass == ["tests.test_mod::test_double"]
    assert r.selector == ["tests/test_mod.py::test_double"]


class Ghost(SuiteFake):
    ghost = ("tests.test_mod::test_ghost",)


class ExtraSkip(SuiteFake):
    extra_skip = 2


@pytest.mark.parametrize("verifier", [Ghost, ExtraSkip])
def test_parity_mismatch_rejects_the_item(pkg_upstream, tmp_path, verifier):
    r = _pkg(pkg_upstream, tmp_path, verifier)
    assert isinstance(r, L.Skip), r
    assert r.reason.startswith("parity:")


def test_dependency_input_change_is_rejected(pkg_upstream, tmp_path):
    c = commit_files(pkg_upstream, "Fix with a dependency change",
                     {"src/pkg/mod.py": FIXED + "# dep\n", "tests/test_mod.py": NEW_TEST + "\n# dep\n",
                      "pyproject.toml": PYPROJECT + "# dep\n"})

    def never(dest):
        raise AssertionError("no verifier may be built")

    r = _pkg(pkg_upstream, tmp_path, never, commit=c)
    assert isinstance(r, L.Skip), r
    assert "dependency inputs" in r.reason and "pyproject.toml" in r.reason


def test_dependency_inputs_by_language():
    assert L.dependency_inputs("rust", ["crates/a/Cargo.toml", "src/lib.rs", ".cargo/config.toml"]) == [
        "crates/a/Cargo.toml", ".cargo/config.toml"]
    assert L.dependency_inputs("python", ["requirements-dev.txt", "docs/requirements.txt", "src/a.py"]) == [
        "requirements-dev.txt"]
    assert L.dependency_inputs("typescript", ["pkg/package.json"]) == ["pkg/package.json"]
    assert L.dependency_inputs("typescript", [".yarnrc.yml", "src/.npmrc", ".yarn/patches/x.patch",
                                              "src/patches/a.ts", "src/a.ts"]) == [
        ".yarnrc.yml", ".yarn/patches/x.patch"]


def test_dependency_inputs_root_npmrc():
    assert L.dependency_inputs("typescript", [".npmrc", "src/a.ts"]) == [".npmrc"]
    assert L.dependency_inputs("typescript", ["sub/.npmrc", "src/a.ts"]) == []


# ---------------------------------------------------------------------------- rust, in-file tests

PARENT_LIB = ("pub fn double(x: i32) -> i32 {\n    x + x + 1\n}\n\n#[cfg(test)]\nmod tests {\n"
              "    use super::*;\n\n    #[test]\n    fn keeps_sign() {\n        assert!(double(1) > 0);\n"
              "    }\n}\n")
FIX_LIB = ("pub fn double(x: i32) -> i32 {\n    x * 2\n}\n\n#[cfg(test)]\nmod tests {\n"
           "    use super::*;\n\n    #[test]\n    fn keeps_sign() {\n        assert!(double(1) > 0);\n    }\n\n"
           "    #[test]\n    fn doubles_two() {\n        assert_eq!(double(2), 4);\n    }\n}\n")
PARENT_IT = "#[test]\nfn it_zero() {\n    assert!(demo::double(0) >= 0);\n}\n"
FIX_IT = PARENT_IT + "\n#[test]\nfn it_doubles() {\n    assert_eq!(demo::double(3), 6);\n}\n"


class FakeCargo:
    def __init__(self, dest):
        self.dest = Path(dest)

    def __call__(self, patch, selector):
        lib = (self.dest / "src" / "lib.rs").read_text()
        it = (self.dest / "tests" / "it.rs").read_text()
        fixed = bool(patch) and "+    x * 2" in patch
        cases = {"src/lib.rs::tests::keeps_sign": True, "tests/it.rs::it_zero": True}
        if "fn doubles_two" in lib:
            cases["src/lib.rs::tests::doubles_two"] = fixed
        if "fn it_doubles" in it:
            cases["tests/it.rs::it_doubles"] = fixed
        rows = [(k, ok) for k, ok in cases.items()
                if not selector or any(k == s or k.startswith(s + "::") for s in selector)]
        return fake_report(rows)


@pytest.fixture
def demo(tmp_path, monkeypatch):
    repo = new_repo(tmp_path, monkeypatch, "demo")
    commit_files(repo, "start", {
        "Cargo.toml": '[package]\nname = "demo"\nversion = "0.1.0"\nedition = "2021"\n',
        "src/lib.rs": PARENT_LIB, "tests/it.rs": PARENT_IT})
    c1 = commit_files(repo, "Fix double", {"src/lib.rs": FIX_LIB, "tests/it.rs": FIX_IT})
    return repo, c1


def test_in_file_unit_test_and_integration_target_are_both_harvested(demo, tmp_path):
    repo, c1 = demo
    item = L.harvest(repo, c1, tmp_path / "work", FakeCargo, repo="me/demo", url="u", licence="MIT",
                     adapter=RustLike(), dep_key=lambda d, lang: "k-test")
    assert isinstance(item, L.Item), item
    both = ["src/lib.rs::tests::doubles_two", "tests/it.rs::it_doubles"]
    assert item.fail_to_pass == both and item.selector == both
    assert item.src_files == ["src/lib.rs"] and item.test_files == ["tests/it.rs"]
    assert item.infile_tests == ["src/lib.rs"]
    assert "+    x * 2" in item.src_patch and "doubles_two" not in item.src_patch
    assert "doubles_two" in item.test_patch and "it_doubles" in item.test_patch
    assert "x * 2" not in item.test_patch
    dest = tmp_path / "work" / f"demo-{c1[:7]}"
    lib = (dest / "src" / "lib.rs").read_text()
    assert "x + x + 1" in lib and "fn doubles_two" in lib
    subprocess.run(["git", "-C", str(dest), "apply", "-"], input=item.src_patch, text=True, check=True)
    assert (dest / "src" / "lib.rs").read_text() == FIX_LIB
    assert item.lang == "rust" and item.env_key == "k-test"


def test_in_file_tests_in_a_created_file_are_skipped(demo, tmp_path):
    repo, _c1 = demo
    extra = ("pub fn one() -> i32 { 1 }\n\n#[cfg(test)]\nmod tests {\n    #[test]\n    fn one_is_one() {\n"
             "        assert_eq!(super::one(), 1);\n    }\n}\n")
    c2 = commit_files(repo, "Add extra", {"src/extra.rs": extra, "src/lib.rs": FIX_LIB + "\npub mod extra;\n"})
    r = L.harvest(repo, c2, tmp_path / "work", FakeCargo, repo="me/demo", url="u", licence="MIT",
                  adapter=RustLike(), dep_key=lambda d, lang: "k")
    assert isinstance(r, L.Skip), r
    assert "creates or deletes" in r.reason


# ---------------------------------------------------------------------------- the scan

def fast_history(repo: Path, n: int) -> None:
    parts = []
    for i in range(n):
        msg, body = f"c{i}\n", f"x = {i}\n"
        parts.append(f"commit refs/heads/main\ncommitter t <t@example.invalid> {1767225600 + i} +0000\n"
                     f"data {len(msg)}\n{msg}M 100644 inline src/f{i % 50}.py\ndata {len(body)}\n{body}")
        if i % 2:
            parts.append(f"M 100644 inline tests/test_f{i % 50}.py\ndata {len(body)}\n{body}")
        parts.append("\n")
    subprocess.run(["git", "-C", str(repo), "fast-import", "--quiet"], input="".join(parts).encode(),
                   check=True, capture_output=True)


def test_scan_is_one_git_call_and_fast_at_2000_commits(tmp_path, monkeypatch):
    repo = new_repo(tmp_path, monkeypatch, "big")
    fast_history(repo, 2000)
    calls = []
    real = L.git

    def counting(*a, **kw):
        calls.append(a)
        return real(*a, **kw)

    monkeypatch.setattr(L, "git", counting)
    found = L.scan(repo, for_name("python"), since="2000-01-01")
    assert len(calls) == 1
    assert found.scanned == 2000 and len(found.commits) == 1000
    assert found.scan_s < 30.0


# ---------------------------------------------------------------------------- doc helpers

SRC = '''"""Module doc."""


def f(x):
    """Doc line one.

    Doc line three.
    """
    # a comment
    return x
'''


def test_python_doc_helpers_are_unchanged_through_the_adapter():
    py = for_name("python")
    assert L.docstring_owners(SRC, py) == L.docstring_owners(SRC)
    assert L.defined_names(SRC, py) == L.defined_names(SRC)
    src = 'def f():\n    """Doc."""\n    return 1\n\n\ndef g():\n    """Other."""\n    return 2\n'
    without_g = 'def f():\n    """Doc."""\n    return 1\n'
    assert L.optional_doc_lines(src, without_g, py) == {2}
    assert L.docstring_owners(SRC, FakeLang()) == {} and L.defined_names(SRC, FakeLang()) == set()


def test_kinds_leave_out_what_the_sandbox_copy_drops():
    """A fix commit that also rebuilds committed output (Fuse's dist/*.cjs) kept those files in its source
    patch, which then never applied: the sandbox copy drops the adapter's ignored directories (2026-12-02)."""
    ts = for_name("typescript")
    src, tests = L._kinds(ts, ["src/core.ts", "dist/fuse.cjs", "packages/a/dist/x.mjs", "build/b.js",
                               "test/core.test.ts", "coverage/c.js", "src/distance.ts", "dist/a.test.ts"])
    assert src == ["src/core.ts", "src/distance.ts"]
    assert tests == ["test/core.test.ts"]
