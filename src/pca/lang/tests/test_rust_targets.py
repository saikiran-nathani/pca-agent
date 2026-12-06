"""Phase 8 T31: the Rust adapter selects the cargo target owning any file, in the root package or a
workspace member. Fixture trees and canned cargo output only; no test here starts cargo."""

from __future__ import annotations

import json
import shlex
from pathlib import Path

import pytest

import pca.lang.rust as rs
from pca.lang.rust import RUST

CARGO = "cargo test --offline --frozen --no-fail-fast"
ZERO = {"total": 0, "failed": 0, "errored": 0, "skipped": 0, "passed": 0}

MEASURED = """\
     Running unittests src/lib.rs (/tmp/t/debug/build/alpha/394a3d8aeb75efac/out/alpha-394a3d8aeb75efac)
test tests::unit ... ok
test result: ok. 1 passed; 0 failed; 0 ignored; 0 measured; 0 filtered out; finished in 0.00s
     Running tests/suite/main.rs (/tmp/t/debug/build/alpha/f6755ed6a1998837/out/suite-f6755ed6a1998837)
test top ... ok
test more::deep ... FAILED
thread 'more::deep' (107) panicked at crates/alpha/tests/suite/more.rs:2:13:
test result: FAILED. 1 passed; 1 failed; 0 ignored; 0 measured; 0 filtered out; finished in 0.00s
"""
# The same run in the older target/debug/deps layout.
MEASURED_OLD = MEASURED.replace(
    "/tmp/t/debug/build/alpha/394a3d8aeb75efac/out/alpha-394a3d8aeb75efac",
    "target/debug/deps/alpha-394a3d8aeb75efac",
).replace(
    "/tmp/t/debug/build/alpha/f6755ed6a1998837/out/suite-f6755ed6a1998837",
    "target/debug/deps/suite-f6755ed6a1998837",
)

TESTSUITE = """\
     Running tests/testsuite/main.rs (target/debug/deps/testsuite-0a1b2c3d4e5f6a7b)

running 2 tests
test env::case ... ok
test other::case ... ok

test result: ok. 2 passed; 0 failed; 0 ignored; 0 measured; 0 filtered out; finished in 0.00s
"""

SERDE = """\
     Running tests/serde/main.rs (target/debug/deps/serde-1b2c3d4e5f6a7b8c)

running 2 tests
test general::case ... ok
test general::bad ... FAILED

failures:

---- general::bad stdout ----

thread 'general::bad' (281) panicked at crates/toml/tests/serde/general.rs:9:5:
assertion failed: false


failures:
    general::bad

test result: FAILED. 1 passed; 1 failed; 0 ignored; 0 measured; 0 filtered out; finished in 0.00s
"""

DOC = """\
   Doc-tests toml

running 1 test
test src/lib.rs - add (line 3) ... ok

test result: ok. 1 passed; 0 failed; 0 ignored; 0 measured; 0 filtered out; finished in 0.19s
"""

OPEN = """\
     Running tests/more.rs (target/debug/deps/more-0a1b2c3d4e5f6a7b)

running 2 tests
test tests::one ... ok
"""


def _script(*lines: str) -> str:
    """The test script; each `CMD || rc=1` line is written as the script writes it, with the exit
    line it echoes when CMD exits nonzero."""
    def line(text: str) -> str:
        if not text.endswith(" || rc=1"):
            return text
        cmd = text.removesuffix(" || rc=1")
        return f'{cmd} || {{ echo "@@pca-exit $?" {shlex.quote(cmd)}; rc=1; }}'
    return "\n".join(["exec 2>&1", "rc=0", *(line(x) for x in lines), "exit $rc"]) + "\n"


def _report(tmp: Path, text: str) -> str:
    path = tmp / "cargo-test.txt"
    path.write_text(text)
    return str(path)


def _write(root: Path, rel: str, text: str = "") -> None:
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text)


def _package(root: Path, rel_dir: str, name: str) -> None:
    manifest = f"{rel_dir}/Cargo.toml" if rel_dir else "Cargo.toml"
    _write(root, manifest, f'[package]\nname = "{name}"\nversion = "0.1.0"\n')


def _toml_workspace(tmp_path: Path) -> Path:
    """A virtual workspace: members = ["crates/*"], crates/toml (package toml) with tests/serde/."""
    root = tmp_path / "ws"
    _write(root, "Cargo.toml", '[workspace]\nmembers = ["crates/*"]\n')
    _package(root, "crates/toml", "toml")
    _write(root, "crates/toml/src/lib.rs")
    _write(root, "crates/toml/tests/serde/main.rs")
    _write(root, "crates/toml/tests/serde/general.rs")
    return root


def test_dir_target_module(tmp_path: Path) -> None:
    root = tmp_path / "r"
    _package(root, "", "demo")
    _write(root, "tests/testsuite/main.rs")
    _write(root, "tests/testsuite/env.rs")
    assert rs.target_flags(str(root), "tests/testsuite/env.rs") == ["--test", "testsuite"]
    sel = ["tests/testsuite/env.rs::env::case"]
    assert RUST.test_command(str(root), "/h", sel, "/r").argv[2] == _script(
        "echo '@@pca-target tests/testsuite/env.rs => tests/testsuite/main.rs'",
        f"{CARGO} --test testsuite -- env::case --exact --test-threads=1 || rc=1",
    )
    alias = "@@pca-target tests/testsuite/env.rs => tests/testsuite/main.rs\n"
    path = _report(tmp_path, alias + TESTSUITE)
    assert RUST.read_report(path, selector=sel)[0] == {**ZERO, "total": 1, "passed": 1}
    assert RUST.read_report(path, selector=["tests/testsuite/env.rs"])[0] == {
        **ZERO, "total": 2, "passed": 2}
    bare = _report(tmp_path, TESTSUITE)
    assert RUST.read_report(bare, selector=sel) == (ZERO, [])


def test_src_module_lib_or_bin(tmp_path: Path) -> None:
    a = tmp_path / "a"
    _package(a, "", "lib-pkg")
    _write(a, "src/lib.rs")
    assert rs.target_flags(str(a), "src/foo.rs") == ["--lib"]
    assert rs.target_flags(str(a), "src/foo/bar.rs") == ["--lib"]
    assert rs.resolve_target(str(a), "src/foo.rs").head == "src/lib.rs"
    b = tmp_path / "b"
    _package(b, "", "demo")
    _write(b, "src/main.rs")
    assert rs.target_flags(str(b), "src/foo.rs") == ["--bin", "demo"]
    assert rs.resolve_target(str(b), "src/foo.rs").head == "src/main.rs"
    c = tmp_path / "c"
    _package(c, "", "none")
    with pytest.raises(ValueError, match=r"src/foo\.rs"):
        rs.target_flags(str(c), "src/foo.rs")


def test_single_file_target_module(tmp_path: Path) -> None:
    root = tmp_path / "r"
    _package(root, "", "demo")
    _write(root, "tests/it.rs")
    _write(root, "src/bin/tool.rs")
    _write(root, "src/bin/cli/main.rs")
    r = str(root)
    t = rs.resolve_target(r, "tests/it/helpers.rs")
    assert (t.flags, t.head) == (["--test", "it"], "tests/it.rs")
    t = rs.resolve_target(r, "src/bin/tool/args.rs")
    assert (t.flags, t.head) == (["--bin", "tool"], "src/bin/tool.rs")
    t = rs.resolve_target(r, "src/bin/cli/parse.rs")
    assert (t.flags, t.head) == (["--bin", "cli"], "src/bin/cli/main.rs")


def test_no_owning_target(tmp_path: Path) -> None:
    root = tmp_path / "r"
    _package(root, "", "demo")
    _write(root, "tests/common/mod.rs")
    r = str(root)
    with pytest.raises(ValueError, match=r"tests/common/mod\.rs"):
        rs.target_flags(r, "tests/common/mod.rs")
    with pytest.raises(ValueError, match=r"build\.rs"):
        rs.target_flags(r, "build.rs")
    with pytest.raises(ValueError, match="not a normalized"):
        rs.target_flags(r, "../x/src/lib.rs")


def test_path_in_no_package(tmp_path: Path) -> None:
    root = tmp_path / "r"
    _write(root, "Cargo.toml", "[workspace]\nmembers = []\n")
    _write(root, "tools/x/src/lib.rs")
    with pytest.raises(ValueError, match=r"no \[package\] name"):
        rs.target_flags(str(root), "tools/x/src/lib.rs")


def test_member_target_and_ids(tmp_path: Path) -> None:
    root = str(_toml_workspace(tmp_path))
    head = "crates/toml/tests/serde/general.rs"
    sel = [f"{head}::general::case"]
    assert rs.target_flags(root, head) == ["-p", "toml", "--test", "serde"]
    assert RUST.test_command(root, "/h", sel, "/r").argv[2] == _script(
        "echo '@@pca-target crates/toml/tests/serde/general.rs => crates/toml/tests/serde/main.rs'",
        "echo '@@pca-package crates/toml'",
        f"{CARGO} -p toml --test serde -- general::case --exact --test-threads=1 || rc=1",
    )
    alias = f"@@pca-target {head} => crates/toml/tests/serde/main.rs\n"
    path = _report(tmp_path, alias + "@@pca-package crates/toml\n" + SERDE)
    counts, failures = RUST.read_report(path, exit_code=101)
    assert counts == {**ZERO, "total": 2, "failed": 1, "passed": 1}
    assert [f.test for f in failures] == ["crates/toml/tests/serde/main.rs::general::bad"]
    assert RUST.read_report(path, selector=sel)[0] == {**ZERO, "total": 1, "passed": 1}


def test_member_doctest(tmp_path: Path) -> None:
    root = str(_toml_workspace(tmp_path))
    entry = "crates/toml/doctest::src/lib.rs - add (line 3)"
    assert rs.split_id(entry) == ("crates/toml/doctest", "src/lib.rs - add (line 3)")
    assert rs.target_flags(root, "crates/toml/doctest") == ["-p", "toml", "--doc"]
    assert RUST.test_command(root, "/h", [entry], "/r").argv[2] == _script(
        "echo '@@pca-package crates/toml'",
        f"{CARGO} -p toml --doc -- 'src/lib.rs - add (line 3)' --test-threads=1 || rc=1",
    )
    path = _report(tmp_path, "@@pca-package crates/toml\n" + DOC)
    assert RUST.read_report(path, selector=[entry])[0] == {**ZERO, "total": 1, "passed": 1}
    want = ("crates/toml/src/lib.rs", "add")
    assert RUST.span_ref(entry) == want
    assert RUST.span_ref("crates/toml/doctest::crates/toml/src/lib.rs - add (line 3)") == want


@pytest.mark.parametrize("text", [MEASURED, MEASURED_OLD])
def test_measured_member_report(tmp_path: Path, text: str) -> None:
    root = str(tmp_path / "r")
    _write(tmp_path / "r", "crates/alpha/src/tests.rs")
    path = _report(tmp_path, "@@pca-package crates/alpha\n" + text)
    counts, failures = RUST.read_report(path, exit_code=101)
    assert counts == {**ZERO, "total": 3, "failed": 1, "passed": 2}
    assert [f.test for f in failures] == ["crates/alpha/tests/suite/main.rs::more::deep"]
    assert [c.target for c in rs.parse_cargo(path)] == [
        "crates/alpha/src/lib.rs",
        "crates/alpha/tests/suite/main.rs",
        "crates/alpha/tests/suite/main.rs",
    ]
    assert RUST.frames(text, root) == [("crates/alpha/tests/suite/more.rs", 2)]
    want = ("crates/alpha/src/tests.rs", "unit")
    assert RUST.span_ref("crates/alpha/src/lib.rs::tests::unit", repo=root) == want
    assert RUST.span_ref("crates/alpha/src/lib.rs::tests::unit") == want


@pytest.mark.parametrize("text", [MEASURED, MEASURED_OLD])
def test_root_ids_unchanged_in_both_layouts(tmp_path: Path, text: str) -> None:
    path = _report(tmp_path, text)
    assert [c.target for c in rs.parse_cargo(path)] == [
        "src/lib.rs", "tests/suite/main.rs", "tests/suite/main.rs"]


def test_virtual_workspace_whole_suite(tmp_path: Path) -> None:
    a = tmp_path / "a"
    _write(a, "Cargo.toml", '[workspace]\nmembers = ["crates/b", "crates/a"]\n')
    _package(a, "crates/b", "b-pkg")
    _package(a, "crates/a", "a-pkg")
    assert RUST.test_command(str(a), "/h", [], "/r").argv[2] == _script(
        "echo '@@pca-package crates/b'",
        f"{CARGO} -p b-pkg -- --test-threads=1 || rc=1",
        "echo '@@pca-package crates/a'",
        f"{CARGO} -p a-pkg -- --test-threads=1 || rc=1",
    )
    b = tmp_path / "b"
    _write(b, "Cargo.toml", '[workspace]\nmembers = ["crates/*"]\nexclude = ["crates/skip"]\n')
    _package(b, "crates/a", "a-pkg")
    _package(b, "crates/b", "b-pkg")
    _package(b, "crates/skip", "skip-pkg")
    _write(b, "crates/README.md")
    tail = "-- tests::adds --exact --test-threads=1 || rc=1"
    assert RUST.test_command(str(b), "/h", ["tests::adds"], "/r").argv[2] == _script(
        "echo '@@pca-package crates/a'",
        f"{CARGO} -p a-pkg {tail}",
        "echo '@@pca-package crates/b'",
        f"{CARGO} -p b-pkg {tail}",
    )


def _root_with_member(tmp_path: Path) -> str:
    root = tmp_path / "w"
    _write(
        root,
        "Cargo.toml",
        '[package]\nname = "root"\nversion = "0.1.0"\n\n[workspace]\nmembers = ["crates/a"]\n',
    )
    _package(root, "crates/a", "a")
    return str(root)


def test_root_package_whole_suite_unchanged(tmp_path: Path) -> None:
    root = _root_with_member(tmp_path)
    assert RUST.test_command(root, "/h", [], "/r").argv[2] == _script(
        f"{CARGO} -- --test-threads=1 || rc=1")


def test_root_commands_first(tmp_path: Path) -> None:
    root = _root_with_member(tmp_path)
    sel = ["crates/a/src/lib.rs::t", "src/lib.rs::u"]
    assert RUST.test_command(root, "/h", sel, "/r").argv[2] == _script(
        f"{CARGO} --lib -- u --exact --test-threads=1 || rc=1",
        "echo '@@pca-package crates/a'",
        f"{CARGO} -p a --lib -- t --exact --test-threads=1 || rc=1",
    )


@pytest.mark.parametrize(
    ("rel", "expected"),
    [
        ("src/tests.rs", True),
        ("src/foo/tests.rs", True),
        ("src/test.rs", True),
        ("crates/a/src/tests.rs", True),
        ("src/testing.rs", False),
        ("src/contest.rs", False),
        ("src/tests_helper.rs", False),
        ("src/lib.rs", False),
    ],
)
def test_is_test_path_cfg_test_files(rel: str, expected: bool) -> None:
    assert RUST.is_test_path(rel) is expected


def test_manifest_errors(tmp_path: Path) -> None:
    root = tmp_path / "r"
    _package(root, "", "demo")
    _write(root, "crates/x/Cargo.toml", '[package]\nversion = "0.1.0"\n')
    _write(root, "crates/y/Cargo.toml", "[package\n")
    with pytest.raises(ValueError, match=r"crates/x/Cargo\.toml"):
        rs.target_flags(str(root), "crates/x/src/lib.rs")
    with pytest.raises(ValueError, match="cannot read"):
        rs.target_flags(str(root), "crates/y/src/lib.rs")
    other = tmp_path / "o"
    _write(other, "Cargo.toml", '[workspace]\nmembers = ["crates/missing"]\n')
    with pytest.raises(ValueError, match="crates/missing"):
        RUST.test_command(str(other), "/h", [], "/r")


def test_marker_inside_open_binary(tmp_path: Path) -> None:
    path = _report(tmp_path, OPEN + "@@pca-package crates/a\n" + TESTSUITE)
    with pytest.raises(ValueError, match="incomplete"):
        RUST.read_report(path, exit_code=101)


BOOL_CMP = "equality checks against false can be replaced by a negation"


def _compiler_message(level: str, line: int, unit: str, code: str, text: str = BOOL_CMP) -> str:
    """One `cargo --message-format=json` compiler-message line, as the lib (`unit` "lib") or its
    unit-test build (`unit` "test") emits it: the outer fields differ, the `message` does not."""
    return json.dumps({
        "reason": "compiler-message",
        "package_id": f"path+file:///w/{unit}#smallvec@1.15.1",
        "manifest_path": f"/w/{unit}/Cargo.toml",
        "target": {"kind": [unit], "crate_types": ["lib"], "name": "smallvec",
                   "src_path": "/w/src/lib.rs", "test": unit == "test"},
        "message": {"level": level, "message": text, "code": {"code": code},
                    "spans": [{"file_name": "src/lib.rs", "line_start": line, "is_primary": True}]},
    })


def test_same_warning_from_two_units_counts_once() -> None:
    text = "\n".join([_compiler_message("warning", 1933, "lib", "clippy::bool_comparison"),
                      _compiler_message("warning", 1933, "test", "clippy::bool_comparison")])
    assert rs.parse_cargo_messages(text, "/w") == ([], [
        {"file": "src/lib.rs", "line": 1933, "code": "clippy::bool_comparison", "message": BOOL_CMP}])


def test_same_error_from_two_units_counts_once() -> None:
    text = "\n".join([_compiler_message("error", 12, "lib", "E0308", "mismatched types"),
                      _compiler_message("error", 12, "test", "E0308", "mismatched types")])
    assert rs.parse_cargo_messages(text, "/w") == ([
        {"file": "src/lib.rs", "line": 12, "code": "E0308", "message": "mismatched types"}], [])


def test_warnings_on_different_lines_both_count_in_order() -> None:
    text = "\n".join([_compiler_message("warning", 1933, "lib", "clippy::bool_comparison"),
                      _compiler_message("warning", 1940, "test", "clippy::bool_comparison"),
                      _compiler_message("warning", 1933, "test", "clippy::bool_comparison")])
    _, warnings = rs.parse_cargo_messages(text, "/w")
    assert [w["line"] for w in warnings] == [1933, 1940]
