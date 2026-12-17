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
patch makes the selected tests pass. A test that passed before and does not pass now (it fails, is
skipped, or is gone) makes the attempt `regressed`: discarded, and named in the next prompt
(`regressions`). Without this, qwen3-coder:30b's patch for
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
from collections import Counter
from collections.abc import Callable
from dataclasses import asdict, dataclass, field

from pca.agent import receipt as R
from pca.agent import snapshot
from pca.agent.bridge import protect_patch, report_from_dict
from pca.agent.edits import build_patch, fence_for, parse_creates, parse_edits
from pca.agent.features import enabled
from pca.context.spans import build_context, index
from pca.lang import Adapter, for_repo
from pca.lang.python import PYTHON
from pca.lang.tiers import checked_by_of, tier_for_state, tier_of
from pca.model.client import PromptTooLong
from pca.sandbox.verify import Report

# (prompt, attempt number) -> the answer: a str, or anything with .text and .stop (a Completion),
# so the loop can tell a truncated answer from a malformed one.
Propose = Callable[[str, int], object]
Verifier = Callable[[str | None, list[str] | None], Report]

TERMINAL = {"fixed", "exhausted", "already_passing", "no_tests", "no_progress", "unseeded", "out_of_time", "baseline_error"}

_INSTRUCTIONS = """\
You are fixing a failing test in {repo}. The numbered code spans below were chosen
from the repository because they appear in the failure.

Reply with one or more edits. Each edit is the word EDIT and a span number on its own line,
followed by the COMPLETE new code for that span in a ```{fence} block. Rewrite only the spans you
need to change. Spans marked "windowed" are partial and cannot be edited. Do not edit tests.
{extra}A long {doc} is shown as \"\"\"[docstring unchanged; PCA keeps it]\"\"\" to save space: keep that
line exactly as it is in your rewrite, and PCA puts the {doc} back.

Example:
EDIT 2
```{fence}
{example}
```
"""


@dataclass(frozen=True)
class _Wording:
    """What the instructions say about one language. The fence tag comes from edits.fence_for."""
    repo: str  # "a Python repository"
    example: str  # the example edit's code, without its fence
    doc: str = "docstring"  # what the elided-doc marker stands for
    extra: str = ""  # one more line after "Do not edit tests.", ending in a newline, or ""


# By adapter name. Any other adapter gets Python's, which is what every repository got before phase 8.
_WORDING = {
    "python": _Wording("a Python repository", "def area(w, h):\n    return w * h"),
    "typescript": _Wording("a TypeScript or JavaScript repository", "function area(w, h) {\n  return w * h\n}",
                           doc="doc comment",
                           extra="Keep each file's language: no type annotations in a .js file.\n"),
    "rust": _Wording("a Rust repository", "fn area(w: u32, h: u32) -> u32 {\n    w * h\n}", doc="doc comment"),
}


def instructions_for(lang: Adapter = PYTHON) -> str:
    """The repair instructions in `lang`'s words; Python's for any adapter without wording of its own."""
    w = _WORDING.get(lang.name, _WORDING["python"])
    return _INSTRUCTIONS.format(repo=w.repo, fence=fence_for(lang), extra=w.extra, doc=w.doc, example=w.example)


INSTRUCTIONS = instructions_for(PYTHON)  # Python's, byte for byte the text before phase 8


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
    protected: list[str] = field(default_factory=list)  # in-file test ranges kept as in the repository


@dataclass
class FixResult:
    status: str
    run_dir: str
    attempts: list[Attempt]
    final_patch: str = ""
    detail: str = ""
    best: dict | None = None  # {"attempt", "passed", "total"} of the best partial patch, if any beat the baseline
    fallback: dict | None = None  # multi-node-fallback: how the loop ended and what the plan after it did
    tier: int = 4  # pca.lang.tiers.TIERS, computed from `evidence` by tier_of, never declared
    checked_by: str = ""  # one line naming what ran
    evidence: dict = field(default_factory=dict)  # tiers.tier_of's input (D3)
    regression: dict | None = None  # the whole-suite check, apart from the tier: {"checked", "regressed_attempts"}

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
    return for_repo(repo).nodeid(name, repo)


def _failing(r: Report) -> list[str]:
    return [f.test for f in r.failures]


def _counted(r: Report) -> int:
    return max(r.total - r.skipped, 0)


def targets_of(baseline: Report, selector: list[str]) -> list[str]:
    """The tests a fix has to turn green: the baseline's failing identities, else the selector."""
    return list(dict.fromkeys(f.test for f in baseline.failures)) or list(selector)


def _outcomes(after: Report, nodeid: Callable[[str], str] | None) -> dict[str, str]:
    """`after.outcomes`, keyed by report name (as `Failure.test`), plus the same outcomes under each name's
    node id when `nodeid` is given: a target taken from the selector is a node id, not a report name."""
    out = dict(after.outcomes)
    if nodeid is not None:
        for name, outcome in after.outcomes.items():
            if (nid := nodeid(name)) and nid not in out:
                out[nid] = outcome
    return out


def _target_outcome(target: str, outcomes: dict[str, str]) -> str:
    """`target`'s outcome in `outcomes`. A target the run does not report under its own name and that
    names no single test (no "::": pytest reports a module that failed to collect as `tests.test_x`,
    and a TypeScript file that failed to run as its path) takes the outcome of the tests reported under
    it, such as `tests.test_x::test_a` or `tests.test_x.TestC::test_a`: "passed" only when at least one
    ran and every one passed, else the worst of them; "missing" when the run reported none (P36)."""
    if target in outcomes:
        return outcomes[target]
    if "::" in target:
        return "missing"
    under = [o for name, o in outcomes.items()
             if name.startswith(target + "::") or (name.startswith(target + ".") and "::" in name[len(target):])]
    if not under:
        return "missing"
    if all(o == "passed" for o in under):
        return "passed"
    return next((o for o in ("errored", "failed", "skipped") if o in under), next(o for o in under if o != "passed"))


def unverified_targets(target: list[str], after: Report,
                       nodeid: Callable[[str], str] | None = None) -> dict[str, str]:
    """Each target whose own outcome in `after` is not "passed", mapped to what it was ("failed",
    "errored", "skipped", or "missing" when the run did not report it). Empty when `after` carries no
    per-test outcomes: then the aggregate is all there is, and the caller says so (2a)."""
    if not after.outcomes:
        return {}
    outcomes = _outcomes(after, nodeid)
    got = {t: _target_outcome(t, outcomes) for t in target}
    return {t: o for t, o in got.items() if o != "passed"}


def describe_targets(unverified: dict[str, str]) -> str:
    names = [f"{t} ({o})" for t, o in unverified.items()]
    return f"{len(names)} target test(s) did not pass: " + ", ".join(names[:6])


def _stem(test_id: str) -> str:
    """A parametrized test's identity without its parameter part: 'm::t[1-2]' -> 'm::t'. Ids without a trailing
    `[...]` are their own stem."""
    i = test_id.find("[")
    return test_id[:i] if i > 0 and test_id.endswith("]") else test_id


def regressions(base: Report, after: Report) -> dict:
    """What a patch lost in the whole suite (2c). With per-test outcomes on both sides, every test that was
    "passed" in `base` and is not "passed" in `after`, by what it became -- "failing" (failed or errored),
    "skipped", or "missing" -- plus any identity failing now that did not fail before. Without outcomes on
    either side: the identities failing now and not before, and how many fewer tests passed. An absent id is
    missing only when its test function passes fewer times (parametrized ids may change between runs)."""
    new_failing = set(_failing(after)) - set(_failing(base))
    reg = {"failing": [], "skipped": [], "missing": [], "flaky": [], "fewer_passed": 0,
           "passed_before": base.passed, "passed_after": after.passed,
           "per_test": bool(base.outcomes and after.outcomes)}
    if reg["per_test"]:
        lost = [t for t, o in base.outcomes.items() if o == "passed" and after.outcomes.get(t) != "passed"]
        reg["failing"] = sorted(new_failing | {t for t in lost if after.outcomes.get(t) in ("failed", "errored")})
        reg["skipped"] = sorted(t for t in lost if after.outcomes.get(t) == "skipped")
        # A parametrized test can change ids between runs (a timestamp or a random value in the id, measured on
        # marshmallow) with nothing lost: count passed instances per test function, and call an absent id missing
        # only when its function passes fewer times than before.
        passed_before = Counter(_stem(t) for t, o in base.outcomes.items() if o == "passed")
        passed_after = Counter(_stem(t) for t, o in after.outcomes.items() if o == "passed")
        short = {s for s, n in passed_before.items() if passed_after.get(s, 0) < n}
        reg["missing"] = sorted(t for t in lost if t not in after.outcomes and _stem(t) in short)
    else:
        reg["failing"] = sorted(new_failing)
        reg["fewer_passed"] = max(base.passed - after.passed, 0)
    return reg


def recheck_flaky(verifier: Verifier, patch: str | None, base: Report, after: Report, reg: dict,
                  nodeid: Callable[[str], str], *, save_to: str | None = None) -> dict:
    """A newly failing suite test is rerun once before it counts as a regression (SK, 2026-12-05: fd's
    `tests/tests.rs::test_exec_nulls` failed in one baseline run and passed in another).

    Reruns, in ONE `verifier(patch, selector)` call on the patched tree, the identities in `reg["failing"]` that
    were not failing in `base`, each selected by its node id. Each one whose own rerun outcome is "passed" moves
    from `reg["failing"]` to `reg["flaky"]`; everything else stays a regression. An identity without a node id,
    or without an outcome in the rerun, stays a regression. No call is made when nothing is newly failing, when
    `after` has no per-test outcomes (a rerun could not show a pass either), or when `after` did not reach a
    verdict. Skipped and missing identities are never rerun. Updates `reg` in place and returns it.

    Whenever newly failing identities were considered, `reg["rerun"]` records what the rerun showed for each:
    `{"report": save_to or "", "outcomes": {identity: "passed" | "failed" | "errored" | "skipped" | "none"
    (the rerun reported no outcome for it) | "not rerun" (no node id)}}`, and with `save_to` the rerun's own
    report is written there (H2, phase 9: a refusal says whether the rerun failed again or gave no outcome)."""
    reg.setdefault("flaky", [])
    before = set(_failing(base)) | {t for t, o in base.outcomes.items() if o in ("failed", "errored")}
    newly = [t for t in reg["failing"] if t not in before]
    if not newly or not after.outcomes or after.status not in ("pass", "fail", "error"):
        return reg
    ids = {t: nodeid(t) for t in newly}
    selector = list(dict.fromkeys(i for i in ids.values() if i))
    if not selector:
        reg["rerun"] = {"report": "", "outcomes": dict.fromkeys(newly, "not rerun")}
        return reg
    rerun = verifier(patch, selector)
    if save_to:
        _write_json(save_to, rerun.to_dict())
    reg["rerun"] = {"report": save_to or "",
                    "outcomes": {t: rerun.outcomes.get(t, "none") if ids[t] else "not rerun" for t in newly}}
    flaky = {t for t in newly if ids[t] and rerun.outcomes.get(t) == "passed"}
    reg["failing"] = [t for t in reg["failing"] if t not in flaky]
    reg["flaky"] = sorted(set(reg["flaky"]) | flaky)
    return reg


def regressed(reg: dict) -> bool:
    """Whether `reg` holds a regression. `flaky` (passed on a rerun) never counts."""
    return bool(reg["failing"] or reg["skipped"] or reg["missing"] or reg["fewer_passed"])


def describe_flaky(flaky: list[str]) -> str:
    """'2 flaky (passed on a rerun): a, b', or '' when there are none."""
    return f"{len(flaky)} flaky (passed on a rerun): {', '.join(flaky[:6])}" if flaky else ""


_RERUN_WORDS = (("failed again", ("failed", "errored")), ("skipped on the rerun", ("skipped",)),
                ("gave no outcome", ("none",)), ("not rerun (no node id)", ("not rerun",)))


def describe_rerun(rerun: dict | None) -> str:
    """'on its one rerun: 1 failed again: a; 1 gave no outcome: b', or '' when no rerun left a test failing."""
    parts = []
    for word, values in _RERUN_WORDS:
        ts = [t for t, o in ((rerun or {}).get("outcomes") or {}).items() if o in values]
        if ts:
            parts.append(f"{len(ts)} {word}: {', '.join(ts[:6])}")
    return "on its one rerun: " + "; ".join(parts) if parts else ""


def describe_regression(reg: dict) -> str:
    """'1 newly failing: a; 2 now skipped: b, c; 1 missing: d', or '2 fewer passing (3 before, 1 now)', then
    '1 flaky (passed on a rerun): e' when a rerun forgave one. Non-empty does not mean regressed: ask
    `regressed(reg)`."""
    parts = [f"{len(reg[key])} {word}: {', '.join(reg[key][:6])}"
             for key, word in (("failing", "newly failing"), ("skipped", "now skipped"), ("missing", "missing"))
             if reg[key]]
    if rerun := describe_rerun(reg.get("rerun")):
        parts.append(rerun)
    if reg["fewer_passed"]:
        parts.append(f"{reg['fewer_passed']} fewer passing ({reg['passed_before']} before, {reg['passed_after']} now)")
    if flaky := describe_flaky(reg.get("flaky") or []):
        parts.append(flaky)
    return "; ".join(parts)


def _evidence(status: str, selector: list[str], baseline: Report, after: Report | None, patch: str,
              nodeid: Callable[[str], str] | None = None) -> dict:
    """What tiers.tier_of reads (D3): the target tests, their origin, how each ended before and after,
    and the patch. Report.failures lists failed and errored tests alike, so each is 'fail' before.

    `after` per target comes from the run's own per-test outcomes: only "passed" is 'pass' (2a).
    `after_from` says where it came from: "outcomes", or "aggregate" when the run reported no per-test
    identities and a passing run is taken to pass every target, or "none" when nothing ran after."""
    target = targets_of(baseline, selector)
    before = dict.fromkeys(target, "fail" if baseline.status in ("fail", "error") else "absent")
    if after is None:
        after_map, after_from = dict.fromkeys(target, "absent"), "none"
    elif after.outcomes:
        word, outcomes = {"passed": "pass", "failed": "fail", "errored": "fail", "skipped": "skipped"}, _outcomes(after, nodeid)
        after_map, after_from = {t: word.get(_target_outcome(t, outcomes), "absent") for t in target}, "outcomes"
    elif after.ok:
        after_map, after_from = dict.fromkeys(target, "pass"), "aggregate"
    else:
        failing = {f.test for f in after.failures}
        after_map, after_from = {t: "fail" if t in failing else "absent" for t in target}, "aggregate"
    return {"status": status, "target": target, "target_origin": "existing", "before": before,
            "after": after_map, "after_from": after_from, "static": None,
            "patch_sha256": hashlib.sha256(patch.encode()).hexdigest() if patch else ""}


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


_CREATE_NOTE = """\
If the fix needs a module that does not exist yet, add a block: the word CREATE and the new file's
path on its own line, then the complete file in a ```{fence} block.
"""
CREATE_NOTE = _CREATE_NOTE.format(fence="python")  # Python's, byte for byte the text before phase 8


def build_prompt(context_text: str, failure: str, attempts: list[Attempt], note: str = "", *,
                 lang: Adapter = PYTHON) -> str:
    """`lang`: the repository's adapter; it picks the wording (pca.lang.for_repo(repo) in the loop)."""
    create = _CREATE_NOTE.format(fence=fence_for(lang)) if enabled("advertise-create") else ""
    instructions = instructions_for(lang) + create
    # Everything that is the same across attempts first, everything that changes last, so a retry's
    # prompt starts with the tokens the model server already has cached: prompt processing 201 -> 109 s
    # per 22-item run (stable-prefix, promoted 2026-11-29, results/13).
    return f"{instructions}\nCODE:\n\n{context_text}{note}{failure}\n\n{_history(attempts)}Your edits:\n"


# ---------------------------------------------------------------------------------- the loop


def _extra_frames(trace: str, paths) -> list[tuple[str, int]]:
    """(path, line) for each frame of a file that exists only in `extra_files` (the approved test).

    The adapter's `frames` drops them: a scratch copy's absolute path is mapped back only to a file that
    exists in the repository. Matches `PATH:LINE` (pytest, vitest, cargo) and `PATH", line LINE` (Python).
    """
    out: list[tuple[str, int]] = []
    for p in sorted(paths):
        pat = re.compile(rf'(?:^|[\s"/]){re.escape(p)}(?::|", line )(\d+)', re.MULTILINE)
        for m in pat.finditer(trace):
            hit = (p, int(m.group(1)))
            if hit not in out:
                out.append(hit)
    return out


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
    extra_files: dict[str, str] | None = None,
    log: Callable[[str], None] = lambda _m: None,
    producer: str = "loop",
    deadline: float | None = None,
    start: dict[str, str] | None = None,
) -> FixResult:
    """`producer` names the caller in the receipt a fixed run writes (pca.agent.receipt).

    `start` is the outer run's start manifest (pca.agent.snapshot): a test-first fix passes the one its run
    took at write_test (D16). None: this loop owns the run and takes it in `run_dir` before its first verifier
    call (a resume reads it back). Every attempt's build_patch gets it as `base`, and the receipt's base is
    its digest."""
    repo = os.path.abspath(repo)
    extra = dict(extra_files or {})
    adapter = for_repo(repo)
    is_source = adapter.is_source
    os.makedirs(run_dir, exist_ok=True)
    state_path = os.path.join(run_dir, "state.json")
    if not resume and os.path.exists(state_path):  # H2 (invariant 1): a fresh run never adopts another's folder
        raise ValueError(f"{run_dir} already holds a run (state.json); resume it, or start in a new folder")

    if resume and os.path.exists(state_path):
        with open(state_path, encoding="utf-8") as fh:
            st = json.load(fh)
        if st["repo"] != repo or st["selector"] != selector:
            raise ValueError(f"{run_dir} is a run for {st['repo']} {st['selector']}, not this one")
        attempts = [Attempt(**a) for a in st["attempts"]]
        if st["status"] in TERMINAL:
            final = os.path.join(run_dir, "final.diff")
            return FixResult(st["status"], run_dir, attempts, _read_text(final), st.get("detail", ""),
                             tier=tier_for_state(st), checked_by=st.get("checked_by", ""),
                             evidence=st.get("evidence") or {}, regression=st.get("regression"))
        log(f"resume    {len(attempts)} attempt(s) on disk")
    else:
        attempts = []
        st = {"repo": repo, "selector": selector, "max_attempts": max_attempts, "budget": budget,
              "status": "running", "detail": "", "started": time.time(), "attempts": []}

    def save(status: str, detail: str = "") -> None:
        st["status"], st["detail"] = status, detail
        st["attempts"] = [asdict(a) for a in attempts]
        _write_json(state_path, st)

    def finish(status: str, detail: str = "", patch: str = "", preimages: dict | None = None,
               after: Report | None = None, regression: dict | None = None) -> FixResult:
        evidence = _evidence(status, selector, baseline, after, patch, nodeid=lambda n: adapter.nodeid(n, repo))
        tier, checked_by = tier_of(evidence), checked_by_of(evidence)
        if patch:
            # The receipt promotion (2.4) replays (H1): the exact bytes the winning diff was built on, its
            # targets, and each check as it happened -- the suite from the baseline on disk, so a resume agrees.
            sb_path = os.path.join(run_dir, "suite-baseline.json")
            suite_seen = _read_report(sb_path) if suite is not None and os.path.exists(sb_path) else None
            targets = targets_of(baseline, selector)
            # Fix F3 (P4): the receipt first. receipt.write refuses one for a different patch (D6), and final.diff
            # must stay the diff final.json names; a crash between the two leaves no final.diff, which promote refuses.
            R.write(run_dir, R.make(
                producer=producer, repo=repo, patch=patch, preimages=preimages or {}, selector=selector,
                targets=targets, suite_args=suite, tier=tier, start=start,
                checks=[R.tests_check(selector, targets), R.suite_entry(suite, suite_seen)]))
            _write(os.path.join(run_dir, "final.diff"), patch)
        st.update(tier=tier, checked_by=checked_by, evidence=evidence, regression=regression)
        save(status, detail)
        log(f"{status:9} {detail}")
        return FixResult(status, run_dir, attempts, patch, detail, tier=tier, checked_by=checked_by,
                         evidence=evidence, regression=regression)

    # -- the start manifest (H5), before the first verifier call; a resume reads it back ---------
    if start is None:
        start = snapshot.take(repo, run_dir)

    # -- baseline: the test has to fail before anything tries to fix it ------------------------
    base_path = os.path.join(run_dir, "baseline.json")
    if resume and os.path.exists(base_path):  # only a resumed run reads back the baseline it measured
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
        if resume and os.path.exists(sb_path):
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

    def end(status: str, detail: str, patch: str = "", preimages: dict | None = None,
            after: Report | None = None, flaky: list[str] | None = None) -> FixResult:
        regression = {"checked": suite_base is not None,
                      "regressed_attempts": [a.n for a in attempts if a.status == "regressed"]}
        if flaky:  # the winning patch's suite tests that failed once and passed on their rerun
            regression["flaky"] = list(flaky)
        r = finish(status, detail, patch, preimages, after=after, regression=regression)
        r.best = best_info()
        return r

    while len(attempts) < max_attempts:
        if time.monotonic() - started > wall_s:
            return end("out_of_time", f"{wall_s:.0f}s wall budget spent after {len(attempts)} attempt(s)")
        # H4: `deadline` is a time.monotonic() value set by the caller before the baselines ran (the board's
        # cap). No attempt starts after it; one already running finishes.
        if deadline is not None and time.monotonic() >= deadline:
            return end("out_of_time", f"the run's deadline passed after {len(attempts)} attempt(s)")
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
        ctx = build_context(index(repo, {**extra, **overlay}), nodeid=nodeid, traceback=trace, budget=b,
                            extra_seeds=_extra_frames(trace, extra))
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
        prompt = build_prompt(ctx.text, failure, attempts, note, lang=adapter)
        _write(os.path.join(adir, "prompt.txt"), prompt)
        log(f"read      {len(ctx.chosen)} spans, {ctx.tokens} tokens  (attempt {n})")

        try:
            got = propose(prompt, n)
        except PromptTooLong:
            # Too long for the model's window: once more with half the context, then a refusal --
            # never the end of the run. widen-retry plus a long failure list can get here.
            ctx = build_context(index(repo, {**extra, **overlay}), nodeid=nodeid, traceback=trace,
                                budget=max(256, b // 2), extra_seeds=_extra_frames(trace, extra))
            _write_json(os.path.join(adir, "context.json"), ctx.to_dict())
            prompt = build_prompt(ctx.text, failure, attempts, note, lang=adapter)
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

        pr = build_patch(repo, ctx.chosen, parse_edits(answer), overlay=overlay, creates=parse_creates(answer),
                         base=start)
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
        # In-file tests are the oracle too (D8): the patch loses every in-file test edit before anything
        # measures it, and the protected bytes are what is verified, stored, built on and promoted.
        guarded = protect_patch(repo, pr.patch)
        protected = guarded.findings
        if protected:
            pr.patch = guarded.patch
            for p, text in guarded.texts.items():
                orig = os.path.join(repo, p)
                if os.path.exists(orig) and _read_text(orig) == text:
                    pr.after.pop(p, None)
                else:
                    pr.after[p] = text
            log(f"protect   {len(protected)} in-file test range(s) kept as in the repository")
            if not pr.patch.strip():
                detail = ("the patch changed only test code, which is kept as in the repository: "
                          + "; ".join(protected))
                attempts.append(Attempt(n, "refused", detail, pr.spans, pr.files, seconds=round(time.monotonic() - t0, 2),
                                        protected=protected))
                feedback = f"it was refused: {detail}. Fix the code under test; the tests stay as they are."
                st["feedback"] = feedback
                save("running")
                log("protect   refused: only test code changed")
                continue
        _write(os.path.join(adir, "patch.diff"), pr.patch)
        sha = hashlib.sha256(pr.patch.encode()).hexdigest()[:16]
        moved = f" (retargeted: {'; '.join(pr.retargeted)})" if pr.retargeted else ""
        if protected:
            moved += f" (in-file tests kept as in the repository: {'; '.join(protected)})"

        if sha in seen:
            # Detected and never re-verified, but no longer a reason to stop: the temperature rises
            # with each attempt, so the last attempts are the likeliest to differ, and an early
            # "no_progress" stop threw exactly those away (3 of 8 gate runs, results/10-11).
            detail = f"the same patch as attempt {seen[sha]}, which did not pass"
            attempts.append(Attempt(n, "repeat", detail, pr.spans, pr.files, sha, seconds=round(time.monotonic() - t0, 2),
                                    protected=protected))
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
            now = {p: pr.after[p] for p in pr.files if is_source(p) and p in pr.after}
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
                                        seconds=round(time.monotonic() - t0, 2), protected=protected))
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

        # A passing run where a target was skipped or never ran is not a pass (2a).
        unverified = (unverified_targets(targets_of(baseline, selector), report, lambda n: adapter.nodeid(n, repo))
                      if report.ok else {})
        if unverified:
            status, detail = "fail", "the selected tests report pass, but " + describe_targets(unverified)
            log(f"verify    {detail}")

        lost, flaky = "", []
        if report.ok and not unverified and suite_base is not None:
            full = verifier(pr.patch, suite)
            _write_json(os.path.join(adir, "suite.json"), full.to_dict())
            # A newly failing test is rerun once before it counts (SK 2026-12-05); one that passes is flaky.
            reg = recheck_flaky(verifier, pr.patch, suite_base, full, regressions(suite_base, full),
                                lambda n: adapter.nodeid(n, repo), save_to=os.path.join(adir, "suite-rerun.json"))
            flaky = reg["flaky"]
            lost = describe_regression(reg) if regressed(reg) else ""
            if full.status not in ("pass", "fail", "error"):
                status, detail = "regressed", f"the whole suite did not complete with this patch ({full.status}: {full.detail})"
            elif lost:
                status = "regressed"
                detail = f"passes the selected tests but breaks tests that passed before: {lost}"
            elif flaky:
                detail = "; ".join(x for x in (detail, f"the whole suite: {describe_flaky(flaky)}") if x)
            log(f"suite     {full.passed} passed, {describe_regression(reg) or 'nothing lost'}"
                + ("" if status != "regressed" else "  ← regressed, discarded"))

        attempts.append(Attempt(n, status, detail + moved, pr.spans, pr.files, sha, report.passed, report.failed,
                                round(time.monotonic() - t0, 2), kept=better, protected=protected))
        if status == "pass":
            return end("fixed", f"{len(attempts)} attempt(s)", pr.patch, pr.preimages, after=report, flaky=flaky)
        if status == "regressed":
            if lost:
                feedback = (f"your patch made the selected tests pass, but it broke tests that passed before: {lost}. "
                            "It was discarded. Fix the failing tests without breaking those.")
            else:
                feedback = f"your patch made the selected tests pass, but {detail}. It was discarded."
            st["feedback"] = feedback
            save("running")
            continue

        if unverified:
            feedback = f"your patch did not make every selected test pass: {describe_targets(unverified)}. It was discarded."
        elif better:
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
