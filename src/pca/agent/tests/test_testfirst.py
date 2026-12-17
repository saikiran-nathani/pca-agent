"""Test-first and static-only: write a test, prove it fails, approve it, fix it (T19). Fakes, plus one Docker run."""

from __future__ import annotations

import difflib
import getpass
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from pca import cli
from pca.agent import bridge, env, loop, testfirst
from pca.agent import promote as P
from pca.agent.bridge import ContainerVerifier, VerifierUnavailable
from pca.agent.tests.conftest import CALC, FIXED_LINE
from pca.agent.tests.test_cli import FakeClient
from pca.agent.tests.test_loop import FIX_ANSWER, OTHER_FIX, fingerprint, span_of_total
from pca.context.spans import fence_for
from pca.lang import for_name, for_repo, tiers
from pca.sandbox import check_cli, verify_cli
from pca.sandbox import verify as verify_mod
from pca.sandbox.verify import Failure, Report

REAL_RUN = subprocess.run
F = "`" * 3
NEW = "tests/test_total_sum.py"
NEW_ID = "tests.test_total_sum::test_plain_sum"
TASK = "total(items) must return the plain sum of the item prices"
TEST_ANSWER = (f"CREATE {NEW}\n{F}python\nfrom pkg.calc import Item, total\n\n\n"
               f"def test_plain_sum():\n    assert total([Item(\"a\", 1)]) == 1\n{F}\n")
# pytest's report for the new test failing by its own assertion (line 5), quoted from a scratch copy: the
# only frame is the test file, which is not in the repository (the gap loop.py's extra_files closes).
FAIL_NEW = Report(status="fail", applied=True, failed=1, total=1, failures=[
    Failure(test=NEW_ID, kind="failure", message="assert 0 == 1",
            text="/tmp/pca-verify-abc123/repo/tests/test_total_sum.py:5: AssertionError")])
PASS_NEW = Report(status="pass", applied=True, passed=1, total=1, fraction=1.0)

TS_FILES = {
    "package.json": '{"name": "slug", "scripts": {"test": "vitest run"}, "devDependencies": {"vitest": "^1.6.0"}}',
    "src/slug.ts": "export function slug(s: string): string {\n  return s\n}\n",
}
TS_ANSWER = ("CREATE src/slug.test.ts\n" + F + "ts\nimport { expect, test } from 'vitest'\n"
             "import { slug } from './slug'\n\ntest('slug', () => {\n  expect(slug('A B')).toBe('a-b')\n})\n"
             + F + "\n")
TS_FAIL = Report(status="fail", applied=True, failed=1, total=1,
                 failures=[Failure("src/slug.test.ts > slug", "failure", "expected 'A B'", "")])


class TFVerifier:
    """verifier(patch, selector, tests=...) and .check(patch): scripted, every call recorded."""

    def __init__(self, before: Report, after: Report = PASS_NEW, checks: list[dict] | None = None):
        self.before, self.after = before, after
        self.calls: list[tuple[str | None, list[str] | None, str | None]] = []
        self.checks = list(checks or [])
        self.check_calls: list[str | None] = []

    def __call__(self, patch, selector, tests=None):
        self.calls.append((patch, selector, tests))
        if patch and "+" + FIXED_LINE in patch:
            return self.after
        return self.before

    def check(self, patch):
        self.check_calls.append(patch)
        return self.checks[min(len(self.check_calls), len(self.checks)) - 1]


def answers(*xs):
    """A model giving its answers in call order; '{n}' is filled with total()'s span id."""
    seen: list[str] = []

    def propose(prompt, n):
        seen.append(prompt)
        a = xs[min(len(seen), len(xs)) - 1]
        return a.format(n=span_of_total(prompt)) if "{n}" in a else a
    propose.prompts = seen
    return propose


def check_report(status: str, names=("tsc",)) -> dict:
    return {"status": status, "detail": "", "checks": [
        {"name": n, "ran": status != "none", "status": status, "issues": [], "warnings": [], "detail": ""}
        for n in names]}


def awaiting(repo, tmp_path) -> tuple[str, TFVerifier]:
    run = str(tmp_path / "run")
    v = TFVerifier(FAIL_NEW)
    r = testfirst.write_test(repo, TASK, answers(TEST_ANSWER), v, run)
    assert r.status == "awaiting_approval"
    return run, v


def _docker_running() -> bool:
    if shutil.which("docker") is None:
        return False
    try:
        return REAL_RUN(["docker", "info"], capture_output=True, timeout=20).returncode == 0
    except subprocess.TimeoutExpired:
        return False


needs_docker = pytest.mark.skipif(not _docker_running(), reason="no running Docker daemon")


@pytest.fixture(autouse=True)
def no_features(monkeypatch):
    monkeypatch.setenv("PCA_FEATURES", "")


@pytest.fixture(autouse=True)
def runs_root(tmp_path, monkeypatch):
    root = tmp_path / "runs"
    monkeypatch.setattr(cli, "RUNS_ROOT", root)
    return root


def run(argv, deps):
    buf = io.StringIO()
    code = cli.main(argv, deps=deps, out=buf)
    return code, buf.getvalue()


def make(root: Path, files: dict[str, str]) -> str:
    for rel, text in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
    return str(root)


@pytest.fixture
def first_repo(tmp_path):
    return make(tmp_path / "first", {"pkg/__init__.py": "", "pkg/calc.py": CALC})


def deps_with(answers_, verifier):
    return cli.Deps(make_client=lambda m, u: FakeClient(answers_), make_verifier=lambda repo: verifier,
                    now=lambda: "20261202-120000")


def state_of(run_dir) -> dict:
    return json.loads(Path(run_dir, "state.json").read_text())


# -- writing and judging the test ----------------------------------------------------------------


def test_a_test_that_passes_before_is_refused(repo, tmp_path):
    run_dir = str(tmp_path / "run")
    v = TFVerifier(PASS_NEW)
    r = testfirst.write_test(repo, TASK, answers(TEST_ANSWER), v, run_dir)
    assert r.status == "test_passes_before" and r.tier == 4
    assert len(v.calls) == 1
    assert not os.path.exists(os.path.join(run_dir, "loop"))
    before = Path(run_dir, "state.json").read_bytes()
    with pytest.raises(testfirst.TestFirstError):
        testfirst.approve(run_dir)
    assert Path(run_dir, "state.json").read_bytes() == before


def test_a_failing_test_waits_for_approval(repo, tmp_path):
    fp = fingerprint(repo)
    run_dir, v = awaiting(repo, tmp_path)
    saved = Path(run_dir, "test", NEW).read_text()
    assert saved == "from pkg.calc import Item, total\n\n\ndef test_plain_sum():\n    assert total([Item(\"a\", 1)]) == 1\n"
    st = state_of(run_dir)
    assert st["test_first"]["sha256"] == hashlib.sha256(saved.encode()).hexdigest()
    assert st["test_first"]["failing"] == [NEW_ID]
    assert len(v.calls) == 1
    patch, selector, diff = v.calls[0]
    assert patch is None and selector == [NEW]
    assert diff.startswith("--- /dev/null\n+++ b/tests/test_total_sum.py\n")
    assert fingerprint(repo) == fp


def test_the_example_is_the_best_matching_test(repo, tmp_path):
    run_dir, _ = awaiting(repo, tmp_path)
    prompt = Path(run_dir, "test-prompt.txt").read_text()
    assert "tests/test_calc.py" in prompt and "def test_total" in prompt and "pytest" in prompt


def test_a_first_test_project_is_told_so(first_repo, tmp_path):
    run_dir, _ = awaiting(first_repo, tmp_path)
    prompt = Path(run_dir, "test-prompt.txt").read_text()
    assert "This project has no tests yet" in prompt and "pytest" in prompt


TWO = TEST_ANSWER + TEST_ANSWER.replace("test_total_sum", "test_other")


@pytest.mark.parametrize("answer", [
    TWO,
    TEST_ANSWER + "EDIT 1\n" + F + "python\nx = 1\n" + F + "\n",
    f"CREATE pkg/new.py\n{F}python\nx = 1\n{F}\n",
    f"CREATE tests/test_calc.py\n{F}python\ndef test_x():\n    assert False\n{F}\n",
    f"CREATE ../x/test_a.py\n{F}python\ndef test_x():\n    assert False\n{F}\n",
    "I think the test should check the sum.",
])
def test_answers_that_are_not_one_new_test_file_are_invalid(repo, tmp_path, answer):
    v = TFVerifier(FAIL_NEW)
    r = testfirst.write_test(repo, TASK, answers(answer), v, str(tmp_path / "run"))
    assert r.status == "test_invalid"
    assert v.calls == []


def test_judge_before_needs_every_executed_identity_to_fail():
    cases = {
        "errored": Report("error", True, errored=1, total=1, failures=[Failure(NEW_ID, "error", "ImportError", "")]),
        "skipped": Report("no_tests", True, skipped=1, total=1),
        "already pass": Report("fail", True, passed=1, failed=1, total=2,
                               failures=[Failure(NEW_ID, "failure", "", "")]),
        "no test": Report("no_tests", True),
        "named 1": Report("fail", True, failed=2, total=2,
                          failures=[Failure(NEW_ID, "failure", "", ""), Failure(NEW_ID, "failure", "", "")]),
    }
    for word, rep in cases.items():
        status, ids, why = testfirst.judge_before(rep)
        assert (status, ids) == ("test_invalid", []) and word in why, (word, why)


def test_judge_after_needs_the_same_identities_passing():
    ok = [
        testfirst.judge_after(PASS_NEW, [NEW_ID]).ok,
        testfirst.judge_after(Report("pass", True, passed=2, total=2), [NEW_ID]).ok,
        testfirst.judge_after(Report("pass", True, passed=1, skipped=1, total=2), [NEW_ID]).ok,
        testfirst.judge_after(FAIL_NEW, [NEW_ID]).ok,
        testfirst.judge_after(PASS_NEW, []).ok,
    ]
    assert ok == [True, False, False, False, False]


def test_judge_after_compares_identities_when_the_report_names_them():
    approved = ["f::test[1]", "f::test[2]"]
    others = Report("pass", True, passed=2, total=2, outcomes={"f::test[3]": "passed", "f::test[4]": "passed"})
    same = Report("pass", True, passed=2, total=2, outcomes=dict.fromkeys(approved, "passed"))
    unnamed = Report("pass", True, passed=2, total=2)
    v = testfirst.judge_after(others, approved)
    assert not v.ok and "f::test[1]" in v.detail and "not passed" in v.detail
    v = testfirst.judge_after(same, approved)
    assert v.ok and "by the counts" not in v.detail
    v = testfirst.judge_after(unnamed, approved)
    assert v.ok and "by the counts" in v.detail


def test_the_test_prompt_fences_with_the_shared_table():
    assert not hasattr(testfirst, "FENCE_LANG")
    for name in ("python", "typescript", "rust"):
        adapter = for_name(name)
        prompt = testfirst.build_test_prompt(TASK, adapter, "runner", None, "", True)
        assert f"{F}{fence_for(adapter)} block" in prompt, name


# -- approval and the fix -------------------------------------------------------------------------


def test_approve_then_fix_is_tier_2(repo, tmp_path):
    fp = fingerprint(repo)
    run_dir, v = awaiting(repo, tmp_path)
    a = testfirst.approve(run_dir, by="sk", at="2026-12-02T10:00:00")
    text_sha = state_of(run_dir)["test_first"]["sha256"]
    assert a.status == "approved"
    assert a.approval == {"by": "sk", "at": "2026-12-02T10:00:00", "sha256": text_sha}
    propose = answers(FIX_ANSWER)
    r = testfirst.fix_approved(run_dir, propose, v, suite=None)
    assert r.status == "fixed" and r.tier == 2
    assert r.evidence["target_origin"] == "approved"
    assert r.evidence["before"] == {NEW_ID: "fail"} and r.evidence["after"] == {NEW_ID: "pass"}
    assert r.approval == a.approval
    diff = v.calls[0][2]
    assert all(c[2] == diff for c in v.calls)
    first = propose.prompts[0]
    assert re.search(r"tests/test_total_sum\.py.*test_plain_sum|test_plain_sum.*tests/test_total_sum\.py", first)
    assert " total  (" in first
    final = Path(run_dir, "final.diff").read_text()
    assert "+++ b/tests/test_total_sum.py" in final and "+" + FIXED_LINE in final
    fj = json.loads(Path(run_dir, "final.json").read_text())
    assert fj["patch_sha256"] == hashlib.sha256(final.encode()).hexdigest()
    assert fj["preimages"][NEW] is None and "pkg/calc.py" in fj["preimages"]
    assert tiers.tier_for_state(state_of(run_dir)) == 2
    assert fingerprint(repo) == fp


def test_a_fixed_test_first_run_records_what_promote_reruns(repo, tmp_path):
    run_dir, v = awaiting(repo, tmp_path)
    testfirst.approve(run_dir)
    r = testfirst.fix_approved(run_dir, answers(FIX_ANSWER), v, suite=[])
    assert r.status == "fixed" and r.tier == 2 and r.evidence["after_from"] == "counts"
    fj = json.loads(Path(run_dir, "final.json").read_text())
    assert fj["tier"] == 2 and fj["base"] == P.base_sha256(repo)
    assert fj["receipt"] == 1 and fj["producer"] == "test-first" and fj["targets"] == [NEW_ID]
    assert fj["checks"] == [
        {"kind": "tests", "selector": [NEW], "targets": [NEW_ID], "approved": [NEW_ID], "status": "ran",
         "outcome": "pass"},
        {"kind": "suite", "selector": [], "baseline_failing": [NEW_ID], "baseline_passed": 0,
         "baseline_outcomes": {}, "status": "ran", "outcome": "pass"}]
    calls = []

    def real_repo(outcomes):
        def verifier(patch, selector):
            calls.append((patch, list(selector)))
            if selector == [NEW]:
                return Report("pass", True, passed=1, total=1, outcomes=outcomes)
            return Report("pass", True, passed=2, total=2)
        return verifier

    p = P.promote(run_dir, verifier=real_repo({"tests.test_total_sum::test_other": "passed"}))
    assert p.status == "reverted" and "not passed" in p.detail and calls == [(None, [NEW])]
    assert not Path(repo, NEW).exists()
    calls.clear()
    p = P.promote(run_dir, verifier=real_repo({NEW_ID: "passed"}))
    assert p.status == "verified" and calls == [(None, [NEW]), (None, [])]
    assert Path(repo, NEW).exists() and FIXED_LINE in Path(repo, "pkg/calc.py").read_text()


def test_a_test_failing_by_its_own_assertion_seeds_the_loop(repo, tmp_path):
    text = "from pkg.calc import Item, total\n\n\ndef test_plain_sum():\n    assert total([Item(\"a\", 1)]) == 1\n"
    diff = testfirst.tests_diff(NEW, text)
    v = TFVerifier(FAIL_NEW)
    r = loop.fix(repo, [NEW], answers(FIX_ANSWER), lambda p, s: v(p, s, tests=diff), str(tmp_path / "run"),
                 extra_files={NEW: text}, suite=None)
    assert r.status == "fixed" and len(r.attempts) == 1
    ctx = json.loads(Path(tmp_path, "run", "attempt-01", "context.json").read_text())
    assert ctx["seeded"] is True
    chosen = {(c["path"], c["name"]): c for c in ctx["chosen"]}
    assert "raised here" in chosen[(NEW, "test_plain_sum")]["why"]
    assert ("pkg/calc.py", "total") in chosen
    bare = loop.fix(repo, [NEW], answers(FIX_ANSWER), lambda p, s: v(p, s, tests=diff), str(tmp_path / "run2"),
                    suite=None)
    assert bare.status == "unseeded"


def test_extra_frames_maps_scratch_paths():
    extra = {"tests/t_test.py": ""}
    assert loop._extra_frames("/tmp/pca-verify-x/repo/tests/t_test.py:5: E", extra) == [("tests/t_test.py", 5)]
    assert loop._extra_frames('File "/tmp/s/repo/tests/t_test.py", line 7', extra) == [("tests/t_test.py", 7)]
    assert loop._extra_frames("tests/t_test.py:5:3", extra) == [("tests/t_test.py", 5)]
    assert loop._extra_frames("xtests/t_test.py:5", extra) == []


def test_a_final_verify_that_does_not_pass_is_not_proven(repo, tmp_path):
    run_dir = str(tmp_path / "run")
    v = TFVerifier(FAIL_NEW, after=Report("pass", True, passed=2, total=2))
    assert testfirst.write_test(repo, TASK, answers(TEST_ANSWER), v, run_dir).status == "awaiting_approval"
    testfirst.approve(run_dir)
    r = testfirst.fix_approved(run_dir, answers(FIX_ANSWER), v, suite=None)
    assert r.status == "not_proven" and r.tier == 4


def test_a_test_edited_after_approval_is_refused(repo, tmp_path):
    run_dir, v = awaiting(repo, tmp_path)
    testfirst.approve(run_dir)
    n = len(v.calls)
    with open(Path(run_dir, "test", NEW), "a") as fh:
        fh.write("# edited\n")
    r = testfirst.fix_approved(run_dir, answers(FIX_ANSWER), v, suite=None)
    assert r.status == "refused" and "hash mismatch" in r.detail
    assert len(v.calls) == n
    assert state_of(run_dir)["status"] == "approved"


def test_a_test_edited_before_approval_is_not_approved(repo, tmp_path):
    run_dir, _ = awaiting(repo, tmp_path)
    with open(Path(run_dir, "test", NEW), "a") as fh:
        fh.write("# edited\n")
    r = testfirst.approve(run_dir)
    assert r.status == "refused" and "hash mismatch" in r.detail
    st = state_of(run_dir)
    assert st["status"] == "awaiting_approval" and st["approval"] is None


def test_approving_twice_is_an_error(repo, tmp_path):
    run_dir, _ = awaiting(repo, tmp_path)
    testfirst.approve(run_dir)
    before = Path(run_dir, "state.json").read_bytes()
    with pytest.raises(testfirst.TestFirstError, match="not awaiting approval"):
        testfirst.approve(run_dir)
    assert Path(run_dir, "state.json").read_bytes() == before


def test_a_refused_second_fix_approved_keeps_the_first_diff(repo, tmp_path):
    """Phase 11 fix F3 (P4) in fix_approved: the run is put back to `fixing` (a kill before its state write)
    and its loop folder removed, so the resumed fix ends on another combined patch. receipt.write refuses it
    (D6), and final.diff must still be the diff final.json names, not the refused one."""
    from pca.agent import receipt as R
    run_dir, v = awaiting(repo, tmp_path)
    testfirst.approve(run_dir)
    assert testfirst.fix_approved(run_dir, answers(FIX_ANSWER), v, suite=None).status == "fixed"
    first = Path(run_dir, "final.diff").read_text()
    Path(run_dir, testfirst.STATE).write_text(json.dumps({**state_of(run_dir), "status": "fixing"}))
    shutil.rmtree(os.path.join(run_dir, testfirst.LOOP_DIR))
    with pytest.raises(R.ReceiptError):
        testfirst.fix_approved(run_dir, answers(OTHER_FIX), v, suite=None)
    assert Path(run_dir, "final.diff").read_text() == first
    assert json.loads(Path(run_dir, "final.json").read_text())["patch_sha256"] == \
        hashlib.sha256(first.encode()).hexdigest()


# -- static-only ---------------------------------------------------------------------------------


def test_static_only_pass_is_tier_3(repo, tmp_path):
    run_dir = str(tmp_path / "run")
    v = TFVerifier(FAIL_NEW, checks=[check_report("pass"), check_report("pass")])
    r = testfirst.static_only(repo, "total of the item prices", answers(FIX_ANSWER), v.check, run_dir)
    assert r.status == "fixed" and r.tier == 3
    assert r.checked_by == "static checks only: tsc"
    assert state_of(run_dir)["tier"] == 3
    assert "+" + FIXED_LINE in Path(run_dir, "final.diff").read_text()


def test_static_only_without_checks_refuses(repo, tmp_path):
    v = TFVerifier(FAIL_NEW, checks=[check_report("none")])
    propose = answers(FIX_ANSWER)
    r = testfirst.static_only(repo, "total of the item prices", propose, v.check, str(tmp_path / "run"))
    assert r.status == "no_static_checks" and r.tier == 4
    assert propose.prompts == []


RUST_SRC = ("pub fn total(items: &[i32]) -> i32 {\n    items.iter().sum::<i32>() - 1\n}\n\n#[cfg(test)]\n"
            "mod tests {\n    #[test]\n    fn sums() {\n        assert_eq!(super::total(&[2, 3]), 4);\n    }\n}\n")
RUST_CODE_EDIT = RUST_SRC.replace(" - 1\n", "\n")
RUST_TEST_EDIT = "assert_eq!(super::total(&[2, 3]), 5)"


def with_rust_section(monkeypatch, repo, *, new_rust: str, keep_python: bool = True):
    """build_patch, plus an edit to src/lib.rs (a Rust file with an in-file test module) in the same patch."""
    Path(repo, "src").mkdir()
    Path(repo, "src/lib.rs").write_text(RUST_SRC)
    real = testfirst.build_patch

    def build(*args, **kw):
        pr = real(*args, **kw)
        rust = "".join(difflib.unified_diff(RUST_SRC.splitlines(True), new_rust.splitlines(True),
                                            "a/src/lib.rs", "b/src/lib.rs"))
        pr.patch = (pr.patch if keep_python else "") + rust
        pr.preimages = {**(pr.preimages if keep_python else {}),
                        "src/lib.rs": hashlib.sha256(RUST_SRC.encode()).hexdigest()}
        return pr
    monkeypatch.setattr(testfirst, "build_patch", build)


def test_static_only_saves_the_protected_patch_it_checked(repo, tmp_path, monkeypatch):
    with_rust_section(monkeypatch, repo, new_rust=RUST_CODE_EDIT.replace("total(&[2, 3]), 4)", "total(&[2, 3]), 5)"))
    run_dir = str(tmp_path / "run")
    v = TFVerifier(FAIL_NEW, checks=[check_report("pass"), check_report("pass")])
    r = testfirst.static_only(repo, "total of the item prices", answers(FIX_ANSWER), v.check, run_dir)
    assert r.status == "fixed" and r.tier == 3
    final = Path(run_dir, "final.diff").read_text()
    assert v.check_calls[-1] == final == r.final_patch  # what was checked is what is saved
    assert RUST_TEST_EDIT not in final and "-    items.iter().sum::<i32>() - 1" in final and "+" + FIXED_LINE in final
    fj = json.loads(Path(run_dir, "final.json").read_text())
    assert fj["patch_sha256"] == hashlib.sha256(final.encode()).hexdigest()
    assert fj["tier"] == 3 and fj["base"] == P.base_sha256(repo)
    assert fj["checks"] == [
        {"kind": "static", "names": ["tsc"], "status": "ran", "outcome": "pass"},
        {"kind": "tests", "status": "waived", "reason": "static-only: no test runs"},
        {"kind": "suite", "status": "waived", "reason": "static-only: no test runs"}]


def test_static_only_refuses_a_patch_that_only_edits_in_file_tests(repo, tmp_path, monkeypatch):
    with_rust_section(monkeypatch, repo, new_rust=RUST_SRC.replace("total(&[2, 3]), 4)", "total(&[2, 3]), 5)"),
                      keep_python=False)
    v = TFVerifier(FAIL_NEW, checks=[check_report("pass")])
    r = testfirst.static_only(repo, "total of the item prices", answers(FIX_ANSWER), v.check,
                              str(tmp_path / "run"), max_attempts=1)
    assert r.status == "exhausted" and r.attempts[0].status == "refused"
    assert "test inside a source file" in r.attempts[0].detail and v.check_calls == [None]


def test_a_static_only_promotion_reruns_the_static_checks_not_the_tests(repo, tmp_path):
    run_dir = str(tmp_path / "run")
    v = TFVerifier(FAIL_NEW, checks=[check_report("pass"), check_report("pass")])
    assert testfirst.static_only(repo, "total of the item prices", answers(FIX_ANSWER), v.check, run_dir).ok
    real = TFVerifier(FAIL_NEW, checks=[check_report("pass", names=("ruff",))])
    p = P.promote(run_dir, verifier=real)
    assert p.status == "reverted" and "did not run: tsc" in p.detail and real.calls == []
    real = TFVerifier(FAIL_NEW, checks=[check_report("pass", names=("tsc", "ruff"))])
    p = P.promote(run_dir, verifier=real)
    assert p.status == "verified" and real.calls == [] and real.check_calls == [None]
    assert FIXED_LINE in Path(repo, "pkg/calc.py").read_text()


def test_a_refused_second_static_only_keeps_the_first_diff(repo, tmp_path):
    """Phase 11 fix F3 (P4) in static_only: a kill after the receipt and before state.json says fixed leaves
    the run resumable. A resume that ends on another patch is refused by receipt.write (D6), and final.diff
    must still be the diff final.json names, not the refused one."""
    from pca.agent import receipt as R
    run_dir = str(tmp_path / "run")
    v = TFVerifier(FAIL_NEW, checks=[check_report("pass")])
    assert testfirst.static_only(repo, "total of the item prices", answers(FIX_ANSWER), v.check, run_dir).ok
    first = Path(run_dir, "final.diff").read_text()
    Path(run_dir, testfirst.STATE).write_text(json.dumps({**state_of(run_dir), "status": "running"}))
    with pytest.raises(R.ReceiptError):
        testfirst.resume_static_only(run_dir, answers(OTHER_FIX), v.check)
    assert Path(run_dir, "final.diff").read_text() == first
    assert json.loads(Path(run_dir, "final.json").read_text())["patch_sha256"] == \
        hashlib.sha256(first.encode()).hexdigest()


# -- verify's helpers, the container entry and the bridge -----------------------------------------


def test_tests_problem_refuses_a_bad_tests_patch(repo):
    adapter = for_repo(repo)
    diff = testfirst.tests_diff(NEW, "def test_a():\n    assert False\n")
    sha = hashlib.sha256(diff.encode()).hexdigest()
    other = testfirst.tests_diff("pkg/calc.py", "x = 1\n")
    assert verify_mod._tests_problem(diff, sha, adapter) == ""
    assert "hash mismatch" in verify_mod._tests_problem(diff, "0" * 64, adapter)
    assert "must come with its sha256" in verify_mod._tests_problem(diff, None, adapter)
    assert "without a tests patch" in verify_mod._tests_problem(None, sha, adapter)
    assert "not tests" in verify_mod._tests_problem(other, hashlib.sha256(other.encode()).hexdigest(), adapter)


def test_pin_restores_the_approved_bytes(tmp_path):
    tree = tmp_path / "tree"
    (tree / "tests").mkdir(parents=True)
    f = tree / "tests" / "t.py"
    pinned = {"tests/t.py": b"A\n"}
    f.write_bytes(b"B\n")
    assert verify_mod._pin(str(tree), pinned) is True and f.read_bytes() == b"A\n"
    f.unlink()
    assert verify_mod._pin(str(tree), pinned) is True and f.read_bytes() == b"A\n"
    outside = tmp_path / "outside.txt"
    outside.write_bytes(b"keep\n")
    f.unlink()
    f.symlink_to(outside)
    assert verify_mod._pin(str(tree), pinned) is True
    assert not f.is_symlink() and f.read_bytes() == b"A\n" and outside.read_bytes() == b"keep\n"
    assert verify_mod._pin(str(tree), pinned) is False and f.read_bytes() == b"A\n"


def test_verify_cli_passes_the_tests_patch_and_its_hash(tmp_path, monkeypatch):
    seen = {}

    def fake_verify(patch, repo, selector, **kw):
        seen.update(patch=patch, repo=repo, selector=selector, **kw)
        return PASS_NEW

    patch_file, tests_file = tmp_path / "patch.diff", tmp_path / "tests.diff"
    patch_file.write_text("")
    tests_file.write_text("--- /dev/null\n+++ b/tests/t.py\n")
    monkeypatch.setattr(verify_cli, "verify", fake_verify)
    monkeypatch.setattr(verify_cli, "PATCH_FILE", str(patch_file))
    monkeypatch.setattr(verify_cli, "TESTS_FILE", str(tests_file))
    assert verify_cli.main(["--lang", "python", "--tests-sha256", "abc", "/target", "t.py"]) == 0
    assert seen["tests_patch"] == "--- /dev/null\n+++ b/tests/t.py\n"
    assert seen["tests_sha256"] == "abc" and seen["lang"] == "python" and seen["selector"] == ["t.py"]
    assert verify_cli.main(["--tests-sha256"]) == 2


class BridgeRun:
    def __init__(self, stdout=None):
        self.argv = None
        self.tests_text = None
        self.stdout = stdout

    def __call__(self, argv, *, env, **kw):
        self.argv = list(argv)
        tf = Path(env["PCA_INPUT"], "tests.diff")
        self.tests_text = tf.read_text() if tf.exists() else None
        out = self.stdout
        if out is None:
            out = verify_cli.MARKER + json.dumps(PASS_NEW.to_dict()) + "\n"
        return subprocess.CompletedProcess(argv, 0, out, "")


@pytest.fixture
def bridge_run(monkeypatch, tmp_path):
    monkeypatch.setattr(bridge.shutil, "which", lambda name: "/usr/local/bin/docker")
    monkeypatch.setenv("HOME", str(tmp_path / "home"))

    def install(stdout=None):
        r = BridgeRun(stdout)
        monkeypatch.setattr(bridge.subprocess, "run", r)
        return r
    return install


def test_bridge_sends_tests_diff_and_hash(repo, bridge_run):
    fake = bridge_run()
    diff = testfirst.tests_diff(NEW, "def test_a():\n    assert False\n")
    ContainerVerifier(repo)(None, [NEW], tests=diff)
    assert fake.argv[-6:] == ["--lang", "python", "--tests-sha256", hashlib.sha256(diff.encode()).hexdigest(),
                              "/target", NEW]
    assert fake.tests_text == diff


def test_bridge_raises_on_a_rejected_tests_patch(repo, bridge_run):
    rejected = Report(status="tests_rejected", applied=False, detail="tests patch hash mismatch")
    bridge_run(verify_cli.MARKER + json.dumps(rejected.to_dict()) + "\n")
    with pytest.raises(VerifierUnavailable, match="refused"):
        ContainerVerifier(repo)(None, [NEW], tests="x")


def test_bridge_check_runs_check_cli(repo, bridge_run):
    fake = bridge_run(check_cli.MARKER + json.dumps(check_report("pass")) + "\n")
    assert ContainerVerifier(repo).check(None)["status"] == "pass"
    assert "pca.sandbox.check_cli" in fake.argv
    assert fake.argv[-3:] == ["--lang", "python", "/target"]
    bridge_run("nothing useful\n")
    with pytest.raises(VerifierUnavailable):
        ContainerVerifier(repo).check(None)


# -- the CLI --------------------------------------------------------------------------------------


def test_cli_selectors_or_task_exactly_one(repo):
    deps = deps_with([TEST_ANSWER], TFVerifier(FAIL_NEW))
    for argv in (["fix", "tests/test_calc.py::test_total", "--task", "x", "--repo", repo, "--json"],
                 ["fix", "--repo", repo, "--json"],
                 ["fix", "--static-only", "tests/test_calc.py::test_total", "--repo", repo, "--json"]):
        code, out = run(argv, deps)
        assert code == 2 and "error" in json.loads(out)


def test_cli_test_first_python_end_to_end(repo):
    v = TFVerifier(FAIL_NEW)
    code, out = run(["fix", "--task", TASK, "--repo", repo, "--json"], deps_with([TEST_ANSWER], v))
    d = json.loads(out)
    assert code == 1 and d["status"] == "awaiting_approval"
    run_dir = d["run_dir"]
    assert d["next"] == f"pca approve {run_dir}" and "--resume" in d["then"]
    code, out = run(["approve", run_dir, "--json"], deps_with([], v))
    d = json.loads(out)
    assert code == 0 and d["status"] == "approved" and d["approval"]["by"] == getpass.getuser()
    code, out = run(["fix", "--repo", repo, "--resume", run_dir, "--json"], deps_with([FIX_ANSWER], v))
    d = json.loads(out)
    assert code == 0 and d["status"] == "fixed" and d["tier"] == 2
    assert d["next"] == f"pca promote {run_dir}"
    code, out = run(["status", run_dir, "--json"], deps_with([], v))
    assert json.loads(out)["run"]["tier"] == 2


def test_cli_awaiting_approval_renders_the_commands(repo):
    code, out = run(["fix", "--task", TASK, "--repo", repo], deps_with([TEST_ANSWER], TFVerifier(FAIL_NEW)))
    assert code == 1 and "pca approve" in out and "fails before the change" in out


def test_cli_first_test_and_typescript_projects_reach_approval(first_repo, tmp_path):
    code, out = run(["fix", "--task", TASK, "--repo", first_repo, "--json"],
                    deps_with([TEST_ANSWER], TFVerifier(FAIL_NEW)))
    assert code == 1 and json.loads(out)["status"] == "awaiting_approval"
    ts = make(tmp_path / "ts", TS_FILES)
    code, out = run(["fix", "--task", "slug lowercases and joins words", "--repo", ts, "--json"],
                    deps_with([TS_ANSWER], TFVerifier(TS_FAIL)))
    d = json.loads(out)
    assert code == 1 and d["status"] == "awaiting_approval" and d["selector"] == ["src/slug.test.ts"]
    prompt = Path(d["run_dir"], "test-prompt.txt").read_text()
    assert "vitest" in prompt and "This project has no tests yet" in prompt


def test_cli_resume_refuses_a_changed_test_and_extra_arguments(repo):
    v = TFVerifier(FAIL_NEW)
    d = json.loads(run(["fix", "--task", TASK, "--repo", repo, "--json"], deps_with([TEST_ANSWER], v))[1])
    run_dir = d["run_dir"]
    run(["approve", run_dir, "--json"], deps_with([], v))
    with open(Path(run_dir, "test", NEW), "a") as fh:
        fh.write("# edited\n")
    code, out = run(["fix", "--repo", repo, "--resume", run_dir, "--json"], deps_with([FIX_ANSWER], v))
    d = json.loads(out)
    assert code == 1 and d["status"] == "refused" and "hash mismatch" in d["detail"]
    code, out = run(["fix", "--repo", repo, "--resume", run_dir, "--task", "x", "--json"],
                    deps_with([FIX_ANSWER], v))
    assert code == 2 and "error" in json.loads(out)


def test_cli_approve_a_run_not_awaiting_is_an_error(repo):
    v = TFVerifier(PASS_NEW)
    d = json.loads(run(["fix", "--task", TASK, "--repo", repo, "--json"], deps_with([TEST_ANSWER], v))[1])
    assert d["status"] == "test_passes_before"
    before = Path(d["run_dir"], "state.json").read_bytes()
    code, out = run(["approve", d["run_dir"], "--json"], deps_with([], v))
    assert code == 2 and "not awaiting approval" in json.loads(out)["error"]
    assert Path(d["run_dir"], "state.json").read_bytes() == before


def test_cli_static_only_stores_tier_3_or_refuses(repo):
    v = TFVerifier(FAIL_NEW, checks=[check_report("pass")] * 2)
    code, out = run(["fix", "--task", "total of the item prices", "--static-only", "--repo", repo, "--json"],
                    deps_with([FIX_ANSWER], v))
    d = json.loads(out)
    assert code == 0 and d["tier"] == 3 and d["checked_by"].startswith("static checks only")
    assert state_of(d["run_dir"])["tier"] == 3
    v = TFVerifier(FAIL_NEW, checks=[check_report("none")])
    code, out = run(["fix", "--task", "total of the item prices", "--static-only", "--repo", repo, "--json"],
                    deps_with([FIX_ANSWER], v))
    d = json.loads(out)
    assert code == 1 and d["status"] == "no_static_checks" and d["tier_label"] == "unverified"


def test_cli_resume_of_a_static_only_run_stays_static_only(repo):
    v = TFVerifier(FAIL_NEW, checks=[check_report("pass")] * 4)
    d = json.loads(run(["fix", "--task", "total of the item prices", "--static-only", "--repo", repo, "--json"],
                       deps_with([FIX_ANSWER], v))[1])
    run_dir = d["run_dir"]
    code, out = run(["fix", "--repo", repo, "--resume", run_dir, "--json"], deps_with([FIX_ANSWER], v))
    d = json.loads(out)
    assert code == 0 and d["status"] == "fixed" and d["tier"] == 3 and d["mode"] == "static-only"
    assert len(v.check_calls) == 2 and v.calls == []  # the finished run as it was: nothing ran again
    st = state_of(run_dir)
    st["status"] = "running"  # interrupted
    Path(run_dir, "state.json").write_text(json.dumps(st))
    code, out = run(["fix", "--repo", repo, "--resume", run_dir, "--json"], deps_with([FIX_ANSWER], v))
    d = json.loads(out)
    assert code == 0 and d["status"] == "fixed" and d["tier"] == 3 and len(v.check_calls) == 4 and v.calls == []


def test_cli_env_check_dispatches_to_node_env(tmp_path, monkeypatch):
    root = make(tmp_path / "npm", {
        "package.json": '{"name": "demo", "devDependencies": {"vitest": "1.6.0"}}\n',
        "package-lock.json": '{"lockfileVersion": 3, "packages": {}}',
        "src/a.ts": "export const a = 1;\n"})
    monkeypatch.setattr(env, "image_exists", lambda tag, **kw: False)
    code, out = run(["env", "--repo", root, "--check", "--json"], cli.Deps())
    d = json.loads(out)
    assert code == 1 and d["language"] == "typescript" and d["manager"] == "npm"
    assert d["sources"] == ["package-lock.json"]
    assert re.fullmatch(r"pca-node-env:[0-9a-f]{16}", d["image"]) and d["built"] is False


def test_cli_env_check_python_is_unchanged(tmp_path):
    root = make(tmp_path / "py", {"pyproject.toml": '[project]\nname = "p"\nversion = "0"\n'})
    code, out = run(["env", "--repo", root, "--check", "--json"], cli.Deps())
    expect = {"command": "env", **env.describe(env.detect(root)), "image": env.BASE_IMAGE, "built": True}
    assert code == 0 and json.loads(out) == json.loads(json.dumps(expect))
    assert "language" not in json.loads(out)


# -- the real bridge -------------------------------------------------------------------------------


@needs_docker
@pytest.mark.timeout(600)
def test_the_approved_test_through_the_real_bridge(tmp_path):
    root = make(tmp_path / "slugs", {
        "pyproject.toml": '[project]\nname = "slugs"\nversion = "0"\n',
        "slugs/__init__.py": "",
        "slugs/core.py": "def slugify(text):\n    return text\n"})
    path = "tests/test_slugify.py"
    body = "from slugs.core import slugify\n\n\ndef test_slugify():\n    assert slugify(\"Hello World\") == \"hello-world\"\n"
    create = f"CREATE {path}\n{F}python\n{body}{F}\n"
    edit = ("EDIT {n}\n" + F + "python\ndef slugify(text):\n    return \"-\".join(text.lower().split())\n" + F + "\n")

    def model(prompt, n):
        if "ONE new test" not in prompt:
            line = next(ln for ln in prompt.splitlines() if ln.startswith("[") and " slugify  (" in ln)
            return edit.format(n=int(line[1:line.index("]")]))
        return create

    cv = ContainerVerifier(root)
    run_dir = str(tmp_path / "run")
    r = testfirst.write_test(root, "slugify lowercases and joins words with dashes", model, cv, run_dir)
    assert r.status == "awaiting_approval" and len(r.failing) == 1
    bare = cv(None, [path])
    assert bare.status not in ("pass", "fail")
    approved = Path(run_dir, "test", path).read_text()
    diff = testfirst.tests_diff(path, approved)
    weak = "".join(difflib.unified_diff(approved.splitlines(keepends=True),
                                        ["def test_slugify():\n", "    assert True\n"],
                                        f"a/{path}", f"b/{path}"))
    rep = cv(weak, [path], tests=diff)
    assert rep.status == "fail" and rep.tests_restored is True
    testfirst.approve(run_dir)
    fixed = testfirst.fix_approved(run_dir, model, cv, suite=None)
    assert fixed.status == "fixed" and fixed.tier == 2

    def refused(answer, name):
        return testfirst.write_test(root, "slugify again", lambda p, n: answer, cv, str(tmp_path / name))

    bad_import = f"CREATE tests/test_import.py\n{F}python\nimport missing_module_xyz\n\n\ndef test_a():\n    assert True\n{F}\n"
    skipped = (f"CREATE tests/test_skip.py\n{F}python\nimport pytest\n\n\n@pytest.mark.skip\n"
               f"def test_a():\n    assert False\n{F}\n")
    assert refused(bad_import, "r1").status == "test_invalid"
    assert refused(skipped, "r2").status == "test_invalid"
    assert cv.check(None)["status"] == "none"
