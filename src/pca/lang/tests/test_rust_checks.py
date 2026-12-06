"""Phase 8 T21: Rust tier 3: cargo check / clippy commands, the compiler-message parser, the
clippy probe, and check_cli's skipped and D43 outcomes. Host-side; no test here starts cargo.

The canned records follow `cargo check --message-format=json` as measured on
rust:1.100-slim-trixie (2026-12-01): reason, message.level, message.message, message.code
({"code": ...} or null) and message.spans (file_name, line_start, column_start, is_primary).
"""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path
from typing import Any

import pytest

import pca.lang.rust as rs
import pca.lang.rust_syntax as rust_syntax
import pca.sandbox.check_cli as check_cli
from pca.lang import for_name
from pca.lang.rust import CARGO_CHECK, CARGO_CLIPPY, RUST, parse_cargo_messages

PATH = "/usr/local/cargo/bin:/usr/local/bin:/usr/bin:/bin"
LOCK_ERR = (
    "error: the lock file /tmp/pca-check-x/repo/Cargo.lock needs to be updated but --frozen was "
    "passed to prevent this\n"
    "If you want to try to generate the lock file without accessing the network, remove the "
    "--frozen flag and use --offline instead.\n"
)


def span(file: str, line: int, primary: bool) -> dict[str, Any]:
    return {"file_name": file, "line_start": line, "line_end": line, "column_start": 5,
            "column_end": 12, "is_primary": primary, "label": None, "text": []}


def record(level: str, message: str, code: str | None = None,
           spans: list[dict[str, Any]] | None = None) -> str:
    """One compiler-message line in the measured shape."""
    return json.dumps({
        "reason": "compiler-message",
        "package_id": "path+file:///work/demo#0.1.0",
        "manifest_path": "/work/demo/Cargo.toml",
        "target": {"kind": ["lib"], "name": "demo", "src_path": "/work/demo/src/lib.rs"},
        "message": {
            "$message_type": "diagnostic",
            "level": level,
            "message": message,
            "code": None if code is None else {"code": code, "explanation": None},
            "spans": spans or [],
            "children": [],
            "rendered": f"{level}: {message}\n",
        },
    })


ARTIFACT = json.dumps({"reason": "compiler-artifact", "package_id": "path+file:///work/demo#0.1.0",
                       "fresh": False, "filenames": []})
FINISHED_OK = json.dumps({"reason": "build-finished", "success": True})
FINISHED_FAIL = json.dumps({"reason": "build-finished", "success": False})

ERROR_OUT = "\n".join([
    record("error", "mismatched types", "E0308",
           [span("src/lib.rs", 1, False), span("src/lib.rs", 2, True)]),
    record("error", "aborting due to 1 previous error"),
    record("failure-note", "For more information about this error, try `rustc --explain E0308`."),
    FINISHED_FAIL,
]) + "\n"
WARN_OUT = "\n".join([
    record("warning", "function `unused` is never used", "dead_code", [span("src/lib.rs", 7, True)]),
    record("warning", "unused variable: `x`", "unused_variables", [span("src/main.rs", 3, True)]),
    record("warning", "2 warnings emitted"),
    ARTIFACT,
    FINISHED_OK,
]) + "\n"
ISSUE = {"file": "src/lib.rs", "line": 2, "code": "E0308", "message": "mismatched types"}
WARNINGS = [
    {"file": "src/lib.rs", "line": 7, "code": "dead_code", "message": "function `unused` is never used"},
    {"file": "src/main.rs", "line": 3, "code": "unused_variables", "message": "unused variable: `x`"},
]


def _crate(root: Path, name: str = "demo") -> str:
    root.mkdir(parents=True, exist_ok=True)
    (root / "Cargo.toml").write_text(f'[package]\nname = "{name}"\nversion = "0.1.0"\n')
    return str(root)


def _consts(monkeypatch: pytest.MonkeyPatch, base: Path, *, present: bool) -> dict[str, Path]:
    paths = {
        "DEPS_CARGO_HOME": base / "deps" / "cargo-home",
        "DEPS_TARGET": base / "deps" / "target",
        "DEPS_TARGET_RO": base / "deps" / "target-ro",
        "IMAGE_CARGO_HOME": base / "usr" / "cargo",
        "RUSTUP_HOME": base / "usr" / "rustup",
    }
    for name, p in paths.items():
        if present:
            p.mkdir(parents=True)
        monkeypatch.setattr(rs, name, str(p))
    return paths


def _exe(tmp: Path, name: str = "tool") -> str:
    """An executable file that is never run (every run goes through fake_run)."""
    path = tmp / name
    path.write_text("#!/bin/sh\nexit 0\n")
    path.chmod(0o755)
    return str(path)


def fake_run(
    monkeypatch: pytest.MonkeyPatch, out: str, rc: int | None,
    timed_out: bool = False, overflowed: bool = False, err: str = "",
) -> list[tuple[Any, ...]]:
    """Replace check_cli._run_tests; return the list its calls are recorded in."""
    calls: list[tuple[Any, ...]] = []

    def run(cmd, tree, scratch, wall_s, cpu_s, mem_mb, fsize_mb):
        calls.append((cmd, tree, scratch, wall_s, cpu_s, mem_mb, fsize_mb))
        return out, err, rc, timed_out, overflowed

    monkeypatch.setattr(check_cli, "_run_tests", run)
    return calls


def _contained(monkeypatch: pytest.MonkeyPatch, tmp: Path, *, clippy: bool) -> None:
    """check() on the host: no containment guard, no /deps, `cargo` resolved to a fake path."""
    monkeypatch.setattr(check_cli, "require_containment", lambda: None)
    _consts(monkeypatch, tmp / "none", present=False)
    monkeypatch.setattr(rs, "_clippy_available", lambda tree, env: clippy)
    monkeypatch.setattr(check_cli, "_executable", lambda argv0, path: "/fake/" + argv0)


def _probe_env(tmp: Path) -> tuple[dict[str, str], str]:
    bindir = tmp / "bin"
    bindir.mkdir()
    cargo = _exe(bindir, "cargo")
    return {"PATH": str(bindir), "HOME": str(tmp)}, cargo


def test_parse_error_record_uses_the_primary_span() -> None:
    assert parse_cargo_messages(ERROR_OUT, "/t/repo") == ([ISSUE], [])


def test_parse_warnings_only() -> None:
    assert parse_cargo_messages(WARN_OUT, "/t/repo") == ([], WARNINGS)


def test_parse_null_code_absolute_path_and_spanless_error() -> None:
    link = "linking with `cc` failed: exit status: 1"
    text = "\n".join([
        record("error", "bad", None, [span("/t/repo/src/main.rs", 4, True)]),
        record("error", link),
        record("error", "outside", None, [span("/usr/local/cargo/registry/src/x/lib.rs", 9, True)]),
    ])
    issues, warnings = parse_cargo_messages(text, "/t/repo")
    assert issues == [
        {"file": "src/main.rs", "line": 4, "code": "", "message": "bad"},
        {"file": "", "line": 0, "code": "", "message": link},
        {"file": "/usr/local/cargo/registry/src/x/lib.rs", "line": 9, "code": "",
         "message": "outside"},
    ]
    assert warnings == []


def test_parse_internal_compiler_error_is_an_issue() -> None:
    text = record("error: internal compiler error", "unexpected panic", None,
                  [span("src/lib.rs", 1, True)])
    assert parse_cargo_messages(text, "/t/repo") == (
        [{"file": "src/lib.rs", "line": 1, "code": "", "message": "unexpected panic"}], [])


def test_parse_ignores_other_levels_reasons_and_non_json() -> None:
    text = "\n".join([
        "   Compiling demo v0.1.0 (/work/demo)",
        "{not json",
        "[1, 2]",
        record("note", "a note", None, [span("src/lib.rs", 1, True)]),
        record("help", "a help", None, [span("src/lib.rs", 1, True)]),
        record("failure-note", "spanless"),
        ARTIFACT,
        FINISHED_OK,
    ])
    assert parse_cargo_messages(text, "/t/repo") == ([], [])


def test_parse_empty() -> None:
    assert parse_cargo_messages("", "/t/repo") == ([], [])


@pytest.mark.parametrize("text", [
    '{"reason": "compiler-message", "message": "x"}',
    '{"reason": "compiler-message", "message": {"message": "no level"}}',
    '{"reason": "compiler-message"}',
])
def test_parse_malformed_compiler_message_raises(text: str) -> None:
    with pytest.raises(ValueError, match="compiler-message"):
        parse_cargo_messages(text, "/t/repo")


def test_check_argv() -> None:
    assert CARGO_CHECK == ["cargo", "check", "--offline", "--frozen", "--all-targets",
                           "--message-format=json"]
    assert CARGO_CLIPPY == ["cargo", "clippy", "--offline", "--frozen", "--all-targets",
                            "--message-format=json"]


def test_static_checks_with_clippy(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[tuple[str, dict[str, str]]] = []

    def probe(tree: str, env: dict[str, str]) -> bool:
        seen.append((tree, env))
        return True

    monkeypatch.setattr(rs, "_clippy_available", probe)
    tree = _crate(tmp_path / "r")
    checks = RUST.static_checks(tree)
    assert [tuple(c) for c in checks] == [
        ("cargo check", CARGO_CHECK, parse_cargo_messages),
        ("cargo clippy", CARGO_CLIPPY, parse_cargo_messages),
    ]
    assert seen[0][0] == tree
    assert seen[0][1]["PATH"] == PATH


def test_static_checks_without_clippy(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(rs, "_clippy_available", lambda tree, env: False)
    checks = RUST.static_checks(_crate(tmp_path / "r"))
    assert [(c.name, c.argv) for c in checks] == [
        ("cargo check", CARGO_CHECK), ("cargo clippy", [])]


@pytest.mark.parametrize(("rc", "expected"), [(0, True), (1, False), (101, False)])
def test_clippy_probe_exit_code(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, rc: int, expected: bool
) -> None:
    env, cargo = _probe_env(tmp_path)
    calls: list[tuple[Any, Any]] = []

    def run(argv, **kwargs):
        calls.append((argv, kwargs))
        return subprocess.CompletedProcess(argv, rc, b"", b"")

    monkeypatch.setattr(rs.subprocess, "run", run)
    assert rs._clippy_available(str(tmp_path), env) is expected
    argv, kwargs = calls[0]
    assert argv == [cargo, "clippy", "--version"]
    assert kwargs["env"] == env
    assert kwargs["cwd"] == str(tmp_path)
    assert kwargs["timeout"] == rs.CLIPPY_PROBE_S


@pytest.mark.parametrize("exc", [FileNotFoundError("cargo"), subprocess.TimeoutExpired(["cargo"], 30)])
def test_clippy_probe_that_cannot_run_is_absent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, exc: Exception
) -> None:
    env, _cargo = _probe_env(tmp_path)

    def run(argv, **kwargs):
        raise exc

    monkeypatch.setattr(rs.subprocess, "run", run)
    assert rs._clippy_available(str(tmp_path), env) is False


def test_clippy_probe_without_cargo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[Any] = []
    monkeypatch.setattr(rs.subprocess, "run", lambda *a, **k: calls.append(a))
    assert rs._clippy_available(str(tmp_path), {"PATH": str(tmp_path / "empty")}) is False
    assert calls == []


def test_static_env_matches_test_env_with_deps(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = _consts(monkeypatch, tmp_path / "c", present=True)
    root = _crate(tmp_path / "root")
    static = RUST.static_env("/h")
    test_env = RUST.test_command(root, "/h", [], "/r").env
    for key in ("PATH", "CARGO_HOME", "RUSTUP_HOME", "CARGO_TARGET_DIR", "HOME"):
        assert static[key] == test_env[key]
    assert static["CARGO_TARGET_DIR"] == str(paths["DEPS_TARGET"])


def test_static_env_without_deps(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _consts(monkeypatch, tmp_path / "c", present=False)
    assert RUST.static_env("/h") == {
        "PATH": PATH, "HOME": "/h", "TMPDIR": "/h", "LC_ALL": "C.UTF-8", "LANG": "C.UTF-8",
        "CARGO_TERM_COLOR": "never",
    }


def _run_cargo_check(tmp: Path) -> tuple[dict[str, Any], str]:
    exe = _exe(tmp, "cargo")
    res = check_cli.run_check(
        "cargo check", [exe, *CARGO_CHECK[1:]], parse_cargo_messages, str(tmp), str(tmp),
        RUST.static_env("/h"),
    )
    return res, exe


def test_run_check_error_record_fails(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    calls = fake_run(monkeypatch, ERROR_OUT, 101)
    res, exe = _run_cargo_check(tmp_path)
    assert res["status"] == "fail"
    assert res["ran"] is True
    assert res["issues"] == [ISSUE]
    cmd = calls[0][0]
    assert cmd.argv == [exe, *CARGO_CHECK[1:]]
    assert cmd.from_stdout is True
    assert cmd.report == os.path.join(str(tmp_path), "check-cargo_check.out")


def test_run_check_warnings_only_passes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fake_run(monkeypatch, WARN_OUT, 0)
    res, _ = _run_cargo_check(tmp_path)
    assert res["status"] == "pass"
    assert res["issues"] == []
    assert res["warnings"] == WARNINGS
    assert res["detail"] == "no issues, 2 warning(s)"


def test_run_check_frozen_lockfile_is_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_run(monkeypatch, "", 101, err=LOCK_ERR)
    res, _ = _run_cargo_check(tmp_path)
    assert res["status"] == "error"
    assert res["ran"] is True
    assert res["issues"] == []
    assert "cargo check exited 101 and reported no issue" in res["detail"]
    assert "needs to be updated but --frozen was passed" in res["detail"]


def test_run_check_warnings_with_nonzero_exit_is_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_run(monkeypatch, WARN_OUT, 101, err="error: could not compile `demo`\n")
    res, _ = _run_cargo_check(tmp_path)
    assert res["status"] == "error"
    assert res["warnings"] == WARNINGS


def test_run_check_keeps_the_last_20_stderr_lines(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    err = "".join(f"L{i:02d}\n" for i in range(30))
    fake_run(monkeypatch, "", 101, err=err)
    res, _ = _run_cargo_check(tmp_path)
    assert "L10" in res["detail"]
    assert "L29" in res["detail"]
    assert "L09" not in res["detail"]


def test_tail_bounds() -> None:
    assert check_cli._tail("") == ""
    assert check_cli._tail("a\nb\n") == "a\nb"
    assert check_cli._tail("x" * 5000) == "..." + "x" * check_cli.TAIL_CHARS


def test_skipped_result_and_summarize() -> None:
    skipped = check_cli.skipped_result("cargo clippy")
    assert skipped == {
        "name": "cargo clippy", "ran": False, "status": "skipped", "issues": [], "warnings": [],
        "detail": "cargo clippy is not available in this image; it did not run, which is not a pass",
    }

    def st(s: str) -> dict[str, Any]:
        return check_cli.result("c", ran=True, status=s)

    summarize = check_cli.summarize
    assert summarize([st("pass"), skipped]) == "pass"
    assert summarize([st("fail"), skipped]) == "fail"
    assert summarize([st("error"), skipped]) == "error"
    assert summarize([skipped]) == "none"
    assert summarize([st("pass"), check_cli.none_result()]) == "error"


def test_check_rust_without_clippy(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _contained(monkeypatch, tmp_path, clippy=False)
    calls = fake_run(monkeypatch, WARN_OUT, 0)
    rep = check_cli.check(None, _crate(tmp_path / "r"), lang="rust")
    assert rep["status"] == "pass"
    assert [c["name"] for c in rep["checks"]] == ["cargo check", "cargo clippy"]
    assert rep["checks"][0]["status"] == "pass"
    assert rep["checks"][0]["warnings"] == WARNINGS
    assert rep["checks"][1] == check_cli.skipped_result("cargo clippy")
    assert len(calls) == 1
    cmd = calls[0][0]
    assert cmd.argv == ["/fake/cargo", *CARGO_CHECK[1:]]
    assert cmd.env == RUST.static_env(cmd.env["HOME"])


def test_check_rust_with_clippy(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _contained(monkeypatch, tmp_path, clippy=True)
    calls = fake_run(monkeypatch, WARN_OUT, 0)
    rep = check_cli.check(None, _crate(tmp_path / "r"), lang="rust")
    assert rep["status"] == "pass"
    assert [(c["name"], c["status"], c["ran"]) for c in rep["checks"]] == [
        ("cargo check", "pass", True), ("cargo clippy", "pass", True)]
    assert [c[0].argv for c in calls] == [
        ["/fake/cargo", *CARGO_CHECK[1:]], ["/fake/cargo", *CARGO_CLIPPY[1:]]]


def test_rust_adapter_has_a_syntax_module() -> None:
    assert RUST.syntax_module == "pca.lang.rust_syntax"
    assert for_name("rust").syntax() is rust_syntax


def test_check_rust_frozen_lockfile_is_never_a_pass(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _contained(monkeypatch, tmp_path, clippy=False)
    fake_run(monkeypatch, "", 101, err=LOCK_ERR)
    rep = check_cli.check(None, _crate(tmp_path / "r"), lang="rust")
    assert rep["status"] == "error"
    assert rep["checks"][0]["status"] == "error"
    assert "--frozen was passed" in rep["checks"][0]["detail"]


# ---------------------------------------------------------------- FX2: de-duplication keeps columns


def _at(file: str, line: int, column: int) -> dict[str, Any]:
    s = span(file, line, True)
    s["column_start"] = column
    return s


def test_parse_drops_only_a_true_duplicate() -> None:
    """--all-targets reports a lib diagnostic twice (the lib, then its test harness): the same
    primary span, kept once. Two errors on one line at different columns are two issues."""
    lib = record("error", "mismatched types", "E0308", [_at("src/lib.rs", 2, 9)])
    other_column = record("error", "mismatched types", "E0308", [_at("src/lib.rs", 2, 17)])
    warn = record("warning", "unused variable: `x`", "unused_variables", [_at("src/lib.rs", 3, 9)])
    issues, warnings = parse_cargo_messages("\n".join([lib, warn, lib, warn, other_column]), "/t/repo")
    assert issues == [ISSUE, ISSUE]
    assert warnings == [
        {"file": "src/lib.rs", "line": 3, "code": "unused_variables", "message": "unused variable: `x`"}
    ]
