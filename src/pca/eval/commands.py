"""`pca eval ...` — the phase 3 commands. JSON first, like every other command.

    pca eval harvest --upstream DIR --repo OWNER/NAME --licence ID [COMMIT...] [--since DATE] [--build-env] [--set NAME]
    pca eval recall  [--set NAME] [--split dev] [--budgets 512,1024,2048,4096] [--attempts 1|2] [--expect FILE [--require-gain]]
    pca eval oracle  [--set NAME] [--split dev] [--budget 2048] [--expect FILE [--require-gain]]
    pca eval report

Each returns (result dict, exit code) to `pca.cli`, which prints it. Exit 0 when the command ran,
whatever the numbers say: a low recall is a measurement, not a failure of the command.
"""

from __future__ import annotations

import argparse
import json
import os
import time
from pathlib import Path

from pca.eval import labelled as L

EXIT_DONE, EXIT_NOT_DONE, EXIT_ERROR = 0, 1, 2


def add_parser(sub) -> None:
    ev = sub.add_parser("eval", help="phase 3: the labelled set, context recall, the oracle, the store")
    es = ev.add_subparsers(dest="eval_command", required=True)

    h = es.add_parser("harvest", help="turn a repository's bug-fix commits into validated items")
    h.add_argument("commits", nargs="*", help="commits to try (default: every commit since --since)")
    h.add_argument("--upstream", required=True, help="a local clone of the repository")
    h.add_argument("--repo", required=True, help="owner/name, recorded on every item")
    h.add_argument("--url", default="", help="the repository's public URL, recorded on every item")
    h.add_argument("--licence", required=True, help="SPDX id of the repository's licence, e.g. MIT")
    h.add_argument("--since", default="2024-01-01", help="with no commits given: scan commits since this date")
    h.add_argument("--split", default="dev", choices=["dev", "held-out"])
    h.add_argument("--set", default=L.DATASET,
                   help="the labelled set the items go to: data/labelled/NAME (default v1)")
    h.add_argument("--build-env", action="store_true", help="build missing dependency images (uses the network)")
    h.add_argument("--workdir", default=None, help="where checkouts go (default: ~/.cache/pca/labelled)")

    r = es.add_parser("recall", help="context recall at budget: does the context hold the lines the fix changed?")
    r.add_argument("--split", default="dev", choices=["dev", "held-out"])
    r.add_argument("--budgets", default="512,1024,2048,4096")
    r.add_argument("--set", default=None, help="the labelled set: data/labelled/NAME (default v1)")
    r.add_argument("--attempts", type=int, default=1, choices=[1, 2],
                   help="2: shown when either of the loop's attempts ALONE shows the fix (attempt 2 at "
                        "min(2b, max(b, 4096)), the widen-retry budget)")
    r.add_argument("--expect", default=None, metavar="FILE",
                   help="exit 2 naming every keep id of the set not shown (recall) or delivered (oracle); "
                        "results/21-phase9-baseline.json")
    r.add_argument("--require-gain", action="store_true",
                   help="with --expect: also exit 2 when a gain id of the set is not shown or delivered")

    rv = es.add_parser("rivals", help="rival agents on labelled items, each in a no-network container that "
                                      "reaches the model only through the logging proxy (PLAN 5.2)")
    rv.add_argument("--agents", default="goose,opencode,cline")
    rv.add_argument("--model", required=True)
    rv.add_argument("--split", default="dev", choices=["dev", "held-out"])
    rv.add_argument("--set", default=None, help="the labelled set: data/labelled/NAME (default v1)")
    rv.add_argument("--items", default="3", help="a count (the first N) or comma-separated ids; empty: all")
    rv.add_argument("--timeout", type=int, default=300,
                    help="seconds per agent per item (300: DECISIONS B2, no calibration fix took over 165)")
    rv.add_argument("--allow-battery", action="store_true",
                    help="run on battery power (refused by default, and checked again before every run)")

    lb = es.add_parser("leaderboard", help="write results/leaderboard.md from the board's runs in the store (PLAN 5.5)")
    lb.add_argument("--set", default=None,
                    help="one labelled set's board, written to results/leaderboard-NAME.md (default v1)")

    kl = es.add_parser("kill", help="does each agent survive a kill? killed mid-task, resumed, scored (PLAN 5.2)")
    kl.add_argument("--agents", default="pca,goose,opencode,cline")
    kl.add_argument("--model", required=True)
    kl.add_argument("--per-agent", type=int, default=3, help="items per agent, from those it fixed on the board")
    kl.add_argument("--kill-after", type=int, default=45, help="seconds before the kill")
    kl.add_argument("--timeout", type=int, default=300, help="seconds for both runs together")
    kl.add_argument("--allow-battery", action="store_true")

    am = es.add_parser("aider-map", help="Aider's repo map against PCA's context at the same budget (no model)")
    am.add_argument("--split", default="dev", choices=["dev", "held-out"])
    am.add_argument("--budgets", default="512,1024,2048,4096")

    o = es.add_parser("oracle", help="run the loop with a model that is right whenever it can see the code")
    o.add_argument("--split", default="dev", choices=["dev", "held-out"])
    o.add_argument("--set", default=None, help="the labelled set: data/labelled/NAME (default v1)")
    o.add_argument("--budget", type=int, default=2048)
    o.add_argument("--items", default="", help="comma-separated item ids (default: the whole split)")
    o.add_argument("--expect", default=None, metavar="FILE",
                   help="exit 2 naming every keep id of the set not shown (recall) or delivered (oracle); "
                        "results/21-phase9-baseline.json")
    o.add_argument("--require-gain", action="store_true",
                   help="with --expect: also exit 2 when a gain id of the set is not shown or delivered")

    m = es.add_parser("run", help="run the real loop with a real model on every labelled item")
    m.add_argument("--model", required=True)
    m.add_argument("--split", default="dev", choices=["dev", "held-out"])
    m.add_argument("--set", default=None, help="the labelled set: data/labelled/NAME (default v1)")
    m.add_argument("--attempts", type=int, default=4)
    m.add_argument("--budget", type=int, default=2048)
    m.add_argument("--answer-tokens", type=int, default=2048)
    m.add_argument("--items", default="", help="comma-separated item ids (default: the whole split)")
    m.add_argument("--plan-nodes", type=int, default=None,
                   help="the most edit nodes a plan holds: 3 for the plan after an exhausted loop (the default), "
                        "6 with --feature multi-node; 0 runs the plain loop alone")
    m.add_argument("--held-out-once", action="store_true",
                   help="with --split held-out: the one scoring of the held-out half (PLAN 5.4)")
    m.add_argument("--ladder", default=None, metavar="MODELS",
                   help="after --model spends every attempt on an item, try these models in turn (PLAN 5.3)")

    si = es.add_parser("sites", help="site recall: does the plan make a node of every place the fix changed?")
    si.add_argument("--split", default="dev", choices=["dev", "held-out"])
    si.add_argument("--caps", default="3,6,10", help="node caps to score at")

    ca = es.add_parser("candidates", help="candidate recall: does an index search with the requirement's words find the code?")
    ca.add_argument("--split", default="dev", choices=["dev", "held-out"])
    ca.add_argument("--ks", default="1,3,8")

    ru = es.add_parser("runner", help="the plan runner with a fixed-speed fake model: tasks/hour, work lost after kills")
    ru.add_argument("--trials", type=int, default=10)

    se = es.add_parser("selection", help="test selection by coverage against the whole suite: tests wrongly skipped")
    se.add_argument("--split", default="dev", choices=["dev", "held-out"])

    it = es.add_parser("intent", help="intent resolution on the requirement text: type, pick accuracy, ask rate")
    it.add_argument("--split", default="dev", choices=["dev", "held-out"])
    it.add_argument("--model", required=True)

    pu = es.add_parser("pure", help="pure-code renames checked against the project's real test suite")
    pu.add_argument("--split", default="dev", choices=["dev", "held-out"])
    pu.add_argument("--n", type=int, default=10, help="functions to rename")
    pu.add_argument("--seed", type=int, default=0)

    fi = es.add_parser("fim", help="fill-in-the-middle benchmark: blank real return expressions, score exact/wrong/quiet")
    fi.add_argument("--split", default="dev", choices=["dev", "held-out"])
    fi.add_argument("--limit", type=int, default=30, help="holes per repository")
    fi.add_argument("--model", default="qwen2.5-coder:1.5b-base")
    fi.add_argument("--line", action="store_true", help="line mode: the model stops at the end of the line")

    es.add_parser("report", help="regenerate the phase 3 report from the store")
    for name, sp in es.choices.items():
        sp.add_argument("--json", action="store_true", help="print one JSON object instead of text")
        if name in ("run", "oracle", "recall"):
            sp.add_argument("--feature", action="append", default=[], metavar="NAME",
                            help="turn on an opt-in behaviour for this measurement; recorded with every result")


def _verifier_factory(build_env: bool):
    def make(dest: str):
        from pca.agent import env
        from pca.agent.bridge import ContainerVerifier, VerifierUnavailable
        try:
            return ContainerVerifier(dest)
        except VerifierUnavailable as e:
            if not build_env or "needs its dependencies" not in str(e):
                raise
            built = env.build(env.detect(dest))  # the network step, only because --build-env was given
            if not built.ok:
                raise VerifierUnavailable(f"env build failed: {built.detail}: {built.log_tail[-300:]}") from e
            return ContainerVerifier(dest)
    return make


def cmd_harvest(a: argparse.Namespace, log) -> tuple[dict, int]:
    upstream = os.path.abspath(a.upstream)
    if not os.path.isdir(os.path.join(upstream, ".git")):
        return {"error": f"not a git clone: {upstream}"}, EXIT_ERROR
    try:
        data_dir = L.set_dir(a.set)
    except ValueError as e:
        return {"error": str(e)}, EXIT_ERROR
    if a.commits:
        commits, scanned, scan_s = list(a.commits), len(a.commits), 0.0
    else:
        found = L.scan(upstream, since=a.since)
        commits, scanned, scan_s = found.commits, found.scanned, found.scan_s
    workdir = Path(a.workdir) if a.workdir else L.default_root()
    make = _verifier_factory(a.build_env)
    spent = [0.0]  # seconds inside the verifier: container time, kept apart from the scan

    def timed(dest: str):
        verify = make(dest)

        def call(patch, selector):
            t0 = time.perf_counter()
            try:
                return verify(patch, selector)
            finally:
                spent[0] += time.perf_counter() - t0
        return call

    items, skips = [], []
    for c in commits:
        r = L.harvest(upstream, c, workdir, timed, repo=a.repo, url=a.url, licence=a.licence, split=a.split,
                      log=log, dataset=a.set)
        if isinstance(r, L.Item):
            L.save(r)
            items.append({"id": r.id, "title": r.title, "fail_to_pass": len(r.fail_to_pass),
                          "selector": r.selector, "lang": r.lang})
        else:
            skips.append({"commit": r.commit[:7], "reason": r.reason})
    return {"repo": a.repo, "set": a.set, "scanned": scanned, "candidates": len(commits),
            "tried": len(commits), "items": items, "skips": skips, "scan_s": round(scan_s, 3),
            "verify_s": round(spent[0], 3), "data_dir": str(data_dir)}, EXIT_DONE


def procedure_of(a: argparse.Namespace) -> str:
    """What a run did, for its record: the plain loop, the loop then a plan, or the plan alone. A
    record without it cannot tell the default from the baseline it is measured against."""
    from pca.agent.features import enabled
    from pca.plan.loopstep import FALLBACK_NODES, PLAN_NODES
    nodes = getattr(a, "plan_nodes", None)
    if nodes == 0:
        return "loop"
    if enabled("multi-node"):
        return f"plan-{PLAN_NODES if nodes is None else nodes}"
    default = f"loop+plan-{FALLBACK_NODES if nodes is None else nodes}"
    if getattr(a, "ladder", None):  # the record's model is the first rung; the rest are named here
        return f"ladder[{','.join(m.strip() for m in a.ladder.split(',') if m.strip())}] {default}"
    return default


def cmd_run(a: argparse.Namespace, log, make_client=None, make_verifier=None) -> tuple[dict, int]:
    """The real loop, a real model, every item: the pass rate every later change is judged by.

    `--set NAME` runs data/labelled/NAME; with no --set it is v1, exactly as before (D6). Every record
    carries the set, split, language and image key, and the run's evidence, so its tier is computed
    from what ran (D3) and never stamped by the legacy rule (D12)."""
    import time

    from pca import rundir
    from pca.agent.env import suite_args
    from pca.agent.loop import fix
    from pca.cli import RUNS_ROOT, model_propose
    from pca.eval import store
    from pca.model.client import ModelError
    if make_client is None:  # the same backends as `pca fix`: Ollama, or a prefixed API / CLI model
        from pca.cli import make_backend
        from pca.model.client import OLLAMA_URL

        def make_client(m):
            return make_backend(m, OLLAMA_URL)
    if make_verifier is None:
        from pca.agent.bridge import ContainerVerifier
        make_verifier = ContainerVerifier
    set_name = getattr(a, "set", None)
    if set_name is not None:
        try:
            L.set_dir(set_name)
        except ValueError as e:
            return {"error": str(e)}, EXIT_ERROR
    items = L.load_all(split=a.split, set=set_name)
    if a.items:
        wanted = set(a.items.split(","))
        items = [i for i in items if i.id in wanted]
    if not items:
        return {"error": f"no matching {a.split} items in {L.set_dir(set_name or L.DATASET)}"}, EXIT_ERROR
    held_out_run = None
    if a.split == "held-out":  # PLAN 5.4: scored exactly once, all of it, by PCA (DECISIONS B2)
        if not getattr(a, "held_out_once", False):
            return {"error": "the held-out half is scored exactly once (PLAN 5.4): pass --held-out-once "
                             "to do it now"}, EXIT_ERROR
        if a.items:
            return {"error": "the held-out half is scored whole: --items would spend its one run on part"}, \
                EXIT_ERROR
        # One run, resumable: a manifest names it before the first item, so an interruption (power,
        # Docker, the model server) resumes the same run on the items it has not scored yet. Each set's
        # held-out half is scored once, under its own manifest; v1's keeps the name it always had.
        manifest = store.STORE.parent / ("held-out-run.json" if (set_name or L.DATASET) == L.DATASET
                                         else f"held-out-run-{set_name}.json")
        held = {i.id for i in items}
        scored = [r for r in store.load(dataset=set_name or L.DATASET) if r.get("item") in held]
        m = json.loads(manifest.read_text()) if manifest.exists() else None
        if m and not m.get("complete") and m.get("model") == a.model:
            held_out_run = m["run_id"]
            if any(r.get("held_out_run") != held_out_run for r in scored):
                return {"error": "held-out records from another run exist: it is scored once"}, EXIT_ERROR
            done = {r["item"] for r in scored}
            items = [i for i in items if i.id not in done]
            log(f"held-out run {held_out_run}: resuming, {len(done)} scored, {len(items)} to go")
        elif scored or m:
            return {"error": "the held-out half has been scored already, and it is scored once"
                             + (f" (run {m['run_id']}, model {m.get('model')})" if m else "")}, EXIT_ERROR
        else:
            held_out_run = time.strftime("%Y-%m-%dT%H:%M:%S")
            manifest.parent.mkdir(parents=True, exist_ok=True)
            manifest.write_text(json.dumps({"run_id": held_out_run, "model": a.model,
                                            "items": sorted(held), "complete": False}, indent=2))
    client = make_client(a.model)
    clients = {a.model: client}
    rungs = [a.model, *(m.strip() for m in (getattr(a, "ladder", None) or "").split(",") if m.strip())]
    if len(rungs) > 1:
        from pca.agent.features import enabled as _on
        if getattr(a, "plan_nodes", None) == 0 or _on("multi-node"):
            return {"error": "--ladder runs the default procedure on every rung: drop --plan-nodes 0 and "
                             "--feature multi-node"}, EXIT_ERROR
        if len(set(rungs)) < len(rungs):
            return {"error": f"a model appears twice on the ladder: {rungs}"}, EXIT_ERROR
    rows = []
    for item in items:
        checkout = L.checkout_path(item, L.default_root())
        tokens = {"prompt": 0, "completion": 0, "calls": 0}
        run_dir = Path(rundir.reserve(RUNS_ROOT, f"eval-{a.model.replace(':', '_')}-{item.id}-{time.strftime('%Y%m%d-%H%M%S')}"))
        t0 = time.monotonic()
        verifier = None  # stays None when make_verifier raises: the record's image_key is then None
        evidence: dict = {}  # FixResult.evidence (D3); {} for a crash, which the legacy rule makes tier 4
        try:
            verifier = make_verifier(str(checkout))  # one per item, as before; its image is recorded

            def item_log(msg: str, i: str = item.id) -> None:
                log(f"[{i}] {msg}")

            from pca.agent.features import enabled
            from pca.plan.loopstep import FALLBACK_NODES, PLAN_NODES
            nodes = getattr(a, "plan_nodes", None)
            ladder = None
            if len(rungs) > 1:  # PLAN 5.3: the model ladder, smallest first, each rung the default procedure
                from pca.plan.ladder import fix_on_ladder

                def make_propose(m: str, tokens=tokens):
                    if m not in clients:
                        clients[m] = make_client(m)
                    return model_propose(clients[m], a.answer_tokens, tokens)

                lr = fix_on_ladder(str(checkout), item.selector, rungs, make_propose,
                                   verifier, str(run_dir), max_attempts=a.attempts,
                                   budget=a.budget, suite=suite_args(str(checkout)), log=item_log,
                                   max_nodes=FALLBACK_NODES if nodes is None else nodes)
                r, ladder = lr.result, {"tried": lr.tried, "fixed_by": lr.fixed_by}
            elif nodes == 0:  # the plain loop alone, first: 0 means no plan whatever else is asked for
                r = fix(str(checkout), item.selector, model_propose(client, a.answer_tokens, tokens),
                        verifier, str(run_dir), max_attempts=a.attempts, budget=a.budget,
                        suite=suite_args(str(checkout)), log=item_log)
            elif enabled("multi-node"):  # PLAN 4.6, measured against the plain loop on the same items
                from pca.plan.loopstep import fix_with_plan
                r = fix_with_plan(str(checkout), item.selector, model_propose(client, a.answer_tokens, tokens),
                                  verifier, str(run_dir), budget=a.budget,
                                  suite=suite_args(str(checkout)), log=item_log,
                                  max_nodes=PLAN_NODES if nodes is None else nodes)
            else:  # the default (results/16): the loop; a plan only where the loop is exhausted
                from pca.plan.loopstep import fix_then_plan
                r = fix_then_plan(str(checkout), item.selector, model_propose(client, a.answer_tokens, tokens),
                                  verifier, str(run_dir), max_attempts=a.attempts,
                                  budget=a.budget, suite=suite_args(str(checkout)), log=item_log,
                                  max_nodes=FALLBACK_NODES if nodes is None else nodes)
            evidence = r.evidence
            row = {"item": item.id, "status": r.status, "attempts": len(r.attempts), "best": r.best,
                   "scores": [f"{x.status}:{x.passed}/{x.passed + x.failed}" for x in r.attempts]}
            if r.fallback:  # the loop's part and the plan's, each with its calls and seconds
                row["fallback"] = r.fallback
            if ladder:  # each rung's model, ending, seconds and calls, and the model that fixed it
                row["ladder"] = ladder
        except ModelError as e:  # the model server, not the item: stop rather than score an outage
            return {"error": f"model unavailable: {e}", "rows": rows}, EXIT_ERROR
        except Exception as e:  # one item's crash is a row, never the end of the batch
            row = {"item": item.id, "status": "crash", "attempts": 0, "best": None, "scores": [],
                   "detail": f"{type(e).__name__}: {e}"[:300]}
        row |= {"seconds": round(time.monotonic() - t0, 1), "tokens": tokens, "run_dir": str(run_dir)}
        rows.append(row)
        # The row stays what the command prints; the record adds the evidence and D6's tags.
        store.record("model", item.id, {"model": a.model, "budget": a.budget, "attempts_max": a.attempts,
                                        "procedure": procedure_of(a),
                                        **({"held_out_run": held_out_run} if held_out_run else {}),
                                        **{k: v for k, v in row.items() if k != "item"},
                                        "evidence": evidence,
                                        **store.run_tags(item, set_name, a.split,
                                                         getattr(verifier, "image", None))})
        log(f"[{item.id}] {row['status']} in {row['seconds']} s")
    if held_out_run:  # every held-out item scored: the one run is complete
        m = json.loads(manifest.read_text())
        manifest.write_text(json.dumps({**m, "complete": True}, indent=2))
    fixed = sum(r["status"] == "fixed" for r in rows)
    return {"model": a.model, "split": a.split, "set": set_name or L.DATASET, "items": len(rows),
            "fixed": fixed, "rows": rows}, EXIT_DONE


def cmd_runner(a: argparse.Namespace, log) -> tuple[dict, int]:
    """PLAN 4.6's two runner measurements, stored: tasks/hour with a fixed-speed fake model, and the
    work lost after real SIGKILLs (target 0)."""
    from pca.eval import store
    from pca.plan.bench import measure
    m = measure(trials=a.trials)
    k = m["kill"]
    store.record("runner", "synthetic", {"tasks_per_hour": m["tasks_per_hour"], "trials": k["trials"],
                                         "work_lost_nodes": k["work_lost_nodes"], "files_match": k["files_match"],
                                         "all_finished": k["all_finished"],
                                         "in_flight_steps_rerun": k["in_flight_steps_rerun"]})
    ok = k["work_lost_nodes"] == 0 and k["files_match"] and k["all_finished"]
    return m, (EXIT_DONE if ok else EXIT_NOT_DONE)


def handle(a: argparse.Namespace, log) -> tuple[dict, int]:
    # PLAN 5.4: the held-out half is scored once, by `pca eval run --held-out-once` (cmd_run guards that
    # run). Every other scorer that takes --split is refused it here, before it loads an item, so no
    # record of another kind lands on a held-out item. harvest's --split only says where new items go.
    if getattr(a, "split", None) == "held-out" and a.eval_command not in ("run", "harvest"):
        return {"error": "the held-out half is scored once, by `pca eval run --split held-out --held-out-once` "
                         f"(PLAN 5.4): `pca eval {a.eval_command}` does not score it"}, EXIT_ERROR
    if a.eval_command == "harvest":
        return cmd_harvest(a, log)
    if a.eval_command == "recall":
        from pca.eval.recall import cmd_recall
        return cmd_recall(a, log)
    if a.eval_command == "aider-map":
        from pca.eval.aider_map import cmd_aider_map
        return cmd_aider_map(a, log)
    if a.eval_command == "rivals":
        from pca.board.rivals import cmd_rivals
        return cmd_rivals(a, log)
    if a.eval_command == "leaderboard":
        from pca.board.leaderboard import cmd_leaderboard
        return cmd_leaderboard(a, log)
    if a.eval_command == "kill":
        from pca.board.kill import cmd_kill
        return cmd_kill(a, log)
    if a.eval_command == "oracle":
        from pca.eval.oracle import cmd_oracle
        return cmd_oracle(a, log)
    if a.eval_command == "run":
        return cmd_run(a, log)
    if a.eval_command == "report":
        from pca.eval.store import cmd_report
        return cmd_report(a, log)
    if a.eval_command == "sites":
        from pca.eval.sites import cmd_sites
        return cmd_sites(a, log)
    if a.eval_command == "candidates":
        from pca.eval.candidates import cmd_candidates
        return cmd_candidates(a, log)
    if a.eval_command == "runner":
        return cmd_runner(a, log)
    if a.eval_command == "selection":
        from pca.eval.selection import cmd_selection
        return cmd_selection(a, log)
    if a.eval_command == "intent":
        from pca.eval.intent_bench import cmd_intent
        return cmd_intent(a, log)
    if a.eval_command == "pure":
        from pca.eval.pure_bench import cmd_pure
        return cmd_pure(a, log)
    if a.eval_command == "fim":
        from pca.eval.fim import cmd_fim
        return cmd_fim(a, log)
    return {"error": f"unknown eval command {a.eval_command}"}, EXIT_ERROR


def _expect_lines(d: dict) -> list[str]:
    e = d.get("expect")
    if not e:
        return []
    ok = not e["lost"] and not (e["require_gain"] and e["unshown_gains"])
    lines = [f"  expect    {'ok' if ok else 'FAILED'} {e['set']}: {e['kept']}/{e['keep']} keep ids · "
             f"gains {len(e['gained'])}/{len(e['gain'])}"]
    for label, key in (("lost", "lost"), ("no row", "no_row"), ("not yet", "unshown_gains"), ("extra", "extra")):
        if e[key]:
            lines.append(f"  {label:9} {', '.join(e[key])}")
    return lines


def render(d: dict) -> str:
    if "error" in d:
        return f"  error     {d['error']}"
    if d.get("eval_command") == "harvest":
        lines = [f"  harvest   {d['repo']}: {len(d['items'])} item(s) from {d['tried']} commit(s)"]
        lines.append(f"  timing    scan {d.get('scan_s', 0)} s ({d.get('candidates', 0)} candidate(s) of "
                     f"{d.get('scanned', 0)}) · verify {d.get('verify_s', 0)} s · set {d.get('set', L.DATASET)}")
        lines += [f"  item      {i['id']}  {i['fail_to_pass']} fail-to-pass  {i['title'][:60]}" for i in d["items"]]
        reasons: dict[str, int] = {}
        for s in d["skips"]:
            key = s["reason"].split(":")[0][:70]
            reasons[key] = reasons.get(key, 0) + 1
        lines += [f"  skipped   {n} x {why}" for why, n in sorted(reasons.items(), key=lambda kv: -kv[1])]
        return "\n".join(lines)
    if d.get("eval_command") == "recall":
        lines = [f"  recall    {d.get('set', L.DATASET)} {d['split']} split · share of items whose context shows every required fix line"]
        lines += [f"  {s['budget']:>6} tok  {s['full_recall']:>3}/{s['items']} items · hunks {s['hunk_recall']}"
                  f" · mean {s['mean_tokens']} tok" for s in d["summary"]]
        if "attempts" in d:
            lines += [f"  shown     {s['shown']}/{s['items']} at {s['budget']} tok by the oracle's rule · "
                      f"{d['attempts']} attempt(s) · failures from {d['failures_from']} · {d['seconds']} s"
                      for s in d["summary"]]
        lines += [f"  missed    {n} x {why}" for why, n in sorted(d["missed_at_largest_budget"].items(), key=lambda kv: -kv[1])]
        lines += _expect_lines(d)
        return "\n".join(lines)
    if d.get("eval_command") == "leaderboard":
        miss = d.get("missing") or []
        return (f"  leaderboard  {d['path']} · {d['cells']} cell(s)"
                + (f" · MISSING {len(miss)}: {'; '.join(miss)}" if miss else " · complete"))
    if d.get("eval_command") == "kill":
        return "\n".join([f"  kill      {d['model']} · killed mid-task, resumed, scored"]
                         + [f"  {ag:9} survived {s['survived']}/{s['tested']}" for ag, s in d["summary"].items()])
    if d.get("eval_command") == "rivals":
        lines = [f"  rivals    {d['model']} · {d['split']} split · each in a no-network container ({d['run_dir']})"]
        for s in d["summary"]:
            lines.append(f"  {s['agent']:9} {s['fixed']}/{s['items']} fixed · {s['mean_seconds']} s and "
                         f"{s['mean_tokens']} tokens per item ({s['mean_calls']} calls) · temperatures "
                         f"{s['temperatures']} · timed out {s['timed_out']} · touched tests {s['touched_tests']}"
                         + (f" · NO MODEL CALL on {s['no_model_call']}" if s["no_model_call"] else "")
                         + (f" · TOKENS MISSING for {s['tokens_missing']} call(s)" if s.get("tokens_missing") else "")
                         + (f" · errors on {s['errors']}" if s["errors"] else ""))
        return "\n".join(lines)
    if d.get("eval_command") == "aider-map":
        net = "network denied" if d["network_denied"] else "NETWORK NOT RESTRICTED"
        lines = [f"  aider-map {d['split']} split · items complete, PCA vs Aider's repo map at the same budget ({net})"]
        for s in d["summary"]:
            lf, df, ff, mt = s["line_full"], s["def_full"], s["file_full"], s["mean_tokens"]
            lines.append(f"  {s['budget']:>6} tok  lines {lf['pca']:>2} vs {lf['aider']:>2} of {s['items']}"
                         f" · defs {df['pca']:>2} vs {df['aider']:>2} of {df['of']}"
                         f" · files {ff['pca']:>2} vs {ff['aider']:>2} of {ff['of']}"
                         f" · mean {mt['pca']} vs {mt['aider']} tok")
        return "\n".join(lines)
    if d.get("eval_command") == "sites":
        lines = [f"  sites     {d['split']} split · share of the real fix's edit sites that become plan nodes"]
        lines += [f"  cap {s['cap']:>3}   {s['site_recall']:>7} sites · {s['full']}/{s['items']} items complete"
                  f" · {s['mean_nodes']} nodes per plan" for s in d["summary"]]
        lines += [f"  missed    {n} x {why}" for why, n in sorted(d["missed_at_largest_cap"].items(), key=lambda kv: -kv[1])]
        return "\n".join(lines)
    if d.get("eval_command") == "candidates":
        lines = [f"  candidates {d['split']} split · the fix's code among the top k index hits for the requirement"]
        for s in d["summary"]:
            ks = [k.split("@")[1] for k in s if k.startswith("recall@")]
            lines.append(f"  {s['query']:11} " + " · ".join(f"top {k}: {s['recall@' + k]}/{s['items']}" for k in ks))
        return "\n".join(lines)
    if d.get("eval_command") == "selection":
        return (f"  selection {d['checks']} whole-suite checks · {d['checks_with_a_broken_test']} broke a test · "
                f"tests wrongly skipped: {d['tests_wrongly_skipped']} · selected {d['mean_selected']} of {d['mean_suite']}"
                f" tests on average")
    if d.get("eval_command") == "intent":
        return (f"  intent    {d['model']} · {d['items']} items · core type {d['core_share']:.0%} · pick hit {d['hit']}"
                f" · asked {d['asked']} · {d['mean_calls']} calls per item · types {d['types']}")
    if d.get("eval_command") == "pure":
        return (f"  pure      {d['item']} · {d['tried']} renames · {d['preserved']} preserved the suite · "
                f"{d['broken']} broke it · {d['refused']} refused {d.get('refusals', {})}")
    if d.get("eval_command") == "fim":
        lines = [f"  fim       {d['model']} on the {d['split']} split · blanked return expressions"
                 f" · {d['repos'][0].get('mode', 'block') if d['repos'] else ''} mode"]
        for r in d["repos"]:
            lines.append(f"  {r.get('item', r.get('repo', '?'))[:24]:24} {r['holes']} holes · exact {r['exact']} · wrong {r['wrong']}"
                         f" · quiet {r['quiet']} · precision {r['precision']} · {r['mean_ms']} ms")
        return "\n".join(lines)
    if d.get("eval_command") == "runner":
        t, k = d["tasks_per_hour"], d["kill"]
        return "\n".join([f"  runner    {t['model']}",
                          *[f"  {name:20} {v} tasks/hour" for name, v in t.items() if name != "model"],
                          f"  kills     {k['trials']} · finished nodes run again: {k['work_lost_nodes']} · files match: "
                          f"{k['files_match']} · in-flight steps re-run: {k['in_flight_steps_rerun']}"])
    if d.get("eval_command") == "oracle":
        lines = [f"  oracle    {d['delivered']}/{d['items']} delivered by a model that is right whenever it can see the code"]
        lines += [f"  lost      {n} x {where}" for where, n in sorted(d["by_layer"].items(), key=lambda kv: -kv[1])
                  if where != "delivered"]
        lines += [f"  {r['item']:20} {r['status']:10} {r['layer']}" for r in d["rows"] if r["layer"] != "delivered"]
        lines += _expect_lines(d)
        return "\n".join(lines)
    if d.get("eval_command") == "run":
        lines = [f"  run       {d['model']} · {d['fixed']}/{d['items']} fixed on the {d['split']} split"]
        lines += [f"  {r['item']:20} {r['status']:12} {' '.join(r['scores'])}" for r in d["rows"]]
        return "\n".join(lines)
    if d.get("eval_command") == "report":
        return f"  report    {d['report']} · from {d['records']} records"
    return "\n".join(f"  {k}: {v}" for k, v in d.items() if k != "eval_command")
