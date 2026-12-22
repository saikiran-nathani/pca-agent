"""`pca verify-patch` and `pca capabilities`: PCA as a verifier for an outside host (AI Workspace), with no
model of PCA's own.

`verify_patch(repo, patch_file, selector, make_verifier) -> (receipt, exit code)`. The patch is a git-style
unified diff someone else wrote. Before anything runs, every file section that names a test file or test
configuration is dropped (`strip_protected`, by pca.board.rivals.patch_filter: the rule a rival agent's patch
is scored by), and every in-file test edit is taken out (pca.agent.bridge.protect_patch). What is left is
measured by pca.board.rivals._score -- the scoring a rival's patch gets -- through the verifier
`make_verifier(repo)` builds: pca.agent.bridge.ContainerVerifier in production, which applies the patch to a
scratch copy inside the hardened container (scripts/run-in-container.sh). Nothing here runs a test itself.
With no test named, the whole suite is the check: it must pass with the patch. The patch file is a regular
file of at most MAX_PATCH_BYTES; anything else is a bad argument.

Nothing is `verified` on a status string alone: every run that was made must have ended (a timeout, a crash
or "no tests" is env_error, never failed), the runs the verdict rests on must show the patch applied and
tests passing, the source files' digest (`base`) must be measurable and unchanged after every run, and the
patch digest in the receipt is the one the verifier reports having measured (`applied_patch_sha256`, "" when
nothing was forwarded; `patch_applied` says a patched run reported the patch applied). `mismatch` is always
`submitted_patch_sha256 != applied_patch_sha256`.

Verdicts and exit codes (pca.cli's contract): verified 0 · failed 1 · patch_rejected 1 · env_error 2, and
bad arguments 2 with an `error` key and no receipt. A harness failure (Docker unreachable, no report, the
repository changed under the run) is env_error and never failed: "the patch is wrong" and "Docker was off"
must never look the same.
"""

from __future__ import annotations

import hashlib
import os
import platform
import re
import stat
from collections.abc import Callable
from pathlib import Path
from typing import Any

from pca import doctor
from pca import lang as langs
from pca._version import __version__
from pca.agent import receipt, snapshot
from pca.agent.bridge import VerifierUnavailable, protect_patch
from pca.agent.env import suite_args
from pca.agent.loop import _evidence, regressions
from pca.board import rivals
from pca.lang import UnsupportedLanguage
from pca.sandbox.verify import Report

PROTOCOL = 1
FEATURES = ("verify-patch",)
VERDICTS = ("verified", "failed", "patch_rejected", "env_error")
EXIT_CODES = {"verified": 0, "failed": 1, "patch_rejected": 1, "env_error": 2}
EXIT_ERROR = 2  # pca.cli.EXIT_ERROR: bad arguments
# _score's verifier calls in its own order (pca/board/rivals.py, _score): the patched selection, the
# selection without the patch, the suite without and with it; any further call is a flaky "rerun".
TEST_LABELS = ("selected", "before", "suite_before", "suite_after")
SUITE_LABELS = ("suite_after", "suite_before")
TEXT_LIMIT = 4000
MAX_PATCH_BYTES = 8 * 1024 * 1024
FINISHED = ("pass", "fail", "error")
HARNESS = ("timeout", "crash", "no_tests", "tests_rejected")  # a run that measured nothing: env_error
MOVED = ("the repository's source files changed while it was being verified, so nothing measured can be "
         "trusted: run verify-patch again")
_HUNK = re.compile(r"^@@ -\d+(?:,(\d+))? \+\d+(?:,(\d+))? @@")
_COPY_RENAME = ("rename from ", "rename to ", "copy from ", "copy to ")


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _path(raw: str) -> str:
    """A `--- `/`+++ ` header's path without its timestamp, quotes or a/ b/ prefix; "" for /dev/null."""
    p = _unquote(raw.split("\t", 1)[0].strip())
    if p == "/dev/null":
        return ""
    return p[2:] if p.startswith(("a/", "b/")) else p


_ESCAPES = {"a": 7, "b": 8, "f": 12, "n": 10, "r": 13, "t": 9, "v": 11, "\\": 92, '"': 34}


def _unquote(token: str) -> str:
    """git's C-style quoted path ("tests/t\\303\\244.py") as the path it names; anything else unchanged."""
    if len(token) < 2 or token[0] != '"' or token[-1] != '"':
        return token
    body, out, i = token[1:-1], bytearray(), 0
    while i < len(body):
        c = body[i]
        if c == "\\" and i + 1 < len(body):
            n = body[i + 1]
            if n in "01234567":
                j = i + 1
                while j < len(body) and j < i + 4 and body[j] in "01234567":
                    j += 1
                out.append(int(body[i + 1:j], 8) & 0xFF)
                i = j
                continue
            if n in _ESCAPES:
                out.append(_ESCAPES[n])
                i += 2
                continue
        out += c.encode()
        i += 1
    return out.decode("utf-8", "replace")


def _tokens(rest: str) -> list[str] | None:
    """`rest` split on spaces, a "quoted token" kept whole; None for an unterminated quote."""
    toks, i, n = [], 0, len(rest)
    while i < n:
        if rest[i] == " ":
            i += 1
        elif rest[i] == '"':
            j = i + 1
            while j < n and rest[j] != '"':
                j += 2 if rest[j] == "\\" else 1
            if j >= n:
                return None
            toks.append(rest[i:j + 1])
            i = j + 1
        else:
            j = rest.find(" ", i)
            j = n if j < 0 else j
            toks.append(rest[i:j])
            i = j
    return toks


def _header_paths(rest: str) -> list[str]:
    """The old and new path of a `diff --git OLD NEW` line (`rest` is what follows `diff --git `), with git's
    default a/ b/ prefixes removed; [] when the line does not name them unambiguously. Reads quoted names,
    names without a prefix (diff.noprefix) and other one-letter prefixes (diff.mnemonicPrefix) as given."""
    toks = _tokens(rest)
    if toks is not None and len(toks) == 2:
        old, new = _unquote(toks[0]), _unquote(toks[1])
    elif '"' not in rest:  # unquoted names containing spaces
        half = len(rest) // 2
        if len(rest) % 2 and rest[half] == " " and rest[:half] == rest[half + 1:]:
            old = new = rest[:half]
        elif rest.startswith("a/") and rest.count(" b/") == 1:
            i = rest.index(" b/")
            old, new = rest[:i], rest[i + 1:]
        else:
            return []
    else:
        return []
    return [old[2:] if old.startswith("a/") else old, new[2:] if new.startswith("b/") else new]


def header_problem(patch: str) -> str:
    """Why `patch` is not a git-style unified diff whose file headers can be checked; "" when it is."""
    if not patch.strip():
        return "the patch is empty"
    lines = patch.splitlines()
    first = next((i for i, ln in enumerate(lines) if ln.startswith("diff --git ")), None)
    if first is None:
        return ("the patch has no `diff --git` header: verify-patch takes git-style unified diffs "
                "(`git diff`, `git format-patch`), whose file headers it can check")
    for i in range(1, first):
        if lines[i].startswith("+++ ") and lines[i - 1].startswith("--- "):
            return f"a file header comes before the first `diff --git` line: {lines[i - 1]!r}"
    for section in re.split(r"(?m)^(?=diff --git )", patch):
        if section.startswith("diff --git ") and not section_paths(section):
            return ("cannot resolve the paths this section changes, so it cannot be checked against the "
                    f"protected files: {section.splitlines()[0]!r}")
    return ""


def section_paths(section: str) -> list[str]:
    """Every path one `diff --git` section names: both sides of its header line, both sides of every
    `--- `/`+++ ` pair in its metadata (git apply also reads traditional headers, so a second pair after a
    finished hunk is another file), and its rename/copy lines. In first-seen order, without duplicates or
    /dev/null. Hunk bodies are skipped by their line counts: a removed `-- x` line and an added `++ y` line
    look like a header pair and are not one."""
    lines = section.splitlines()
    paths: list[str] = []
    body = lines
    if lines and lines[0].startswith("diff --git "):
        paths.extend(_header_paths(lines[0][len("diff --git "):]))
        body = lines[1:]
    old_left = new_left = 0
    prev = ""
    for ln in body:
        if old_left > 0 or new_left > 0:  # inside a hunk body
            c = ln[:1]
            if c in (" ", ""):
                old_left, new_left = old_left - 1, new_left - 1
            elif c == "-":
                old_left -= 1
            elif c == "+":
                new_left -= 1
            elif c != "\\":  # not a hunk line: the hunk ended early
                old_left = new_left = 0
            prev = ""
            continue
        if m := _HUNK.match(ln):
            old_left = int(m.group(1)) if m.group(1) is not None else 1
            new_left = int(m.group(2)) if m.group(2) is not None else 1
            prev = ""
            continue
        if ln.startswith("+++ ") and prev.startswith("--- "):
            paths.extend([_path(prev[4:]), _path(ln[4:])])
        for word in _COPY_RENAME:
            if ln.startswith(word):
                paths.append(_unquote(ln[len(word):].strip()))
        prev = ln
    return [p for p in dict.fromkeys(paths) if p]


def _variants(path: str) -> list[str]:
    """`path` as written and as `git apply -p1` reads it (first component removed): both are checked."""
    return [path, path.split("/", 1)[1]] if "/" in path else [path]


def strip_protected(patch: str, is_protected: Callable[[str], bool]) -> tuple[str, list[str]]:
    """(the patch without every section that names a protected path, every path the dropped sections name).
    Splits as pca.board.rivals.split_patch does, so a patch with nothing protected comes back byte for byte;
    stricter than split_patch in one way: a section goes when ANY path it names is protected, not only its
    a/ side (a rename into tests/, or a pytest.ini header pair hidden inside another file's section).
    A mail preamble (before the first `diff --git`) is kept only with a section that is kept: with every
    section dropped nothing is left."""
    keep: list[str] = []
    dropped: list[str] = []
    for section in re.split(r"(?m)^(?=diff --git )", patch):
        if not section:
            continue
        paths = section_paths(section)
        if any(is_protected(v) for p in paths for v in _variants(p)):
            dropped.extend(p for p in paths if p not in dropped)
        else:
            keep.append(section)
    if not any(k.startswith("diff --git ") for k in keep):
        return "", dropped
    return "".join(keep), dropped


class RepoMoved(VerifierUnavailable):
    """The repository's source files are not what the run started on."""


class Recorder:
    """The verifier, keeping every call's (label, patched, selector, report) so the receipt can show the runs
    _score made. Labels follow `labels` in call order; any call past them is a "rerun". `forwarded` holds, for
    each patched call that returned, the digest of the patch the verifier reports having measured
    (`last_measured`, as pca.agent.bridge.ContainerVerifier sets it), else of the patch it was handed.
    After every call `guard()` is asked whether the repository moved; if so the run stops (RepoMoved)."""

    def __init__(self, inner: Any, labels: tuple[str, ...], guard: Callable[[], bool] | None = None) -> None:
        self.inner = inner
        self.labels = labels
        self.guard = guard
        self.moved = False
        self.forwarded: list[str] = []
        self.runs: list[tuple[str, bool, list[str], Report]] = []

    def __call__(self, patch: str | None, selector: list[str] | None = None, **kw: Any) -> Report:
        report = self.inner(patch, selector, **kw)
        n = len(self.runs)
        label = self.labels[n] if n < len(self.labels) else "rerun"
        self.runs.append((label, bool(patch), list(selector or []), report))
        if patch:
            measured = getattr(self.inner, "last_measured", None)
            self.forwarded.append(measured["patch_sha256"] if isinstance(measured, dict)
                                  and "patch_sha256" in measured else receipt.sha256(patch))
        if self.guard is not None and self.guard():
            self.moved = True
            raise RepoMoved(MOVED)
        return report

    def __getattr__(self, name: str) -> Any:
        return getattr(self.inner, name)

    def get(self, label: str) -> Report | None:
        return next((r for lab, _, _, r in self.runs if lab == label), None)


def _clip(text: str) -> str:
    return text[-TEXT_LIMIT:] if text else ""


def run_summary(label: str, patched: bool, selector: list[str], r: Report) -> dict:
    return {"label": label, "patched": patched, "selector": list(selector), "status": r.status,
            "applied": r.applied, "passed": r.passed, "failed": r.failed, "errored": r.errored,
            "skipped": r.skipped, "total": r.total, "duration_ms": r.duration_ms, "exit_code": r.exit_code,
            "detail": r.detail, "touched_tests": list(r.touched_tests), "tests_restored": r.tests_restored}


def diagnostics_of(label: str, r: Report) -> list[dict]:
    """Why a patched run did not pass: each failure, else the run's own status, detail and output tail."""
    if r.status == "pass":
        return []
    out = [{"run": label, "test": f.test, "kind": f.kind, "message": f.message, "text": _clip(f.text)}
           for f in r.failures]
    return out or [{"run": label, "test": "", "kind": r.status, "message": r.detail,
                    "text": _clip(r.stderr or r.stdout)}]


def _outcome_map(r: Report | None) -> dict[str, str]:
    """identity -> outcome: the run's own per-test outcomes, else its failures (failed or errored)."""
    if r is None:
        return {}
    if r.outcomes:
        return dict(r.outcomes)
    return {f.test: "errored" if f.kind == "error" else "failed" for f in r.failures}


def per_test(repo: str, before: Report | None, after: Report | None, *, skip_passing: bool) -> list[dict]:
    """One row per test either run reports: {test, nodeid, before, after}, an outcome or None (not run, or
    not reported). With `skip_passing`, a test that passed both times is left out (a whole suite)."""
    b, a = _outcome_map(before), _outcome_map(after)
    try:
        adapter = langs.for_repo(repo)
    except UnsupportedLanguage:
        adapter = None
    rows = []
    for name in sorted(set(b) | set(a)):
        if skip_passing and b.get(name) == a.get(name) == "passed":
            continue
        try:
            nid = adapter.nodeid(name, repo) if adapter is not None else ""
        except NotImplementedError:
            nid = ""
        rows.append({"test": name, "nodeid": nid, "before": b.get(name), "after": a.get(name)})
    return rows


def _why(score: dict) -> str:
    if score.get("selected") != "pass":
        return f"the selected tests did not pass with the patch: {score.get('selected')}"
    if score.get("suite") not in FINISHED:
        return f"the whole suite did not finish with the patch: {score.get('suite')}"
    if score.get("newly_failing"):
        return "the patch breaks tests that passed before: " + ", ".join(score["newly_failing"])
    return "the patch loses tests that passed before (skipped or missing): see regression"


def _tests_mode(repo: str, selector: list[str], patch: str, verifier: Recorder, out: dict) -> tuple[str, str]:
    score, evidence = rivals._score(Path(repo), list(selector), patch, verifier)
    out["score"], out["evidence"] = score, evidence
    out["suite_args"] = suite_args(repo)
    out["regression"] = evidence.get("regression")
    out["tests"] = per_test(repo, verifier.get("before"), verifier.get("selected"), skip_passing=False)
    sel = verifier.get("selected")
    if sel is not None and sel.status == "patch_rejected":
        return "patch_rejected", f"the patch does not apply: {sel.detail}"
    if score.get("fixed"):
        return "verified", "the selected tests pass with the patch and the whole suite fails nothing new"
    return "failed", _why(score)


def _suite_mode(repo: str, patch: str, verifier: Recorder, out: dict) -> tuple[str, str]:
    suite = suite_args(repo)
    out["suite_args"] = suite
    after = verifier(patch, suite)
    if after.status == "patch_rejected":
        return "patch_rejected", f"the patch does not apply: {after.detail}"
    before = verifier(None, suite)
    if after.status in FINISHED and before.status in FINISHED:
        out["regression"] = regressions(before, after)
    out["tests"] = per_test(repo, before, after, skip_passing=True)
    if after.status == "pass":
        return "verified", "no test was named, so the whole suite was the check: it passes with the patch"
    return "failed", f"no test was named, so the whole suite was the check: it ended {after.status} with the patch"


def _nodeid_of(repo: str) -> Callable[[str], str] | None:
    try:
        adapter = langs.for_repo(repo)
    except UnsupportedLanguage:
        return None

    def nodeid(name: str) -> str:
        try:
            return adapter.nodeid(name, repo)
        except NotImplementedError:
            return ""
    return nodeid


def _executed(r: Report | None, *, patched: bool) -> bool:
    """A report that shows tests actually ran (and, for a patched run, that the patch applied)."""
    return r is not None and r.passed > 0 and (r.applied or not patched)


def _audit(selector: list[str], verifier: Recorder, verdict: str, detail: str) -> tuple[str, str]:
    """The verdict, checked against every run that was made. A patched run the container could not apply is
    patch_rejected; a run that ended without measuring anything (timeout, crash, no tests) is env_error
    whatever the verdict was; and `verified` needs the runs it rests on to show tests that passed, the patch
    applied, and a baseline suite that finished."""
    for _lab, patched, _, r in verifier.runs:
        if patched and r.status == "patch_rejected":
            return "patch_rejected", f"the patch does not apply: {r.detail}"
    for lab, _, _, r in verifier.runs:
        if r.status in HARNESS:
            return "env_error", f"the {lab} run ended {r.status}, so it measured nothing: {r.detail or 'no detail'}"
    hashes = set(verifier.forwarded)
    if "" in hashes:
        return "env_error", "the verifier reports measuring an empty patch, so the patch was not what ran"
    if len(hashes) > 1:
        return "env_error", "the verifier measured different patch bytes in different runs"
    if verdict != "verified":
        return verdict, detail
    if selector:
        patched_runs, needed = ("selected", "suite_after"), ("selected", "before", "suite_before", "suite_after")
    else:
        patched_runs, needed = ("suite_after",), ("suite_after", "suite_before")
    for lab in needed:
        if verifier.get(lab) is None:
            return "env_error", f"the {lab} run was never made, so the check is incomplete"
    base = verifier.get("suite_before")
    if base is not None and base.status not in FINISHED:
        return "env_error", f"the baseline suite run (suite_before) ended {base.status}: nothing to compare with"
    for lab in patched_runs:
        if not _executed(verifier.get(lab), patched=True):
            return "env_error", f"the {lab} run shows no applied patch and passing tests: nothing was verified"
    return verdict, detail


def _base(repo: str) -> str | None:
    """The digest pca.agent.receipt records as `base`: every source file's sha256 (pca.agent.snapshot)."""
    return snapshot.digest(snapshot.source_hashes(repo))


def _read_patch(path: str) -> bytes:
    """The patch file's bytes. A regular file of at most MAX_PATCH_BYTES, checked before it is opened (a named
    pipe would block the open) and again while it is read; ValueError says which limit was hit."""
    if not stat.S_ISREG(os.stat(path).st_mode):
        raise ValueError("it is not a regular file")
    with open(path, "rb") as fh:
        data = fh.read(MAX_PATCH_BYTES + 1)
    if len(data) > MAX_PATCH_BYTES:
        raise ValueError(f"it is larger than the {MAX_PATCH_BYTES}-byte limit")
    return data


def verify_patch(repo: str, patch_file: str, selector: list[str],
                 make_verifier: Callable[[str], Any]) -> tuple[dict, int]:
    """Verify the unified diff in `patch_file` against `repo`; (the receipt, its exit code)."""
    repo = os.path.abspath(repo)
    if not os.path.isdir(repo):
        return {"error": f"no such repository: {repo}"}, EXIT_ERROR
    try:
        raw = _read_patch(patch_file)
    except OSError as e:
        return {"error": f"cannot read the patch {patch_file}: {e.strerror or e}"}, EXIT_ERROR
    except ValueError as e:
        return {"error": f"cannot read the patch {patch_file}: {e}"}, EXIT_ERROR
    out: dict = {
        "protocol": PROTOCOL, "pca_version": __version__, "verdict": "", "detail": "",
        "repo": repo, "language": langs.detect(repo), "base": None, "commit": receipt.head_commit(repo),
        "base_moved": False, "submitted_patch_sha256": sha256_bytes(raw), "applied_patch_sha256": "",
        "mismatch": True, "patch_applied": False, "stripped_files": [], "protected_in_file": [],
        "mode": "tests" if selector else "suite", "selector": list(selector), "suite_args": [],
        "score": None, "evidence": {}, "regression": None, "tests": [], "runs": [], "diagnostics": [],
    }

    def done(verdict: str, detail: str) -> tuple[dict, int]:
        out["verdict"], out["detail"] = verdict, detail
        out["mismatch"] = out["applied_patch_sha256"] != out["submitted_patch_sha256"]  # from the digests, always
        if verdict in ("patch_rejected", "env_error") and not any(
                d["kind"] == verdict for d in out["diagnostics"]):
            out["diagnostics"].append({"run": "", "test": "", "kind": verdict, "message": detail, "text": ""})
        return out, EXIT_CODES[verdict]

    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as e:
        return done("patch_rejected", f"the patch is not UTF-8 text: {e}")
    if problem := header_problem(text):
        return done("patch_rejected", problem)
    try:
        kept, dropped = strip_protected(text, rivals.patch_filter(Path(repo)))
        protected = protect_patch(repo, kept) if kept.strip() else None
    except UnsupportedLanguage as e:
        return done("env_error", f"{repo}: {e}")
    except (OSError, ValueError) as e:
        return done("env_error", f"PCA could not read the files the patch changes: {e}")
    applied = protected.patch if protected is not None else kept
    out["stripped_files"] = dropped
    out["protected_in_file"] = list(protected.findings) if protected is not None else []
    if not applied.strip():
        return done("patch_rejected", "nothing is left to measure: every file the patch changes is a test file "
                                      f"or test configuration, which verify-patch never applies ({', '.join(dropped)})")
    base = out["base"] = _base(repo)
    if base is None:
        return done("env_error", "the repository's source files could not be digested, so nothing measured "
                                 "could be tied to one revision of them")
    try:
        verifier = Recorder(make_verifier(repo), TEST_LABELS if selector else SUITE_LABELS,
                            guard=lambda: _base(repo) != base)
    except (VerifierUnavailable, UnsupportedLanguage, OSError) as e:
        return done("env_error", f"the verifier is unavailable: {e}")
    try:
        if selector:
            verdict, detail = _tests_mode(repo, selector, applied, verifier, out)
        else:
            verdict, detail = _suite_mode(repo, applied, verifier, out)
        if verdict != "env_error":
            verdict, detail = _audit(selector, verifier, verdict, detail)
    except (VerifierUnavailable, UnsupportedLanguage, OSError) as e:
        verdict, detail = "env_error", f"the verifier could not finish: {e}"
    out["runs"] = [run_summary(lab, p, s, r) for lab, p, s, r in verifier.runs]
    out["patch_applied"] = any(p and r.applied for _, p, _, r in verifier.runs)
    if verifier.forwarded:  # what the verifier reports measuring, not what was meant to be sent
        out["applied_patch_sha256"] = verifier.forwarded[0] if len(set(verifier.forwarded)) == 1 else ""
    for lab, p, _, r in verifier.runs:
        if p:
            out["diagnostics"].extend(diagnostics_of(lab, r))
    if not selector and (after := verifier.get("suite_after")) and (before := verifier.get("suite_before")):
        out["evidence"] = _evidence("fixed" if verdict == "verified" else "not_fixed",
                                    sorted(after.outcomes), before, after, applied, _nodeid_of(repo))
    if verifier.moved or _base(repo) != base:
        out["base_moved"] = True
        verdict, detail = "env_error", MOVED
    return done(verdict, detail)


def capabilities(run: Callable[..., Any]) -> dict:
    """What this PCA offers an outside host. `run` is subprocess.run (Deps.run), for `docker version`."""
    docker = doctor.check_docker(run)
    return {"protocol": PROTOCOL, "pca_version": __version__, "python": platform.python_version(),
            "languages": langs.languages(),
            "docker": {"reachable": docker["ok"], "detail": docker["detail"],
                       "server": docker["data"].get("server")},
            "features": list(FEATURES),
            "verify_patch": {"verdicts": list(VERDICTS), "exit_codes": dict(EXIT_CODES)}}
