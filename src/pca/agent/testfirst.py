"""Test-first (PLAN phase 8, T19): write a test, prove it fails, the user approves it, then fix (tier 2).

    write_test(repo, task, propose, verifier, run_dir)  awaiting_approval | test_passes_before | test_invalid
    approve(run_dir, by=None, at=None)                  approved | refused (hash mismatch); TestFirstError else
    fix_approved(run_dir, propose, verifier, ...)       the loop's statuses, not_proven, refused; fixed is tier 2
    static_only(repo, task, propose, checker, run_dir)  fixed at tier 3 | no_static_checks | exhausted | ...
    resume_static_only(run_dir, propose, checker)       a finished run's result, else static_only again

A test-first verifier is called as verifier(patch, selector, tests=TESTS_DIFF): the approved test reaches
verify as its own hash-checked tests patch (/in/tests.diff, D1), never inside the candidate patch. Evidence
is identity-level (D2): every executed identity of the new file fails before and passes after; after the fix,
by `Report.outcomes` when the runner names its tests, else by the counts, and the evidence says which
(`after_from`).

What is saved is what was checked (2e): the patch is protected (pca.check.infile: no in-file test edit) before
it is checked, and `final.json` records the checked diff's sha256, the base it was checked on (the digest of
the run's start manifest, pca.agent.snapshot, taken at write_test and kept through approval, the fix and any
resume), the tier and the exact checks that ran, which `pca promote` reruns and nothing else.
"""

from __future__ import annotations

import difflib
import getpass
import json
import os
import re
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass, field

from pca.agent import receipt as R
from pca.agent import snapshot
from pca.agent.digest import lf_sha256
from pca.agent.edits import build_patch, parse_creates, parse_edits
from pca.agent.loop import Attempt, fix
from pca.check.chain import NewTestVerdict
from pca.check.infile import protect
from pca.context.spans import build_context, fence_for, index
from pca.index.project import ProjectIndex
from pca.lang import Adapter, for_path, for_repo
from pca.lang.tiers import checked_by_of, tier_of
from pca.sandbox.verify import Report

FENCE = "`" * 3
STATE = "state.json"
LOOP_DIR = "loop"
TEST_DIR = "test"
EXAMPLE_MAX_CHARS = 6000
RUNNERS = {"python": "pytest", "rust": "cargo test"}  # typescript: resolve_runner(repo).name
TEST_RULES = {
    "python": "a test_*.py or *_test.py file, or a .py file under tests/",
    "typescript": "a *.test.ts or *.spec.ts file, or a .ts file under __tests__/ or tests/",
    "rust": "a tests/NAME.rs file (an integration test)",
}
DONE = {"test_invalid", "test_passes_before", "fixed", "not_proven", "exhausted", "already_passing",
        "no_tests", "no_progress", "unseeded", "out_of_time", "baseline_error", "no_static_checks"}
# H2 (invariant 5): every status a test-first run writes to state.json, and what `pca fix --resume` does with it.
# write_test: ask for the test again (the run stopped before it was proven); wait_for_approval: report the run as
# it is (next: pca approve); fix: fix_approved; report: the finished run's stored result. `resume` dispatches on it.
RESUME = {"writing_test": "write_test", "awaiting_approval": "wait_for_approval", "approved": "fix",
          "fixing": "fix", **dict.fromkeys(DONE, "report")}

TEST_PROMPT = """\
You are writing ONE new test for a {lang} project whose tests run with {runner}. The task below is not
done yet, so the test must FAIL on the current code and pass once the task is done.

Reply with exactly one block: the word CREATE and the new test file's path on its own line, then the
complete file in a {fence}{fence_lang} block. The path must be a new file that {runner} runs as a test:
{rule}. Do not reply with EDIT blocks and do not change any other file.

TASK:
{task}

{example}Your test file:
"""
EXAMPLE_NOTE = "AN EXISTING TEST IN THIS PROJECT, {path}, for its imports and style:\n{fence}{fence_lang}\n{text}\n{fence}\n\n"
FIRST_TEST_NOTE = "This project has no tests yet: this is its first {runner} test.\n\n"
NO_MATCH_NOTE = ("No existing test in this project matched the task's words, so none is shown. Write the file "
                 "the way {runner} tests are usually written.\n\n")
STATIC_PROMPT = """\
You are making a change to a repository. The task is below; the numbered code spans were chosen from the
repository because they match the task's words. No test checks this change: only the project's static
checks (build, type check, lint) will run on it.

Reply with one or more edits. Each edit is the word EDIT and a span number on its own line, followed by the
COMPLETE new code for that span in a fenced code block. Rewrite only the spans you need to change. Spans
marked "windowed" are partial and cannot be edited. To add a new source file, write the word CREATE and its
path on its own line, then the complete file in a fenced code block. Do not edit tests.

TASK:
{task}
"""

Propose = Callable[[str, int], object]


class TestFirstError(ValueError):
    """A run that cannot go on: not a test-first run, the wrong status, or an unknown test runner."""

    __test__ = False  # not a pytest class


@dataclass
class TestFirstResult:
    __test__ = False  # not a pytest class

    status: str
    run_dir: str
    detail: str = ""
    test_path: str = ""
    test_sha256: str = ""
    failing: list[str] = field(default_factory=list)
    approval: dict | None = None
    attempts: list[Attempt] = field(default_factory=list)
    final_patch: str = ""
    tier: int = 4
    checked_by: str = ""
    evidence: dict = field(default_factory=dict)
    best: dict | None = None

    @property
    def ok(self) -> bool:
        return self.status == "fixed"


# ------------------------------------------------------------------------------ small pieces


def sha256(text: str) -> str:
    """CRLF made LF first (pca.agent.digest), as every recorded digest is."""
    return lf_sha256(text)


def _read(path: str) -> str:
    try:
        with open(path, encoding="utf-8", newline="") as fh:
            return fh.read()
    except OSError:
        return ""


def _write(path: str, text: str) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="") as fh:
        fh.write(text)
    os.replace(tmp, path)


def _write_json(path: str, obj) -> None:
    _write(path, json.dumps(obj, indent=2, default=str) + "\n")


def load_state(run_dir: str) -> dict:
    try:
        with open(os.path.join(run_dir, STATE), encoding="utf-8") as fh:
            st = json.load(fh)
    except (OSError, ValueError) as e:
        raise TestFirstError(f"not a run folder (no readable state.json): {run_dir}") from e
    if not isinstance(st, dict):
        raise TestFirstError(f"not a run folder (state.json is not an object): {run_dir}")
    return st


def _answer(got: object) -> str:
    return got if isinstance(got, str) else got.text  # type: ignore[attr-defined]


def tests_diff(path: str, text: str) -> str:
    """The new-file unified diff git apply takes for the approved test (the shape edits._diff writes)."""
    out = []
    for line in difflib.unified_diff([], text.splitlines(keepends=True), "/dev/null", f"b/{path}"):
        out.append(line if line.endswith("\n") else line + "\n\\ No newline at end of file\n")
    return "".join(out)


def runner_name(adapter: Adapter, repo: str) -> str:
    if adapter.name == "typescript":
        from pca.lang.typescript import RunnerError, resolve_runner
        try:
            return resolve_runner(repo).name
        except RunnerError as e:
            raise TestFirstError(str(e)) from e
    if adapter.name not in RUNNERS:
        raise TestFirstError(f"test-first does not know the {adapter.name} test runner")
    return RUNNERS[adapter.name]


def is_new_test_path(adapter: Adapter, rel: str) -> bool:
    if not (adapter.is_source(rel) and adapter.is_test_path(rel)):
        return False
    return adapter.name != "rust" or re.fullmatch(r"tests/[^/]+\.rs", rel) is not None


def has_tests(repo: str, adapter: Adapter) -> bool:
    skip = {".git", "node_modules", "target", "__pycache__", ".venv", "venv", *adapter.ignore}
    for d, dirs, files in os.walk(repo):
        dirs[:] = sorted(x for x in dirs if x not in skip and not x.startswith("."))
        rel_dir = os.path.relpath(d, repo).replace(os.sep, "/")
        for f in files:
            rel = f if rel_dir == "." else f"{rel_dir}/{f}"
            if adapter.is_source(rel) and adapter.is_test_path(rel):
                return True
    return False


def pick_example(repo: str, task: str, adapter: Adapter, db_path: str) -> str | None:
    """The test file of this language the project index ranks highest for the task's words, else None."""
    pidx = ProjectIndex.open(repo, db_path)
    try:
        pidx.update()
        hits = pidx.search(task, k=200)
    except NotImplementedError:  # the index has no parser for this language yet: no example
        return None
    finally:
        pidx.close()
    for c in hits:
        p = c.symbol.path
        if adapter.is_source(p) and adapter.is_test_path(p) and os.path.isfile(os.path.join(repo, p)):
            return p
    return None


def build_test_prompt(task: str, adapter: Adapter, runner: str, example: str | None,
                      example_text: str, any_tests: bool) -> str:
    fence_lang = fence_for(adapter)
    if example:
        note = EXAMPLE_NOTE.format(path=example, fence=FENCE, fence_lang=fence_lang,
                                   text=example_text[:EXAMPLE_MAX_CHARS].rstrip("\n"))
    elif any_tests:
        note = NO_MATCH_NOTE.format(runner=runner)
    else:
        note = FIRST_TEST_NOTE.format(runner=runner)
    return TEST_PROMPT.format(lang=adapter.name, runner=runner, fence=FENCE, fence_lang=fence_lang,
                              rule=TEST_RULES.get(adapter.name, "a test file"), task=task.strip(),
                              example=note)


def parse_test_answer(answer: str, repo: str, adapter: Adapter, runner: str) -> tuple[str, str] | str:
    """(path, text) of the one new test file the answer creates, or why the answer is not that."""
    creates, edits = parse_creates(answer), parse_edits(answer)
    if edits or len(creates) != 1:
        return (f"the answer must be exactly one CREATE block for one new test file "
                f"(found {len(creates)} CREATE and {len(edits)} EDIT)")
    raw, code = creates[0]
    path = raw.strip()
    norm = os.path.normpath(path).replace(os.sep, "/")
    if os.path.isabs(path) or norm.startswith("..") or norm != path.strip("/"):
        return f"CREATE {path}: must be a plain path inside the repository"
    if not is_new_test_path(adapter, norm):
        return f"CREATE {path}: not a {adapter.name} test file that {runner} runs ({TEST_RULES.get(adapter.name, '')})"
    full = os.path.realpath(os.path.join(repo, norm))
    if not full.startswith(os.path.realpath(repo) + os.sep):
        return f"CREATE {path}: resolves outside the repository"
    if os.path.lexists(os.path.join(repo, norm)):
        return f"CREATE {path}: already exists; a test-first test must be a new file"
    text = code.rstrip("\n") + "\n"
    if not text.strip():
        return f"CREATE {path}: the test file is empty"
    return norm, text


def judge_before(report: Report) -> tuple[str, list[str], str]:
    """(status, failing identities, detail) for the new file on the unchanged code (D2)."""
    if report.status == "pass":
        return ("test_passes_before", [],
                f"the new test passes on the unchanged code ({report.passed} passed): it cannot show the change")
    if report.status == "fail" and not (report.errored or report.skipped or report.passed) and report.total >= 1:
        ids = list(dict.fromkeys(f.test for f in report.failures if f.kind == "failure"))
        if len(ids) == report.total == report.failed:
            return "awaiting_approval", ids, f"{len(ids)} test(s) fail on the unchanged code"
        return ("test_invalid", [],
                f"the run counted {report.failed} failure(s) of {report.total} but named {len(ids)}")
    if report.status == "no_tests" and report.total == 0:
        why = f"no test in the new file ran ({report.detail})"
    elif report.errored:
        why = (f"{report.errored} test(s) errored before running; a collection or import error is not "
               "a failing test")
    elif report.skipped:
        why = f"{report.skipped} test(s) were skipped; every test in the new file must run and fail"
    elif report.passed:
        why = (f"{report.passed} test(s) in the new file already pass; every test in it must fail before "
               "the change")
    else:
        why = f"{report.status}: {report.detail}"
    return "test_invalid", [], why


def judge_after(report: Report, failing: list[str]) -> NewTestVerdict:
    """The final patch: every approved identity executed and passed, and nothing else ran (D2). By identity
    when the report has `outcomes`; by the counts alone only when it has none, and the detail says so."""
    counts = (report.status == "pass" and not (report.failed or report.errored or report.skipped)
              and report.passed == report.total == len(failing) and len(failing) > 0)
    missing = [t for t in failing if report.outcomes.get(t) != "passed"] if report.outcomes else []
    basis = "" if report.outcomes else "; by the counts: the runner named no test"
    if counts and not missing:
        return NewTestVerdict(True, True, True, f"the approved test fails on the old code and passes with the fix "
                                                f"({len(failing)}{basis})")
    if counts:
        return NewTestVerdict(False, True, False,
                              f"the approved test did not pass on the final patch: {len(missing)} approved "
                              f"identit{'y' if len(missing) == 1 else 'ies'} not passed "
                              f"({', '.join(missing[:3])}), though {report.passed} of {report.total} passed")
    return NewTestVerdict(False, True, False,
                          f"the approved test did not pass on the final patch: {report.status}, "
                          f"{report.passed} of {report.total} passed, {report.skipped} skipped "
                          f"(expected {len(failing)} executed passes{basis})")


def _result(run_dir: str, st: dict, final_patch: str = "") -> TestFirstResult:
    tf = st.get("test_first") or {}
    return TestFirstResult(
        st.get("status", ""), run_dir, st.get("detail", ""), tf.get("path", ""), tf.get("sha256", ""),
        list(tf.get("failing") or []), st.get("approval"),
        [Attempt(**a) for a in st.get("attempts") or []], final_patch, int(st.get("tier") or 4),
        st.get("checked_by", ""), st.get("evidence") or {}, st.get("best"))


def _finish(run_dir: str, st: dict, status: str, detail: str, attempts: list[Attempt] | None = None,
            evidence: dict | None = None, best: dict | None = None, final_patch: str = "") -> TestFirstResult:
    evidence = evidence or {}
    st.update(status=status, detail=detail, attempts=[asdict(a) for a in attempts or []],
              evidence=evidence, tier=tier_of(evidence), checked_by=checked_by_of(evidence), best=best)
    _write_json(os.path.join(run_dir, STATE), st)
    return _result(run_dir, st, final_patch)


def _approved_evidence(status: str, failing: list[str], after: dict[str, str], patch: str) -> dict:
    return {"status": status, "target": list(failing), "target_origin": "approved",
            "before": dict.fromkeys(failing, "fail"), "after": after, "static": None,
            "patch_sha256": sha256(patch) if patch else ""}


# ------------------------------------------------------------------------------ the steps


def write_test(repo: str, task: str, propose: Propose, verifier, run_dir: str, *,
               log: Callable[[str], None] = lambda _m: None) -> TestFirstResult:
    repo = os.path.abspath(repo)
    adapter = for_repo(repo)
    runner = runner_name(adapter, repo)
    os.makedirs(run_dir, exist_ok=True)
    # The run's start manifest (H5, D16), before the first verifier call. A resume that asks for the test
    # again reads it back; fix_approved reads it back too and hands it to the loop and the receipt.
    snapshot.take(repo, run_dir)
    tf = {"task": task, "lang": adapter.name, "runner": runner, "example": None, "path": "", "file": "",
          "sha256": "", "tests_diff_sha256": "", "failing": []}
    st = {"repo": repo, "selector": [], "status": "writing_test", "detail": "", "started": time.time(),
          "attempts": [], "test_first": tf, "approval": None, "tier": 4, "checked_by": "", "evidence": {}}
    _write_json(os.path.join(run_dir, STATE), st)

    example = pick_example(repo, task, adapter, os.path.join(run_dir, "index.sqlite"))
    tf["example"] = example
    example_text = _read(os.path.join(repo, example)) if example else ""
    prompt = build_test_prompt(task, adapter, runner, example, example_text, has_tests(repo, adapter))
    _write(os.path.join(run_dir, "test-prompt.txt"), prompt)
    log(f"test      asking for one new {runner} test" + (f" (example {example})" if example else ""))
    answer = _answer(propose(prompt, 1))
    _write(os.path.join(run_dir, "test-answer.txt"), answer)

    parsed = parse_test_answer(answer, repo, adapter, runner)
    if isinstance(parsed, str):
        return _finish(run_dir, st, "test_invalid", parsed)
    path, text = parsed
    tf["file"] = f"{TEST_DIR}/{path}"
    _write(os.path.join(run_dir, tf["file"]), text)
    diff = tests_diff(path, text)
    tf.update(path=path, sha256=sha256(text), tests_diff_sha256=sha256(diff))
    st["selector"] = [path]
    _write_json(os.path.join(run_dir, STATE), st)

    report = verifier(None, [path], tests=diff)
    _write_json(os.path.join(run_dir, "before.json"), report.to_dict())
    status, failing, detail = judge_before(report)
    tf["failing"] = failing
    log(f"before    {report.status}  {report.passed} passed, {report.failed} failed  -> {status}")
    if status == "awaiting_approval":
        detail += f"; review {os.path.join(run_dir, tf['file'])}, then: pca approve {run_dir}"
    return _finish(run_dir, st, status, detail)


def approve(run_dir: str, *, by: str | None = None, at: str | None = None) -> TestFirstResult:
    st = load_state(run_dir)
    tf = st.get("test_first")
    if not tf:
        raise TestFirstError(f"{run_dir} is not a test-first run")
    if st.get("status") != "awaiting_approval":
        raise TestFirstError(f"{run_dir} is not awaiting approval (status {st.get('status')})")
    now = sha256(_read(os.path.join(run_dir, tf["file"])))
    if now != tf["sha256"]:
        r = _result(run_dir, st)
        r.status = "refused"
        r.detail = (f"{tf['file']} changed since it was proven to fail (hash mismatch: proven "
                    f"{tf['sha256'][:12]}, now {now[:12]}); nothing was approved")
        return r
    st["approval"] = {"by": by or getpass.getuser(), "at": at or time.strftime("%Y-%m-%dT%H:%M:%S%z"),
                      "sha256": now}
    st["status"], st["detail"] = "approved", f"approved; next: pca fix --resume {run_dir}"
    _write_json(os.path.join(run_dir, STATE), st)
    return _result(run_dir, st)


def fix_approved(run_dir: str, propose: Propose, verifier, *, max_attempts: int = 4, wall_s: float = 900.0,
                 budget: int = 1024, suite: list[str] | None = None,
                 log: Callable[[str], None] = lambda _m: None) -> TestFirstResult:
    st = load_state(run_dir)
    tf = st.get("test_first")
    if not tf:
        raise TestFirstError(f"{run_dir} is not a test-first run")
    status = st.get("status")
    if status in DONE:
        return _result(run_dir, st, _read(os.path.join(run_dir, "final.diff")))
    if status not in ("approved", "fixing"):
        hint = f": pca approve {run_dir}" if status == "awaiting_approval" else ""
        raise TestFirstError(f"{run_dir} is {status}; only an approved test-first run can be fixed{hint}")
    approval = st.get("approval") or {}
    text = _read(os.path.join(run_dir, tf["file"]))
    now = sha256(text)
    diff = tests_diff(tf["path"], text)
    if not approval or now != approval.get("sha256") or now != tf["sha256"] \
            or sha256(diff) != tf["tests_diff_sha256"]:
        r = _result(run_dir, st)
        r.status = "refused"
        r.detail = (f"the approved test {tf['file']} changed after approval (hash mismatch: approved "
                    f"{str(approval.get('sha256', 'none'))[:12]}, now {now[:12]}); restore it, or start "
                    "again with pca fix --task")
        return r

    st["status"] = "fixing"
    _write_json(os.path.join(run_dir, STATE), st)
    start = snapshot.take(st["repo"], run_dir)  # write_test's manifest, read back (D16)
    loop_dir = os.path.join(run_dir, LOOP_DIR)
    # The test exists only in the tests patch: the loop indexes it from extra_files, so its spans seed
    # the context and the model sees it (loop.py step 4).
    r = fix(st["repo"], [tf["path"]], propose, lambda patch, sel: verifier(patch, sel, tests=diff), loop_dir,
            max_attempts=max_attempts, wall_s=wall_s, budget=budget, suite=suite,
            resume=os.path.exists(os.path.join(loop_dir, STATE)), extra_files={tf["path"]: text}, log=log,
            start=start)
    failing = list(tf["failing"])
    if r.status != "fixed":
        ev = _approved_evidence(r.status, failing, dict.fromkeys(failing, "absent"), r.final_patch)
        return _finish(run_dir, st, r.status, r.detail, r.attempts, ev, r.best)

    checked = protect(st["repo"], r.final_patch, for_path)[0]  # 2e: what is saved is what is checked
    final = verifier(checked, [tf["path"]], tests=diff)
    _write_json(os.path.join(run_dir, "final-verify.json"), final.to_dict())
    verdict = judge_after(final, failing)
    if not verdict.ok:
        failed = {f.test for f in final.failures}
        after = {t: "fail" if t in failed else "absent" for t in failing}
        ev = _approved_evidence("not_proven", failing, after, checked)
        return _finish(run_dir, st, "not_proven", verdict.detail, r.attempts, ev, r.best)

    combined = diff + checked
    with open(os.path.join(loop_dir, "final.json"), encoding="utf-8") as fh:
        loop_final = json.load(fh)
    whole = None
    if suite is not None:
        try:
            with open(os.path.join(loop_dir, "suite-baseline.json"), encoding="utf-8") as fh:
                whole = json.load(fh)
        except (OSError, ValueError):
            whole = None
    # Fix F3 (P4): the receipt first. receipt.write refuses one for a different patch (D6), and final.diff must
    # stay the diff final.json names; a crash between the two leaves no final.diff, which promote refuses.
    R.write(run_dir, R.make(
        producer="test-first", repo=st["repo"], patch=combined,
        preimages={**(loop_final.get("preimages") or {}), tf["path"]: None}, selector=[tf["path"]],
        targets=failing, suite_args=suite, tier=2, start=start,
        checks=[R.tests_check([tf["path"]], failing, approved=failing), R.suite_entry(suite, whole)]))
    _write(os.path.join(run_dir, "final.diff"), combined)
    ev = _approved_evidence("fixed", failing, dict.fromkeys(failing, "pass"), combined)
    ev["approval"] = approval
    ev["after_from"] = "outcomes" if final.outcomes else "counts"
    return _finish(run_dir, st, "fixed", f"{len(r.attempts)} attempt(s); {verdict.detail}", r.attempts, ev,
                   r.best, combined)


def resume(run_dir: str, propose: Propose, verifier, *, max_attempts: int = 4, wall_s: float = 900.0,
           budget: int = 1024, suite: list[str] | None = None,
           log: Callable[[str], None] = lambda _m: None) -> TestFirstResult:
    """`pca fix --resume` on a test-first run: the next action of its stored status, from RESUME."""
    st = load_state(run_dir)
    tf = st.get("test_first")
    if not tf:
        raise TestFirstError(f"{run_dir} is not a test-first run")
    status = st.get("status")
    action = RESUME.get(status)
    if action is None:
        raise TestFirstError(f"{run_dir} is in state {status!r}, which no step of a test-first run writes; "
                             "start again with pca fix --task")
    if action == "write_test":
        log("resume    the run stopped before its test was proven: asking for the test again")
        return write_test(st["repo"], tf["task"], propose, verifier, run_dir, log=log)
    if action == "wait_for_approval":
        return _result(run_dir, st)
    if action == "report":  # D8: a finished run is reported here, never through fix_approved
        return _result(run_dir, st, _read(os.path.join(run_dir, "final.diff")))
    return fix_approved(run_dir, propose, verifier, max_attempts=max_attempts, wall_s=wall_s, budget=budget,
                        suite=suite, log=log)


def resume_static_only(run_dir: str, propose: Propose, checker: Callable[[str | None], dict], *,
                       max_attempts: int = 4, budget: int = 2048,
                       log: Callable[[str], None] = lambda _m: None) -> TestFirstResult:
    """`pca fix --resume` on a static-only run: a finished run's result as it is, else the same task again
    in the same folder (static-only keeps no partial attempts to continue from)."""
    st = load_state(run_dir)
    if "static_only" not in st:
        raise TestFirstError(f"{run_dir} is not a static-only run")
    if st.get("status") in DONE:
        return _result(run_dir, st, _read(os.path.join(run_dir, "final.diff")))
    return static_only(st["repo"], st["static_only"]["task"], propose, checker, run_dir,
                       max_attempts=max_attempts, budget=budget, log=log)


def static_only(repo: str, task: str, propose: Propose, checker: Callable[[str | None], dict], run_dir: str,
                *, max_attempts: int = 4, budget: int = 2048,
                log: Callable[[str], None] = lambda _m: None) -> TestFirstResult:
    """D11: no test; the project's static checks are the only oracle. A pass is tier 3."""
    repo = os.path.abspath(repo)
    adapter = for_repo(repo)
    os.makedirs(run_dir, exist_ok=True)
    st = {"repo": repo, "selector": [], "status": "running", "detail": "", "started": time.time(),
          "attempts": [], "static_only": {"task": task}, "tier": 4, "checked_by": "", "evidence": {}}
    _write_json(os.path.join(run_dir, STATE), st)

    start = snapshot.take(repo, run_dir)  # the start manifest (H5), before the first check; a resume reads it back
    base = checker(None)
    _write_json(os.path.join(run_dir, "static-baseline.json"), base)
    if base.get("status") == "none":
        return _finish(run_dir, st, "no_static_checks",
                       "this project configures no static check, so --static-only cannot check a change "
                       "here; tier 3 needs at least one check that runs")
    if base.get("status") not in ("pass", "fail"):
        return _finish(run_dir, st, "baseline_error",
                       f"the static checks did not run on the unchanged code ({base.get('status')}): "
                       f"{base.get('detail', '')}")

    pidx = ProjectIndex.open(repo, os.path.join(run_dir, "index.sqlite"))
    try:
        pidx.update()
        seeds = [(c.symbol.path, c.symbol.start) for c in pidx.search(task, k=8)
                 if not adapter.is_test_path(c.symbol.path)]
        ctx = build_context(index(repo), extra_seeds=seeds, budget=budget) if seeds else None
    except NotImplementedError:  # no parser for this language yet: nothing can be shown to the model
        return _finish(run_dir, st, "unseeded", f"the project index cannot parse {adapter.name} code yet")
    finally:
        pidx.close()
    if ctx is None or not ctx.seeded:
        return _finish(run_dir, st, "unseeded", "no code in the project matches the task's words")
    _write_json(os.path.join(run_dir, "context.json"), ctx.to_dict())

    attempts: list[Attempt] = []
    feedback, ran = "", []
    for n in range(1, max_attempts + 1):
        adir = os.path.join(run_dir, f"attempt-{n:02d}")
        prompt = (STATIC_PROMPT.format(task=task.strip()) + "\nCODE:\n\n" + ctx.text
                  + (f"\n\nABOUT YOUR LAST ANSWER: {feedback}" if feedback else "") + "\n\nYour edits:\n")
        _write(os.path.join(adir, "prompt.txt"), prompt)
        answer = _answer(propose(prompt, n))
        _write(os.path.join(adir, "answer.txt"), answer)
        pr = build_patch(repo, ctx.chosen, parse_edits(answer), creates=parse_creates(answer), base=start)
        if not pr.ok:
            attempts.append(Attempt(n, "refused", pr.detail))
            feedback = f"it was refused: {pr.detail}"
            continue
        # 2e: the checker measures the protected patch (no in-file test edit), and that is what is saved.
        patch, protected = protect(repo, pr.patch, for_path)
        if not patch.strip():
            why = "every change was to a test inside a source file: " + "; ".join(protected)
            attempts.append(Attempt(n, "refused", why, pr.spans, pr.files))
            feedback = f"it was refused: {why}. Do not edit tests"
            continue
        _write(os.path.join(adir, "patch.diff"), patch)
        rep = checker(patch)
        _write_json(os.path.join(adir, "check.json"), rep)
        ran = [c["name"] for c in rep.get("checks", []) if c.get("ran")]
        sha = sha256(patch)[:16]
        if rep.get("status") == "pass" and ran:
            attempts.append(Attempt(n, "pass", "static checks passed: " + ", ".join(ran), pr.spans, pr.files, sha))
            # Fix F3 (P4): the receipt first. receipt.write refuses one for a different patch (D6), and final.diff
            # must stay the diff final.json names; a crash between the two leaves no final.diff, which promote refuses.
            R.write(run_dir, R.make(
                producer="static-only", repo=repo, patch=patch, preimages=pr.preimages, selector=[], targets=[],
                suite_args=None, tier=3, start=start,
                checks=[R.static_entry(ran), R.waived("tests", "static-only: no test runs"),
                        R.waived("suite", "static-only: no test runs")]))
            _write(os.path.join(run_dir, "final.diff"), patch)
            ev = {"status": "fixed", "target": [], "target_origin": None, "before": {}, "after": {},
                  "static": {"passed": True, "ran": ran}, "patch_sha256": sha256(patch)}
            log(f"check     pass  {', '.join(ran)}")
            return _finish(run_dir, st, "fixed", f"{n} attempt(s); static checks passed: {', '.join(ran)}",
                           attempts, ev, final_patch=patch)
        issues = [f"{i.get('file')}:{i.get('line')}: {i.get('code')} {i.get('message')}"
                  for c in rep.get("checks", []) for i in c.get("issues", [])][:5]
        why = "; ".join(issues) or str(rep.get("detail") or rep.get("status"))
        attempts.append(Attempt(n, str(rep.get("status", "error")), why, pr.spans, pr.files, sha))
        feedback = "the static checks did not pass: " + why
        log(f"check     {rep.get('status')}  {why[:120]}")
    ev = {"status": "exhausted", "target": [], "target_origin": None, "before": {}, "after": {},
          "static": {"passed": False, "ran": ran}, "patch_sha256": ""}
    return _finish(run_dir, st, "exhausted", f"{max_attempts} attempt(s), the static checks never passed",
                   attempts, ev)
