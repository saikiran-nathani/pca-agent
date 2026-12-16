"""H5 (phase 9's review, P1): one start manifest per run, and build_patch never reverts a concurrent edit.

The base is the per-file manifest pca.agent.snapshot.take records before a run's first verifier call (D17).
build_patch checks every path an attempt writes against it; promotion checks the untouched source files
through the receipt's base digest. Every test here fails on the code before card T5."""

from __future__ import annotations

import hashlib
import io
import json
import os
import random
import shutil
from pathlib import Path

import pytest

from pca import engine_cli as E
from pca.agent import edits, snapshot, testfirst
from pca.agent import loop as L
from pca.agent import promote as P
from pca.agent import receipt as R
from pca.agent.edits import build_patch
from pca.agent.loop import fix
from pca.agent.tests.conftest import FIXED_LINE, SELECTOR
from pca.agent.tests.test_edits import FIXED_TOTAL, ctx_for, span_id
from pca.agent.tests.test_loop import FIX_ANSWER, WRONG_ANSWER, FakeVerifier, span_of_total
from pca.agent.tests.test_loopstep import plan_only_fixes
from pca.agent.tests.test_receipt import (
    PASS,
    PRODUCERS,
    Recording,
    receipt_of,
    runs_root,  # noqa: F401  (autouse: RUNS_ROOT in tmp_path)
)
from pca.agent.tests.test_testfirst import TFVerifier, answers, awaiting
from pca.context.spans import build_context, index
from pca.lang import UnsupportedLanguage
from pca.plan import loopstep
from pca.plan import run as plan_run
from pca.plan.loopstep import fix_then_plan
from pca.sandbox.verify import Report

USER_LINE = "USER_EDIT = 1  # the user's own edit, made while the run was going\n"
STALE = "pkg/calc.py changed since the run started; PCA will not patch over a change it did not make. Re-run pca fix."
MOVED = "the repository moved since the patch was checked"


def _edit_outside_the_spans(repo: str) -> None:
    """The user appends a line to pkg/calc.py, outside every span PCA edits."""
    with open(os.path.join(repo, "pkg/calc.py"), "a", encoding="utf-8") as fh:
        fh.write("\n\n" + USER_LINE)


def _improving(baseline: Report):
    """A verifier: WRONG_ANSWER's patch passes one more test (the loop keeps it as the overlay), the fix passes."""
    better = Report(status="fail", applied=True, passed=1, failed=1, total=2, failures=baseline.failures)

    def verify(patch, selector):
        if patch and "+" + FIXED_LINE in patch:
            return PASS
        if patch and "items) + 1" in patch:
            return better
        return baseline
    return verify


def _overlay_ctx(repo: str, baseline: Report, overlay: dict[str, str]):
    f = baseline.failures[0]
    return build_context(index(repo, overlay), nodeid=L.nodeid_from_junit(f.test, repo), traceback=f.text)


def _tree(root: Path, files: dict[str, str]) -> str:
    for rel, text in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
    return str(root)


# -- P1: an overlay built on the start text never reverts a concurrent edit ------------------------------

def test_an_overlay_never_reverts_a_concurrent_edit(repo, baseline, tmp_path):
    loop_repo = str(tmp_path / "loop_repo")
    shutil.copytree(repo, loop_repo)

    # build_patch alone: the overlay is an earlier attempt's text, read at the start.
    start = snapshot.take(repo, str(tmp_path / "snap"))
    original = Path(repo, "pkg/calc.py").read_text()
    overlay = {"pkg/calc.py": original.replace("items) - 1", "items) - 0")}
    _edit_outside_the_spans(repo)
    ctx = _overlay_ctx(repo, baseline, overlay)
    pr = build_patch(repo, ctx.chosen, [(span_id(ctx, "total"), FIXED_TOTAL)], overlay=overlay, base=start)
    assert not pr.ok and pr.detail == STALE
    assert pr.patch == "" and pr.after == {} and pr.preimages == {}

    # The loop: attempt 1 is kept (the overlay); the user edits the file before attempt 2's answer.
    def propose(prompt, n):
        if n == 2:
            _edit_outside_the_spans(loop_repo)
        return (WRONG_ANSWER if n == 1 else FIX_ANSWER).format(n=span_of_total(prompt))

    run = str(tmp_path / "run")
    r = fix(loop_repo, SELECTOR, propose, _improving(baseline), run, max_attempts=2)
    assert r.attempts[0].kept
    assert r.status == "exhausted" and r.attempts[1].status == "refused" and r.attempts[1].detail == STALE
    diffs = list(Path(run).rglob("*.diff"))
    assert diffs  # attempt 1's patch.diff at least: the check below looked at something
    for d in diffs:
        assert "-" + USER_LINE not in d.read_text(), d
    assert Path(loop_repo, "pkg/calc.py").read_text().endswith(USER_LINE)  # the repository is never written


def test_build_patch_reads_each_file_once(repo, baseline, monkeypatch):
    ctx = ctx_for(repo, baseline)
    target = os.path.join(repo, "pkg/calc.py")
    first = Path(target).read_bytes()
    real_open = open
    reads: list[str] = []

    def open_then_edit(file, mode="r", *args, **kwargs):
        fh = real_open(file, mode, *args, **kwargs)
        if os.path.abspath(file) != target or "r" not in mode:
            return fh
        reads.append(mode)
        if len(reads) > 1:
            return fh
        with fh:  # the user edits the file right after PCA's first read of it
            data = fh.read()
        with real_open(target, "a", encoding="utf-8") as w:
            w.write("\n\n" + USER_LINE)
        return io.BytesIO(data) if "b" in mode else io.StringIO(data, newline="")

    monkeypatch.setattr(edits, "open", open_then_edit, raising=False)
    pr = build_patch(repo, ctx.chosen, [(span_id(ctx, "total"), FIXED_TOTAL)])
    assert pr.ok, pr.detail
    assert reads == ["rb"]                                                      # one read, in bytes
    assert pr.preimages["pkg/calc.py"] == hashlib.sha256(first).hexdigest()     # the pre-image is that read's
    assert USER_LINE not in pr.patch                                            # so is the diff's base
    assert pr.after["pkg/calc.py"] == first.decode().replace(                   # and the splice's
        "    return sum(i.price for i in items) - 1\n", FIXED_LINE)


@pytest.mark.parametrize("case", ["changed", "created", "deleted", "created-again"])
def test_a_file_changed_created_or_deleted_since_the_start_is_refused(case, repo, baseline, tmp_path):
    Path(repo, "pkg/old.py").write_text("OLD = 1\n")
    start = snapshot.take(repo, str(tmp_path / "run"))
    overlay: dict[str, str] = {}
    creates: list[tuple[str, str]] = []
    if case == "changed":          # an edited file, changed outside its span since the start
        _edit_outside_the_spans(repo)
        path = "pkg/calc.py"
    elif case == "created":        # an earlier attempt created pkg/new.py; someone else has created it since
        overlay = {"pkg/new.py": "NEW = 1\n"}
        Path(repo, "pkg/new.py").write_text("NEW = 2\n")
        path = "pkg/new.py"
    elif case == "deleted":        # an earlier attempt changed pkg/old.py; the user has deleted it since
        overlay = {"pkg/old.py": "OLD = 2\n"}
        Path(repo, "pkg/old.py").unlink()
        path = "pkg/old.py"
    else:                          # a CREATE of a path the start holds, deleted since
        Path(repo, "pkg/old.py").unlink()
        creates = [("pkg/old.py", "OLD = 3")]
        path = "pkg/old.py"
    ctx = _overlay_ctx(repo, baseline, overlay)
    span_edits = [] if creates else [(span_id(ctx, "total"), FIXED_TOTAL)]
    pr = build_patch(repo, ctx.chosen, span_edits, overlay=overlay, creates=creates, base=start)
    assert not pr.ok
    assert pr.detail == (f"{path} changed since the run started; PCA will not patch over a change it did not "
                         "make. Re-run pca fix.")


def test_a_create_of_a_path_absent_at_the_start_and_still_absent_is_allowed(repo, baseline, tmp_path):
    start = snapshot.take(repo, str(tmp_path / "run"))
    ctx = ctx_for(repo, baseline)
    pr = build_patch(repo, ctx.chosen, [(span_id(ctx, "total"), FIXED_TOTAL)],
                     creates=[("pkg/extra.py", "def extra():\n    return 1")], base=start)
    assert pr.ok, pr.detail
    assert pr.files == ["pkg/calc.py", "pkg/extra.py"]
    assert pr.preimages == {"pkg/calc.py": start["pkg/calc.py"], "pkg/extra.py": None}


# -- the manifest ----------------------------------------------------------------------------------------

def test_take_is_written_once_and_read_back(repo, tmp_path):
    run = str(tmp_path / "run")
    first = snapshot.take(repo, run)
    assert set(first) == {"pkg/__init__.py", "pkg/calc.py", "tests/test_calc.py"}
    assert json.loads(Path(run, snapshot.FILE).read_text()) == first == snapshot.source_hashes(repo)
    Path(repo, "pkg/calc.py").write_text("changed = 1\n")
    Path(repo, "pkg/extra.py").write_text("x = 1\n")
    assert snapshot.take(repo, run) == first != snapshot.source_hashes(repo)
    assert sorted(os.listdir(run)) == [snapshot.FILE]  # the temporary file was renamed into place


NEST = {"a.py": "A = 1\n", "a/z.py": "Z = 1\n", "ab.py": "AB = 1\n", "b/c/d.py": "D = 1\n",
        "__pycache__/x.py": "X = 1\n", "node_modules/n.py": "N = 1\n", "notes.txt": "notes\n",
        "pyproject.toml": "[project]\nname = 'nest'\n"}
# promote.base_sha256 of NEST, run on the code before card T5 (D18): the value receipts already hold.
NEST_BASE = "7813f760210ef12823fa4f55294e0f8ce0f1d46ab06c280a9b12468028f67558"


def test_digest_is_base_sha256_in_walk_order(tmp_path):
    repo = _tree(tmp_path / "nest", NEST)
    hashes = snapshot.source_hashes(repo)
    assert list(hashes) == ["a.py", "ab.py", "a/z.py", "b/c/d.py"]   # walk order; ignored and non-source out
    assert sorted(hashes) == ["a.py", "a/z.py", "ab.py", "b/c/d.py"]  # a plain sort is another order
    plain = hashlib.sha256("".join(f"{k}\0{hashes[k]}\n" for k in sorted(hashes)).encode()).hexdigest()
    assert snapshot.digest(hashes) == P.base_sha256(repo) != plain


def test_the_digest_keeps_the_value_receipts_already_hold(tmp_path):  # D18
    repo = _tree(tmp_path / "nest", NEST)
    fresh = snapshot.source_hashes(repo)
    shuffled = dict(random.Random(0).sample(list(fresh.items()), len(fresh)))
    assert list(shuffled) != list(fresh)  # the shuffle changed the dict's order, so the next line means something
    assert snapshot.digest(fresh) == NEST_BASE
    assert snapshot.digest(shuffled) == NEST_BASE
    assert snapshot.digest(json.loads(json.dumps(fresh, sort_keys=True))) == NEST_BASE
    assert P.base_sha256(repo) == NEST_BASE


def test_an_unsupported_repository_has_no_base(repo, tmp_path, monkeypatch):  # D19
    def unsupported(r, override=None):
        raise UnsupportedLanguage("cobol")

    monkeypatch.setattr(snapshot, "for_repo", unsupported)
    run = str(tmp_path / "run")
    assert snapshot.source_hashes(repo) is None and P.base_sha256(repo) is None
    assert snapshot.take(repo, run) is None
    assert Path(run, snapshot.FILE).read_text().strip() == "null"
    assert snapshot.take(repo, run) is None and snapshot.digest(None) is None
    rec = R.make(producer="loop", repo=repo, patch="p", preimages={"pkg/calc.py": "0" * 64}, selector=SELECTOR,
                 targets=SELECTOR, suite_args=None, tier=1, checks=[R.tests_check(SELECTOR, SELECTOR)], start=None)
    assert rec["base"] is None and R.validate(rec)["base"] is None


def test_a_repository_with_no_source_file_has_the_empty_digest(tmp_path):  # D19
    repo = _tree(tmp_path / "empty", {"pyproject.toml": "[project]\nname = 'empty'\n", "notes.txt": "n\n"})
    assert snapshot.source_hashes(repo) == {}
    assert snapshot.digest({}) == hashlib.sha256(b"").hexdigest() == P.base_sha256(repo)


# -- the receipt's base is the start ---------------------------------------------------------------------

def test_the_receipt_base_is_the_start_snapshot(repo, baseline, tmp_path):
    def propose(prompt, n):  # the user edits a file the patch does not touch while the run is going
        Path(repo, "pkg/__init__.py").write_text("# the user's edit\n")
        return FIX_ANSWER.format(n=span_of_total(prompt))

    run = str(tmp_path / "run")
    assert fix(repo, SELECTOR, propose, FakeVerifier(baseline), run).status == "fixed"
    start = json.loads(Path(run, snapshot.FILE).read_text())
    assert receipt_of(run)["base"] == snapshot.digest(start) != P.base_sha256(repo)
    r = P.promote(run, verifier=Recording(PASS))
    assert r.status == "refused" and MOVED in r.detail


def test_the_fallback_receipt_keeps_the_loop_s_start(repo, baseline, tmp_path):  # D16 (a)
    def propose(prompt, n):
        if "FOCUS:" in prompt:  # the plan has started: the user edits a file the patch does not touch
            Path(repo, "pkg/__init__.py").write_text("# edited during the fallback\n")
        return plan_only_fixes(prompt, n)

    run = str(tmp_path / "run")
    r = fix_then_plan(repo, SELECTOR, propose, FakeVerifier(baseline), run, max_attempts=2)
    assert r.status == "fixed" and r.run_dir.endswith("plan")
    start = json.loads(Path(run, snapshot.FILE).read_text())
    assert not Path(r.run_dir, snapshot.FILE).exists()  # one manifest per logical run: the loop's
    assert receipt_of(r.run_dir)["base"] == snapshot.digest(start) != P.base_sha256(repo)
    res = P.promote(r.run_dir, verifier=Recording(PASS))
    assert res.status == "refused" and MOVED in res.detail


def test_a_test_first_receipt_keeps_the_write_test_start(repo, tmp_path):  # D16 (b)
    run_dir, v = awaiting(repo, tmp_path)
    start = json.loads(Path(run_dir, snapshot.FILE).read_text())
    testfirst.approve(run_dir)
    Path(repo, "pkg/__init__.py").write_text("# edited between write_test and the fix\n")
    assert testfirst.fix_approved(run_dir, answers(FIX_ANSWER), v).status == "fixed"
    assert not Path(run_dir, testfirst.LOOP_DIR, snapshot.FILE).exists()  # the loop used write_test's
    assert receipt_of(run_dir)["base"] == snapshot.digest(start) != P.base_sha256(repo)
    res = P.promote(run_dir, verifier=Recording(PASS))
    assert res.status == "refused" and MOVED in res.detail


def test_a_resumed_test_first_receipt_keeps_the_write_test_start(repo, tmp_path):  # D16 (c)
    run_dir, v = awaiting(repo, tmp_path)
    start = json.loads(Path(run_dir, snapshot.FILE).read_text())
    testfirst.approve(run_dir)
    st = testfirst.load_state(run_dir)
    st["status"] = "fixing"  # stopped inside its fix, as a killed run leaves it
    Path(run_dir, testfirst.STATE).write_text(json.dumps(st))
    Path(repo, "pkg/__init__.py").write_text("# edited before the resume\n")
    assert testfirst.resume(run_dir, answers(FIX_ANSWER), v).status == "fixed"
    assert json.loads(Path(run_dir, snapshot.FILE).read_text()) == start
    assert receipt_of(run_dir)["base"] == snapshot.digest(start) != P.base_sha256(repo)
    res = P.promote(run_dir, verifier=Recording(PASS))
    assert res.status == "refused" and MOVED in res.detail


# -- every producer, one rule (invariant 2) --------------------------------------------------------------

@pytest.mark.parametrize("producer", sorted(PRODUCERS))
def test_every_producer_snapshots_before_its_first_verifier_call(producer, repo, baseline, tmp_path,
                                                                 monkeypatch):
    """test_receipt.PRODUCERS drives each producer as a user would. Recorded in order: each `take` (after which
    RUN/preimages-start.json must exist), each verifier call (FakeVerifier, TFVerifier and its .check, and for
    `do` the plan run that holds its suite), and the `base` each build_patch gets. `do` builds no patch (its
    steps are pure refactors), so it is checked for the take and the receipt only."""
    events: list[tuple[str, object]] = []
    planning: list[bool] = []
    real_take = snapshot.take

    def take(repo_, run_dir):
        got = real_take(repo_, run_dir)
        assert os.path.exists(os.path.join(run_dir, snapshot.FILE))
        events.append(("take", got))
        return got

    monkeypatch.setattr(snapshot, "take", take)
    for module in (L, loopstep, testfirst):
        real_build = module.build_patch

        def build(*args, _real=real_build, **kwargs):
            events.append(("patch", kwargs.get("base")))
            return _real(*args, **kwargs)

        monkeypatch.setattr(module, "build_patch", build)
    for cls, name in ((FakeVerifier, "__call__"), (TFVerifier, "__call__"), (TFVerifier, "check")):
        real_call = getattr(cls, name)

        def call(self, *args, _real=real_call, **kwargs):
            if not planning:  # `pca plan` before a run-plan is not the run: its baseline is not counted
                events.append(("verify", None))
            return _real(self, *args, **kwargs)

        monkeypatch.setattr(cls, name, call)
    real_run_plan, real_cmd_plan = plan_run.run_plan, E.cmd_plan

    def run_plan(*args, **kwargs):  # `do` runs its suite only inside the plan
        events.append(("verify", None))
        return real_run_plan(*args, **kwargs)

    def cmd_plan(*args, **kwargs):
        planning.append(True)
        try:
            return real_cmd_plan(*args, **kwargs)
        finally:
            planning.pop()

    monkeypatch.setattr(plan_run, "run_plan", run_plan)
    monkeypatch.setattr(E, "cmd_plan", cmd_plan)

    run_dir = PRODUCERS[producer](repo, baseline, tmp_path, monkeypatch)
    kinds = [k for k, _ in events]
    assert "take" in kinds and "verify" in kinds, kinds
    assert kinds.index("take") < kinds.index("verify"), kinds
    start = events[kinds.index("take")][1]
    assert start == snapshot.source_hashes(repo)  # the repository is never written by a run
    assert all(v == start for k, v in events if k in ("take", "patch")), events  # one manifest, every patch
    assert ("patch" in kinds) == (producer != "do"), kinds
    assert receipt_of(run_dir)["base"] == snapshot.digest(start)


# -- a resume keeps its start --------------------------------------------------------------------------

class Stopped(Exception):
    """The process stops (a kill, a crash) between two attempts."""


def test_a_resumed_run_keeps_its_start_snapshot(repo, baseline, tmp_path):
    run = str(tmp_path / "run")
    verify = _improving(baseline)

    def stops_after_one(prompt, n):
        if n == 2:
            raise Stopped
        return WRONG_ANSWER.format(n=span_of_total(prompt))

    with pytest.raises(Stopped):
        fix(repo, SELECTOR, stops_after_one, verify, run, max_attempts=2)
    first = json.loads(Path(run, snapshot.FILE).read_text())
    assert first == snapshot.source_hashes(repo)
    _edit_outside_the_spans(repo)
    r = fix(repo, SELECTOR, lambda p, n: FIX_ANSWER.format(n=span_of_total(p)), verify, run, max_attempts=2,
            resume=True)
    assert json.loads(Path(run, snapshot.FILE).read_text()) == first != snapshot.source_hashes(repo)
    assert len(r.attempts) == 2 and r.attempts[0].kept
    assert r.attempts[1].status == "refused" and r.attempts[1].detail == STALE
    assert r.status == "exhausted"
