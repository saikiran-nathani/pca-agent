"""The loop — phase 2.3. read → propose → verify → repair, bounded, resumable, on disk.

    fix(repo, selector, propose, verifier, run_dir) -> FixResult

    baseline   verify(None): the test must fail first. Passing → already_passing; no tests → no_tests
    attempt k  context from the LATEST failure → prompt → model answer → span edits → diff (host)
               → verify(diff) in the container → fixed, or feed the new failure into attempt k+1

**Nothing is written to the repository.** The winning diff lands in `run_dir/final.diff`; 2.4
promotes it. A loop that edits files as it goes leaves a half-repaired tree when it is killed.

**Every intermediate state is on disk**, written atomically, before the next step starts:

    run_dir/state.json            the whole run: settings, status, one line per attempt
    run_dir/baseline.json         the unpatched report
    run_dir/attempt-NN/           prompt.txt · answer.txt · context.json · patch.diff · report.json

`resume=True` reloads `state.json` and continues after the last *completed* attempt. An attempt
interrupted halfway (model timeout, Docker gone, Ctrl-C) is not in the state file and runs again.

**Hard stops, all of them counted as attempts so the bound is real:**

* `max_attempts` — default 4. A small model that has not fixed it in four tries is rarely one try away.
* `wall_s` — checked between attempts; one attempt is never killed halfway.
* **no progress** — the same diff twice is a model going in circles. The second repeat stops the run.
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
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass, field

from pca.agent.bridge import report_from_dict
from pca.agent.edits import build_patch, parse_edits
from pca.context.spans import build_context, index
from pca.sandbox.verify import Report

Propose = Callable[[str, int], str]  # (prompt, attempt number) -> answer
Verifier = Callable[[str | None, list[str] | None], Report]

TERMINAL = {"fixed", "exhausted", "already_passing", "no_tests", "no_progress", "unseeded", "out_of_time", "baseline_error"}

INSTRUCTIONS = """\
You are fixing a failing test in a Python repository. The numbered code spans below were chosen
from the repository because they appear in the failure.

Reply with one or more edits. Each edit is the word EDIT and a span number on its own line,
followed by the COMPLETE new code for that span in a ```python block. Rewrite only the spans you
need to change. Spans marked "windowed" are partial and cannot be edited. Do not edit tests.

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
    status: str  # pass | fail | error | timeout | crash | patch_rejected | no_tests | refused | repeat
    detail: str = ""
    spans: list[int] = field(default_factory=list)
    files: list[str] = field(default_factory=list)
    patch_sha: str = ""
    passed: int = 0
    failed: int = 0
    seconds: float = 0.0


@dataclass
class FixResult:
    status: str
    run_dir: str
    attempts: list[Attempt]
    final_patch: str = ""
    detail: str = ""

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


def _failure_text(r: Report, limit: int = 900) -> str:
    """The part of a failed report the model needs: which test, the message, the traceback tail."""
    if not r.failures:
        return f"status {r.status}: {r.detail}"[:limit]
    f = r.failures[0]
    tail = "\n".join(f.text.strip().splitlines()[-14:])
    more = f"\n({len(r.failures) - 1} more failing)" if len(r.failures) > 1 else ""
    return f"FAILING: {f.test}\n{f.message}\n{tail}{more}"[-limit:]


def _history(attempts: list[Attempt]) -> str:
    if not attempts:
        return ""
    lines = []
    for a in attempts[-2:]:
        what = f"edited span(s) {a.spans}" if a.spans else "made no usable edit"
        lines.append(f"- attempt {a.n} {what}: {a.status}. {a.detail[:240]}")
    return "PREVIOUS ATTEMPTS (they did not work; do something different):\n" + "\n".join(lines) + "\n\n"


def build_prompt(context_text: str, failure: str, attempts: list[Attempt]) -> str:
    return f"{INSTRUCTIONS}\n{failure}\n\n{_history(attempts)}CODE:\n\n{context_text}Your edits:\n"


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
        last = _read_report(base_path)
    else:
        save("running", "baseline")
        last = verifier(None, selector)
        _write_json(base_path, last.to_dict())
    log(f"baseline  {last.status}  {last.passed} passed, {last.failed} failed")
    if last.status == "pass":
        return finish("already_passing", "the selected tests pass without a patch")
    if last.status == "no_tests":
        return finish("no_tests", last.detail)
    if last.status not in ("fail", "error"):
        return finish("baseline_error", f"{last.status}: {last.detail}")

    # The latest real report is what the next attempt repairs against.
    for a in attempts:
        rp = os.path.join(run_dir, f"attempt-{a.n:02d}", "report.json")
        if os.path.exists(rp):
            last = _read_report(rp)

    started = time.monotonic()
    seen: dict[str, int] = {a.patch_sha: a.n for a in attempts if a.patch_sha}
    repeats = sum(a.status == "repeat" for a in attempts)
    feedback = attempts[-1].detail if attempts and attempts[-1].status in ("refused", "repeat") else ""

    while len(attempts) < max_attempts:
        if time.monotonic() - started > wall_s:
            return finish("out_of_time", f"{wall_s:.0f}s wall budget spent after {len(attempts)} attempt(s)")
        n = len(attempts) + 1
        adir = os.path.join(run_dir, f"attempt-{n:02d}")
        os.makedirs(adir, exist_ok=True)
        t0 = time.monotonic()

        failure = _failure_text(last)
        nodeid = nodeid_from_junit(last.failures[0].test, repo) if last.failures else ""
        trace = "\n".join(f.text for f in last.failures)
        ctx = build_context(index(repo), nodeid=nodeid, traceback=trace, budget=budget)
        _write_json(os.path.join(adir, "context.json"), ctx.to_dict())
        if not ctx.seeded:
            return finish("unseeded", f"could not locate the failure in the code: {ctx.detail}")

        if feedback:
            failure += f"\n\nYOUR LAST ANSWER WAS NOT USABLE: {feedback}"
        prompt = build_prompt(ctx.text, failure, attempts)
        _write(os.path.join(adir, "prompt.txt"), prompt)
        log(f"read      {len(ctx.chosen)} spans, {ctx.tokens} tokens  (attempt {n})")

        answer = propose(prompt, n)
        _write(os.path.join(adir, "answer.txt"), answer)

        pr = build_patch(repo, ctx.chosen, parse_edits(answer))
        if not pr.ok:
            attempts.append(Attempt(n, "refused", pr.detail, seconds=round(time.monotonic() - t0, 2)))
            feedback = pr.detail
            save("running")
            log(f"propose   refused: {pr.detail}")
            continue
        _write(os.path.join(adir, "patch.diff"), pr.patch)
        sha = hashlib.sha256(pr.patch.encode()).hexdigest()[:16]

        if sha in seen:
            repeats += 1
            detail = f"the same patch as attempt {seen[sha]}, which already failed"
            attempts.append(Attempt(n, "repeat", detail, pr.spans, pr.files, sha, seconds=round(time.monotonic() - t0, 2)))
            feedback = detail
            if repeats >= 2:
                return finish("no_progress", "the model proposed an already-failed patch twice")
            save("running")
            log(f"propose   {detail}")
            continue
        seen[sha] = n
        log(f"propose   span(s) {pr.spans} in {', '.join(pr.files)}")

        report = verifier(pr.patch, selector)
        _write_json(os.path.join(adir, "report.json"), report.to_dict())
        a = Attempt(n, report.status, report.detail or (report.failures[0].message if report.failures else ""),
                    pr.spans, pr.files, sha, report.passed, report.failed, round(time.monotonic() - t0, 2))
        attempts.append(a)
        log(f"verify    {report.status}  {report.passed} passed, {report.failed} failed  [container · no network]")
        if report.ok:
            return finish("fixed", f"{len(attempts)} attempt(s)", pr.patch, pr.preimages)
        feedback = report.detail if report.status == "patch_rejected" else ""
        if report.status in ("fail", "error"):
            last = report
        save("running")

    return finish("exhausted", f"{max_attempts} attempt(s), no passing patch")
