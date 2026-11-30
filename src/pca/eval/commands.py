"""`pca eval ...` — the phase 3 commands. JSON first, like every other command.

    pca eval harvest --upstream DIR --repo OWNER/NAME --licence ID [COMMIT...] [--since DATE] [--build-env]
    pca eval recall  [--split dev] [--budgets 512,1024,2048,4096]
    pca eval oracle  [--split dev] [--budget 2048]
    pca eval report

Each returns (result dict, exit code) to `pca.cli`, which prints it. Exit 0 when the command ran,
whatever the numbers say: a low recall is a measurement, not a failure of the command.
"""

from __future__ import annotations

import argparse
import os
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
    h.add_argument("--build-env", action="store_true", help="build missing dependency images (uses the network)")
    h.add_argument("--workdir", default=None, help="where checkouts go (default: ~/.cache/pca/labelled)")

    r = es.add_parser("recall", help="context recall at budget: does the context hold the lines the fix changed?")
    r.add_argument("--split", default="dev", choices=["dev", "held-out"])
    r.add_argument("--budgets", default="512,1024,2048,4096")

    o = es.add_parser("oracle", help="run the loop with a model that is right whenever it can see the code")
    o.add_argument("--split", default="dev", choices=["dev", "held-out"])
    o.add_argument("--budget", type=int, default=2048)
    o.add_argument("--items", default="", help="comma-separated item ids (default: the whole split)")

    m = es.add_parser("run", help="run the real loop with a real model on every labelled item")
    m.add_argument("--model", required=True)
    m.add_argument("--split", default="dev", choices=["dev", "held-out"])
    m.add_argument("--attempts", type=int, default=4)
    m.add_argument("--budget", type=int, default=2048)
    m.add_argument("--answer-tokens", type=int, default=2048)
    m.add_argument("--items", default="", help="comma-separated item ids (default: the whole split)")
    m.add_argument("--plan-nodes", type=int, default=6,
                   help="with --feature multi-node or multi-node-fallback: the most edit nodes a plan holds")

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
    commits = a.commits or [c for c in L.git(upstream, "log", "--no-merges", f"--since={a.since}", "--format=%H",
                                             "--", ".").split() if c]
    workdir = Path(a.workdir) if a.workdir else L.default_root()
    make = _verifier_factory(a.build_env)
    items, skips = [], []
    for c in commits:
        r = L.harvest(upstream, c, workdir, make, repo=a.repo, url=a.url, licence=a.licence, split=a.split, log=log)
        if isinstance(r, L.Item):
            L.save(r)
            items.append({"id": r.id, "title": r.title, "fail_to_pass": len(r.fail_to_pass), "selector": r.selector})
        else:
            skips.append({"commit": r.commit[:7], "reason": r.reason})
    return {"repo": a.repo, "tried": len(commits), "items": items, "skips": skips,
            "data_dir": str(L.DATA_DIR)}, EXIT_DONE


def cmd_run(a: argparse.Namespace, log, make_client=None, make_verifier=None) -> tuple[dict, int]:
    """The real loop, a real model, every item: the pass rate every later change is judged by."""
    import time

    from pca.agent.env import suite_args
    from pca.agent.loop import fix
    from pca.cli import RUNS_ROOT, model_propose
    from pca.eval import store
    from pca.model.client import ModelError, OllamaClient
    make_client = make_client or (lambda m: OllamaClient(m))
    if make_verifier is None:
        from pca.agent.bridge import ContainerVerifier
        make_verifier = ContainerVerifier
    items = L.load_all(split=a.split)
    if a.items:
        wanted = set(a.items.split(","))
        items = [i for i in items if i.id in wanted]
    if not items:
        return {"error": f"no matching {a.split} items in {L.DATA_DIR}"}, EXIT_ERROR
    client = make_client(a.model)
    rows = []
    for item in items:
        checkout = L.checkout_path(item, L.default_root())
        tokens = {"prompt": 0, "completion": 0, "calls": 0}
        run_dir = RUNS_ROOT / f"eval-{a.model.replace(':', '_')}-{item.id}-{time.strftime('%Y%m%d-%H%M%S')}"
        t0 = time.monotonic()
        try:
            def item_log(msg: str, i: str = item.id) -> None:
                log(f"[{i}] {msg}")

            from pca.agent.features import enabled
            if enabled("multi-node"):  # PLAN 4.6, measured against the plain loop on the same items
                from pca.plan.loopstep import fix_with_plan
                r = fix_with_plan(str(checkout), item.selector, model_propose(client, a.answer_tokens, tokens),
                                  make_verifier(str(checkout)), str(run_dir), budget=a.budget,
                                  suite=suite_args(str(checkout)), log=item_log,
                                  max_nodes=getattr(a, "plan_nodes", 6))
            elif enabled("multi-node-fallback"):  # the loop; the plan only where the loop is exhausted (results/15)
                from pca.plan.loopstep import fix_then_plan
                r = fix_then_plan(str(checkout), item.selector, model_propose(client, a.answer_tokens, tokens),
                                  make_verifier(str(checkout)), str(run_dir), max_attempts=a.attempts,
                                  budget=a.budget, suite=suite_args(str(checkout)), log=item_log,
                                  max_nodes=getattr(a, "plan_nodes", 6))
            else:
                r = fix(str(checkout), item.selector, model_propose(client, a.answer_tokens, tokens),
                        make_verifier(str(checkout)), str(run_dir), max_attempts=a.attempts, budget=a.budget,
                        suite=suite_args(str(checkout)), log=item_log)
            row = {"item": item.id, "status": r.status, "attempts": len(r.attempts), "best": r.best,
                   "scores": [f"{x.status}:{x.passed}/{x.passed + x.failed}" for x in r.attempts]}
            if r.fallback:  # the loop's part and the plan's, each with its calls and seconds
                row["fallback"] = r.fallback
        except ModelError as e:  # the model server, not the item: stop rather than score an outage
            return {"error": f"model unavailable: {e}", "rows": rows}, EXIT_ERROR
        except Exception as e:  # one item's crash is a row, never the end of the batch
            row = {"item": item.id, "status": "crash", "attempts": 0, "best": None, "scores": [],
                   "detail": f"{type(e).__name__}: {e}"[:300]}
        row |= {"seconds": round(time.monotonic() - t0, 1), "tokens": tokens, "run_dir": str(run_dir)}
        rows.append(row)
        store.record("model", item.id, {"model": a.model, "budget": a.budget, "attempts_max": a.attempts,
                                        **{k: v for k, v in row.items() if k != "item"}})
        log(f"[{item.id}] {row['status']} in {row['seconds']} s")
    fixed = sum(r["status"] == "fixed" for r in rows)
    return {"model": a.model, "split": a.split, "items": len(rows), "fixed": fixed, "rows": rows}, EXIT_DONE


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
    if a.eval_command == "harvest":
        return cmd_harvest(a, log)
    if a.eval_command == "recall":
        from pca.eval.recall import cmd_recall
        return cmd_recall(a, log)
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


def render(d: dict) -> str:
    if "error" in d:
        return f"  error     {d['error']}"
    if d.get("eval_command") == "harvest":
        lines = [f"  harvest   {d['repo']}: {len(d['items'])} item(s) from {d['tried']} commit(s)"]
        lines += [f"  item      {i['id']}  {i['fail_to_pass']} fail-to-pass  {i['title'][:60]}" for i in d["items"]]
        reasons: dict[str, int] = {}
        for s in d["skips"]:
            key = s["reason"].split(":")[0][:70]
            reasons[key] = reasons.get(key, 0) + 1
        lines += [f"  skipped   {n} x {why}" for why, n in sorted(reasons.items(), key=lambda kv: -kv[1])]
        return "\n".join(lines)
    if d.get("eval_command") == "recall":
        lines = [f"  recall    {d['split']} split · share of items whose context shows every required fix line"]
        lines += [f"  {s['budget']:>6} tok  {s['full_recall']:>3}/{s['items']} items · hunks {s['hunk_recall']}"
                  f" · mean {s['mean_tokens']} tok" for s in d["summary"]]
        lines += [f"  missed    {n} x {why}" for why, n in sorted(d["missed_at_largest_budget"].items(), key=lambda kv: -kv[1])]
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
        return "\n".join(lines)
    if d.get("eval_command") == "run":
        lines = [f"  run       {d['model']} · {d['fixed']}/{d['items']} fixed on the {d['split']} split"]
        lines += [f"  {r['item']:20} {r['status']:12} {' '.join(r['scores'])}" for r in d["rows"]]
        return "\n".join(lines)
    if d.get("eval_command") == "report":
        return f"  report    {d['report']} · from {d['records']} records"
    return "\n".join(f"  {k}: {v}" for k, v in d.items() if k != "eval_command")
