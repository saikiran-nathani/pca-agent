"""Phase 4's engine functions on the command line -- JSON out with --json, and JSON in with `pca call`.

    pca index   [--repo DIR] [--search WORDS | --symbol NAME | --callers NAME | --measure]
    pca plan    TEST_ID... [--repo DIR] [--max-nodes N] [--traceback-file F]   the task graph, for approval
    pca explain REQUIREMENT [--repo DIR] [--model NAME | --offline]           anchors, paths in, tests, questions
    pca complete FILE LINE COL [--model NAME]                                fill-in-the-middle, quiet when unsure
    pca check   FILE... [--repo DIR]                                         parse, compile, lint: no container
    pca rename  OLD NEW [--repo DIR] [--defined-in PATH]                     a pure-code step: prints the diff
    pca context [--repo DIR] [--nodeid ID] [--traceback-file F | --traceback TEXT] [--budget N]   ranked read-only spans
    pca expand  HANDLE [--repo DIR]                                          the whole span a context handle names
    pca call    REQUEST_JSON                                                 any command, as one JSON object

Every handler returns (result dict, exit code), exactly like `pca fix`: 0 done, 1 ran and did not get
there (a refusal, a failing check), 2 could not run. None of them writes to the repository: the
index lives under ~/.cache/pca, a rename prints its diff, a plan is shown before anything runs.
"""

from __future__ import annotations

import argparse
import difflib
import hashlib
import json
import os
from pathlib import Path

DEFAULT_FIM_MODEL = os.environ.get("PCA_FIM_MODEL", "qwen2.5-coder:1.5b-base")


def add_parsers(sub, default_model: str) -> None:
    ix = sub.add_parser("index", help="build or update the project index; search it")
    ix.add_argument("--repo", default=".")
    ix.add_argument("--search", default="", help="words to look for in names, docstrings and paths")
    ix.add_argument("--symbol", default="", help="every definition of a name")
    ix.add_argument("--callers", default="", help="every definition that calls a name")
    ix.add_argument("--k", type=int, default=8)
    ix.add_argument("--measure", action="store_true", help="time build, update and query on a copy")
    ix.add_argument("--db", default=None, help="index file (default: ~/.cache/pca/index/<repo hash>.sqlite)")

    pl = sub.add_parser("plan", help="the task graph for failing tests: nodes, evidence, order (runs nothing)")
    pl.add_argument("selector", nargs="+")
    pl.add_argument("--repo", default=".")
    pl.add_argument("--max-nodes", type=int, default=6)
    pl.add_argument("--traceback-file", default=None, help="a saved failure, instead of running the tests")
    pl.add_argument("--save", action="store_true", help="store the plan in a run folder for `pca run-plan`")

    rp = sub.add_parser("run-plan", help="run a plan saved by `pca plan --save`, after you have read it")
    rp.add_argument("run_dir")
    rp.add_argument("--model", default=default_model)
    rp.add_argument("--url", default=None)
    rp.add_argument("--answer-tokens", type=int, default=2048)

    do = sub.add_parser("do", help="a plain-English requirement: resolve it, plan it from its type's template, "
                                   "and with --run carry out its pure-code steps")
    do.add_argument("requirement")
    do.add_argument("--repo", default=".")
    do.add_argument("--model", default=default_model)
    do.add_argument("--run", action="store_true", help="run the plan now (default: show it for approval)")

    ex = sub.add_parser("explain", help="what a requirement touches: anchors, paths in, tests, open questions")
    ex.add_argument("requirement")
    ex.add_argument("--repo", default=".")
    ex.add_argument("--model", default=default_model)
    ex.add_argument("--offline", action="store_true", help="no model: the index search alone")
    ex.add_argument("--k", type=int, default=5)

    co = sub.add_parser("complete", help="fill in the middle at FILE:LINE:COL; quiet when unsure")
    co.add_argument("file")
    co.add_argument("line", type=int)
    co.add_argument("col", type=int)
    co.add_argument("--model", default=DEFAULT_FIM_MODEL)
    co.add_argument("--max-tokens", type=int, default=64)
    co.add_argument("--line", dest="line_mode", action="store_true", help="the default: complete only to the end of the line (no-op)")
    co.add_argument("--block", dest="block_mode", action="store_true",
                    help="complete freely instead of stopping at the end of the line")

    ck = sub.add_parser("check", help="static checks: parse, compile, ruff's can-not-run rules")
    ck.add_argument("files", nargs="+")
    ck.add_argument("--repo", default=".")

    rn = sub.add_parser("rename", help="rename a module-level function or class everywhere; prints the diff")
    rn.add_argument("old")
    rn.add_argument("new")
    rn.add_argument("--repo", default=".")
    rn.add_argument("--defined-in", default=None)

    cx = sub.add_parser("context", help="ranked read-only spans for a failure, bound to a snapshot")
    cx.add_argument("--repo", default=".")
    cx.add_argument("--nodeid", default="", help="the failing test's node id")
    cx.add_argument("--traceback-file", default=None, help="a saved failure output")
    cx.add_argument("--traceback", default="", help="the failure output itself")
    cx.add_argument("--budget", type=int, default=2000, help="token budget (default 2000)")

    xp = sub.add_parser("expand", help="the whole span a `pca context` handle names, if unchanged")
    xp.add_argument("handle")
    xp.add_argument("--repo", default=".")

    ca = sub.add_parser("call", help="run any command from one JSON object: {\"command\": ..., <its options>}")
    ca.add_argument("request", help="JSON text, or - to read it from stdin")


COMMANDS = ("index", "plan", "run-plan", "do", "explain", "complete", "check", "rename", "context",
            "expand")


# -- index ---------------------------------------------------------------------------------------

def _sym(s) -> dict:
    return {"path": s.path, "kind": s.kind, "name": s.name, "start": s.start, "end": s.end, "doc": s.doc}


def cmd_index(a: argparse.Namespace, deps, log) -> tuple[dict, int]:
    from pca.index.project import ProjectIndex, measure
    repo = os.path.abspath(a.repo)
    if not os.path.isdir(repo):
        return {"error": f"not a directory: {repo}"}, 2
    if a.measure:
        return {"repo": repo, "measure": measure(repo)}, 0
    pi = ProjectIndex.open(repo, a.db)
    try:
        st = pi.update()
        out: dict = {"repo": repo, "update": vars(st), "stats": pi.stats()}
        if a.search:
            out["results"] = [{**_sym(c.symbol), "score": c.score} for c in pi.search(a.search, a.k)]
        elif a.symbol:
            out["results"] = [_sym(s) for s in pi.symbols(a.symbol)]
        elif a.callers:
            out["results"] = [_sym(s) for s in pi.callers(a.callers)]
        return out, 0
    finally:
        pi.close()


# -- context / expand ----------------------------------------------------------------------------

def _packet_code(out: dict) -> int:
    """0 for a packet or a span, 2 for a malformed handle, 1 for every other refusal."""
    if "error" not in out:
        return 0
    return 2 if out["error"] == "bad handle" else 1


def cmd_context(a: argparse.Namespace, deps, log) -> tuple[dict, int]:
    from pca.context import packet
    from pca.lang import UnsupportedLanguage
    repo = os.path.abspath(a.repo)
    if bad := _no_repo(repo):
        return bad
    if a.budget < 1:
        return {"error": f"budget must be a positive integer, not {a.budget}"}, 2
    if a.traceback and a.traceback_file:
        return {"error": "give --traceback or --traceback-file, not both"}, 2
    traceback = a.traceback
    if a.traceback_file:
        try:
            traceback = Path(a.traceback_file).read_text(encoding="utf-8", errors="replace")
        except OSError as e:
            return {"error": f"cannot read traceback file {a.traceback_file}: {e.strerror}"}, 2
    try:
        out = packet.build_packet(repo, nodeid=a.nodeid, traceback=traceback, budget=a.budget)
    except UnsupportedLanguage as e:
        return {"error": f"unsupported language: {e.name}"}, 2
    return out, _packet_code(out)


def cmd_expand(a: argparse.Namespace, deps, log) -> tuple[dict, int]:
    from pca.context import packet
    from pca.lang import UnsupportedLanguage
    repo = os.path.abspath(a.repo)
    if bad := _no_repo(repo):
        return bad
    try:
        out = packet.expand(repo, a.handle)
    except UnsupportedLanguage as e:
        return {"error": f"unsupported language: {e.name}"}, 2
    return out, _packet_code(out)


# -- plan ----------------------------------------------------------------------------------------

def cmd_plan(a: argparse.Namespace, deps, log) -> tuple[dict, int]:
    from pca.agent.bridge import VerifierUnavailable
    from pca.agent.loop import nodeid_from_junit
    from pca.context.spans import index
    from pca.plan.fixplan import plan_fix
    repo = os.path.abspath(a.repo)
    if bad := _no_repo(repo):
        return bad
    if a.traceback_file:
        if not os.path.isfile(a.traceback_file):
            return {"error": f"no such traceback file: {a.traceback_file}"}, 2
        trace, nodeid, baseline = Path(a.traceback_file).read_text(), "", "from file"
        if "::" in a.selector[0]:
            nodeid = a.selector[0]
    else:
        try:
            rep = deps.make_verifier(repo)(None, a.selector)
        except VerifierUnavailable as e:
            return {"error": f"cannot run the tests: {e}"}, 2
        if rep.ok:
            return {"status": "passing", "detail": "the tests already pass: nothing to plan"}, 0
        if not rep.failures:
            return {"status": rep.status, "error": f"no failures to plan from ({rep.status}): {rep.detail}"}, 2
        nodeid = nodeid_from_junit(rep.failures[0].test, repo)
        trace = "\n".join(f.text for f in rep.failures)
        baseline = f"{rep.status}: {rep.failed + rep.errored} of {rep.total} failing"
    plan = plan_fix(index(repo), selector=list(a.selector), nodeid=nodeid, traceback=trace, max_nodes=a.max_nodes)
    out = {"status": "planned", "baseline": baseline, "plan": plan.to_dict(), "batches": plan.batches(),
           "text": plan.render(), "note": "shown for approval; nothing has run"}
    if getattr(a, "save", False):
        run_dir = _save_plan(plan, repo, list(a.selector), "plan")
        out.update(run_dir=run_dir, next=f"pca run-plan {run_dir}")
    return out, 0


def _read_json(path: Path) -> dict | None:
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return None


def _new_run_dir(repo: str, kind: str) -> str:
    import time

    from pca import rundir
    from pca.cli import RUNS_ROOT
    return rundir.reserve(RUNS_ROOT, f"{kind}-{os.path.basename(repo)}-{time.strftime('%Y%m%d-%H%M%S')}")


def _save_plan(plan, repo: str, selector: list[str], kind: str) -> str:
    """The approval step (PLAN 4.6): the plan is written where the user can read it before anything runs."""
    run_dir = _new_run_dir(repo, kind)
    Path(run_dir, "plan.json").write_text(json.dumps(plan.to_dict(), indent=2))
    Path(run_dir, "plan.txt").write_text(plan.render() + "\n")
    Path(run_dir, "plan-meta.json").write_text(json.dumps({"repo": repo, "selector": selector}, indent=2))
    return run_dir


def cmd_run_plan(a: argparse.Namespace, deps, log) -> tuple[dict, int]:
    from pca.agent import receipt as R
    from pca.agent import snapshot
    from pca.agent.bridge import VerifierUnavailable
    from pca.agent.env import suite_args
    from pca.agent.loop import _evidence, targets_of
    from pca.cli import model_propose
    from pca.lang import for_repo
    from pca.lang.tiers import tier_of
    from pca.model.client import OLLAMA_URL, ModelError
    from pca.plan.graph import Plan
    from pca.plan.loopstep import finish_run, make_step, usable_suite_base
    from pca.plan.run import run_plan
    run_dir = os.path.abspath(a.run_dir)
    try:
        plan = Plan.from_dict(json.loads(Path(run_dir, "plan.json").read_text()))
        meta = json.loads(Path(run_dir, "plan-meta.json").read_text())
    except (OSError, ValueError, KeyError) as e:
        return {"error": f"not a saved plan: {run_dir} ({e})"}, 2
    repo, selector = meta["repo"], meta["selector"]
    tokens = {"prompt": 0, "completion": 0, "calls": 0}
    notes: list[str] = []
    try:
        client = deps.make_client(a.model, a.url or os.environ.get("PCA_OLLAMA_URL", OLLAMA_URL))
        verifier = deps.make_verifier(repo)
        # The start manifest (H5), before the first verifier call; a resume reads it back.
        start = snapshot.take(repo, run_dir)
        # The selected tests as the run starts (H1): what the targets are, and whether there is anything to fix --
        # a plan saved while failing may meet a repository fixed since, which must not end `fixed` (A6).
        baseline = verifier(None, selector)
        if baseline.ok:
            return {"status": "already_passing", "run_dir": run_dir, "tokens": tokens, "notes": notes,
                    "detail": "the selected tests pass without a patch: nothing to run, nothing to promote"}, 0
        if baseline.status not in ("fail", "error"):
            return {"status": "baseline_error", "run_dir": run_dir, "tokens": tokens, "notes": notes,
                    "detail": f"{baseline.status}: {baseline.detail}"}, 1
        suite = suite_args(repo)
        suite_args0 = suite  # what the receipt records, before an unusable baseline turns the check off
        # [] is the whole suite with no extra arguments, not "no check" (1a): only None turns the check off.
        suite_base = verifier(None, suite) if suite is not None else None
        suite_seen = suite_base
        if suite_base is not None and not usable_suite_base(suite_base):
            # As the loop does: a suite that cannot run to a verdict cannot anchor a regression check.
            notes.append(f"suite check off: the whole suite's baseline was {suite_base.status}")
            suite, suite_base = None, None
        reports: dict = {}
        step = make_step(repo, selector, model_propose(client, a.answer_tokens, tokens), verifier, suite=suite,
                         suite_base=suite_base, reports=reports, log=log, start=start)
        summary = run_plan(plan, step, Path(run_dir, "plan-journal.jsonl"), workers=1, max_failures=2, max_size=1,
                           fatal=(ModelError, VerifierUnavailable))
    except (ModelError, VerifierUnavailable) as e:
        return {"error": f"{type(e).__name__}: {e}", "run_dir": run_dir,
                "resume": f"pca run-plan {run_dir}"}, 2
    if summary.status == "refused":  # the journal belongs to another plan: nothing ran
        return {"error": summary.detail, "run_dir": run_dir}, 2
    targets = targets_of(baseline, selector)
    lang = for_repo(repo)

    def receipt(patch: str) -> dict:
        after = reports.get("check") or verifier(patch, selector)  # resumed past its check node: once more
        ev = _evidence("fixed", selector, baseline, after, patch, nodeid=lambda n: lang.nodeid(n, repo))
        return {"producer": "run-plan", "targets": targets, "suite_args": suite_args0, "tier": tier_of(ev),
                "checks": [R.tests_check(selector, targets), R.suite_entry(suite_args0, suite_seen)]}

    status, detail = finish_run(run_dir, repo, selector, summary, start, receipt=receipt)
    out = {"status": status, "run_dir": run_dir, "done": summary.done, "detail": detail or summary.detail,
           "tokens": tokens, "notes": notes,
           "suite_check": R.suite_ran(_read_json(Path(run_dir, "final.json")) if status == "fixed" else None)}
    if status == "fixed":
        out["next"] = f"pca promote {run_dir}"
    return out, (0 if status == "fixed" else 1)


def cmd_do(a: argparse.Namespace, deps, log) -> tuple[dict, int]:
    from pca.agent import receipt as R
    from pca.agent import snapshot
    from pca.agent.env import image_for
    from pca.eval.pure_bench import SuiteUnavailable, docker_suite
    from pca.gateway import Gateway
    from pca.index.project import ProjectIndex
    from pca.intent import resolve
    from pca.intent.templates import plan_requirement, pure_step
    from pca.model.client import OLLAMA_URL, ModelError
    from pca.plan.loopstep import finish_run
    from pca.plan.run import run_plan
    repo = os.path.abspath(a.repo)
    if bad := _no_repo(repo):
        return bad
    if err := _python_only(repo, "do (pure refactors)"):
        return err, 2
    pi = ProjectIndex.open(repo)
    try:
        pi.update()
        gw = Gateway(deps.make_client(a.model, os.environ.get("PCA_OLLAMA_URL", OLLAMA_URL)))
        try:
            res = resolve(gw, pi, a.requirement)
        except ModelError as e:
            return {"error": f"model unavailable: {e}"}, 2
    finally:
        pi.close()
    files = _python_files(repo)
    plan, why = plan_requirement(res, files)
    frame = {"type": res.frame.type, "slots": res.frame.slots}
    if plan is None:
        return {"status": "no-plan", "frame": frame, "reasons": why, "questions": res.questions,
                "model_calls": res.calls}, 1
    run_dir = _save_plan(plan, repo, [], "do")
    out = {"status": "planned", "frame": frame, "text": plan.render(), "run_dir": run_dir, "questions": res.questions,
           "model_calls": res.calls}
    if not a.run:
        out["next"] = f"pca do {json.dumps(a.requirement)} --repo {repo} --run"
        return out, 0
    _, image = image_for(repo)
    if image is None:
        return {**out, "error": "no environment image to check the result in: run `pca env` first"}, 2
    start = snapshot.take(repo, run_dir)  # the start manifest (H5), before the suite first runs
    try:
        summary = run_plan(plan, pure_step(docker_suite(repo, image), files), Path(run_dir, "plan-journal.jsonl"),
                           workers=1, max_failures=1, max_size=1, fatal=(SuiteUnavailable,))
    except SuiteUnavailable as e:
        return {**out, "error": f"the test suite could not run: {e}"}, 2
    # NEEDS-OWNER (H1, decision 3): `do` checked "the whole suite's results are unchanged" by node-id sets
    # (pure_step); the receipt records the replay promotion has always made: the whole suite must pass.
    status, detail = finish_run(run_dir, repo, [], summary, start, receipt=lambda patch: {
        "producer": "do", "targets": [], "suite_args": [], "tier": None,
        "checks": [R.tests_check([], [])]})
    out.update(status=status, detail=detail or summary.detail, done=summary.done, tokens=summary.tokens)
    if status == "fixed":
        out["next"] = f"pca promote {run_dir}"
    return out, (0 if status == "fixed" else 1)


# -- explain ---------------------------------------------------------------------------------------

def _code_sha_of(repo: str):
    def sha(path: str, symbol: str) -> str:
        from pca.context.spans import Index, index_source
        f = Path(repo, path)
        if not f.is_file():
            return ""
        idx = Index(repo)
        index_source(path, f.read_bytes(), idx)
        spans = idx.by_path.get(path, [])
        exact = [s for s in spans if s.name == symbol]
        short = [s for s in spans if s.short == symbol]
        # The exact name first: "parse" is the module-level def, not A.parse. A short name only
        # counts when it is unambiguous -- hashing the wrong span would keep a stale entry alive.
        hit = exact[0] if exact else (short[0] if len(short) == 1 else None)
        return hashlib.sha256(hit.text.encode()).hexdigest()[:16] if hit else ""
    return sha


def cmd_explain(a: argparse.Namespace, deps, log) -> tuple[dict, int]:
    from pca.index.project import ProjectIndex
    from pca.lang import is_test_path
    repo = os.path.abspath(a.repo)
    if bad := _no_repo(repo):
        return bad
    if err := _python_only(repo, "explain"):
        return err, 2
    pi = ProjectIndex.open(repo)
    try:
        pi.update()
        out: dict = {"requirement": a.requirement, "frame": None, "picks": [], "questions": [], "warnings": [],
                     "model_calls": 0, "data": {}}
        anchors = []
        if not a.offline:
            from pca.gateway import Gateway
            from pca.intent import Glossary, resolve
            from pca.model.client import OLLAMA_URL, ModelError
            gl_dir = Path.home() / ".cache" / "pca" / "glossary"
            gl_dir.mkdir(parents=True, exist_ok=True)
            gl = Glossary(str(gl_dir / f"{hashlib.sha256(repo.encode()).hexdigest()[:16]}.sqlite"), _code_sha_of(repo))
            gw = Gateway(deps.make_client(a.model, os.environ.get("PCA_OLLAMA_URL", OLLAMA_URL)))
            try:
                res = resolve(gw, pi, a.requirement, gl)
            except ModelError as e:
                return {"error": f"model unavailable: {e}; use --offline for the index search alone"}, 2
            out.update(frame={"type": res.frame.type, "slots": res.frame.slots, "problems": res.frame.problems},
                       picks=[{"slot": p.slot, "phrase": p.phrase, "symbol": _sym(p.choice) if p.choice else None,
                               "new": p.is_new, "votes": p.votes, "confidence": p.confidence, "ask": p.ask}
                              for p in res.picks],
                       questions=res.questions, warnings=res.warnings, model_calls=res.calls)
            anchors = [p.choice for p in res.picks if p.choice is not None]
        found = [c.symbol for c in pi.search(a.requirement, a.k * 2)]
        code = [s for s in found if not is_test_path(s.path, "python")]  # explain is Python-only
        if not anchors:
            anchors = code[: a.k]
            if not anchors:
                out["questions"].append("Nothing in the code matches the requirement's words: which file or function is it about?")
        out["anchors"] = [_sym(s) for s in anchors]
        from pca.explain import summary
        for s in anchors:
            try:
                lines = Path(repo, s.path).read_text().splitlines()[s.start - 1:s.end]
            except (OSError, UnicodeDecodeError):
                continue
            if flow := summary("\n".join(lines)):
                out["data"][s.name] = flow
        out["paths_in"] = {s.name: [_sym(c) for c in pi.callers(s.short) if not is_test_path(c.path, "python")]
                           for s in anchors}
        out["calls"] = {s.name: [_sym(c) for c in pi.callees(s.path, s.start)] for s in anchors}
        out["tests"] = {s.name: [_sym(c) for c in pi.callers(s.short) if is_test_path(c.path, "python")]
                        for s in anchors}
        keys = {(s.path, s.start) for s in anchors}
        out["reuse"] = [_sym(s) for s in code if (s.path, s.start) not in keys][: a.k]
        return out, 0
    finally:
        pi.close()


# -- complete --------------------------------------------------------------------------------------

def cmd_complete(a: argparse.Namespace, deps, log) -> tuple[dict, int]:
    from pca.complete import suggest_file
    from pca.gateway import Gateway
    from pca.model.client import OLLAMA_URL, ModelError
    if not os.path.isfile(a.file):
        return {"error": f"no such file: {a.file}"}, 2
    if err := _python_only(_root_of(a.file), "complete (fill-in-the-middle)"):
        return err, 2
    gw = Gateway(deps.make_client(a.model, os.environ.get("PCA_OLLAMA_URL", OLLAMA_URL)))
    block = bool(getattr(a, "block_mode", False))
    try:
        s = suggest_file(gw, a.file, a.line, a.col, max_tokens=a.max_tokens, stop=None if block else ["\n"])
    except ValueError as e:
        return {"error": str(e)}, 2
    except ModelError as e:
        return {"error": f"model unavailable: {e}"}, 2
    return {**vars(s), "mode": "block" if block else "line", "cache_hits": gw.usage.cache_hits}, 0


# -- check -----------------------------------------------------------------------------------------

def cmd_check(a: argparse.Namespace, deps, log) -> tuple[dict, int]:
    from pca.check import run_static
    from pca.lang import for_repo
    files: dict[str, str] = {}
    skipped = []
    is_source = for_repo(a.repo).is_source
    for f in a.files:
        p = Path(a.repo, f)
        if not is_source(p.name):
            skipped.append(f"{f}: not a Python file")
        elif not p.is_file():
            return {"error": f"no such file: {p}"}, 2
        else:
            files[f] = p.read_text(encoding="utf-8", errors="replace")
    if not files:
        return {"error": "nothing to check: no Python files were given", "notes": skipped}, 2
    r = run_static(files)
    return {"ok": r.ok, "issues": [vars(i) for i in r.issues], "notes": r.notes + skipped, "ms": r.ms,
            "checked": sorted(files)}, (0 if r.ok else 1)


# -- rename ----------------------------------------------------------------------------------------

def _python_files(repo: str) -> dict[str, str]:
    from pca.lang import for_repo
    from pca.sandbox.verify import IGNORE
    out = {}
    is_source = for_repo(repo).is_source
    for dirpath, dirnames, filenames in os.walk(repo):
        ignored = IGNORE(dirpath, dirnames + filenames)
        dirnames[:] = sorted(d for d in dirnames if d not in ignored)
        for fn in sorted(filenames):
            if is_source(fn) and fn not in ignored:
                full = os.path.join(dirpath, fn)
                if not os.path.islink(full):
                    out[os.path.relpath(full, repo).replace(os.sep, "/")] = Path(full).read_text(
                        encoding="utf-8", errors="replace")
    return out


def _no_repo(repo: str) -> tuple[dict, int] | None:
    return None if os.path.isdir(repo) else ({"error": f"not a directory: {repo}"}, 2)


_ROOT_MARKERS = ("pyproject.toml", "setup.py", "setup.cfg", "Cargo.toml", "package.json", ".git")


def _python_only(repo: str, feature: str) -> dict | None:
    """None for a Python repository; else the error naming the phase-8 boundary (decision D20)."""
    from pca.lang import UnsupportedLanguage, for_repo
    try:
        lang = for_repo(repo).name
    except UnsupportedLanguage as e:
        lang = e.name
    if lang == "python":
        return None
    return {"error": f"{feature} is Python-only in phase 8; this repository is {lang}"}


def _root_of(path: str) -> str:
    """The nearest directory at or above `path`'s own that holds a repository marker, else its own."""
    start = Path(path).resolve().parent
    for d in (start, *start.parents):
        if any((d / m).exists() for m in _ROOT_MARKERS):
            return str(d)
    return str(start)


def cmd_rename(a: argparse.Namespace, deps, log) -> tuple[dict, int]:
    from pca.pure import rename_symbol
    repo = os.path.abspath(a.repo)
    if bad := _no_repo(repo):
        return bad
    if err := _python_only(repo, "rename (a pure refactor)"):
        return err, 2
    files = _python_files(repo)
    r = rename_symbol(files, a.old, a.new, defined_in=a.defined_in)
    diff = "".join("".join(difflib.unified_diff(files[p].splitlines(keepends=True), t.splitlines(keepends=True),
                                                f"a/{p}", f"b/{p}")) for p, t in sorted(r.files.items()))
    return {"ok": r.ok, "refused": r.refused, "sites": r.sites, "files": sorted(r.files), "diff": diff,
            "tokens": 0, "note": "nothing was written; apply the diff with `git apply`"}, (0 if r.ok else 1)


# -- JSON in ---------------------------------------------------------------------------------------

def _coerce(act: argparse.Action, v):
    """A JSON value checked and converted the way argparse treats the same flag's text."""
    many = act.nargs in ("+", "*") or isinstance(act, argparse._AppendAction)
    if many:
        if not isinstance(v, list):
            raise ValueError(f"{act.dest} takes a list, not {type(v).__name__}")
        if act.nargs == "+" and not v:
            raise ValueError(f"{act.dest} needs at least one value")
        return [_one(act, x) for x in v]
    if isinstance(act, (argparse._StoreTrueAction, argparse._StoreFalseAction)):
        if not isinstance(v, bool):
            raise ValueError(f"{act.dest} is true or false, not {v!r}")
        return v
    if isinstance(v, (list, dict)):
        raise ValueError(f"{act.dest} takes one value, not a {type(v).__name__}")
    return _one(act, v)


def _one(act: argparse.Action, x):
    if x is not None:
        if isinstance(x, bool):  # bool is an int to Python; true for --k is a mistake, not 1
            raise ValueError(f"{act.dest}: expected {getattr(act.type, '__name__', 'text')}, got {x!r}")
        try:
            x = act.type(x) if act.type is not None else str(x)
        except (TypeError, ValueError) as err:
            raise ValueError(f"{act.dest}: {err}") from None
    if act.choices is not None and x not in act.choices:
        raise ValueError(f"{act.dest} must be one of {sorted(act.choices)}, not {x!r}")
    return x


def _fill(p: argparse.ArgumentParser, request: dict, values: dict, required: list[str], path: str,
          actions: dict | None = None) -> None:
    for act in p._actions:
        if isinstance(act, argparse._HelpAction):
            continue
        if isinstance(act, argparse._SubParsersAction):  # a command, or a nested one (`eval recall`)
            name = request.get(act.dest)
            choices = sorted(c for c in act.choices if c != "call")
            if name not in choices:
                raise ValueError(f"{path}{act.dest} must be one of {choices}, not {name!r}")
            values[act.dest] = name
            _fill(act.choices[name], request, values, required, f"{path}{name} ", actions)
            continue
        if actions is not None:
            actions[act.dest] = act
        values.setdefault(act.dest, act.default)
        if act.required or (not act.option_strings and act.nargs not in ("?", "*")):
            required.append(act.dest)


def namespace_from_json(p: argparse.ArgumentParser, request: dict) -> argparse.Namespace:
    """The Namespace argparse would build for `request` = {"command": name, option: value, ...}: each
    (sub)command's own defaults, overridden by the request. Unknown options and missing required ones
    are errors, never silently ignored -- a typo must not run the command with a default instead."""
    values: dict = {}
    required: list[str] = []
    actions: dict[str, argparse.Action] = {}
    _fill(p, request, values, required, "", actions)
    unknown = sorted(set(request) - set(values))
    if unknown:
        raise ValueError(f"unknown option(s) for {request['command']}: {unknown}; "
                         f"known: {sorted(set(values) - {'command', 'json'})}")
    values.update({k: _coerce(actions[k], v) if k in actions else v for k, v in request.items()})
    missing = [d for d in required if values.get(d) in (None, [], "")]
    if missing:
        raise ValueError(f"{request['command']} needs {missing}")
    values["json"] = True
    return argparse.Namespace(**values)


def load_request(text: str, stdin) -> dict:
    raw = stdin.read() if text == "-" else text
    req = json.loads(raw)
    if not isinstance(req, dict):
        raise ValueError("a request is one JSON object")
    return req
