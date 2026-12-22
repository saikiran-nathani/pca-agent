"""pca verify-patch and pca capabilities, with a fake container runner. No Docker, no model, no network."""

from __future__ import annotations

import hashlib
import io
import json
import os
import platform
import subprocess
import sys
import textwrap
import threading
from pathlib import Path

import pytest

from pca import cli, verifypatch
from pca._version import __version__
from pca.agent.bridge import VerifierUnavailable
from pca.sandbox.verify import Failure, Report

T = "tests/test_calc.py::test_add"     # the node id a host names
NAME = "tests.test_calc::test_add"     # the identity a JUnit report gives the same test
OTHER = "tests.test_calc::test_other"

CALC = "def add(a, b):\n    return a - b\n"
TEST_FILE = "from demo.calc import add\ndef test_add():\n    assert add(2, 3) == 5\n"
CLEAN = (
    "diff --git a/src/demo/calc.py b/src/demo/calc.py\n"
    "--- a/src/demo/calc.py\n"
    "+++ b/src/demo/calc.py\n"
    "@@ -1,2 +1,2 @@\n"
    " def add(a, b):\n"
    "-    return a - b\n"
    "+    return a + b\n"
)
TEST_EDIT = (
    "diff --git a/tests/test_calc.py b/tests/test_calc.py\n"
    "--- a/tests/test_calc.py\n"
    "+++ b/tests/test_calc.py\n"
    "@@ -1,3 +1,3 @@\n"
    " from demo.calc import add\n"
    " def test_add():\n"
    "-    assert add(2, 3) == 5\n"
    "+    assert True\n"
)
SMUGGLED = CLEAN + (  # a traditional header pair inside calc.py's section: git apply would create pytest.ini
    "--- /dev/null\n"
    "+++ b/pytest.ini\n"
    "@@ -0,0 +1,2 @@\n"
    "+[pytest]\n"
    "+addopts = -k nothing\n"
)
PLAIN = CLEAN.split("\n", 1)[1]  # the same change without its `diff --git` line


@pytest.fixture
def repo(tmp_path):
    root = tmp_path / "repo"
    (root / "src" / "demo").mkdir(parents=True)
    (root / "tests").mkdir()
    (root / "pyproject.toml").write_text('[project]\nname = "demo"\nversion = "0.1.0"\n')
    (root / "src" / "demo" / "__init__.py").write_text("")
    (root / "src" / "demo" / "calc.py").write_text(CALC)
    (root / "tests" / "test_calc.py").write_text(TEST_FILE)
    return root


def write_patch(tmp_path, text: str) -> str:
    path = tmp_path / "change.diff"
    path.write_bytes(text.encode())  # exact bytes: write_text would translate "\n" on a Windows host
    return str(path)


def sha(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def rep(status: str, outcomes: dict | None = None, *, detail: str = "", applied: bool = True) -> Report:
    outcomes = dict(outcomes or {})
    failing = [t for t, o in outcomes.items() if o in ("failed", "errored")]
    return Report(status=status, applied=applied, outcomes=outcomes, detail=detail,
                  passed=sum(o == "passed" for o in outcomes.values()), failed=len(failing),
                  total=len(outcomes),
                  failures=[Failure(test=t, kind="failure", message="assert -1 == 5", text="E  assert -1 == 5")
                            for t in failing])


class FakeRunner:
    """Stands in for ContainerVerifier: answers by (patched or not, the named test or anything else), and
    records every (patch, selector) it was given. An answer that is an exception is raised."""

    def __init__(self, **answers):
        self.answers = answers
        self.calls: list[tuple[str | None, list[str]]] = []

    def __call__(self, patch, selector=None, **kw):
        self.calls.append((patch, list(selector or [])))
        key = ("patched" if patch else "clean") + ("_sel" if selector == [T] else "_suite")
        answer = self.answers[key]
        if isinstance(answer, BaseException):
            raise answer
        return answer


def fixes() -> FakeRunner:
    """The target fails before and passes after; the suite gains it and loses nothing."""
    return FakeRunner(patched_sel=rep("pass", {NAME: "passed"}), clean_sel=rep("fail", {NAME: "failed"}),
                      clean_suite=rep("fail", {NAME: "failed", OTHER: "passed"}),
                      patched_suite=rep("pass", {NAME: "passed", OTHER: "passed"}))


def never(repo):
    raise AssertionError("no verifier may be built for this patch")


def run(repo, tmp_path, text, runner, tests=(T,)):
    return verifypatch.verify_patch(str(repo), write_patch(tmp_path, text), list(tests), lambda r: runner)


def labels(out):
    return [r["label"] for r in out["runs"]]


# -- verify_patch ---------------------------------------------------------------------------------

def test_clean_patch_that_fixes_the_test_is_verified(repo, tmp_path):
    runner = fixes()
    out, code = run(repo, tmp_path, CLEAN, runner)
    assert (out["verdict"], code) == ("verified", 0)
    assert out["submitted_patch_sha256"] == out["applied_patch_sha256"] == sha(CLEAN)
    assert out["mismatch"] is False and out["stripped_files"] == []
    assert labels(out) == ["selected", "before", "suite_before", "suite_after"]
    assert runner.calls[0] == (CLEAN, [T])
    assert out["tests"] == [{"test": NAME, "nodeid": T, "before": "failed", "after": "passed"}]
    assert out["evidence"]["after"] == {NAME: "pass"} and out["evidence"]["patch_sha256"] == sha(CLEAN)
    assert out["score"]["fixed"] is True and out["diagnostics"] == []
    assert out["base"] is not None and len(out["base"]) == 64 and out["base_moved"] is False
    assert out["protocol"] == 1 and out["pca_version"] == __version__ and out["language"] == "python"


def test_patch_that_does_not_apply_is_patch_rejected(repo, tmp_path):
    runner = FakeRunner(patched_sel=rep("patch_rejected", detail="error: patch failed: src/demo/calc.py:1",
                                        applied=False))
    out, code = run(repo, tmp_path, CLEAN, runner)
    assert (out["verdict"], code) == ("patch_rejected", 1)
    assert "patch failed" in out["detail"] and labels(out) == ["selected"]
    assert out["diagnostics"][0]["kind"] == "patch_rejected" and out["diagnostics"][0]["run"] == "selected"


def test_patch_touching_a_protected_test_is_measured_without_it(repo, tmp_path):
    runner = fixes()
    out, code = run(repo, tmp_path, CLEAN + TEST_EDIT, runner)
    assert (out["verdict"], code) == ("verified", 0)
    assert out["mismatch"] is True
    assert out["submitted_patch_sha256"] == sha(CLEAN + TEST_EDIT)
    assert out["applied_patch_sha256"] == sha(CLEAN)
    assert out["stripped_files"] == ["tests/test_calc.py"]
    assert {patch for patch, _ in runner.calls} == {CLEAN, None}  # the test edit never reached the container


def test_header_pair_hidden_in_a_section_drops_that_section(repo, tmp_path):
    out, code = verifypatch.verify_patch(str(repo), write_patch(tmp_path, SMUGGLED), [T], never)
    assert (out["verdict"], code) == ("patch_rejected", 1)
    assert out["mismatch"] is True and out["applied_patch_sha256"] == ""
    assert "pytest.ini" in out["stripped_files"] and "src/demo/calc.py" in out["stripped_files"]


def test_plain_diff_without_git_headers_is_refused_before_any_run(repo, tmp_path):
    out, code = verifypatch.verify_patch(str(repo), write_patch(tmp_path, PLAIN), [T], never)
    assert (out["verdict"], code) == ("patch_rejected", 1)
    assert "diff --git" in out["detail"] and out["runs"] == []


def test_empty_patch_is_refused(repo, tmp_path):
    out, code = verifypatch.verify_patch(str(repo), write_patch(tmp_path, " \n"), [T], never)
    assert (out["verdict"], code, out["detail"]) == ("patch_rejected", 1, "the patch is empty")


def test_target_still_failing_is_failed_with_diagnostics(repo, tmp_path):
    runner = FakeRunner(patched_sel=rep("fail", {NAME: "failed"}))
    out, code = run(repo, tmp_path, CLEAN, runner)
    assert (out["verdict"], code) == ("failed", 1)
    assert labels(out) == ["selected"]
    assert out["tests"] == [{"test": NAME, "nodeid": T, "before": None, "after": "failed"}]
    d = out["diagnostics"][0]
    assert (d["run"], d["test"], d["kind"], d["message"]) == ("selected", NAME, "failure", "assert -1 == 5")


def test_new_suite_failure_is_failed_and_named(repo, tmp_path):
    runner = fixes()
    runner.answers["patched_suite"] = rep("fail", {NAME: "passed", OTHER: "failed"})
    out, code = run(repo, tmp_path, CLEAN, runner)
    assert (out["verdict"], code) == ("failed", 1)
    assert out["score"]["newly_failing"] == [OTHER] and OTHER in out["detail"]
    assert labels(out) == ["selected", "before", "suite_before", "suite_after", "rerun"]
    assert out["regression"]["failing"] == [OTHER]
    assert any(d["test"] == OTHER and d["run"] == "suite_after" for d in out["diagnostics"])


def test_verifier_unavailable_at_build_is_env_error(repo, tmp_path):
    def no_docker(repo):
        raise VerifierUnavailable("docker is not on PATH")

    out, code = verifypatch.verify_patch(str(repo), write_patch(tmp_path, CLEAN), [T], no_docker)
    assert (out["verdict"], code) == ("env_error", 2)
    assert out["runs"] == [] and "docker is not on PATH" in out["diagnostics"][-1]["message"]
    assert out["diagnostics"][-1]["kind"] == "env_error"


def test_verifier_failing_mid_run_is_env_error_and_keeps_the_runs_so_far(repo, tmp_path):
    runner = fixes()
    runner.answers["clean_sel"] = VerifierUnavailable("no report from the container (exit 125)")
    out, code = run(repo, tmp_path, CLEAN, runner)
    assert (out["verdict"], code) == ("env_error", 2)
    assert labels(out) == ["selected"] and "exit 125" in out["detail"]


def test_repository_changing_during_the_run_is_env_error(repo, tmp_path):
    runner = fixes()
    inner = runner.__call__

    def writes_then_answers(patch, selector=None, **kw):
        (repo / "src" / "demo" / "calc.py").write_text("def add(a, b):\n    return 0\n")
        return inner(patch, selector, **kw)

    out, code = run(repo, tmp_path, CLEAN, writes_then_answers)
    assert (out["verdict"], code) == ("env_error", 2) and out["base_moved"] is True


def test_no_test_named_makes_the_whole_suite_the_check(repo, tmp_path):
    runner = fixes()
    out, code = run(repo, tmp_path, CLEAN, runner, tests=())
    assert (out["verdict"], code, out["mode"]) == ("verified", 0, "suite")
    assert labels(out) == ["suite_after", "suite_before"]
    assert out["tests"] == [{"test": NAME, "nodeid": T, "before": "failed", "after": "passed"}]


def test_missing_repository_or_patch_file_is_a_bad_argument(repo, tmp_path):
    out, code = verifypatch.verify_patch(str(tmp_path / "nope"), write_patch(tmp_path, CLEAN), [T], never)
    assert code == 2 and "no such repository" in out["error"]
    out, code = verifypatch.verify_patch(str(repo), str(tmp_path / "missing.diff"), [T], never)
    assert code == 2 and "cannot read the patch" in out["error"]


def test_exit_codes_follow_the_cli_contract():
    assert verifypatch.EXIT_CODES == {"verified": cli.EXIT_DONE, "failed": cli.EXIT_NOT_DONE,
                                      "patch_rejected": cli.EXIT_NOT_DONE, "env_error": cli.EXIT_ERROR}
    assert set(verifypatch.EXIT_CODES) == set(verifypatch.VERDICTS)


# -- capabilities ---------------------------------------------------------------------------------

def docker_run(answer):
    def run(argv, **kw):
        if isinstance(answer, BaseException):
            raise answer
        return subprocess.CompletedProcess(argv, 0, answer, "")
    return run


def test_capabilities_shape():
    caps = verifypatch.capabilities(docker_run("29.8.2\n"))
    assert set(caps) == {"protocol", "pca_version", "python", "languages", "docker", "features", "verify_patch"}
    assert caps["protocol"] == 1 and caps["pca_version"] == __version__
    assert caps["python"] == platform.python_version()
    assert caps["languages"] == ["python", "typescript", "rust"]
    assert caps["docker"] == {"reachable": True, "detail": "server 29.8.2", "server": "29.8.2"}
    assert caps["features"] == ["verify-patch"]
    assert caps["verify_patch"]["exit_codes"] == verifypatch.EXIT_CODES
    json.dumps(caps)  # one JSON object, nothing that does not serialize


def test_capabilities_reports_docker_unreachable_and_still_answers():
    caps = verifypatch.capabilities(docker_run(FileNotFoundError(2, "No such file", "docker")))
    assert caps["docker"]["reachable"] is False and "not found" in caps["docker"]["detail"]
    assert caps["docker"]["server"] is None


# -- through the real CLI, flags and `pca call` ---------------------------------------------------

def cli_run(argv, deps):
    buf = io.StringIO()
    return cli.main(argv, deps=deps, out=buf), json.loads(buf.getvalue())


def test_cli_and_call_give_the_same_receipt(repo, tmp_path):
    patch = write_patch(tmp_path, CLEAN)
    code, flags = cli_run(["verify-patch", "--repo", str(repo), "--patch", patch, "--test", T, "--json"],
                          cli.Deps(make_verifier=lambda r: fixes()))
    req = json.dumps({"command": "verify-patch", "repo": str(repo), "patch": patch, "test": [T]})
    code2, called = cli_run(["call", req], cli.Deps(make_verifier=lambda r: fixes()))
    assert code == code2 == 0
    assert flags["command"] == called["command"] == "verify-patch"
    assert flags == called and flags["verdict"] == "verified"


def test_cli_verify_patch_env_error_exits_2(repo, tmp_path):
    def no_docker(repo):
        raise VerifierUnavailable("docker is not on PATH")

    code, out = cli_run(["verify-patch", "--repo", str(repo), "--patch", write_patch(tmp_path, CLEAN),
                         "--json"], cli.Deps(make_verifier=no_docker))
    assert (code, out["verdict"]) == (2, "env_error")


def test_call_verify_patch_without_its_required_options_is_refused():
    code, out = cli_run(["call", '{"command": "verify-patch"}'], cli.Deps())
    assert code == 2 and "needs" in out["error"]


def test_cli_and_call_capabilities():
    deps = cli.Deps(run=docker_run("29.8.2\n"))
    code, flags = cli_run(["capabilities", "--json"], deps)
    code2, called = cli_run(["call", '{"command": "capabilities"}'], deps)
    assert code == code2 == 0 and flags == called
    assert flags["command"] == "capabilities" and flags["features"] == ["verify-patch"]


# -- design-review findings (REVIEW-FIXES.md): each test failed before its fix ---------------------

class SeqRunner:
    """Answers by call order: answers[i] is the Report (or exception) for the i-th call."""

    def __init__(self, *answers):
        self.answers = list(answers)
        self.calls: list[tuple[str | None, list[str]]] = []

    def __call__(self, patch, selector=None, **kw):
        self.calls.append((patch, list(selector or [])))
        answer = self.answers[len(self.calls) - 1]
        if isinstance(answer, BaseException):
            raise answer
        return answer


class Measuring(FakeRunner):
    """A FakeRunner that, like ContainerVerifier, records what it measured on `last_measured`."""

    def __init__(self, measured: str, **answers):
        super().__init__(**answers)
        self.measured = measured
        self.last_measured: dict = {}

    def __call__(self, patch, selector=None, **kw):
        report = super().__call__(patch, selector, **kw)
        self.last_measured = {"patch_sha256": self.measured if patch else "", "protected": []}
        return report


def bare(status: str, *, applied: bool = True, **counts) -> Report:
    return Report(status=status, applied=applied, **counts)


def ok_suite(**kw) -> FakeRunner:
    both = rep("pass", {NAME: "passed", OTHER: "passed"})
    return FakeRunner(patched_suite=both, clean_suite=rep("pass", {NAME: "passed", OTHER: "passed"}), **kw)


# VERIFY-PATCH-1: suite mode must see an applied report with positive execution evidence

@pytest.mark.parametrize("after", [
    bare("pass"),                                                         # zero counts
    bare("pass", applied=False, passed=2, total=2, outcomes={NAME: "passed", OTHER: "passed"}),  # unapplied
    bare("pass", skipped=2, total=2, outcomes={NAME: "skipped", OTHER: "skipped"}),              # skipped only
], ids=["zero-count", "unapplied", "skipped-only"])
def test_suite_mode_needs_an_applied_report_with_passing_tests(repo, tmp_path, after):
    runner = FakeRunner(patched_suite=after, clean_suite=rep("pass", {NAME: "passed", OTHER: "passed"}))
    out, code = run(repo, tmp_path, CLEAN, runner, tests=())
    assert (out["verdict"], code) == ("env_error", 2)


def test_all_green_suite_is_verified_and_carries_evidence(repo, tmp_path):
    out, code = run(repo, tmp_path, CLEAN, ok_suite(), tests=())
    assert (out["verdict"], code) == ("verified", 0)
    assert out["tests"] == []  # nothing changed outcome
    ev = out["evidence"]
    assert ev["status"] == "fixed" and ev["patch_sha256"] == sha(CLEAN)
    assert ev["after"] == {NAME: "pass", OTHER: "pass"} and ev["after_from"] == "outcomes"


# VERIFY-PATCH-2: an unusable suite baseline cannot certify "the suite lost nothing"

def test_timed_out_suite_baseline_is_env_error_not_verified(repo, tmp_path):
    runner = FakeRunner(patched_sel=rep("pass", {NAME: "passed"}), clean_sel=rep("fail", {NAME: "failed"}),
                        clean_suite=bare("timeout", detail="no report in 600s"),
                        patched_suite=rep("pass", {NAME: "passed"}))
    out, code = run(repo, tmp_path, CLEAN, runner)
    assert (out["verdict"], code) == ("env_error", 2)
    assert "suite_before" in out["detail"] and "timeout" in out["detail"]


@pytest.mark.parametrize("selected", [bare("pass"), bare("pass", applied=False, passed=1, total=1,
                                                         outcomes={NAME: "passed"})],
                         ids=["zero-count", "unapplied"])
def test_selected_run_needs_positive_execution_evidence(repo, tmp_path, selected):
    runner = fixes()
    runner.answers["patched_sel"] = selected
    out, code = run(repo, tmp_path, CLEAN, runner)
    assert out["verdict"] != "verified" and code != 0


# VERIFY-PATCH-3: sections git applies must be read the way git reads them

NOPREFIX_MODE = "diff --git tests/test_calc.py tests/test_calc.py\nold mode 100644\nnew mode 100755\n"


def test_mode_only_change_to_a_test_file_without_prefixes_is_dropped(repo, tmp_path):
    runner = fixes()
    out, code = run(repo, tmp_path, CLEAN + NOPREFIX_MODE, runner)
    assert (out["verdict"], code) == ("verified", 0)
    assert out["stripped_files"] == ["tests/test_calc.py"]
    assert all("test_calc.py" not in (p or "") for p, _ in runner.calls)


def test_other_header_spellings_are_read(repo):
    keep = lambda p: p.startswith("tests/")  # noqa: E731
    quoted = 'diff --git "a/tests/t\\303\\244.py" "b/tests/t\\303\\244.py"\nold mode 100644\nnew mode 100755\n'
    mnemonic = "diff --git i/tests/t.py w/tests/t.py\nold mode 100644\nnew mode 100755\n"
    for section in (quoted, mnemonic):
        assert verifypatch.strip_protected(CLEAN + section, keep)[0] == CLEAN


def test_a_section_whose_paths_cannot_be_resolved_is_refused(repo, tmp_path):
    odd = "diff --git foo bar baz\nold mode 100644\nnew mode 100755\n"
    out, code = verifypatch.verify_patch(str(repo), write_patch(tmp_path, CLEAN + odd), [T], never)
    assert (out["verdict"], code) == ("patch_rejected", 1) and "paths" in out["detail"]


# VERIFY-PATCH-4: the product path must not import the benchmark's Unix-only modules

BLOCK_UNIX = "for m in ('resource', 'fcntl', 'termios', 'pwd', 'grp'): sys.modules[m] = None  # as on native Windows\n"


def _python(code: str):
    return subprocess.run([sys.executable, "-c", "import sys\n" + BLOCK_UNIX + textwrap.dedent(code)],
                          capture_output=True, text=True, timeout=120,
                          env={**os.environ, "PYTHONPATH": str(Path(cli.__file__).parents[1])})


def test_the_benchmark_module_imports_where_the_resource_module_does_not_exist():
    p = _python("import pca.board.rivals\nprint('ok')")
    assert p.returncode == 0, p.stderr[-600:]


@pytest.mark.xfail(strict=True, reason="NEEDS-SANDBOX: src/pca/sandbox/executor.py:28 has a top-level "
                                       "`import resource`, reached through pca.agent.receipt -> snapshot -> "
                                       "sandbox.verify -> sandbox.executor; see REVIEW-FIXES.md")
def test_capabilities_runs_where_the_resource_module_does_not_exist():
    p = _python("""
        import io, json, subprocess
        from pca import cli
        def run(argv, **kw):
            return subprocess.CompletedProcess(argv, 0, "29.8.2\\n", "")
        buf = io.StringIO()
        rc = cli.main(["capabilities", "--json"], deps=cli.Deps(run=run), out=buf)
        print(rc, json.loads(buf.getvalue())["docker"]["reachable"])
    """)
    assert p.returncode == 0, p.stderr[-600:]
    assert p.stdout.split() == ["0", "True"]


# VERIFY-PATCH-5: a base that was never measured, or that moved between runs, is not a verification

def test_unavailable_base_digest_is_env_error_before_any_run(repo, tmp_path, monkeypatch):
    monkeypatch.setattr(verifypatch, "_base", lambda r: None)
    out, code = verifypatch.verify_patch(str(repo), write_patch(tmp_path, CLEAN), [T], never)
    assert (out["verdict"], code) == ("env_error", 2) and out["base"] is None and out["runs"] == []


def test_source_changed_between_runs_and_restored_is_env_error(repo, tmp_path):
    runner = fixes()
    calc = repo / "src" / "demo" / "calc.py"
    seen = []

    def flaky_checkout(patch, selector=None, **kw):
        seen.append(1)
        if len(seen) == 2:
            calc.write_text("def add(a, b):\n    return 0\n")   # a parallel worker edits ...
        if len(seen) == 3:
            calc.write_text(CALC)                                # ... and puts it back
        return runner(patch, selector, **kw)

    out, code = run(repo, tmp_path, CLEAN, flaky_checkout)
    assert (out["verdict"], code) == ("env_error", 2) and out["base_moved"] is True


# VERIFY-PATCH-6: the applied digest is what the verifier was handed, not what was meant to be

def test_nothing_forwarded_means_no_applied_digest(repo, tmp_path):
    def no_docker(repo):
        raise VerifierUnavailable("docker is not on PATH")

    out, _ = verifypatch.verify_patch(str(repo), write_patch(tmp_path, CLEAN), [T], no_docker)
    assert out["runs"] == [] and out["applied_patch_sha256"] == "" and out["patch_applied"] is False
    assert out["mismatch"] is True


def test_applied_digest_is_the_one_the_verifier_reports_measuring(repo, tmp_path):
    runner = Measuring("f" * 64, **fixes().answers)
    out, _code = run(repo, tmp_path, CLEAN, runner)
    assert out["applied_patch_sha256"] == "f" * 64 and out["mismatch"] is True
    assert out["patch_applied"] is True


def test_verifier_that_measured_an_empty_patch_is_env_error(repo, tmp_path):
    runner = Measuring("", **fixes().answers)
    runner.last_measured = {}
    out, code = run(repo, tmp_path, CLEAN, runner)
    assert (out["verdict"], code) == ("env_error", 2)


def test_clean_run_confirms_application(repo, tmp_path):
    out, _ = run(repo, tmp_path, CLEAN, fixes())
    assert out["patch_applied"] is True and out["applied_patch_sha256"] == sha(CLEAN)


# VERIFY-PATCH-7: `mismatch` is derived from the two digests, whatever the verdict

def _bytes_patch(tmp_path, data: bytes) -> str:
    path = tmp_path / "raw.diff"
    path.write_bytes(data)
    return str(path)


@pytest.mark.parametrize("data", [b"\xff\xfe not utf-8 \x80", b" \n", PLAIN.encode(), CLEAN.encode(),
                                  (CLEAN + TEST_EDIT).encode(), SMUGGLED.encode()],
                         ids=["non-utf8", "empty", "plain-diff", "clean", "stripped", "smuggled"])
def test_mismatch_always_agrees_with_the_digests(repo, tmp_path, data):
    out, _ = verifypatch.verify_patch(str(repo), _bytes_patch(tmp_path, data), [T], lambda r: fixes())
    assert out["mismatch"] == (out["submitted_patch_sha256"] != out["applied_patch_sha256"])
    assert out["submitted_patch_sha256"] == hashlib.sha256(data).hexdigest()


def test_non_utf8_patch_reports_the_mismatch(repo, tmp_path):
    out, _ = verifypatch.verify_patch(str(repo), _bytes_patch(tmp_path, b"\xff\xfe"), [T], never)
    assert out["applied_patch_sha256"] == "" and out["mismatch"] is True


# VERIFY-PATCH-8: every report status, and every factory failure, is classified

@pytest.mark.parametrize("status", ["timeout", "crash", "no_tests"])
def test_unfinished_selected_run_is_env_error(repo, tmp_path, status):
    runner = FakeRunner(patched_sel=bare(status, detail="harness gave up"))
    out, code = run(repo, tmp_path, CLEAN, runner)
    assert (out["verdict"], code) == ("env_error", 2) and status in out["detail"]
    assert labels(out) == ["selected"]  # the completed run is kept


@pytest.mark.parametrize("status", ["timeout", "crash"])
def test_unfinished_suite_run_is_env_error(repo, tmp_path, status):
    runner = FakeRunner(patched_suite=bare(status), clean_suite=rep("pass", {NAME: "passed", OTHER: "passed"}))
    out, code = run(repo, tmp_path, CLEAN, runner, tests=())
    assert (out["verdict"], code) == ("env_error", 2)
    runner = FakeRunner(patched_suite=rep("pass", {NAME: "passed"}), clean_suite=bare(status))
    out, code = run(repo, tmp_path, CLEAN, runner, tests=())
    assert (out["verdict"], code) == ("env_error", 2)


def test_unfinished_flaky_rerun_is_env_error(repo, tmp_path):
    base_ok = rep("pass", {NAME: "passed", OTHER: "passed"})
    runner = SeqRunner(rep("pass", {NAME: "passed"}), rep("fail", {NAME: "failed"}), base_ok,
                       rep("fail", {NAME: "passed", OTHER: "failed"}), bare("crash"))
    out, code = run(repo, tmp_path, CLEAN, runner)
    assert (out["verdict"], code) == ("env_error", 2) and labels(out)[-1] == "rerun"


def test_factory_oserror_is_env_error_with_a_receipt(repo, tmp_path):
    def broken(repo):
        raise OSError("Cannot connect to the Docker daemon")

    out, code = verifypatch.verify_patch(str(repo), write_patch(tmp_path, CLEAN), [T], broken)
    assert (out["verdict"], code) == ("env_error", 2) and "Docker daemon" in out["detail"]


# VERIFY-PATCH-9: hunk bodies are not file headers; a preamble is not a change

DOC_HUNK = (
    "diff --git a/docs/notes.md b/docs/notes.md\n"
    "--- a/docs/notes.md\n"
    "+++ b/docs/notes.md\n"
    "@@ -1,2 +1,2 @@\n"
    "--- a/pytest.ini\n"
    "+++ b/pytest.ini\n"
    " context\n"
)
MAIL = "From 1a2b Mon Sep 17 00:00:00 2001\nFrom: A <a@b.c>\nSubject: [PATCH] tests\n\n---\n"


def test_header_lookalikes_inside_a_hunk_do_not_strip_the_section(repo):
    kept, dropped = verifypatch.strip_protected(DOC_HUNK, rivals_filter(repo))
    assert (kept, dropped) == (DOC_HUNK, [])


def test_real_header_pair_after_a_finished_hunk_is_still_read(repo):
    kept, dropped = verifypatch.strip_protected(CLEAN + SMUGGLED[len(CLEAN):], rivals_filter(repo))
    assert kept == "" and "pytest.ini" in dropped


def test_format_patch_with_only_a_test_edit_leaves_nothing_to_measure(repo, tmp_path):
    mail = MAIL + " tests/test_calc.py | 2 +-\n 1 file changed\n\n" + TEST_EDIT + "-- \n2.39.0\n"
    out, code = verifypatch.verify_patch(str(repo), write_patch(tmp_path, mail), [T], never)
    assert (out["verdict"], code) == ("patch_rejected", 1) and out["runs"] == []
    assert out["applied_patch_sha256"] == ""


def rivals_filter(repo):
    from pca.board import rivals
    return rivals.patch_filter(Path(repo))


# VERIFY-PATCH-10: the fixture writes exact bytes (on Windows write_text translates "\n")

@pytest.mark.parametrize("newline", ["\n", "\r\n"], ids=["lf", "crlf"])
def test_patch_fixture_and_receipt_use_the_exact_bytes(repo, tmp_path, monkeypatch, newline):
    real = Path.write_text

    def windows_write_text(self, data, encoding=None, errors=None, newline=None):
        return real(self, data.replace("\n", "\r\n") if newline is None else data, encoding, errors, newline)

    monkeypatch.setattr(Path, "write_text", windows_write_text)  # what a Windows host does
    text = CLEAN.replace("\n", newline)
    path = write_patch(tmp_path, text)
    raw = Path(path).read_bytes()
    assert raw == text.encode()
    runner = fixes()
    out, _ = verifypatch.verify_patch(str(repo), path, [T], lambda r: runner)
    assert out["submitted_patch_sha256"] == hashlib.sha256(raw).hexdigest()
    assert runner.calls[0][0].encode() == raw  # the forwarded bytes, checked on their own


# VERIFY-PATCH-11: bad direct argv gets the JSON error object too

def _pca(*argv: str, stdin: str = ""):
    return subprocess.run([sys.executable, "-m", "pca", *argv], capture_output=True, text=True, timeout=120,
                          input=stdin, env={**os.environ, "PYTHONPATH": str(Path(cli.__file__).parents[1])})


def test_direct_argv_missing_a_required_option_prints_json_on_stdout():
    p = _pca("verify-patch", "--json")
    assert p.returncode == 2
    err = json.loads(p.stdout)
    assert err["command"] == "verify-patch" and "--repo" in err["error"]


def test_direct_argv_unknown_flag_prints_json_on_stdout():
    p = _pca("verify-patch", "--repo", "x", "--patch", "y", "--bogus", "--json")
    assert p.returncode == 2 and "error" in json.loads(p.stdout)


def test_malformed_call_requests_print_json_on_stdout():
    for req in ("{not json", '{"command": "verify-patch"}', '{"command": "verify-patch", "repo": "r", "patch": "p", "bogus": 1}'):
        p = _pca("call", req)
        assert p.returncode == 2 and "error" in json.loads(p.stdout), req


def test_human_mode_argparse_errors_are_unchanged():
    p = _pca("verify-patch")
    assert p.returncode == 2 and p.stdout == "" and "usage" in p.stderr


# VERIFY-PATCH-12: the capability probe lists every adapter that loads, independently

def test_languages_includes_registered_adapters_and_survives_a_broken_one(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from pca import lang
    (tmp_path / "broken_adapter_mod.py").write_text("import a_dependency_that_is_not_installed_xyz\n")
    monkeypatch.syspath_prepend(str(tmp_path))
    monkeypatch.setitem(lang._MODULES, "broken", "broken_adapter_mod")
    monkeypatch.setitem(lang.REGISTRY, "zig", SimpleNamespace(name="zig"))
    assert lang.languages() == ["python", "typescript", "rust", "zig"]


# VERIFY-PATCH-13: the patch file is a bounded regular file

def test_oversized_patch_is_a_bad_argument(repo, tmp_path, monkeypatch):
    monkeypatch.setattr(verifypatch, "MAX_PATCH_BYTES", 100)
    out, code = verifypatch.verify_patch(str(repo), write_patch(tmp_path, CLEAN), [T], never)
    assert code == 2 and "limit" in out["error"] and "receipt" not in out and "verdict" not in out


def test_patch_exactly_at_the_limit_is_read(repo, tmp_path, monkeypatch):
    monkeypatch.setattr(verifypatch, "MAX_PATCH_BYTES", len(CLEAN.encode()))
    out, code = run(repo, tmp_path, CLEAN, fixes())
    assert (out["verdict"], code) == ("verified", 0)


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="needs named pipes")
def test_named_pipe_is_refused_instead_of_waiting_forever(repo, tmp_path):
    fifo = tmp_path / "pipe.diff"
    os.mkfifo(fifo)
    result: list = []
    t = threading.Thread(target=lambda: result.append(verifypatch.verify_patch(str(repo), str(fifo), [T], never)),
                         daemon=True)
    t.start()
    t.join(5)
    if t.is_alive():  # unblock the reader so the test process can end
        fd = os.open(fifo, os.O_WRONLY)
        os.close(fd)
        t.join(5)
    assert result, "verify_patch waited on the pipe"
    out, code = result[0]
    assert code == 2 and "regular file" in out["error"]
