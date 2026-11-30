"""The loop — phase 2.3. read → propose → verify → repair, bounded, resumable, on disk.

    fix(repo, selector, propose, verifier, run_dir) -> FixResult

    baseline   verify(None): the test must fail first. Passing → already_passing; no tests → no_tests
    attempt k  context from the BEST state so far → prompt → model answer → span edits → diff (host)
               → verify(diff) in the container → fixed, or kept if it beat the best, else discarded

**The best patch so far is kept and built on.** An attempt that passes more of the selected tests
than the best so far becomes the new base: the next attempt sees the code with it applied (an
overlay on the index; the repository is still never written) and is told how far it got. An
attempt that does no better is discarded, and the next one is told what it broke. Without this,
qwen2.5-coder:32b on humanize #354 climbed 17 → 18 → 20 → 22 of 25 with every attempt starting from
scratch, and qwen3-coder:30b on #392 reached 1 of 2 and then fell back to 0 (results/10).

**The model sees every failing case**, not only the first: a parametrized test that fails five
ways shows the pattern only when all five are listed.

**"Fixed" means the whole suite, not only the selected tests.** With `suite` set, the project's
whole suite runs once at the baseline (its pre-existing failures recorded) and again whenever a
patch makes the selected tests pass. A test that passed before and fails now makes the attempt
`regressed`: discarded, and named in the next prompt. Without this, qwen3-coder:30b's patch for
humanize #392 was reported `fixed` while breaking an existing `intcomma` test (results/11).

**Nothing is written to the repository.** The winning diff lands in `run_dir/final.diff`; 2.4
promotes it. A loop that edits files as it goes leaves a half-repaired tree when it is killed.

**Every intermediate state is on disk**, written atomically, before the next step starts:

    run_dir/state.json            the whole run: settings, status, one line per attempt
    run_dir/baseline.json         the unpatched report
    run_dir/attempt-NN/           prompt.txt · answer.txt · context.json · patch.diff · report.json
                                  · after.json (file texts with this attempt's patch, for the overlay)
    run_dir/best.diff             the best partial patch so far, kept even when the run ends unfixed

`resume=True` reloads `state.json` and continues after the last *completed* attempt. An attempt
interrupted halfway (model timeout, Docker gone, Ctrl-C) is not in the state file and runs again.

**Hard stops, all of them counted as attempts so the bound is real:**

* `max_attempts` — default 4. A small model that has not fixed it in four tries is rarely one try away.
* `wall_s` — checked between attempts; one attempt is never killed halfway.
* **repeats** — a diff already tried is detected and never re-verified; it costs the attempt but does
  not end the run, because the temperature rises and the last attempts are the likeliest to differ.
* **unseeded** — if the failure cannot be located in the code at all, the run stops rather than
  asking the model to guess from nothing. `pca.context` makes the same refusal one level down.

What fails on the host — no EDIT block, a syntax error, a stale or overlapping edit, an edit to a
test — costs an attempt but **not** a container run, and the exact refusal is fed back as the
next attempt's feedback.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass, field

from pca.agent.bridge import report_from_dict
from pca.agent.edits import build_patch, parse_creates, parse_edits
from pca.agent.features import enabled
from pca.context.spans import build_context, index
from pca.model.client import PromptTooLong
from pca.sandbox.verify import Report

# (prompt, attempt number) -> the answer: a str, or anything with .text and .stop (a Completion),
# so the loop can tell a truncated answer from a malformed one.
Propose = Callable[[str, int], object]
Verifier = Callable[[str | None, list[str] | None], Report]

TERMINAL = {"fixed", "exhausted", "already_passing", "no_tests", "no_progress", "unseeded", "out_of_time", "baseline_error"}

INSTRUCTIONS = """\
You are fixing a failing test in a Python repository. The numbered code spans below were chosen
from the repository because they appear in the failure.

Reply with one or more edits. Each edit is the word EDIT and a span number on its own line,
followed by the COMPLETE new code for that span in a ```python block. Rewrite only the spans you
need to change. Spans marked "windowed" are partial and cannot be edited. Do not edit tests.
A long docstring is shown as \"\"\"[docstring unchanged; PCA keeps it]\"\"\" to save space: keep that
line exactly as it is in your rewrite, and PCA puts the docstring back.

Example:
EDIT 2
```python
def area(w, h):
    return w * h
```
"""


@dataclass
class Attempt:
    n: int
    status: str  # pass | fail | error | timeout | crash | patch_rejected | no_tests | refused | repeat | regressed
    detail: str = ""
    spans: list[int] = field(default_factory=list)
    files: list[str] = field(default_factory=list)
    patch_sha: str = ""
    passed: int = 0
    failed: int = 0
    seconds: float = 0.0
    kept: bool = False  # beat the best so far and became the base for the next attempt


@dataclass
class FixResult:
    status: str
    run_dir: str
    attempts: list[Attempt]
    final_patch: str = ""
    detail: str = ""
    best: dict | None = None  # {"attempt", "passed", "total"} of the best partial patch, if any beat the baseline
    fallback: dict | None = None  # multi-node-fallback: how the loop ended and what the plan after it did

    @property
    def ok(self) -> bool:
        return self.status == "fixed"


# ---------------------------------------------------------------------------------- disk


def _write(path: str, text: str) -> None:
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        fh.write(text)
    os.replace(tmp, path)  # atomic: a reader sees the old file or the new one, never half


def _read_text(path: str) -> str:
    if not os.path.exists(path):
        return ""
    with open(path, encoding="utf-8") as fh:
        return fh.read()


def _write_json(path: str, obj) -> None:
    _write(path, json.dumps(obj, indent=2, default=str) + "\n")


def _read_report(path: str) -> Report:
    with open(path, encoding="utf-8") as fh:
        return report_from_dict(json.load(fh))


# ----------------------------------------------------------------------------- helpers


def nodeid_from_junit(name: str, repo: str) -> str:
    """`tests.test_parser.TestX::test_y` (JUnit) → `tests/test_parser.py::TestX::test_y` (pytest)."""
    if "::" not in name:
        return ""
    classname, test = name.rsplit("::", 1)
    parts = classname.split(".")
    for i in range(len(parts), 0, -1):
        path = "/".join(parts[:i]) + ".py"
        if os.path.isfile(os.path.join(repo, path)):
            return "::".join([path, *parts[i:], test])
    return ""


def _failing(r: Report) -> list[str]:
    return [f.test for f in r.failures]


def _counted(r: Report) -> int:
    return max(r.total - r.skipped, 0)


# verify() checks each patch in a fresh `pca-verify-<random>` scratch copy. A failure message quoting a path
# carried that random name into the prompt, so the same code and the same model gave two runs different
# prompts -- humanize 9627694 diverged at attempt 2 (results/13). Paths are shown repo-relative instead,
# which is also how the CODE section names them.
_SCRATCH = re.compile(r"/(?:private/)?(?:tmp|var/folders/[^\s'\"]+?/T)/pca-verify-[^/\s'\"]+/repo/")


def _failure_text(r: Report, limit: int = 1800) -> str:
    """Every failing case, one line each, then the first one's traceback. Scratch paths repo-relative.

    A parametrized test that fails five ways shows its pattern only when all five are on the page;
    the first version listed one and said "(4 more failing)" (humanize #354, results/10).
    """
    if not r.failures:
        return _SCRATCH.sub("", f"status {r.status}: {r.detail}")[:limit]
    lines = [f"FAILING: {len(r.failures)} of {_counted(r) or len(r.failures)} selected tests"]
    for f in r.failures[:10]:
        first = (f.message.strip().splitlines() or [""])[0][:160]
        lines.append(f"- {f.test}: {first}")
    if len(r.failures) > 10:
        lines.append(f"- ... and {len(r.failures) - 10} more")
    tail = "\n".join(r.failures[0].text.strip().splitlines()[-14:])
    head = "\n".join(lines)
    room = max(limit - len(head) - 40, 200)
    return _SCRATCH.sub("", f"{head}\n\nFIRST FAILURE IN DETAIL:\n{tail[-room:]}")


def _history(attempts: list[Attempt]) -> str:
    if not attempts:
        return ""
    lines = []
    for a in attempts[-3:]:
        what = f"edited span(s) {a.spans}" if a.spans else "made no usable edit"
        score = f" {a.passed}/{a.passed + a.failed}" if a.status in ("fail", "error") else ""
        kept = " (kept: the best so far)" if a.kept else ""
        lines.append(f"- attempt {a.n} {what}: {a.status}{score}{kept}. {a.detail[:200]}")
    return "PREVIOUS ATTEMPTS:\n" + "\n".join(lines) + "\n\n"


CREATE_NOTE = """\
If the fix needs a module that does not exist yet, add a block: the word CREATE and the new file's
path on its own line, then the complete file in a ```python block.
"""


def build_prompt(context_text: str, failure: str, attempts: list[Attempt], note: str = "") -> str:
    instructions = INSTRUCTIONS + (CREATE_NOTE if enabled("advertise-create") else "")
    # Everything that is the same across attempts first, everything that changes last, so a retry's
    # prompt starts with the tokens the model server already has cached: prompt processing 201 -> 109 s
    # per 22-item run (stable-prefix, promoted 2026-11-29, results/13).
    return f"{instructions}\nCODE:\n\n{context_text}{note}{failure}\n\n{_history(attempts)}Your edits:\n"


# ---------------------------------------------------------------------------------- the loop


def fix(
    repo: str,
    selector: list[str],
    propose: Propose,
    verifier: Verifier,
    run_dir: str,
    *,
    max_attempts: int = 4,
    wall_s: float = 900.0,
    budget: int = 1024,
    suite: list[str] | None = None,
    resume: bool = False,
    log: Callable[[str], None] = lambda _m: None,
) -> FixResult:
    repo = os.path.abspath(repo)
    os.makedirs(run_dir, exist_ok=True)
    state_path = os.path.join(run_dir, "state.json")

    if resume and os.path.exists(state_path):
        with open(state_path, encoding="utf-8") as fh:
            st = json.load(fh)
        if st["repo"] != repo or st["selector"] != selector:
            raise ValueError(f"{run_dir} is a run for {st['repo']} {st['selector']}, not this one")
        attempts = [Attempt(**a) for a in st["attempts"]]
        if st["status"] in TERMINAL:
            final = os.path.join(run_dir, "final.diff")
            return FixResult(st["status"], run_dir, attempts,
                             _read_text(final), st.get("detail", ""))
        log(f"resume    {len(attempts)} attempt(s) on disk")
    else:
        attempts = []
        st = {"repo": repo, "selector": selector, "max_attempts": max_attempts, "budget": budget,
              "status": "running", "detail": "", "started": time.time(), "attempts": []}

    def save(status: str, detail: str = "") -> None:
        st["status"], st["detail"] = status, detail
        st["attempts"] = [asdict(a) for a in attempts]
        _write_json(state_path, st)

    def finish(status: str, detail: str = "", patch: str = "", preimages: dict | None = None) -> FixResult:
        if patch:
            _write(os.path.join(run_dir, "final.diff"), patch)
            # What promotion (2.4) checks against: the exact bytes the winning diff was built on.
            _write_json(os.path.join(run_dir, "final.json"), {
                "patch_sha256": hashlib.sha256(patch.encode()).hexdigest(),
                "preimages": preimages or {}, "selector": selector})
        save(status, detail)
        log(f"{status:9} {detail}")
        return FixResult(status, run_dir, attempts, patch, detail)

    # -- baseline: the test has to fail before anything tries to fix it ------------------------
    base_path = os.path.join(run_dir, "baseline.json")
    if os.path.exists(base_path):
        baseline = _read_report(base_path)
    else:
        save("running", "baseline")
        baseline = verifier(None, selector)
        _write_json(base_path, baseline.to_dict())
    log(f"baseline  {baseline.status}  {baseline.passed} passed, {baseline.failed} failed")
    if baseline.status == "pass":
        return finish("already_passing", "the selected tests pass without a patch")
    if baseline.status == "no_tests":
        return finish("no_tests", baseline.detail)
    if baseline.status not in ("fail", "error"):
        return finish("baseline_error", f"{baseline.status}: {baseline.detail}")

    # The best state so far: the baseline, or the best kept attempt -- restored on resume.
    best_report, overlay, best_n = baseline, {}, None
    if st.get("best"):
        best_n = st["best"]["attempt"]
        bdir = os.path.join(run_dir, f"attempt-{best_n:02d}")
        best_report = _read_report(os.path.join(bdir, "report.json"))
        with open(os.path.join(bdir, "after.json"), encoding="utf-8") as fh:
            overlay = json.load(fh)

    # The whole-suite baseline: which tests already fail before any patch, so a later run can tell a
    # regression from a pre-existing failure. Unusable baselines turn the check off, and say so.
    suite_base: Report | None = None
    if suite is not None:
        sb_path = os.path.join(run_dir, "suite-baseline.json")
        if os.path.exists(sb_path):
            suite_base = _read_report(sb_path)
        else:
            suite_base = verifier(None, suite)
            _write_json(sb_path, suite_base.to_dict())
        if suite_base.status in ("fail", "error", "pass"):
            log(f"suite     {suite_base.passed} passed, {len(suite_base.failures)} already failing before any patch")
        else:
            log(f"suite     baseline unusable ({suite_base.status}); whole-suite regression check is OFF")
            st["suite_check"] = f"off: whole-suite baseline was {suite_base.status}"
            suite_base = None

    started = time.monotonic()
    seen: dict[str, int] = {a.patch_sha: a.n for a in attempts if a.patch_sha}
    feedback = st.get("feedback", "")

    def best_info() -> dict | None:
        if best_n is None:
            return None
        return {"attempt": best_n, "passed": best_report.passed, "total": _counted(best_report)}

    def end(status: str, detail: str, patch: str = "", preimages: dict | None = None) -> FixResult:
        r = finish(status, detail, patch, preimages)
        r.best = best_info()
        return r

    while len(attempts) < max_attempts:
        if time.monotonic() - started > wall_s:
            return end("out_of_time", f"{wall_s:.0f}s wall budget spent after {len(attempts)} attempt(s)")
        n = len(attempts) + 1
        adir = os.path.join(run_dir, f"attempt-{n:02d}")
        os.makedirs(adir, exist_ok=True)
        t0 = time.monotonic()

        failure = _failure_text(best_report)
        nodeid = nodeid_from_junit(best_report.failures[0].test, repo) if best_report.failures else ""
        trace = "\n".join(f.text for f in best_report.failures)
        # A retry sees more of the code before anything else is tried (widen-retry, promoted
        # 2026-11-29: humanize 0f5d294 is complete at 4,096 tokens and not at 2,048, results/13).
        b = budget if n == 1 else min(budget * 2, max(budget, 4096))
        ctx = build_context(index(repo, overlay), nodeid=nodeid, traceback=trace, budget=b)
        _write_json(os.path.join(adir, "context.json"), ctx.to_dict())
        if not ctx.seeded:
            return end("unseeded", f"could not locate the failure in the code: {ctx.detail}")

        note = ""
        if best_n is not None:
            note = (f"PROGRESS: the code below already includes your best patch so far (attempt {best_n}: "
                    f"{best_report.passed} of {_counted(best_report)} selected tests pass). Build on it: fix what "
                    "still fails without breaking what passes.\n\n")
        if feedback:
            failure += f"\n\nABOUT YOUR LAST ANSWER: {feedback}"
        # The failed patch itself is deliberately NOT shown. Measured on humanize #354 (results/11):
        # with only the text feedback, qwen2.5-coder:32b's attempt 2 was a new patch that reached
        # 22/25; with the failed diff added to the prompt, attempt 2 was a byte-identical copy of
        # it -- at the same temperature and seed. Models copy what they are shown.
        prompt = build_prompt(ctx.text, failure, attempts, note)
        _write(os.path.join(adir, "prompt.txt"), prompt)
        log(f"read      {len(ctx.chosen)} spans, {ctx.tokens} tokens  (attempt {n})")

        try:
            got = propose(prompt, n)
        except PromptTooLong:
            # Too long for the model's window: once more with half the context, then a refusal --
            # never the end of the run. widen-retry plus a long failure list can get here.
            ctx = build_context(index(repo, overlay), nodeid=nodeid, traceback=trace, budget=max(256, b // 2))
            _write_json(os.path.join(adir, "context.json"), ctx.to_dict())
            prompt = build_prompt(ctx.text, failure, attempts, note)
            _write(os.path.join(adir, "prompt.txt"), prompt)
            log(f"read      {len(ctx.chosen)} spans, {ctx.tokens} tokens  (attempt {n}, halved: prompt too long)")
            try:
                got = propose(prompt, n)
            except PromptTooLong as e:
                attempts.append(Attempt(n, "refused", f"the prompt does not fit the model's window: {e}",
                                        seconds=round(time.monotonic() - t0, 2)))
                feedback = ""
                st["feedback"] = feedback
                save("running")
                log("propose   refused: the prompt does not fit the model's window")
                continue
        answer = got if isinstance(got, str) else got.text
        truncated = getattr(got, "stop", "stop") == "length"
        _write(os.path.join(adir, "answer.txt"), answer)

        pr = build_patch(repo, ctx.chosen, parse_edits(answer), overlay=overlay, creates=parse_creates(answer))
        if not pr.ok and truncated:
            # Said for what it is. The first humanize gate run reported four "syntax errors" that
            # were really four answers cut off by a 512-token output limit (2026-11-28).
            pr.detail = ("your answer was cut off at the output limit before the code block closed. "
                         "Rewrite only the span that must change, completely, and nothing else.")
        if not pr.ok:
            attempts.append(Attempt(n, "refused", pr.detail, seconds=round(time.monotonic() - t0, 2)))
            feedback = f"it was refused: {pr.detail}"
            st["feedback"] = feedback
            save("running")
            log(f"propose   refused: {pr.detail}")
            continue
        _write(os.path.join(adir, "patch.diff"), pr.patch)
        sha = hashlib.sha256(pr.patch.encode()).hexdigest()[:16]
        moved = f" (retargeted: {'; '.join(pr.retargeted)})" if pr.retargeted else ""

        if sha in seen:
            # Detected and never re-verified, but no longer a reason to stop: the temperature rises
            # with each attempt, so the last attempts are the likeliest to differ, and an early
            # "no_progress" stop threw exactly those away (3 of 8 gate runs, results/10-11).
            detail = f"the same patch as attempt {seen[sha]}, which did not pass"
            attempts.append(Attempt(n, "repeat", detail, pr.spans, pr.files, sha, seconds=round(time.monotonic() - t0, 2)))
            feedback = f"{detail}. Propose a different change."
            st["feedback"] = feedback
            save("running")
            log(f"propose   {detail}")
            continue
        seen[sha] = n
        log(f"propose   span(s) {pr.spans} in {', '.join(pr.files)}{moved}")

        if enabled("static-check"):
            # Milliseconds on the host instead of seconds in the container (PLAN 4.3): a patch that
            # names an undefined variable is refused before anything runs.
            from pca.check import run_static
            now = {p: pr.after[p] for p in pr.files if p.endswith(".py") and p in pr.after}
            # Each file as it was before this attempt -- the best patch so far, else the repository -- so the
            # type stage reports only errors this attempt INTRODUCED, never the project's existing ones.
            was = {p: overlay[p] if p in overlay
                   else (_read_text(os.path.join(repo, p)) if os.path.exists(os.path.join(repo, p)) else None)
                   for p in now}
            sres = run_static(now, before=was, types=True)
            for note in sres.notes:  # a stage that did not run is said, never passed off as a pass
                log(f"check     note: {note}")
            if not sres.ok:
                i = sres.issues[0]
                where = f"{i.path}:{i.line}: {i.code} {i.message}"
                attempts.append(Attempt(n, "refused", f"static check: {where}", pr.spans, pr.files, sha,
                                        seconds=round(time.monotonic() - t0, 2)))
                feedback = f"it was refused before the tests ran: {where}. Fix that and keep the rest of the change."
                st["feedback"] = feedback
                save("running")
                log(f"check     refused: {where}")
                continue

        report = verifier(pr.patch, selector)
        _write_json(os.path.join(adir, "report.json"), report.to_dict())
        _write_json(os.path.join(adir, "after.json"), pr.after)
        better = report.status in ("fail", "error") and report.passed > best_report.passed
        status, detail = report.status, (report.detail or (report.failures[0].message if report.failures else ""))
        log(f"verify    {report.status}  {report.passed} passed, {report.failed} failed  [container · no network]"
            + ("  ← kept, best so far" if better else ""))

        broke: list[str] = []
        if report.ok and suite_base is not None:
            full = verifier(pr.patch, suite)
            _write_json(os.path.join(adir, "suite.json"), full.to_dict())
            broke = sorted(set(_failing(full)) - set(_failing(suite_base)))
            if full.status not in ("pass", "fail", "error"):
                status, detail = "regressed", f"the whole suite did not complete with this patch ({full.status}: {full.detail})"
            elif broke:
                status = "regressed"
                detail = f"passes the selected tests but breaks {len(broke)} test(s) that passed before: {', '.join(broke[:6])}"
            log(f"suite     {full.passed} passed, {len(broke)} newly failing" + ("" if status != "regressed" else "  ← regressed, discarded"))

        attempts.append(Attempt(n, status, detail + moved, pr.spans, pr.files, sha, report.passed, report.failed,
                                round(time.monotonic() - t0, 2), kept=better))
        if status == "pass":
            return end("fixed", f"{len(attempts)} attempt(s)", pr.patch, pr.preimages)
        if status == "regressed":
            if broke:
                feedback = (f"your patch made the selected tests pass, but it broke {len(broke)} test(s) that passed "
                            f"before: {', '.join(broke[:6])}. It was discarded. Fix the failing tests without "
                            "breaking those.")
            else:
                feedback = f"your patch made the selected tests pass, but {detail}. It was discarded."
            st["feedback"] = feedback
            save("running")
            continue

        if better:
            best_report, overlay, best_n = report, pr.after, n
            st["best"] = best_info()
            _write(os.path.join(run_dir, "best.diff"), pr.patch)
            feedback = ""
        elif report.status == "patch_rejected":
            feedback = f"the diff was rejected: {report.detail}"
        elif report.status in ("fail", "error"):
            broken = sorted(set(_failing(report)) - set(_failing(best_report)))
            feedback = (f"your patch passed {report.passed} of {_counted(report)}, no better than the best so far "
                        f"({best_report.passed}), so it was discarded and the code below is unchanged by it.")
            if broken:
                feedback += f" It broke tests that were passing: {', '.join(broken[:6])}."
        else:
            feedback = f"{report.status}: {report.detail}"
        st["feedback"] = feedback
        save("running")

    return end("exhausted", f"{max_attempts} attempt(s), no passing patch")
