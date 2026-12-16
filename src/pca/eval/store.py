"""The results store — phase 3.5. One append-only file; every report regenerates from it.

    record(kind, item, payload)   one JSON line: when, which PCA commit, which dataset, what was measured
    load(dataset=None)            every record, or one labelled set's (D6)
    set_of(rec)                   the labelled set a record measured; v1 for a record that names none
    run_tags(item, set, split, image)  the set, split, language and image key a run's record carries (D6)
    latest()                      the newest record per (kind, item, budget, set) -- what a report shows
    cmd_report                    results/phase3-report.md, rebuilt from the store's v1 records alone

**Why a store and not a results table typed by hand:** from the first stored number, this
repository holds measurements that cannot be re-derived without re-running the work. Every number
in the report is traceable to a record, and every record says which commit of PCA produced it --
including whether the tree was dirty, because a number from uncommitted code is a number nobody
can reproduce.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import time
from pathlib import Path

from pca.eval.labelled import DATASET

ROOT = Path(__file__).resolve().parents[3]
# PCA_STORE and PCA_COMMIT let a frozen copy of the code (a long measurement run while development
# goes on in the checkout) write into the checkout's store under the commit it was copied from.
STORE = Path(os.environ.get("PCA_STORE") or ROOT / "results" / "store" / "records.jsonl")
REPORT = ROOT / "results" / "phase3-report.md"


def pca_commit() -> str:
    if os.environ.get("PCA_COMMIT"):
        return os.environ["PCA_COMMIT"]
    try:
        head = subprocess.run(["git", "-C", str(ROOT), "rev-parse", "--short", "HEAD"], capture_output=True,
                              text=True, timeout=10).stdout.strip()
        dirty = subprocess.run(["git", "-C", str(ROOT), "status", "--porcelain", "--untracked-files=no"],
                               capture_output=True, text=True, timeout=10).stdout.strip()
    except (OSError, subprocess.TimeoutExpired):
        return "unknown"
    return f"{head}{'-dirty' if dirty else ''}" if head else "unknown"


_CODE: str | None = None


def code_hash(fresh: bool = False) -> str:
    """A fingerprint of the source that produced a number: every non-test .py file a run executes.
    The git commit alone says `-dirty` for every uncommitted change, so two records from different
    uncommitted code would look the same; with runs queued while development continues, that is
    how a number gets attributed to the wrong code.

    Taken ONCE per process, when this module is imported -- next to the moment the run's own code
    was imported. Hashing at each record() read the files on disk at write time, so an edit made
    while a 15-minute batch was running stamped the batch's later records with code it never ran."""
    global _CODE
    if _CODE is None or fresh:
        _CODE = _hash_run_files()
    return _CODE


def _hash_run_files() -> str:
    import hashlib
    h = hashlib.sha256()
    src = ROOT / "src" / "pca"
    # The code a measured run executes. New packages (phase 4's index, gateway, check, intent, plan)
    # join this list when the loop starts importing them -- until then, building them must not make
    # two identical runs look different.
    files = [f for d in RUN_PACKAGES for f in (src / d).rglob("*.py")] + [src / f for f in RUN_FILES]
    files += sorted((ROOT / "docker").glob("*Dockerfile"))  # the image recipes a verify runs in (D33)
    for f in sorted(set(files)):
        if "/tests/" in f.as_posix() or not f.exists():
            continue
        h.update(f.relative_to(ROOT).as_posix().encode())
        h.update(f.read_bytes())
    return h.hexdigest()[:12]


# The code a measured number depends on: what the run executes, and what scores it. Scorers joined on
# 2026-11-29 -- before then a change to eval/recall.py's rule re-scored items under an unchanged
# fingerprint. The phase 4 packages joined when `pca eval sites`/`candidates` started importing them.
# lang and check joined in phase 8 (D33): adapters and check tiers change results.
RUN_PACKAGES = ("agent", "context", "model", "sandbox", "plan", "index", "lang", "check")
RUN_FILES = ("cli.py", "eval/commands.py", "eval/labelled.py", "eval/recall.py", "eval/oracle.py",
             "eval/sites.py", "eval/candidates.py")
code_hash()  # at import: the code this process loaded, whatever happens on disk afterwards


def record(kind: str, item: str, payload: dict, store: Path | None = None) -> dict:
    store = store or STORE
    from pca.agent.features import active
    # The opt-in features that were on: a number is never attributed to the wrong code. `dataset` is the
    # labelled set the payload names (D6: its `set`), else v1, so a v2 record never reads as a v1 one.
    rec = {"ts": time.strftime("%Y-%m-%dT%H:%M:%S"), "commit": pca_commit(), "code": code_hash(),
           "dataset": payload.get("set") or DATASET, "features": active(), "kind": kind, "item": item,
           **payload}
    from pca.lang import tiers
    if "evidence" in payload or kind in tiers.VERIFIED_KINDS:
        # Computed, never declared (D3): a tier the payload brought is dropped and re-derived.
        rec.pop("tier", None)
        rec["tier"] = tiers.tier_for_record(rec)
        rec["checked_by"] = tiers.checked_by_for_record(rec)
    store.parent.mkdir(parents=True, exist_ok=True)
    with open(store, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(rec) + "\n")
    return rec


def load(store: Path | None = None, *, dataset: str | None = None) -> list[dict]:
    """Every record, in file order; with `dataset`, only the records of that labelled set (D6)."""
    store = store or STORE
    if not store.exists():
        return []
    records = [json.loads(ln) for ln in store.read_text().splitlines() if ln.strip()]
    return records if dataset is None else [r for r in records if set_of(r) == dataset]


def set_of(rec: dict) -> str:
    """The labelled set a record measured (D6): its `set`, else its `dataset`, else v1. Records from
    before phase 8 name only `dataset`, and it is always v1."""
    return rec.get("set") or rec.get("dataset") or DATASET


def run_tags(item, set_name: str | None, split: str, image_key: object = None) -> dict:
    """The fields D6 carries on every eval-run, oracle and board record: the set the command loaded
    (v1 when no --set was given), the item's split, its adapter language, and the image the verifier
    ran in (None when the verifier names none, as a test's stand-in does). A board test's stand-in
    item may lack `split` and `lang`: they default to `split` and python."""
    return {"set": set_name or DATASET, "split": getattr(item, "split", None) or split,
            "lang": getattr(item, "lang", None) or "python",
            "image_key": image_key if isinstance(image_key, str) else None}


# H4 (review C4): the kinds whose newest row never hides one from another code version. A board row is
# keyed as a model run is: a cell is built from one code version (pca.board.leaderboard.cells). A kill row
# too (design review D12): the cell's kill statistic reads the outcomes of the cell's own code version.
CODE_KEYED = ("model", "rival", "rival-kill")


def latest(records: list[dict]) -> list[dict]:
    """The newest record per measurement. A model run is also keyed by the code that produced it: those
    runs cost minutes each and compare code versions (before and after a promotion, results/13), so a new
    run never hides an older one. Cheap, re-runnable measurements show only their newest number. The
    labelled set is part of every key (D6): the same item in two sets is two measurements."""
    keep: dict[tuple, dict] = {}
    for r in records:  # file order is time order
        code = r.get("code", "?") if r["kind"] in CODE_KEYED else None
        keep[(r["kind"], r["item"], r.get("budget"), r.get("model"), ",".join(r.get("features", [])),
              r.get("cap"), r.get("query"), r.get("mode"), r.get("agent"), r.get("procedure"), code,
              set_of(r))] = r
    return list(keep.values())


def render(records: list[dict]) -> str:
    from pca.lang import tiers
    now = latest(records)
    lines = ["# Measurement report: phases 3 to 5", "",
             f"Regenerated from `results/store/records.jsonl` ({len(records)} records). Do not edit by hand.", ""]
    def feats(r) -> str:
        return ",".join(r.get("features", []))

    # Recall and oracle tables show the DEFAULT code (no opt-in features); feature runs are listed apart.
    recall = [r for r in now if r["kind"] == "recall" and not feats(r)]
    if recall:
        lines += ["## Context recall at budget", "",
                  "Share of items whose context shows every line the human fix changes, visible and editable.", "",
                  "| Budget | Items | Full recall | Hunks covered | Mean context tokens |", "|---|---|---|---|---|"]
        for b in sorted({r["budget"] for r in recall}):
            at = [r for r in recall if r["budget"] == b]
            lines.append(f"| {b} | {len(at)} | {sum(r['full'] for r in at)} | {sum(r['covered'] for r in at)}/"
                         f"{sum(r['hunks'] for r in at)} | {round(sum(r['tokens'] for r in at) / len(at))} |")
        top = max(r["budget"] for r in recall)
        misses = [m for r in recall if r["budget"] == top for m in r["missed"]]
        if misses:
            lines += ["", f"Misses at {top} tokens, with the layer that lost them:", ""]
            lines += [f"- `{r['item']}` {m}" for r in recall if r["budget"] == top for m in r["missed"]]
        lines.append("")
    oracle = [r for r in now if r["kind"] == "oracle" and not feats(r)]
    if oracle:
        lines += ["## The oracle, end to end", "",
                  "A model that answers with the real fix whenever its context shows the lines the fix changes. "
                  "Anything but `fixed` is an infrastructure fault.", "",
                  "| Item | Status | Attempts | Layer | Detail | Tier |", "|---|---|---|---|---|---|"]
        for r in sorted(oracle, key=lambda r: r["item"]):
            lines.append(f"| `{r['item']}` | {r['status']} | {r['attempts']} | {r['layer']} | {r['detail'][:90]} | "
                         f"{tiers.label(tiers.tier_for_record(r)) if tiers.fixed_status(r) else '—'} |")
        by_layer: dict[str, int] = {}
        for r in oracle:
            by_layer[r["layer"]] = by_layer.get(r["layer"], 0) + 1
        lines += ["", "Where fixes are lost, by layer:", ""]
        lines += [f"- **{k}**: {v}" for k, v in sorted(by_layer.items(), key=lambda kv: -kv[1])]
        lines.append("")
    model = [r for r in now if r["kind"] == "model"]
    for r in model:
        r["label"] = (r["model"] + (f" + {feats(r)}" if feats(r) else "")
                      + (f" [{r['procedure']}]" if r.get("procedure") else "") + f" @{r.get('code', '?')[:6]}")
    if model:
        lines += ["## Real models, the real loop", "",
                  "Each item: the loop with the model below, whole-suite check on. One run per item per model.", "",
                  "| Model | Items | Fixed | Mean attempts | Mean seconds | Tiers |", "|---|---|---|---|---|---|"]
        for m in sorted({r["label"] for r in model}):
            at = [r for r in model if r["label"] == m]
            lines.append(f"| `{m}` | {len(at)} | **{tiers.counts(at)['fixed']}** | "
                         f"{sum(r['attempts'] for r in at) / len(at):.1f} | {sum(r['seconds'] for r in at) / len(at):.0f} | "
                         f"{tiers.summary(at)} |")
        labels = sorted({r["label"] for r in model})
        lines += ["", "| Item | " + " | ".join(f"`{m}`" for m in labels) + " |", "|---|" + "---|" * len(labels)]
        for it in sorted({r["item"] for r in model}):
            cells = []
            for m in labels:
                hit = next((r for r in model if r["item"] == it and r["label"] == m), None)
                cells.append("—" if hit is None else ("**fixed**" if tiers.is_counted(hit) else "unverified"
                                                  if tiers.fixed_status(hit) else hit["status"]))
            lines.append(f"| `{it}` | " + " | ".join(cells) + " |")
        lines.append("")
    lines += _phase4(now)
    lines += _phase5(now)
    extra = sorted({feats(r) for r in now if r["kind"] in ("recall", "oracle") and feats(r)})
    if extra:
        lines += [f"Recall and oracle runs with opt-in features are in the store too ({'; '.join(extra)}); "
                  "the tables above show the default code.", ""]
    commits = sorted({r["commit"] for r in now})
    lines += [f"PCA commit(s) behind these numbers: {', '.join(f'`{c}`' for c in commits)}."]
    if any(c.endswith("-dirty") for c in commits):
        lines.append("A `-dirty` commit means uncommitted code produced the number; re-run after committing.")
    return "\n".join(lines) + "\n"


def _phase4(now: list[dict]) -> list[str]:
    """Phase 4's measurements: the gate's floor, site and candidate recall, and the plan runner."""
    out: list[str] = []
    floor = [r for r in now if r["kind"] == "floor"]
    if floor:
        f = max(floor, key=lambda r: r["ts"])
        cr = f["context_recall"]
        out += ["## The phase 4 floor", "",
                f"Written {f['ts']} (code `{f.get('code', '?')}`), before the project index joined the loop. "
                "The gate: context recall and site recall above it.", "",
                "| Budget | Context recall |", "|---|---|"]
        out += [f"| {b} | {v[0]}/{v[1]} |" for b, v in sorted(cr.items(), key=lambda kv: int(kv[0]))]
        out += ["", f"Site recall: {f['site_recall']} ({f.get('note', '')})", ""]
    sites = [r for r in now if r["kind"] == "sites"]
    if sites:
        out += ["## Site recall: the plan's nodes against the real fix's edit sites", "",
                "| Node cap | Items | Sites covered | Items complete | Mean nodes |", "|---|---|---|---|---|"]
        for cap in sorted({r["cap"] for r in sites}):
            at = [r for r in sites if r["cap"] == cap]
            out.append(f"| {cap} | {len(at)} | {sum(r['matched'] for r in at)}/{sum(r['sites'] for r in at)} | "
                       f"{sum(r['matched'] == r['sites'] for r in at)} | {sum(r['nodes'] for r in at) / len(at):.1f} |")
        top = max(r["cap"] for r in sites)
        out += ["", f"Missed at a cap of {top}:", ""]
        out += [f"- `{r['item']}` {m}" for r in sites if r["cap"] == top for m in r["missed"]] or ["- none"]
        out.append("")
    cands = [r for r in now if r["kind"] == "candidates"]
    if cands:
        ks = sorted({int(k) for r in cands for k in r["found_at"]})
        out += ["## Candidate recall: the fix's code among the index's top hits for the requirement", "",
                "| Query | Items | " + " | ".join(f"Top {k}" for k in ks) + " |", "|---|---|" + "---|" * len(ks)]
        for q in sorted({r["query"] for r in cands}):
            at = [r for r in cands if r["query"] == q]
            out.append(f"| {q} | {len(at)} | " + " | ".join(
                f"{sum(1 for r in at if r['first_hit'] and r['first_hit'] <= k)}" for k in ks) + " |")
        out.append("")
    sel = [r for r in now if r["kind"] == "selection"]
    if sel:
        r = max(sel, key=lambda r: r["ts"])
        out += ["## Test selection by coverage, against the whole suite", "",
                f"{r['checks']} whole-suite checks in the stored runs; {r['checks_with_a_broken_test']} broke a test. "
                f"Had only the tests covering the changed lines run: **{r['tests_wrongly_skipped']} tests wrongly "
                f"skipped** (target 0), {r['mean_selected']} tests per check instead of {r['mean_suite']}.", ""]
    intent = [r for r in now if r["kind"] == "intent"]
    if intent:
        out += ["## Intent: the requirement text resolved to code", "",
                "| Model | Items | Core type | Picked a real edit site | Asked | Calls per item |", "|---|---|---|---|---|---|"]
        for m in sorted({r["model"] for r in intent}):
            at = [r for r in intent if r["model"] == m]
            out.append(f"| `{m}` | {len(at)} | {sum(r['core'] for r in at)} | {sum(r['hit'] for r in at)} | "
                       f"{sum(r['asked'] for r in at)} | {sum(r['calls'] for r in at) / len(at):.2f} |")
        out.append("")
    pure = [r for r in now if r["kind"] == "pure"]
    if pure:
        r = max(pure, key=lambda r: r["ts"])
        out += ["## Pure-code steps against the project's real suite", "",
                f"`{r['item']}`: {r['tried']} renames — **{r['preserved']} left the suite's results unchanged**, "
                f"{r['broken']} broke it, {r['refused']} refused ({r.get('refusals', {})}).", ""]
    fim = [r for r in now if r["kind"] == "fim"]
    if fim:
        out += ["## Completion (fill in the middle) on blanked return expressions", "",
                "| Model | Mode | Holes | Exact | Wrong | Quiet |", "|---|---|---|---|---|---|"]
        for r in sorted(fim, key=lambda r: (r["model"], r.get("mode", "block"))):
            out.append(f"| `{r['model']}` | {r.get('mode', 'block')} | {r['holes']} | {r['exact']} | {r['wrong']} | {r['quiet']} |")
        out.append("")
    runner = [r for r in now if r["kind"] == "runner"]
    if runner:
        r = max(runner, key=lambda r: r["ts"])
        t = r["tasks_per_hour"]
        out += ["## The plan runner (fixed-speed fake model)", "",
                f"{t.get('model', '')}. Work lost after {r['trials']} random SIGKILLs: **{r['work_lost_nodes']} "
                f"finished nodes run again** (target 0); files identical to a run never killed: "
                f"{r['files_match']}; in-flight steps re-run: {r['in_flight_steps_rerun']}.", "",
                "| Mode | Tasks/hour |", "|---|---|"]
        out += [f"| {k} | {v} |" for k, v in t.items() if k != "model"]
        out.append("")
    return out


def _phase5(now: list[dict]) -> list[str]:
    """Phase 5's measurements: Aider's repo map at PCA's budget (PLAN 3.4) and the board's agents (5.2)."""
    from pca.lang import tiers
    out: list[str] = []
    am = [r for r in now if r["kind"] == "aider-map"]
    if am:
        out += ["## Aider's repo map against PCA's context at the same budget (PLAN 3.4)", "",
                "Hunks of the human fix whose required lines are all shown (PCA: also editable); the def or "
                "class line around each hunk; the files the fix changes. The same failure text and the same "
                "token counter on both sides. Aider ran with the network denied.", "",
                "| Budget | Items | Lines PCA | Lines Aider | Defs PCA | Defs Aider | Files PCA | Files Aider "
                "| Tokens PCA | Tokens Aider |", "|---|---|---|---|---|---|---|---|---|---|"]
        for b in sorted({r["budget"] for r in am}):
            at = [r for r in am if r["budget"] == b]
            n = {k: sum(r[k] for r in at) for k in ("hunks", "defs", "files")}

            def side(s: str, k: str, at=at) -> int:
                return sum(r[s][k] for r in at)

            out.append(f"| {b} | {len(at)} | {side('pca', 'line')}/{n['hunks']} | {side('aider', 'line')}/"
                       f"{n['hunks']} | {side('pca', 'def')}/{n['defs']} | {side('aider', 'def')}/{n['defs']} | "
                       f"{side('pca', 'file')}/{n['files']} | {side('aider', 'file')}/{n['files']} | "
                       f"{round(side('pca', 'tokens') / len(at))} | {round(side('aider', 'tokens') / len(at))} |")
        out.append("")
    rv = [r for r in now if r["kind"] == "rival"]
    if rv:
        out += ["## The board's agents (PLAN 5.2)", "",
                "Each rival in a container with no network but the logging proxy to the model; PCA on the host "
                "through the same proxy; every patch scored by the same check (the item's tests pass, the whole "
                "suite fails nothing new). Tokens, calls and temperatures are what the proxy recorded.", "",
                "| Model | Agent | Items | Fixed | Mean s | Mean tokens | Mean calls | Timed out | Temperatures | Tiers |",
                "|---|---|---|---|---|---|---|---|---|---|"]
        for model, agent in sorted({(r["model"], r["agent"]) for r in rv}):
            at = [r for r in rv if (r["model"], r["agent"]) == (model, agent)]
            ran = [r for r in at if "seconds" in r and "proxy" in r]
            if not ran:
                out.append(f"| `{model}` | {agent} | {len(at)} | 0 | — | — | — | — | — | — |")
                continue
            tok = [r["proxy"]["prompt_tokens"] + r["proxy"]["completion_tokens"] for r in ran]
            temps = sorted({str(t) for r in ran for t in r["proxy"].get("temperatures", [])})
            out.append(f"| `{model}` | {agent} | {len(at)} | **{tiers.counts(at)['fixed']}** | "
                       f"{sum(r['seconds'] for r in ran) / len(ran):.0f} | {round(sum(tok) / len(tok))} | "
                       f"{sum(r['proxy']['model_calls'] for r in ran) / len(ran):.1f} | "
                       f"{sum(bool(r.get('timed_out')) for r in ran)} | {', '.join(temps) or '—'} | "
                       f"{tiers.summary(at)} |")
        missing: dict[tuple[str, str], int] = {}
        for r in rv:  # summed over a cell's items (review finding 8: a dict comprehension kept the last)
            if r.get("proxy", {}).get("tokens_missing"):
                key = (r["model"], r["agent"])
                missing[key] = missing.get(key, 0) + r["proxy"]["tokens_missing"]
        if missing:
            out += ["", "Calls with no token count (a stream cut off mid-answer), so the tokens above undercount: "
                    + "; ".join(f"{a} on `{m}` {n}" for (m, a), n in sorted(missing.items())) + "."]
        out.append("")
    return out


def cmd_report(a: argparse.Namespace, log) -> tuple[dict, int]:
    everything = load()
    if not everything:
        return {"error": f"the store is empty: {STORE}"}, 2
    records = [r for r in everything if set_of(r) == DATASET]  # the phase 3 report is v1's (D6)
    if not records:
        return {"error": f"the store holds no {DATASET} records: {STORE}"}, 2
    REPORT.write_text(render(records))
    return {"report": str(REPORT), "records": len(records)}, 0
