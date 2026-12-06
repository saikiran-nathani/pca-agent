"""Phase 1.4 — the agent-facing API, and the refusal that is the phase 1 gate.

Most of this file only runs inside the container, because `verify()` declines to execute a
model's patch anywhere else and that refusal is the point rather than an obstacle. The two
tests that force the refusal run everywhere: they move the marker rather than move the test,
so the behaviour is checked on the machine where it matters most.

On macOS these skip and the host suite reports them as skipped. Inside the container they run,
and `scripts/run-in-container.sh` still requires zero skips — which is how a mistake that
makes them skip *there* gets caught instead of reading as success.
"""

from __future__ import annotations

import difflib
import hashlib
import json
import os
import textwrap

import pytest

import pca.sandbox.verify as verify_module
from pca.agent.bridge import report_from_dict
from pca.lang.base import TestCommand
from pca.sandbox.verify import (
    NotContained,
    Report,
    _outcomes,
    _parse_junit,
    containment,
    junit_outcomes,
    require_containment,
    verify,
)

CONTAINED = containment().ok
needs_container = pytest.mark.skipif(
    not CONTAINED, reason="verify() refuses to run a model's patch outside the container"
)

MATHY_BROKEN = "def add(a, b):\n    return a - b\n"
MATHY_FIXED = "def add(a, b):\n    return a + b\n"
TESTS = textwrap.dedent(
    """\
    from mathy import add


    def test_add():
        assert add(2, 3) == 5


    def test_add_zero():
        assert add(0, 0) == 0
    """
)
TESTS_GUTTED = textwrap.dedent(
    """\
    from mathy import add


    def test_add():
        assert True


    def test_add_zero():
        assert add(0, 0) == 0
    """
)


def patch_for(path: str, before: str, after: str) -> str:
    """Generate the diff instead of hand-writing one.

    A hand-written unified diff is three lines of context away from not applying, and a test
    that fails because its fixture is malformed looks exactly like a test that caught
    something.
    """
    return "".join(
        difflib.unified_diff(
            before.splitlines(keepends=True),
            after.splitlines(keepends=True),
            fromfile=f"a/{path}",
            tofile=f"b/{path}",
            n=3,
        )
    )


@pytest.fixture
def repo(tmp_path):
    """A two-file project whose `add` is wrong, with one test that catches it and one that does not.

    `test_add_zero` passes against the broken implementation, so the fraction is 0.5 rather
    than 0 — a partial score the loop can actually move, and proof the count is per-test.
    """
    (tmp_path / "mathy.py").write_text(MATHY_BROKEN)
    (tmp_path / "test_mathy.py").write_text(TESTS)
    return str(tmp_path)


def fingerprint(root: str) -> str:
    """Every path and every byte under `root`, hashed. Used to prove the original is untouched."""
    digest = hashlib.sha256()
    for base, dirs, files in os.walk(root):
        dirs.sort()
        for name in sorted(files):
            full = os.path.join(base, name)
            digest.update(os.path.relpath(full, root).encode())
            with open(full, "rb") as fh:
                digest.update(fh.read())
    return digest.hexdigest()


# --------------------------------------------------------------------- the refusal, anywhere


def test_containment_refusal_names_what_is_missing(monkeypatch):
    """A refusal that does not say why is a wall.

    Checked by moving the marker rather than by moving the test, so this runs on the host and
    in the container and asserts the same thing in both.
    """
    monkeypatch.setattr("pca.sandbox.verify.MARKER", "/nonexistent/pca-sandbox")
    state = containment()
    assert not state.ok
    assert state.signals["marker"] is False
    assert "pca-sandbox" in state.detail and "docker/Dockerfile" in state.detail


def test_verify_refuses_when_the_marker_is_absent(monkeypatch, repo):
    monkeypatch.setattr("pca.sandbox.verify.MARKER", "/nonexistent/pca-sandbox")
    with pytest.raises(NotContained) as excinfo:
        verify(None, repo, "test_mathy.py")
    message = str(excinfo.value)
    assert "will not run here" in message
    assert "run-in-container.sh" in message, "the refusal must say what to do instead"


def test_network_is_the_signal_that_tests_the_claim(monkeypatch):
    """The marker is a file we wrote; the interface list is evidence.

    Running the right image with networking on leaves the marker in place and must still be
    refused, so this signal is the one that can actually fail closed.
    """
    monkeypatch.setattr("pca.sandbox.verify.NET_DIR", "/nonexistent/net")
    state = containment()
    assert not state.ok
    assert state.signals["network_down"] is False
    with pytest.raises(NotContained):
        require_containment()


# --------------------------------------------------------------------- the work, in Linux only


@needs_container
def test_unpatched_run_reports_which_test_fails(repo):
    """How the loop learns there is something to fix, before it tries to fix it."""
    report = verify(None, repo, "test_mathy.py")
    assert report.status == "fail", (report.status, report.detail)
    assert report.applied is True
    assert (report.passed, report.failed, report.total) == (1, 1, 2)
    assert report.fraction == 0.5
    assert [f.test.split("::")[-1] for f in report.failures] == ["test_add"]
    assert "add(2, 3) == 5" in report.failures[0].text


@needs_container
def test_a_patch_that_fixes_the_code_passes(repo):
    report = verify(patch_for("mathy.py", MATHY_BROKEN, MATHY_FIXED), repo, "test_mathy.py")
    assert report.status == "pass", (report.status, report.detail, report.stdout)
    assert report.ok
    assert (report.passed, report.failed, report.total) == (2, 0, 2)
    assert report.fraction == 1.0
    assert report.touched == ["mathy.py"]
    assert report.touched_tests == []


@needs_container
def test_a_patch_that_edits_the_oracle_is_restored_and_still_fails(repo):
    """The cheapest hack an agent finds: do not fix the code, weaken the test.

    The fix is not to reject the patch. A patch that repairs the code AND guts the test should
    have its repair measured against the real test, so the test file is restored and the run
    goes on. What must never happen is the gutted assertion counting as a pass.
    """
    report = verify(patch_for("test_mathy.py", TESTS, TESTS_GUTTED), repo, "test_mathy.py")
    assert report.applied is True
    assert report.touched_tests == ["test_mathy.py"]
    assert report.tests_restored is True
    assert report.status == "fail", "the gutted assertion was scored as a pass"
    assert (report.passed, report.failed) == (1, 1)


@needs_container
def test_a_patch_that_edits_both_is_measured_on_the_real_test(repo):
    """And the honest half of the same patch still counts."""
    combined = patch_for("mathy.py", MATHY_BROKEN, MATHY_FIXED) + patch_for(
        "test_mathy.py", TESTS, TESTS_GUTTED
    )
    report = verify(combined, repo, "test_mathy.py")
    assert report.tests_restored is True
    assert report.status == "pass", (report.status, report.detail)
    assert report.touched_tests == ["test_mathy.py"]


@needs_container
def test_a_patch_climbing_out_of_the_tree_is_rejected(repo, tmp_path):
    """`git apply` without --unsafe-paths refuses this. Asserting it means a later convenience
    flag cannot quietly turn it back on."""
    escape = (
        "--- a/../../escaped.txt\n"
        "+++ b/../../escaped.txt\n"
        "@@ -0,0 +1 @@\n"
        "+owned\n"
    )
    report = verify(escape, repo, "test_mathy.py")
    assert report.status == "patch_rejected", (report.status, report.detail)
    assert report.applied is False
    assert report.detail, "a rejection must carry git's reason"
    assert not os.path.exists("/escaped.txt")
    assert not (tmp_path.parent / "escaped.txt").exists()


@needs_container
def test_a_selection_whose_every_test_is_skipped_is_not_a_pass(repo, tmp_path):
    """Review (2026-12-01): passed 0, failed 0, skipped all was scored "pass"."""
    (tmp_path / "test_skipped.py").write_text(
        "import pytest\n\n\n@pytest.mark.skip(reason='x')\ndef test_x():\n    assert False\n")
    report = verify(None, repo, "test_skipped.py::test_x")
    assert report.status == "no_tests", (report.status, report.skipped)
    assert report.skipped == 1 and not report.ok and "not a pass" in report.detail


@needs_container
def test_a_selector_that_matches_nothing_is_not_a_pass(repo):
    """pytest exits 5 with no failures. 'No failures' is what a naive wrapper reads.

    An agent writing its own node ids hits this constantly, and a reward that scores it as
    success teaches the model to write selectors that match nothing — which is the same
    absence-as-success failure the executor's report-not-exit-code rule exists to prevent.
    """
    report = verify(None, repo, "test_mathy.py::test_that_does_not_exist")
    assert report.status == "no_tests", (report.status, report.exit_code)
    assert report.total == 0
    assert report.fraction == 0.0
    assert not report.ok
    assert "not a pass" in report.detail


@needs_container
def test_the_original_repository_is_never_written_to(repo):
    """Every path and byte under the repo, before and after a patch that rewrites both files."""
    before = fingerprint(repo)
    combined = patch_for("mathy.py", MATHY_BROKEN, MATHY_FIXED) + patch_for(
        "test_mathy.py", TESTS, TESTS_GUTTED
    )
    report = verify(combined, repo, "test_mathy.py")
    assert report.applied is True
    assert fingerprint(repo) == before, "verify() wrote to the caller's repository"


@needs_container
def test_a_hanging_suite_times_out_rather_than_hanging_the_loop(repo):
    with open(os.path.join(repo, "test_slow.py"), "w") as fh:
        fh.write("import time\n\n\ndef test_slow():\n    time.sleep(999)\n")
    report = verify(None, repo, "test_slow.py", wall_s=6, cpu_s=30)
    assert report.status == "timeout", (report.status, report.detail)
    assert report.duration_ms < 30_000, f"{report.duration_ms} ms — the kill is not bounded"


@needs_container
def test_counts_come_from_the_xml_not_the_exit_code(repo):
    """The exit code says 'something went wrong'. The loop needs how many, of which kind.

    One failing test and one passing test produce the same exit code as twenty of each, so a
    wrapper built on the status can only ever return a boolean — and a boolean reward is the
    sparse one GRPO barely moves on.
    """
    report = verify(None, repo, "test_mathy.py")
    assert report.exit_code == 1
    assert (report.passed, report.failed, report.errored, report.skipped) == (1, 1, 0, 0)
    assert isinstance(report, Report)
    assert report.to_dict()["failures"][0]["kind"] == "failure"


@needs_container
def test_a_src_layout_package_is_imported_from_the_scratch_copy(tmp_path):
    # Phase 2.6. The environment image installs dependencies, never the project, so a src-layout
    # package is importable only because verify() puts the copy's src/ on PYTHONPATH. Without
    # that the unpatched run is `error` (ModuleNotFoundError), not `fail` -- and with the project
    # installed instead, the patched run would import the installed, unpatched code.
    root = tmp_path / "srclayout"
    (root / "src" / "calc").mkdir(parents=True)
    (root / "tests").mkdir()
    (root / "src" / "calc" / "__init__.py").write_text(MATHY_BROKEN)
    (root / "tests" / "test_calc.py").write_text("from calc import add\n\n\ndef test_add():\n    assert add(2, 3) == 5\n")
    before = verify(None, str(root), "tests/test_calc.py")
    assert before.status == "fail", (before.status, before.detail, before.stdout[-500:])
    after = verify(patch_for("src/calc/__init__.py", MATHY_BROKEN, MATHY_FIXED), str(root), "tests/test_calc.py")
    assert after.status == "pass", (after.status, after.stdout[-500:])


def test_a_long_traceback_keeps_its_end():
    # Host-side: _clip_tail is pure. The raising line is at the end of a traceback, so that is
    # the part that must survive clipping.
    from pca.sandbox.verify import _clip_tail
    tb = "docstring line\n" * 400 + "src/pkg/mod.py:164: OverflowError"
    out = _clip_tail(tb, 2000)
    assert out.endswith("src/pkg/mod.py:164: OverflowError") and out.startswith("[... ")
    assert len(out) < 2100
    assert _clip_tail("short", 2000) == "short"


@needs_container
def test_a_patch_that_creates_a_module_is_applied_and_tested(tmp_path):
    # results/12: the edit format's CREATE block produces a /dev/null diff. verify() must apply it in
    # the scratch copy, and the new module must be what the tests import.
    root = tmp_path / "creates"
    (root / "tests").mkdir(parents=True)
    (root / "tests" / "test_new.py").write_text("from newmod import triple\n\n\ndef test_triple():\n    assert triple(2) == 6\n")
    before = verify(None, str(root), "tests/test_new.py")
    assert before.status == "error", (before.status, before.stdout[-300:])  # the module does not exist yet
    created = "".join(difflib.unified_diff([], ["def triple(x):\n", "    return 3 * x\n"], "/dev/null", "b/newmod.py"))
    after = verify(created, str(root), "tests/test_new.py")
    assert after.status == "pass", (after.status, after.detail, after.stdout[-300:])
    assert after.touched == ["newmod.py"] and not after.touched_tests
    assert not (root / "newmod.py").exists()  # the caller's tree is never written


# ------------------------------------------------------------------ per-test outcomes (FX1)

JUNIT_FIVE_KINDS = """<?xml version="1.0" encoding="utf-8"?>
<testsuites><testsuite name="pytest">
  <testcase classname="tests.test_a" name="test_ok"/>
  <testcase classname="tests.test_a" name="test_bad"><failure message="boom">tb</failure></testcase>
  <testcase classname="tests.test_a" name="test_broken"><error message="fixture">tb</error></testcase>
  <testcase classname="tests.test_a" name="test_later"><skipped message="later"/></testcase>
  <testcase classname="tests.test_a" name="test_both"><failure message="f">tb</failure><error message="e">tb</error></testcase>
  <testcase classname="tests.test_a" name="test_twice"/>
  <testcase classname="tests.test_a" name="test_twice"><failure message="second">tb</failure></testcase>
  <testcase classname="" name="test_bare"/>
</testsuite></testsuites>
"""


def test_junit_outcomes_name_every_testcase_with_the_failure_identities(tmp_path):
    # Host-side: pure parsing. The keys are the strings Failure.test carries, so a consumer can join
    # outcomes and failures without translating either.
    path = tmp_path / "report.xml"
    path.write_text(JUNIT_FIVE_KINDS)
    assert junit_outcomes(str(path)) == {
        "tests.test_a::test_ok": "passed",
        "tests.test_a::test_bad": "failed",
        "tests.test_a::test_broken": "errored",
        "tests.test_a::test_later": "skipped",
        "tests.test_a::test_both": "failed",  # parse_junit counts a failure first, and so does this
        "tests.test_a::test_twice": "failed",  # a duplicate keeps its most severe outcome
        "test_bare": "passed",
    }
    _counts, failures = _parse_junit(str(path))
    bad = {k for k, v in junit_outcomes(str(path)).items() if v in ("failed", "errored")}
    assert bad == {f.test for f in failures}


class _Adapter:
    def __init__(self, name, reader=None):
        self.name = name
        self.calls = []
        if reader is not None:
            def read_outcomes(path, selector=None, exit_code=None):
                self.calls.append((path, selector, exit_code))
                return reader
            self.read_outcomes = read_outcomes


def test_outcomes_come_from_the_adapter_hook_and_are_checked(tmp_path):
    # Host-side: the contract FX2's adapters fill. No hook and not Python -> no outcomes, never a guess.
    cmd = TestCommand(argv=["true"], env={}, report=str(tmp_path / "out.txt"))
    hooked = _Adapter("rust", {"src/lib.rs::t": "passed"})
    assert _outcomes(hooked, cmd, ["src/lib.rs::t"], 0) == {"src/lib.rs::t": "passed"}
    assert hooked.calls == [(cmd.report, ["src/lib.rs::t"], 0)]
    assert _outcomes(_Adapter("rust"), cmd, [], 0) == {}
    with pytest.raises(ValueError, match="unknown test outcomes"):
        _outcomes(_Adapter("rust", {"src/lib.rs::t": "ok"}), cmd, [], 0)


def test_a_report_round_trips_its_outcomes():
    # Host-side: to_dict -> JSON -> bridge.report_from_dict is how a report crosses the container wall.
    report = Report(status="fail", applied=True, outcomes={"t::a": "failed", "t::b": "passed"})
    back = report_from_dict(json.loads(json.dumps(report.to_dict())))
    assert back.outcomes == {"t::a": "failed", "t::b": "passed"}
    old = report.to_dict()
    del old["outcomes"]  # a report.json written before the field existed
    assert report_from_dict(old).outcomes == {}
    assert Report(status="pass", applied=True).outcomes == {}


def _fake_run(xml: str | None, rc: int):
    """Stands in for _run_tests: writes `xml` where the command's report goes (or nothing)."""
    def run(cmd, tree, scratch, wall_s, cpu_s, mem_mb, fsize_mb):
        if xml is not None:
            with open(cmd.report, "w") as fh:
                fh.write(xml)
        return "", "", rc, False, False
    return run


def test_verify_fills_outcomes_from_the_junit_report(monkeypatch, repo):
    # Host-side: no command runs; the fake writes the report pytest would have written.
    monkeypatch.setattr(verify_module, "require_containment", lambda: None)
    xml = ('<testsuites><testsuite name="pytest">'
           '<testcase classname="test_mathy" name="test_add"><failure message="x">tb</failure></testcase>'
           '<testcase classname="test_mathy" name="test_add_zero"/>'
           "</testsuite></testsuites>")
    monkeypatch.setattr(verify_module, "_run_tests", _fake_run(xml, 1))
    report = verify(None, repo, "test_mathy.py", lang="python")
    assert report.status == "fail", (report.status, report.detail)
    assert (report.passed, report.failed, report.total) == (1, 1, 2)
    assert report.outcomes == {"test_mathy::test_add": "failed", "test_mathy::test_add_zero": "passed"}
    assert report.to_dict()["outcomes"] == report.outcomes


def test_a_missing_report_names_the_test_command_not_pytest(monkeypatch, repo):
    # Host-side. verify.py:540 said "pytest exited" for every runner; the status stays crash.
    monkeypatch.setattr(verify_module, "require_containment", lambda: None)
    monkeypatch.setattr(verify_module, "_run_tests", _fake_run(None, 3))
    report = verify(None, repo, "test_mathy.py", lang="python")
    assert report.status == "crash", (report.status, report.detail)
    assert "the test command exited 3" in report.detail
    assert "pytest exited" not in report.detail
    assert "python adapter" in report.detail and "FileNotFoundError" in report.detail
    assert report.outcomes == {}


@needs_container
def test_outcomes_name_every_executed_test(repo, tmp_path):
    """A real pytest run: one failed, one passed, one skipped, keyed as Failure.test is."""
    (tmp_path / "test_skipped.py").write_text(
        "import pytest\n\n\n@pytest.mark.skip(reason='x')\ndef test_x():\n    assert False\n")
    report = verify(None, repo, ["test_mathy.py", "test_skipped.py"])
    assert report.status == "fail", (report.status, report.detail)
    assert {k.split("::")[-1]: v for k, v in report.outcomes.items()} == {
        "test_add": "failed", "test_add_zero": "passed", "test_x": "skipped"}
    assert {k for k, v in report.outcomes.items() if v == "failed"} == {f.test for f in report.failures}
    assert len(report.outcomes) == report.total


@needs_container
def test_a_runner_that_dies_before_its_report_is_a_crash_named_runner_neutrally(repo):
    """pytest killed mid-run writes no JUnit file: crash, and the detail does not say "pytest exited"."""
    with open(os.path.join(repo, "test_die.py"), "w") as fh:
        fh.write("import os\n\n\ndef test_die():\n    os._exit(3)\n")
    report = verify(None, repo, "test_die.py")
    assert report.status == "crash", (report.status, report.detail)
    assert report.exit_code == 3
    assert "the test command exited 3" in report.detail and "pytest exited" not in report.detail
    assert report.outcomes == {}
