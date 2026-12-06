"""Phase 8 T16: the Rust adapter: cargo test argv, the text report, node ids, span lookup, frames.

The canned reports follow cargo test's stable text output, measured on rust:1.100-slim-trixie and on
cargo 1.94.1 with stderr merged into stdout (2026-12-01/02). No test here starts cargo.
"""

from __future__ import annotations

import os
import re
import shlex
import statistics
import subprocess
import sys
import textwrap
import time
import tracemalloc
from pathlib import Path
from typing import Any

import pytest

import pca.lang
import pca.lang.rust as rs
from pca.context.spans import Index, Span, span_for_nodeid
from pca.lang import for_path, for_repo
from pca.lang.junit import Failure
from pca.lang.rust import RUST

SRC = str(Path(pca.lang.__file__).resolve().parents[2])
CARGO = "cargo test --offline --frozen --no-fail-fast"

LIB = """\
   Compiling demo v0.1.0 (/tmp/pca-verify-x/repo)
    Finished `test` profile [unoptimized + debuginfo] target(s) in 0.52s
     Running unittests src/lib.rs (target/debug/deps/demo-39afa7a4eadb09f1)

running 3 tests
test tests::adds ... ok
test tests::slow ... ignored, slow
test tests::subs ... FAILED

failures:

---- tests::subs stdout ----
captured output

thread 'tests::subs' (276) panicked at src/lib.rs:12:49:
assertion `left == right` failed
  left: 2
 right: 3
note: run with `RUST_BACKTRACE=1` environment variable to display a backtrace


failures:
    tests::subs

test result: FAILED. 1 passed; 1 failed; 1 ignored; 0 measured; 0 filtered out; finished in 0.00s

error: test failed, to rerun pass `--lib`
"""

IT = """\
     Running tests/it.rs (target/debug/deps/it-1d345afe5ddffa02)

running 2 tests
test tests::adds ... ok
test tests::boom - should panic ... ok

test result: ok. 2 passed; 0 failed; 0 ignored; 0 measured; 0 filtered out; finished in 0.00s

"""

DOC = """\
   Doc-tests demo

running 3 tests
test src/lib.rs - add (line 3) ... ok
test src/lib.rs - two (line 30) - compile ... ok
test src/lib.rs - two (line 38) ... ignored

test result: ok. 2 passed; 0 failed; 1 ignored; 0 measured; 0 filtered out; finished in 0.19s

error: 1 target failed:
    `--lib`
"""

INCOMPLETE = """\
     Running tests/more.rs (target/debug/deps/more-0a1b2c3d4e5f6a7b)

running 2 tests
test tests::one ... ok
"""

MISMATCH = """\
     Running unittests src/lib.rs (target/debug/deps/demo-39afa7a4eadb09f1)

running 2 tests
test tests::adds ... ok

test result: ok. 2 passed; 0 failed; 0 ignored; 0 measured; 0 filtered out; finished in 0.00s
"""

SAME_NAME = """\
     Running unittests src/lib.rs (target/debug/deps/demo-39afa7a4eadb09f1)

running 1 test
test foo::tests::adds ... ok

test result: ok. 1 passed; 0 failed; 0 ignored; 0 measured; 0 filtered out; finished in 0.00s

     Running tests/it.rs (target/debug/deps/it-1d345afe5ddffa02)

running 1 test
test foo::tests::adds ... FAILED

failures:

---- foo::tests::adds stdout ----

thread 'foo::tests::adds' (281) panicked at tests/it.rs:9:9:
assertion failed: false
note: run with `RUST_BACKTRACE=1` environment variable to display a backtrace


failures:
    foo::tests::adds

test result: FAILED. 0 passed; 1 failed; 0 ignored; 0 measured; 0 filtered out; finished in 0.00s

"""

ZERO = {"total": 0, "failed": 0, "errored": 0, "skipped": 0, "passed": 0}


def _report(tmp: Path, text: str) -> str:
    path = tmp / "cargo-test.txt"
    path.write_text(text)
    return str(path)


def _crate(root: Path, name: str = "demo") -> str:
    root.mkdir(parents=True, exist_ok=True)
    (root / "Cargo.toml").write_text(f'[package]\nname = "{name}"\nversion = "0.1.0"\n')
    return str(root)


def _line(cmd: str) -> str:
    """One command as the test script writes it: on a nonzero exit it echoes its code and text."""
    return f'{cmd} || {{ echo "@@pca-exit $?" {shlex.quote(cmd)}; rc=1; }}'


def _script(*cmds: str) -> str:
    return "\n".join(["exec 2>&1", "rc=0", *(_line(c) for c in cmds), "exit $rc"]) + "\n"


def _touch(root: Path, rel: str, text: str = "") -> None:
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text)


def _consts(monkeypatch: pytest.MonkeyPatch, base: Path, *, present: bool) -> dict[str, Path]:
    paths = {
        "DEPS_CARGO_HOME": base / "deps" / "cargo-home",
        "DEPS_TARGET": base / "deps" / "target",
        "IMAGE_CARGO_HOME": base / "usr" / "cargo",
        "RUSTUP_HOME": base / "usr" / "rustup",
    }
    for name, p in paths.items():
        if present:
            p.mkdir(parents=True)
        monkeypatch.setattr(rs, name, str(p))
    return paths


def test_attributes() -> None:
    assert RUST.name == "rust"
    assert RUST.extensions == (".rs",)
    assert RUST.markers == ("Cargo.toml",)
    assert RUST.ignore == ("target",)
    assert RUST.skip_marks == ("#[ignore", "#[cfg(any())]")
    assert RUST.assert_starts == ("assert!", "assert_eq!", "assert_ne!", "panic!")
    assert RUST.is_source("src/lib.rs") is True
    assert RUST.is_source("Cargo.toml") is False


def test_detect_and_registry(tmp_path: Path) -> None:
    root = _crate(tmp_path / "c")
    assert for_repo(root) is RUST
    assert pca.lang.for_name("rust") is RUST
    assert for_path("src/lib.rs") is RUST
    assert pca.lang._MODULES["rust"] == "pca.lang.rust"


@pytest.mark.parametrize(
    ("rel", "expected"),
    [
        ("tests/it.rs", True),
        ("benches/example.rs", True),
        ("examples/demo.rs", True),
        ("src/parser_test.rs", True),
        ("crates/a/tests/it.rs", True),
        ("crates/a/benches/b.rs", True),
        ("src/lib.rs", False),
        ("src/tests_helper.rs", False),
        ("src/contest.rs", False),
        ("build.rs", False),
    ],
)
def test_is_test_path(rel: str, expected: bool) -> None:
    assert RUST.is_test_path(rel) is expected


def test_test_command_empty_selector(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _consts(monkeypatch, tmp_path / "none", present=False)
    root = _crate(tmp_path / "r")
    cmd = RUST.test_command(root, "/h", [], "/r")
    assert cmd.argv == ["sh", "-c", _script(f"{CARGO} -- --test-threads=1")]
    assert cmd.report == "/r/cargo-test.txt"
    assert cmd.from_stdout is True
    assert cmd.env == {
        "PATH": "/usr/local/cargo/bin:/usr/local/bin:/usr/bin:/bin",
        "HOME": "/h",
        "TMPDIR": "/h",
        "LC_ALL": "C.UTF-8",
        "LANG": "C.UTF-8",
        "CARGO_TERM_COLOR": "never",
        "CARGO_TARGET_DIR": os.path.join(root, "target"),
    }


def test_test_command_env_with_deps(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    paths = _consts(monkeypatch, tmp_path / "p", present=True)
    root = _crate(tmp_path / "r")
    env = RUST.test_command(root, "/h", [], "/r").env
    assert env["CARGO_HOME"] == str(paths["DEPS_CARGO_HOME"])
    assert env["CARGO_TARGET_DIR"] == str(paths["DEPS_TARGET"])
    assert env["RUSTUP_HOME"] == str(paths["RUSTUP_HOME"])
    assert "RUST_BACKTRACE" not in env
    paths["DEPS_CARGO_HOME"].rmdir()
    env = RUST.test_command(root, "/h", [], "/r").env
    assert env["CARGO_HOME"] == str(paths["IMAGE_CARGO_HOME"])


# -- the image's toolchain over a project's pin (T24) ----------------------------------------------


def test_env_carries_the_image_toolchain(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _consts(monkeypatch, tmp_path / "p", present=True)
    root = _crate(tmp_path / "r")
    _touch(Path(root), "rust-toolchain.toml", '[toolchain]\nchannel = "1.95.0"\n')
    monkeypatch.setenv("RUSTUP_TOOLCHAIN", "1.100.1")
    probed: list[dict[str, str]] = []

    def probe(tree: str, env: dict[str, str]) -> bool:
        probed.append(dict(env))
        return True

    monkeypatch.setattr(rs, "_clippy_available", probe)
    assert RUST.test_command(root, "/h", [], "/r").env["RUSTUP_TOOLCHAIN"] == "1.100.1"
    assert RUST.test_command(root, "/h", ["tests::adds"], "/r").env["RUSTUP_TOOLCHAIN"] == "1.100.1"
    assert RUST.static_env("/h")["RUSTUP_TOOLCHAIN"] == "1.100.1"
    checks = RUST.static_checks(root)
    assert [c.argv[:2] for c in checks] == [["cargo", "check"], ["cargo", "clippy"]]
    assert [e["RUSTUP_TOOLCHAIN"] for e in probed] == ["1.100.1"]


@pytest.mark.parametrize("value", [None, ""])
def test_env_invents_no_toolchain(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, value: str | None
) -> None:
    _consts(monkeypatch, tmp_path / "p", present=True)
    root = _crate(tmp_path / "r")
    _touch(Path(root), "rust-toolchain.toml", '[toolchain]\nchannel = "1.95.0"\n')
    if value is None:
        monkeypatch.delenv("RUSTUP_TOOLCHAIN", raising=False)
    else:
        monkeypatch.setenv("RUSTUP_TOOLCHAIN", value)
    monkeypatch.setenv("RUST_VERSION", "1.100.1")  # the base image's variable is not carried by itself
    probed: list[dict[str, str]] = []

    def probe(tree: str, env: dict[str, str]) -> bool:
        probed.append(dict(env))
        return True

    monkeypatch.setattr(rs, "_clippy_available", probe)
    RUST.static_checks(root)
    for env in (RUST.test_command(root, "/h", [], "/r").env, RUST.static_env("/h"), *probed):
        assert "RUSTUP_TOOLCHAIN" not in env
        assert "RUST_VERSION" not in env
    assert len(probed) == 1


def test_test_command_untargeted_name(tmp_path: Path) -> None:
    root = _crate(tmp_path / "r")
    cmd = RUST.test_command(root, "/h", ["tests::adds"], "/r")
    assert cmd.argv[2] == _script(f"{CARGO} -- tests::adds --exact --test-threads=1")


def test_test_command_groups(tmp_path: Path) -> None:
    root = _crate(tmp_path / "r", "my-tool")
    selector = [
        "src/lib.rs::tests::adds",
        "tests/it.rs::foo::tests::adds",
        "src/lib.rs::tests::subs",
        "src/lib.rs::tests::adds",
        "src/main.rs::tests::cli",
        "src/bin/extra.rs::t",
        "benches/example.rs::b",
        "doctest::src/lib.rs - add (line 3)",
    ]
    cmd = RUST.test_command(root, "/h", selector, "/r")
    assert cmd.argv[2] == _script(
        f"{CARGO} --lib -- tests::adds tests::subs --exact --test-threads=1",
        f"{CARGO} --test it -- foo::tests::adds --exact --test-threads=1",
        f"{CARGO} --bin my-tool -- tests::cli --exact --test-threads=1",
        f"{CARGO} --bin extra -- t --exact --test-threads=1",
        f"{CARGO} --bench example -- b --exact --test-threads=1",
        f"{CARGO} --doc -- 'src/lib.rs - add (line 3)' --test-threads=1",
    )


def test_test_command_whole_target(tmp_path: Path) -> None:
    root = _crate(tmp_path / "r")
    cmd = RUST.test_command(root, "/h", ["tests/it.rs::a", "tests/it.rs"], "/r")
    assert cmd.argv[2] == _script(f"{CARGO} --test it -- --test-threads=1")


def test_test_command_refused(tmp_path: Path) -> None:
    root = _crate(tmp_path / "r")
    with pytest.raises(ValueError, match="cannot select cargo target"):
        RUST.test_command(root, "/h", ["src/foo.rs::tests::a"], "/r")
    (tmp_path / "r" / "Cargo.toml").write_text("[workspace]\n")
    with pytest.raises(ValueError, match=r"no \[package\] name"):
        RUST.test_command(root, "/h", ["src/main.rs::t"], "/r")


def test_prepare_tree(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ro = tmp_path / "target-ro"
    dep = ro / "debug" / "deps" / "libdep.rlib"
    dep.parent.mkdir(parents=True)
    dep.write_text("x")
    os.utime(dep, (1_000_000_000, 1_000_000_000))
    target = tmp_path / "target"
    target.mkdir()
    monkeypatch.setattr(rs, "DEPS_TARGET_RO", str(ro))
    monkeypatch.setattr(rs, "DEPS_TARGET", str(target))
    RUST.prepare_tree(str(tmp_path))
    RUST.prepare_tree(str(tmp_path))
    copy = target / "debug" / "deps" / "libdep.rlib"
    assert copy.read_text() == "x"
    assert copy.stat().st_mtime == 1_000_000_000
    absent = tmp_path / "absent"
    monkeypatch.setattr(rs, "DEPS_TARGET", str(absent))
    RUST.prepare_tree(str(tmp_path))
    assert not absent.exists()


def test_as_limit_mb_is_default(tmp_path: Path) -> None:
    assert RUST.as_limit_mb(str(tmp_path), 2048) == 2048


def test_read_report_one_binary(tmp_path: Path) -> None:
    counts, failures = RUST.read_report(_report(tmp_path, LIB), exit_code=101)
    assert counts == {"total": 3, "failed": 1, "errored": 0, "skipped": 1, "passed": 1}
    assert len(failures) == 1
    f = failures[0]
    assert f.test == "src/lib.rs::tests::subs"
    assert f.kind == "failure"
    assert f.message == "assertion `left == right` failed"
    assert f.text.startswith("---- tests::subs stdout ----\ncaptured output\n")
    assert "panicked at src/lib.rs:12:49:" in f.text
    assert f.text.endswith("display a backtrace")


def test_read_report_two_binaries_and_doctests(tmp_path: Path) -> None:
    counts, failures = RUST.read_report(_report(tmp_path, LIB + IT + DOC), exit_code=101)
    assert counts == {"total": 8, "failed": 1, "errored": 0, "skipped": 2, "passed": 5}
    assert [f.test for f in failures] == ["src/lib.rs::tests::subs"]


def test_read_report_identities_and_mode_suffix(tmp_path: Path) -> None:
    path = _report(tmp_path, IT + DOC)
    counts, _ = RUST.read_report(path, selector=["tests/it.rs::tests::boom"])
    assert counts["passed"] == 1
    counts, _ = RUST.read_report(path, selector=["doctest::src/lib.rs - two (line 30)"])
    assert counts == {**ZERO, "total": 1, "passed": 1}


def test_read_report_rejects(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="summary counts 2"):
        RUST.read_report(_report(tmp_path, MISMATCH))
    with pytest.raises(ValueError, match="no test binary"):
        RUST.read_report(_report(tmp_path, ""))
    with pytest.raises(OSError):
        RUST.read_report(str(tmp_path / "missing.txt"))
    with pytest.raises(ValueError, match="unreadable summary"):
        RUST.read_report(_report(tmp_path, IT.replace("test result: ok.", "test result: weird.")))
    with pytest.raises(ValueError, match="unknown result"):
        RUST.read_report(_report(tmp_path, IT.replace("tests::adds ... ok", "tests::adds ... bench")))


def test_read_report_incomplete_binary(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="incomplete"):
        RUST.read_report(_report(tmp_path, IT + INCOMPLETE), exit_code=101)
    with pytest.raises(ValueError, match="incomplete"):
        RUST.read_report(_report(tmp_path, INCOMPLETE + IT), exit_code=101)


def test_read_report_unexplained_exit(tmp_path: Path) -> None:
    path = _report(tmp_path, IT)
    with pytest.raises(ValueError, match="counts no failed test"):
        RUST.read_report(path, exit_code=101)
    assert RUST.read_report(path, exit_code=0)[0]["passed"] == 2
    assert RUST.read_report(path)[0]["passed"] == 2


def test_read_report_selector(tmp_path: Path) -> None:
    path = _report(tmp_path, LIB + IT + DOC)

    def rr(sel: list[str]) -> tuple[dict[str, int], list[Failure]]:
        return RUST.read_report(path, selector=sel, exit_code=101)

    counts, failures = rr(["src/lib.rs::tests::subs"])
    assert counts == {**ZERO, "total": 1, "failed": 1}
    assert [f.test for f in failures] == ["src/lib.rs::tests::subs"]
    assert rr(["tests::adds"])[0] == {**ZERO, "total": 2, "passed": 2}
    assert rr(["tests/it.rs"])[0] == {**ZERO, "total": 2, "passed": 2}
    assert rr(["src/lib.rs::tests::nope"]) == (ZERO, [])
    assert rr(["src/lib.rs::tests::slow"]) == (ZERO, [])  # an ignored test is not executed


def test_same_name_round_trip(tmp_path: Path) -> None:
    repo = Path(_crate(tmp_path / "repo"))
    _touch(repo, "src/foo.rs")
    lib_id = "src/lib.rs::foo::tests::adds"
    it_id = "tests/it.rs::foo::tests::adds"
    path = _report(tmp_path, SAME_NAME)
    counts, failures = RUST.read_report(path, exit_code=101)
    assert counts == {**ZERO, "total": 2, "failed": 1, "passed": 1}
    assert [f.test for f in failures] == [it_id]
    assert RUST.nodeid(it_id, str(repo)) == it_id
    assert RUST.read_report(path, selector=[lib_id], exit_code=101) == (
        {**ZERO, "total": 1, "passed": 1},
        [],
    )
    assert RUST.read_report(path, selector=[it_id], exit_code=101)[0] == {
        **ZERO,
        "total": 1,
        "failed": 1,
    }
    cmd = RUST.test_command(str(repo), "/h", [lib_id, it_id], "/r")
    assert cmd.argv[2] == _script(
        f"{CARGO} --lib -- foo::tests::adds --exact --test-threads=1",
        f"{CARGO} --test it -- foo::tests::adds --exact --test-threads=1",
    )
    assert RUST.span_ref(lib_id, repo=str(repo)) == ("src/foo.rs", "tests::adds")
    assert RUST.span_ref(it_id, repo=str(repo)) == ("tests/it.rs", "foo::tests::adds")


def test_span_ref(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    for rel in ("src/a/mod.rs", "src/a/b.rs", "src/bin/tool/cli.rs"):
        _touch(repo, rel)
    r = str(repo)
    assert RUST.span_ref("src/lib.rs::tests::adds", repo=r) == ("src/lib.rs", "tests::adds")
    assert RUST.span_ref("src/lib.rs::a::tests::adds", repo=r) == ("src/a/mod.rs", "tests::adds")
    assert RUST.span_ref("src/lib.rs::a::b::tests::adds", repo=r) == ("src/a/b.rs", "tests::adds")
    assert RUST.span_ref("src/main.rs::a::x", repo=r) == ("src/a/mod.rs", "x")
    assert RUST.span_ref("src/bin/tool.rs::cli::t", repo=r) == ("src/bin/tool/cli.rs", "t")
    assert RUST.span_ref("src/lib.rs::adds", repo=r) == ("src/lib.rs", "adds")
    assert RUST.span_ref("doctest::src/lib.rs - Foo::bar (line 12)", repo=r) == (
        "src/lib.rs",
        "Foo::bar",
    )
    assert RUST.span_ref("doctest::src/lib.rs - (line 1)", repo=r) is None
    assert RUST.span_ref("tests::adds", repo=r) is None
    assert RUST.span_ref("src/lib.rs", repo=r) is None


def test_span_ref_without_repo() -> None:
    assert RUST.span_ref("src/lib.rs::foo::tests::adds") == ("src/foo.rs", "tests::adds")
    assert RUST.span_ref("src/bin/tool.rs::cli::t") == ("src/bin/tool/cli.rs", "t")
    assert RUST.span_ref("src/lib.rs::adds") == ("src/lib.rs", "adds")
    assert RUST.span_ref("tests/it.rs::foo::tests::adds") == ("tests/it.rs", "foo::tests::adds")


def test_span_for_nodeid_rust_index(tmp_path: Path) -> None:
    repo = Path(_crate(tmp_path / "repo"))
    _touch(repo, "src/lib.rs", "mod foo;\n")
    body = "#[cfg(test)]\nmod tests {\n    #[test]\n    fn adds() {}\n}\n"
    _touch(repo, "src/foo.rs", body)
    idx = Index(str(repo), lang="rust")
    idx.add(Span("src/lib.rs", "function", "tests::adds", 1, 1, "mod foo;"))
    want = Span("src/foo.rs", "function", "tests::adds", 3, 4, "    #[test]\n    fn adds() {}")
    idx.add(want)
    nid = "src/lib.rs::foo::tests::adds"
    assert span_for_nodeid(idx, nid) is want
    assert span_for_nodeid(idx, "src/lib.rs::foo::tests::nope") is None
    (repo / "src" / "foo").mkdir()
    (repo / "src" / "foo.rs").rename(repo / "src" / "foo" / "mod.rs")
    moved = Span("src/foo/mod.rs", "function", "tests::adds", 3, 4, "    #[test]\n    fn adds() {}")
    idx.add(moved)
    assert span_for_nodeid(idx, nid) is moved


def test_frames(tmp_path: Path) -> None:
    root = str(tmp_path)
    assert RUST.frames("thread 'tests::adds' panicked at src/lib.rs:10:5:", root) == [("src/lib.rs", 10)]
    text = textwrap.dedent(
        """\
        thread 'tests::subs' panicked at src/lib.rs:12:49:
          --> src/parse.rs:7:18
        note: test did not panic as expected at tests/it.rs:50:8
           at /rustc/1a2b3c/library/core/src/panicking.rs:75:14
           at /deps/cargo-home/registry/src/index.crates.io-1/dep-1.0/src/lib.rs:3:5
        thread 'tests::subs' panicked at src/lib.rs:12:49:
        """
    )
    assert RUST.frames(text, root) == [("src/lib.rs", 12), ("src/parse.rs", 7), ("tests/it.rs", 50)]
    assert RUST.frames("", root) == []


def test_frames_of_a_failure(tmp_path: Path) -> None:
    _, failures = RUST.read_report(_report(tmp_path, LIB), exit_code=101)
    assert RUST.frames(failures[0].text, str(tmp_path)) == [("src/lib.rs", 12)]


def test_imports_without_tree_sitter() -> None:
    code = (
        "import sys\n"
        "sys.modules['tree_sitter'] = None\n"
        "sys.modules['tree_sitter_rust'] = None\n"
        "import pca.lang\n"
        "print(pca.lang.for_name('rust').name)\n"
    )
    out = subprocess.run(
        [sys.executable, "-S", "-c", code],
        env={"PYTHONPATH": SRC},
        capture_output=True,
        text=True,
        check=False,
    )
    assert out.returncode == 0, out.stderr
    assert out.stdout.strip() == "rust"


# ------------------------------------------------------------------------ scaling and budget

PAD = "captured output line, padded to a fixed width of seventy-five characters...\n"


def _big_report(tmp: Path, n: int, pad: int) -> str:
    """`n` failing tests in one binary, each with `pad` captured lines of 76 bytes."""
    parts = [
        "     Running unittests src/lib.rs (target/debug/deps/demo-39afa7a4eadb09f1)\n",
        "\n",
        f"running {n} tests\n",
    ]
    parts += [f"test m{i}::tests::t{i} ... FAILED\n" for i in range(n)]
    parts += ["\n", "failures:\n", "\n"]
    for i in range(n):
        parts.append(f"---- m{i}::tests::t{i} stdout ----\n")
        parts.append(PAD * pad)
        parts.append(
            f"\nthread 'm{i}::tests::t{i}' (276) panicked at src/m{i}.rs:12:49:\n"
            "assertion `left == right` failed\n  left: 2\n right: 3\n\n"
        )
    parts += ["\n", "failures:\n", *(f"    m{i}::tests::t{i}\n" for i in range(n))]
    parts += [
        "\n",
        f"test result: FAILED. 0 passed; {n} failed; 0 ignored; 0 measured; 0 filtered out; "
        "finished in 0.00s\n",
    ]
    tmp.mkdir(parents=True, exist_ok=True)
    path = tmp / "cargo-test.txt"
    path.write_text("".join(parts))
    return str(path)


def growth(fn: Any, make_input: Any, n: int, k: int = 8, repeats: int = 5) -> float:
    """t(k*n) / t(n), each the median of `repeats` runs."""

    def t(m: int) -> float:
        data = make_input(m)
        runs = []
        for _ in range(repeats):
            start = time.perf_counter()
            fn(data)
            runs.append(time.perf_counter() - start)
        return statistics.median(runs)

    return t(k * n) / t(n)


def _read(path: str) -> Any:
    return RUST.read_report(path, exit_code=101)


def test_scaling_read_report_cargo(tmp_path: Path) -> None:
    # The design review's proof: 625 and 8 x 625 = 5,000 tests (the largest supported run), then
    # the count held at 625 and the captured output per test raised eightfold (8 -> 64 lines).
    ratio = growth(_read, lambda m: _big_report(tmp_path / f"n{m}", m, 8), n=625, repeats=7)
    print(f"SCALING read_report_cargo ratio={ratio:.1f}")  # the phase-end review reads this
    assert ratio < 20  # linear gives about 8 to 10 (measured 8.6); quadratic about 64
    ratio = growth(_read, lambda m: _big_report(tmp_path / f"p{m}", 625, m), n=8, repeats=7)
    print(f"SCALING read_report_cargo_output ratio={ratio:.1f}")
    assert ratio < 20  # linear in bytes: about 3.5 measured (6x the bytes); quadratic far above


def test_read_report_cargo_budget(tmp_path: Path) -> None:
    path = _big_report(tmp_path / "ceiling", 5000, 18)  # about 7.9 MB, under CARGO_MAX_BYTES
    assert 7_500_000 < os.path.getsize(path) <= rs.CARGO_MAX_BYTES
    runs = []
    for _ in range(5):
        start = time.perf_counter()
        counts, failures = _read(path)
        runs.append(time.perf_counter() - start)
    assert statistics.median(runs) < 0.100  # budget 100 ms; about 23 ms measured
    assert counts == {**ZERO, "total": 5000, "failed": 5000}
    assert [f.test for f in failures[:2]] == ["src/lib.rs::m0::tests::t0", "src/lib.rs::m1::tests::t1"]
    assert all(len(f.text) <= 2100 for f in failures)
    big = _big_report(tmp_path / "over", 5000, 20)  # about 8.7 MB, over the limit
    assert os.path.getsize(big) > rs.CARGO_MAX_BYTES
    tracemalloc.start()
    try:
        with pytest.raises(ValueError, match="byte limit"):
            _read(big)
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert peak < 1024 * 1024


# ---------------------------------------------------------------- T29: the hooks T16 left to the base


def test_test_name_hook() -> None:
    assert rs.RUST.test_name("    #[test] fn it_works() {") == "it_works"
    assert rs.RUST.test_name("#[tokio::test] async fn polls() {") == "polls"
    assert rs.RUST.test_name("    fn helper() {") is None


def test_import_error_modules_hook() -> None:
    text = ("error[E0432]: unresolved import `crate::util::x`\n"
            "error[E0583]: file not found for module `parser`\n")
    assert rs.RUST.import_error_modules(text) == ["crate::util::x", "parser"]


def test_module_files_and_suite_args() -> None:
    assert rs.RUST.module_files("crate::util") == ["src/util.rs", "src/util/mod.rs"]
    assert rs.RUST.module_files("a::b")[:2] == ["src/a/b.rs", "src/a/b/mod.rs"]
    assert rs.RUST.module_files("crate") == []
    assert rs.RUST.suite_args("/r") == []


def test_no_base_hook_is_left_unimplemented(tmp_path) -> None:
    # Every hook the base class raises NotImplementedError for must be overridden by the adapter.
    import inspect

    from pca.lang.base import Adapter

    for name, fn in inspect.getmembers(Adapter, inspect.isfunction):
        # syntax() is inherited on purpose: it raises only when no syntax_module is named.
        if name != "syntax" and "NotImplementedError" in inspect.getsource(fn):
            assert getattr(type(rs.RUST), name) is not fn, f"rust adapter leaves {name} to the base"
    from pca.lang import rust_syntax

    assert rs.RUST.syntax() is rust_syntax


# --------------------------------------------- FX2: each command's own exit code, per-test outcomes

# The workspace report of the 2d proof (.orchestrate/phase8/proofs/chatgpt-review-2026-12-05,
# test_2d_rust_workspace_compile_error_masked): crates/a has an ordinary failing test, crates/b does
# not compile. Written as the script before FX2 wrote it, with no exit lines.
A_FAILS = (
    "@@pca-package crates/a\n"
    "     Running unittests src/lib.rs (target/debug/deps/a-1)\n\n"
    "running 1 test\n"
    "test tests::old_fail ... FAILED\n\n"
    "failures:\n\n---- tests::old_fail stdout ----\npanicked at x\n\nfailures:\n    tests::old_fail\n\n"
    "test result: FAILED. 0 passed; 1 failed; 0 ignored; 0 measured; 0 filtered out; finished in 0.00s\n\n"
)
B_BROKEN = (
    "@@pca-package crates/b\n"
    "   Compiling b v0.1.0\n"
    "error[E0425]: cannot find value `y` in this scope\n"
    "error: could not compile `b` (lib test) due to 1 previous error\n"
)
CMD_A = f"{CARGO} -p a -- --test-threads=1"
CMD_B = f"{CARGO} -p b -- --test-threads=1"


def _exit(code: int, cmd: str) -> str:
    """The exit line the script echoes after a command that exits nonzero."""
    return f"@@pca-exit {code} {cmd}\n"


def test_script_echoes_each_failing_commands_own_exit(tmp_path: Path) -> None:
    script = rs._script([
        ("", ["sh", "-c", "exit 3"]),
        ("crates/b", ["true"]),
        ("crates/c", ["sh", "-c", "echo hi; exit 101"]),
    ])
    proc = subprocess.run(["sh", "-c", script], capture_output=True, text=True, timeout=30, check=False)
    assert proc.returncode == 1
    assert proc.stdout == (
        "@@pca-exit 3 sh -c 'exit 3'\n"
        "@@pca-package crates/b\n"
        "@@pca-package crates/c\n"
        "hi\n"
        "@@pca-exit 101 sh -c 'echo hi; exit 101'\n"
    )


def test_compile_failure_beside_a_failing_test_is_a_crash(tmp_path: Path) -> None:
    path = _report(tmp_path, A_FAILS + _exit(101, CMD_A) + B_BROKEN + _exit(101, CMD_B))
    with pytest.raises(ValueError, match="no failed test of its own") as info:
        RUST.read_report(path, exit_code=1)
    assert f"`{CMD_B}` exited 101" in str(info.value)
    assert CMD_A not in str(info.value)
    with pytest.raises(ValueError, match=re.escape(f"`{CMD_B}` exited 101")):
        RUST.read_outcomes(path, exit_code=1)


def test_the_2d_proof_report_is_a_crash(tmp_path: Path) -> None:
    """The proof's exact report, with no exit lines: crates/b's section holds no test binary."""
    path = _report(tmp_path, A_FAILS + B_BROKEN)
    with pytest.raises(ValueError, match="package crates/b ran no test binary"):
        RUST.read_report(path, selector=[], exit_code=1)


def test_a_root_command_that_does_not_compile_is_named(tmp_path: Path) -> None:
    lib_cmd = f"{CARGO} --lib -- tests::subs --exact --test-threads=1"
    it_cmd = f"{CARGO} --test it -- --test-threads=1"
    broken = "error[E0425]: cannot find value `y` in this scope\n"
    path = _report(tmp_path, LIB + _exit(101, lib_cmd) + broken + _exit(101, it_cmd))
    with pytest.raises(ValueError, match=re.escape(f"`{it_cmd}` exited 101")):
        RUST.read_report(path, exit_code=1)


def test_exit_lines_that_failed_tests_explain_change_nothing(tmp_path: Path) -> None:
    b_ok = "@@pca-package crates/b\n" + IT
    path = _report(tmp_path, A_FAILS + _exit(101, CMD_A) + b_ok)
    counts, failures = RUST.read_report(path, exit_code=1)
    assert counts == {**ZERO, "total": 3, "failed": 1, "passed": 2}
    assert [f.test for f in failures] == ["crates/a/src/lib.rs::tests::old_fail"]


def test_an_exit_line_inside_a_binary_is_incomplete(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="before its command exited"):
        RUST.read_report(_report(tmp_path, INCOMPLETE + _exit(101, CARGO)), exit_code=1)


def test_read_outcomes(tmp_path: Path) -> None:
    path = _report(tmp_path, LIB + IT + DOC)
    outcomes = RUST.read_outcomes(path, exit_code=101)
    assert outcomes == {
        "src/lib.rs::tests::adds": "passed",
        "src/lib.rs::tests::slow": "skipped",
        "src/lib.rs::tests::subs": "failed",
        "tests/it.rs::tests::adds": "passed",
        "tests/it.rs::tests::boom": "passed",
        "doctest::src/lib.rs - add (line 3)": "passed",
        "doctest::src/lib.rs - two (line 30)": "passed",
        "doctest::src/lib.rs - two (line 38)": "skipped",
    }
    counts, failures = RUST.read_report(path, exit_code=101)
    assert len(outcomes) == counts["total"]
    assert all(outcomes[f.test] == "failed" for f in failures)
    assert RUST.read_outcomes(path, selector=["tests/it.rs::tests::boom"]) == {
        "tests/it.rs::tests::boom": "passed"}
    assert RUST.read_outcomes(path, selector=["tests/it.rs::tests::nope"]) == {}


def _one(result: str) -> str:
    passed, failed = (1, 0) if result == "ok" else (0, 1)
    return (
        "     Running unittests src/lib.rs (target/debug/deps/demo-1)\n\n"
        f"running 1 test\ntest t ... {result}\n\n"
        f"test result: {'ok' if passed else 'FAILED'}. {passed} passed; {failed} failed; 0 ignored; "
        "0 measured; 0 filtered out; finished in 0.00s\n\n"
    )


def test_read_outcomes_keeps_the_most_severe_of_a_repeated_identity(tmp_path: Path) -> None:
    assert RUST.read_outcomes(_report(tmp_path, _one("ok") + _one("FAILED"))) == {"src/lib.rs::t": "failed"}
    assert RUST.read_outcomes(_report(tmp_path, _one("FAILED") + _one("ok"))) == {"src/lib.rs::t": "failed"}
