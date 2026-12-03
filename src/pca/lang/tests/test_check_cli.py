"""Phase 8 T14: tier-3 static checks: TypeScript command construction, the tsc and eslint parsers, and
check_cli's outcomes and refusal. Host-side; no test runs node, tsc or eslint (T15 runs them in the image)."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import pytest

import pca.lang.typescript as ts
import pca.sandbox.check_cli as check_cli
from pca.lang.typescript import (
    ESLINT_CONFIGS,
    TYPESCRIPT,
    StaticCheck,
    find_static_checks,
    parse_eslint,
    parse_tsc,
)
from pca.sandbox.verify import NotContained

TSC_OUT = (
    "src/a.ts(3,7): error TS2322: Type 'string' is not assignable to type 'number'.\n"
    "src/b.ts(10,1): error TS2345: Argument of type '{ a: number; }' is not assignable to "
    "parameter of type 'B'.\n"
    "  Property 'b' is missing in type '{ a: number; }' but required in type 'B'.\n"
)
TSC_CONFIG_ERROR = "error TS5083: Cannot read file '/t/repo/tsconfig.base.json'.\n"

# eslint --format json: one error and one warning in src/a.js, nothing in src/b.js. @TREE@ is the tree.
ESLINT_JSON = r"""[{"filePath":"@TREE@/src/a.js","messages":[{"ruleId":"no-unused-vars","severity":2,"message":"'x' is assigned a value but never used.","line":1,"column":5,"nodeType":"Identifier","messageId":"unusedVar","endLine":1,"endColumn":6},{"ruleId":"prefer-const","severity":1,"message":"'y' is never reassigned. Use 'const' instead.","line":2,"column":5,"nodeType":"Identifier","messageId":"useConst","endLine":2,"endColumn":6}],"suppressedMessages":[],"errorCount":1,"fatalErrorCount":0,"warningCount":1,"fixableErrorCount":0,"fixableWarningCount":1,"usedDeprecatedRules":[]},{"filePath":"@TREE@/src/b.js","messages":[],"suppressedMessages":[],"errorCount":0,"fatalErrorCount":0,"warningCount":0,"fixableErrorCount":0,"fixableWarningCount":0,"usedDeprecatedRules":[]}]"""
ESLINT_WARN_ONLY = r"""[{"filePath":"@TREE@/src/a.js","messages":[{"ruleId":"prefer-const","severity":1,"message":"'y' is never reassigned. Use 'const' instead.","line":2,"column":5}],"errorCount":0,"warningCount":1}]"""

ADD_TSCONFIG = (
    "diff --git a/tsconfig.json b/tsconfig.json\n"
    "new file mode 100644\n"
    "--- /dev/null\n"
    "+++ b/tsconfig.json\n"
    "@@ -0,0 +1 @@\n"
    "+{}\n"
)
BAD_PATCH = (
    "diff --git a/missing.ts b/missing.ts\n"
    "--- a/missing.ts\n"
    "+++ b/missing.ts\n"
    "@@ -1 +1 @@\n"
    "-old\n"
    "+new\n"
)

TS = {"devDependencies": {"typescript": "5.6.3"}}
ES = {"devDependencies": {"eslint": "9.15.0"}}
BOTH = {"devDependencies": {"typescript": "5.6.3", "eslint": "9.15.0"}}
ENV = TYPESCRIPT.static_env("/h")


def BIN(root: str) -> str:
    return os.path.join(root, "node_modules", ".bin")


def _proj(root: Path, pkg: dict[str, Any] | None, files: tuple[str, ...] = ()) -> str:
    """A project in `root`: package.json from `pkg` (None: no package.json) and empty `files`."""
    root.mkdir(parents=True, exist_ok=True)
    if pkg is not None:
        (root / "package.json").write_text(json.dumps(pkg))
    for rel in files:
        (root / rel).write_text("{}")
    return str(root)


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


def _contained(monkeypatch: pytest.MonkeyPatch) -> None:
    """Skip the containment guard for check() tests that run no static check binary."""
    monkeypatch.setattr(check_cli, "require_containment", lambda: None)
    monkeypatch.setattr(ts, "DEPS_NODE_MODULES", "/nonexistent/deps/node_modules")


def _names(checks: list[StaticCheck]) -> list[str]:
    return [c.name for c in checks]


def _eslint(text: str, tree: Path) -> str:
    return text.replace("@TREE@", str(tree))


# ------------------------------------------------------------------ command construction


def test_tsc_with_tsconfig_and_dependency(tmp_path: Path) -> None:
    root = _proj(tmp_path, TS, ("tsconfig.json",))
    checks = find_static_checks(root)
    assert len(checks) == 1
    c = checks[0]
    assert c.name == "tsc"
    assert c.argv == [os.path.join(BIN(root), "tsc"), "--noEmit", "--pretty", "false", "-p", "tsconfig.json"]
    assert c.parse is parse_tsc
    assert TYPESCRIPT.static_checks(root) == checks


def test_no_tsc_without_tsconfig(tmp_path: Path) -> None:
    assert find_static_checks(_proj(tmp_path, TS)) == []


def test_no_tsc_without_typescript_dependency(tmp_path: Path) -> None:
    root = _proj(tmp_path, {"dependencies": {"left-pad": "1"}}, ("tsconfig.json",))
    assert find_static_checks(root) == []


def test_tsc_from_dependencies(tmp_path: Path) -> None:
    root = _proj(tmp_path, {"dependencies": {"typescript": "5"}}, ("tsconfig.json",))
    assert _names(find_static_checks(root)) == ["tsc"]


@pytest.mark.parametrize("cfg", ESLINT_CONFIGS)
def test_eslint_per_config_file(tmp_path: Path, cfg: str) -> None:
    root = _proj(tmp_path, ES, (cfg,))
    checks = find_static_checks(root)
    assert len(checks) == 1
    c = checks[0]
    assert c.name == "eslint"
    assert c.argv == [os.path.join(BIN(root), "eslint"), "--format", "json", "."]
    assert c.parse is parse_eslint


def test_eslint_from_package_eslintconfig(tmp_path: Path) -> None:
    root = _proj(tmp_path, {"eslintConfig": {"root": True}, "devDependencies": {"eslint": "8"}})
    assert _names(find_static_checks(root)) == ["eslint"]


def test_no_eslint_without_dependency(tmp_path: Path) -> None:
    assert find_static_checks(_proj(tmp_path, TS, ("eslint.config.js",))) == []


def test_no_eslint_without_config(tmp_path: Path) -> None:
    assert find_static_checks(_proj(tmp_path, ES)) == []


def test_both_checks_in_order(tmp_path: Path) -> None:
    root = _proj(tmp_path, BOTH, ("tsconfig.json", "eslint.config.mjs"))
    checks = find_static_checks(root)
    assert _names(checks) == ["tsc", "eslint"]
    assert all(isinstance(c, StaticCheck) for c in checks)


def test_no_checks_for_missing_or_bad_package_json(tmp_path: Path) -> None:
    a = _proj(tmp_path / "a", None, ("tsconfig.json",))
    b = _proj(tmp_path / "b", None, ("tsconfig.json",))
    (tmp_path / "b" / "package.json").write_text("{")
    c = _proj(tmp_path / "c", None, ("tsconfig.json",))
    (tmp_path / "c" / "package.json").write_text("[1]")
    for root in (a, b, c):
        assert find_static_checks(root) == []


def test_static_env() -> None:
    assert TYPESCRIPT.static_env("/h") == {
        "PATH": "/usr/local/bin:/usr/bin:/bin", "HOME": "/h", "TMPDIR": "/h",
        "LC_ALL": "C.UTF-8", "LANG": "C.UTF-8", "CI": "true", "NO_COLOR": "1", "FORCE_COLOR": "0",
    }


# ------------------------------------------------------------------ parsers


def test_parse_tsc_issues() -> None:
    issues, warnings = parse_tsc(TSC_OUT, "/t/repo")
    assert warnings == []
    assert len(issues) == 2
    assert issues[0] == {
        "file": "src/a.ts", "line": 3, "code": "TS2322",
        "message": "Type 'string' is not assignable to type 'number'.",
    }
    assert issues[1]["file"] == "src/b.ts"
    assert issues[1]["line"] == 10
    assert issues[1]["code"] == "TS2345"
    assert issues[1]["message"].endswith(
        "\nProperty 'b' is missing in type '{ a: number; }' but required in type 'B'."
    )


def test_parse_tsc_absolute_path_made_relative() -> None:
    issues, _ = parse_tsc("/t/repo/src/a.ts(1,1): error TS1005: ';' expected.\n", "/t/repo")
    assert len(issues) == 1
    assert (issues[0]["file"], issues[0]["line"], issues[0]["code"]) == ("src/a.ts", 1, "TS1005")


def test_parse_tsc_config_error() -> None:
    assert parse_tsc(TSC_CONFIG_ERROR, "/t/repo") == (
        [{"file": "", "line": 0, "code": "TS5083",
          "message": "Cannot read file '/t/repo/tsconfig.base.json'."}],
        [],
    )


def test_parse_tsc_empty() -> None:
    assert parse_tsc("", "/t") == ([], [])
    assert parse_tsc("\n\n", "/t") == ([], [])


@pytest.mark.parametrize("text", ["Version 5.6.3\n", "  indented first line\n"])
def test_parse_tsc_unrecognised_line(text: str) -> None:
    with pytest.raises(ValueError):
        parse_tsc(text, "/t")


def test_parse_eslint_error_and_warning() -> None:
    issues, warnings = parse_eslint(ESLINT_JSON.replace("@TREE@", "/t/repo"), "/t/repo")
    assert issues == [{"file": "src/a.js", "line": 1, "code": "no-unused-vars",
                       "message": "'x' is assigned a value but never used."}]
    assert warnings == [{"file": "src/a.js", "line": 2, "code": "prefer-const",
                         "message": "'y' is never reassigned. Use 'const' instead."}]


def test_parse_eslint_warnings_only() -> None:
    issues, warnings = parse_eslint(ESLINT_WARN_ONLY.replace("@TREE@", "/t/repo"), "/t/repo")
    assert issues == []
    assert len(warnings) == 1


def test_parse_eslint_fatal_parse_error() -> None:
    text = (
        '[{"filePath":"/t/repo/a.js","messages":[{"ruleId":null,"fatal":true,"severity":2,'
        '"message":"Parsing error: Unexpected token","line":3,"column":1}]}]'
    )
    issues, _ = parse_eslint(text, "/t/repo")
    assert issues == [{"file": "a.js", "line": 3, "code": "", "message": "Parsing error: Unexpected token"}]


@pytest.mark.parametrize(
    "text",
    [
        "",
        "Oops! Something went wrong!",
        "{}",
        '[{"messages": []}]',
        '[{"filePath": "a.js", "messages": [{"severity": 0, "message": "x"}]}]',
    ],
)
def test_parse_eslint_invalid(text: str) -> None:
    with pytest.raises(ValueError):
        parse_eslint(text, "/t")


# ------------------------------------------------------------------ check_cli units


def test_none_result_and_summarize() -> None:
    none = check_cli.none_result()
    assert none == {"name": "none", "ran": False, "status": "none", "issues": [], "warnings": [],
                    "detail": "no static check is configured"}

    def r(status: str) -> dict[str, Any]:
        return check_cli.result("x", ran=True, status=status)

    s = check_cli.summarize
    assert s([]) == "none"
    assert s([none]) == "none"
    assert s([r("pass"), r("pass")]) == "pass"
    assert s([r("pass"), r("fail")]) == "fail"
    assert s([r("fail"), r("error")]) == "error"
    assert s([r("pass"), none]) == "error"


def test_result_caps_issue_lists() -> None:
    res = check_cli.result("tsc", ran=True, status="fail", issues=[{}] * 500, warnings=[{}] * 201)
    assert len(res["issues"]) == 200
    assert len(res["warnings"]) == 200


def test_run_check_missing_executable(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    calls = fake_run(monkeypatch, "", 0)
    res = check_cli.run_check(
        "tsc", [str(tmp_path / "node_modules/.bin/tsc"), "--noEmit"], parse_tsc,
        str(tmp_path), str(tmp_path), ENV,
    )
    assert res["ran"] is False
    assert res["status"] == "error"
    assert "executable not found" in res["detail"]
    assert calls == []


def test_run_check_tsc_fail(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    calls = fake_run(monkeypatch, TSC_OUT, 2)
    exe = _exe(tmp_path)
    res = check_cli.run_check("tsc", [exe, "--noEmit"], parse_tsc, str(tmp_path), str(tmp_path), ENV)
    assert res["status"] == "fail"
    assert res["ran"] is True
    assert len(res["issues"]) == 2
    cmd, _tree, _scratch, wall_s, cpu_s, mem_mb, fsize_mb = calls[0]
    assert cmd.argv == [exe, "--noEmit"]
    assert cmd.from_stdout is True
    assert cmd.env == ENV
    assert cmd.report == os.path.join(str(tmp_path), "check-tsc.out")
    assert (wall_s, cpu_s, mem_mb, fsize_mb) == (180, 150, 2048, 64)


def test_run_check_tsc_config_error_fails(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fake_run(monkeypatch, TSC_CONFIG_ERROR, 1)
    res = check_cli.run_check("tsc", [_exe(tmp_path)], parse_tsc, str(tmp_path), str(tmp_path), ENV)
    assert res["status"] == "fail"
    assert res["issues"][0]["code"] == "TS5083"


def test_run_check_tsc_clean_passes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fake_run(monkeypatch, "", 0)
    res = check_cli.run_check("tsc", [_exe(tmp_path)], parse_tsc, str(tmp_path), str(tmp_path), ENV)
    assert res["status"] == "pass"
    assert res["issues"] == []


def test_run_check_failed_invocation_without_issues(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_run(monkeypatch, "", 1, err="boom")
    res = check_cli.run_check("tsc", [_exe(tmp_path)], parse_tsc, str(tmp_path), str(tmp_path), ENV)
    assert res["status"] == "error"
    assert "exited 1" in res["detail"]
    assert "boom" in res["detail"]


def test_run_check_eslint_error_and_warning(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fake_run(monkeypatch, _eslint(ESLINT_JSON, tmp_path), 1)
    res = check_cli.run_check(
        "eslint", [_exe(tmp_path)], parse_eslint, str(tmp_path), str(tmp_path), ENV
    )
    assert res["status"] == "fail"
    assert len(res["issues"]) == 1
    assert res["issues"][0]["file"] == "src/a.js"
    assert len(res["warnings"]) == 1


def test_run_check_eslint_warnings_only_pass(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fake_run(monkeypatch, _eslint(ESLINT_WARN_ONLY, tmp_path), 0)
    res = check_cli.run_check(
        "eslint", [_exe(tmp_path)], parse_eslint, str(tmp_path), str(tmp_path), ENV
    )
    assert res["status"] == "pass"
    assert res["issues"] == []
    assert len(res["warnings"]) == 1


def test_run_check_unreadable_output(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fake_run(monkeypatch, "", 2, err="Oops! Something went wrong!")
    res = check_cli.run_check(
        "eslint", [_exe(tmp_path)], parse_eslint, str(tmp_path), str(tmp_path), ENV
    )
    assert res["status"] == "error"
    assert res["ran"] is True
    assert "unreadable eslint output" in res["detail"]


def test_run_check_timeout_and_overflow(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    exe = _exe(tmp_path)
    fake_run(monkeypatch, TSC_OUT, -9, timed_out=True)
    a = check_cli.run_check("tsc", [exe], parse_tsc, str(tmp_path), str(tmp_path), ENV)
    fake_run(monkeypatch, TSC_OUT, -25, overflowed=True)
    b = check_cli.run_check("tsc", [exe], parse_tsc, str(tmp_path), str(tmp_path), ENV)
    assert a["status"] == b["status"] == "error"
    assert "did not finish within 180s" in a["detail"]
    assert "output limit" in b["detail"]


# ------------------------------------------------------------------ check() and main()


def _refuse(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("pca.sandbox.verify.MARKER", "/nonexistent/pca-sandbox")


def test_check_refuses_outside_container(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _refuse(monkeypatch)
    with pytest.raises(NotContained) as excinfo:
        check_cli.check(None, _proj(tmp_path, TS))
    assert "will not run here" in str(excinfo.value)


def test_main_reports_the_refusal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _refuse(monkeypatch)
    monkeypatch.setattr(check_cli, "PATCH_FILE", str(tmp_path / "none.diff"))
    root = _proj(tmp_path / "r", TS)
    assert check_cli.main(["--lang", "typescript", root]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert len(lines) == 1
    assert lines[0].startswith("PCA-CHECK-JSON ")
    rep = json.loads(lines[0][len("PCA-CHECK-JSON "):])
    assert rep["status"] == "error"
    assert rep["checks"] == []
    assert rep["detail"].startswith("NotContained: ")


def test_main_usage(capsys: pytest.CaptureFixture[str]) -> None:
    for argv in ([], ["--lang"], ["a", "b"]):
        assert check_cli.main(argv) == 2
    assert capsys.readouterr().out == ""


def test_check_adapter_without_static_checks(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _contained(monkeypatch)
    repo = tmp_path / "py"
    repo.mkdir()
    (repo / "a.py").write_text("x = 1\n")
    assert check_cli.check(None, str(repo), lang="python") == {
        "status": "none", "checks": [check_cli.none_result()], "detail": "",
    }


def test_check_project_with_no_configured_check(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _contained(monkeypatch)
    root = _proj(tmp_path / "r", TS)
    rep = check_cli.check(None, root, lang="typescript")
    assert rep["status"] == "none"
    assert rep["checks"] == [check_cli.none_result()]


def test_check_patch_turns_on_tsc_and_missing_exe_is_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _contained(monkeypatch)
    root = _proj(tmp_path / "r", TS)
    calls = fake_run(monkeypatch, "", 0)
    rep = check_cli.check(ADD_TSCONFIG, root, lang="typescript")
    assert rep["status"] == "error"
    assert len(rep["checks"]) == 1
    c = rep["checks"][0]
    assert c["name"] == "tsc"
    assert c["ran"] is False
    assert "executable not found" in c["detail"]
    assert calls == []
    assert not os.path.exists(os.path.join(root, "tsconfig.json"))


def test_check_rejected_patch(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _contained(monkeypatch)
    root = _proj(tmp_path / "r", TS)
    rep = check_cli.check(BAD_PATCH, root, lang="typescript")
    assert rep["status"] == "error"
    assert rep["checks"] == []
    assert rep["detail"].startswith("patch rejected: ")


def test_check_missing_repo_and_unknown_language(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _contained(monkeypatch)
    a = check_cli.check(None, str(tmp_path / "nope"))
    b = check_cli.check(None, _proj(tmp_path / "r", TS), lang="cobol")
    assert a["status"] == b["status"] == "error"
    assert a["checks"] == b["checks"] == []
    assert a["detail"].startswith("no such repository: ")
    assert "cobol" in b["detail"]
