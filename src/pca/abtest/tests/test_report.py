from __future__ import annotations

from pca.abtest import report as R


def line(task, arm, rep, accepted, cost, *, slot=0, turns=5, wall=10.0, tok=(100, 1000, 50, 20),
         status=None, timed_out=False, exit=0, scored=True, contaminated=False, **extra):
    usage = {"totals": {"fresh_input": tok[0], "cache_read": tok[1], "cache_write_5m": 0,
                        "cache_write_1h": tok[2], "cache_write_total": tok[2], "output": tok[3],
                        "thinking": 0},
             "cost_known_part": cost or 0.0}
    d = {"run_id": f"{task}__{arm}__r{rep}", "task": task, "arm": arm, "replicate": rep,
         "slot": slot, "accepted": accepted, "cost_usd": cost,
         "usage_status": status or ("known" if cost is not None else "unknown: no transcript"),
         "usage": usage, "turns": turns, "wall_s": wall, "timed_out": timed_out, "exit": exit,
         "scored": scored, "contaminated": contaminated,
         "reason": "accepted" if accepted else "tests not passed: 1 of 1 nodes"}
    d.update(extra)
    return d


def test_failed_runs_count_in_the_numerator():
    ls = [line("A", "native", 0, True, 1.0), line("A", "native", 1, False, 3.0)]
    s = R.arm_stats(ls)["native"]
    assert s["cost_total"] == 4.0
    assert s["cost_per_accepted"] == 4.0
    assert s["tokens_total"] == {"fresh_input": 200, "cache_read": 2000,
                                 "cache_write_total": 100, "output": 40}
    assert s["tokens_per_accepted"]["cache_read"] == 2000.0
    assert s["success_rate"] == 0.5
    assert s["cost_reason"] is None


def test_unknown_usage_makes_cost_none_and_names_run():
    ls = [line("A", "all", 0, True, 1.0), line("A", "all", 1, True, None)]
    s = R.arm_stats(ls)["all"]
    assert s["cost_per_accepted"] is None
    assert s["cost_total"] is None
    assert s["tokens_per_accepted"] is None
    assert s["cost_reason"] == "usage unknown: A__all__r1"
    assert s["unmetered"] == ["A__all__r1"]
    assert s["metered"] == 1
    assert s["cost_known_part"] == 1.0


def test_zero_accepted_all_known_is_no_accepted_changes():
    ls = [line("A", "native", 0, False, 1.0), line("A", "native", 1, False, 2.0)]
    s = R.arm_stats(ls)["native"]
    assert s["cost_per_accepted"] is None
    assert s["cost_reason"] == "no accepted changes"
    assert s["cost_total"] == 3.0
    assert s["tokens_reason"] == "no accepted changes"
    assert "no accepted changes" in R.render(ls)


def _two(task, arm, k, cost=1.0):
    return [line(task, arm, i, i < k, cost, slot=i) for i in range(2)]


def test_lost_gained_split_same_vs_native():
    ls = [*_two("A", "native", 2), *_two("A", "all", 0),
          *_two("B", "native", 0), *_two("B", "all", 2),
          *_two("C", "native", 2), *_two("C", "all", 1),
          *_two("D", "native", 2), *_two("D", "all", 2),
          *_two("E", "native", 2)]
    c = R.compare(ls, "all")
    assert c["lost"] == ["A"]
    assert c["gained"] == ["B"]
    assert c["split"] == ["C"]
    assert c["same"] == ["D"]
    assert c["missing"] == ["E"]
    assert c["common_solved"] == ["D"]


def test_split_is_not_lost():
    ls = [*_two("C", "native", 2), *_two("C", "inject", 1)]
    c = R.compare(ls, "inject")
    assert "C" in c["split"]
    assert "C" not in c["lost"]


def test_cost_on_commonly_solved_tasks():
    ls = [line("D", "native", 0, True, 1.0), line("D", "native", 1, True, 3.0),
          line("D", "all", 0, True, 2.0), line("D", "all", 1, True, 2.0),
          *_two("A", "native", 2), *_two("A", "all", 0)]
    c = R.compare(ls, "all")
    assert c["cost_common_base"] == 2.0
    assert c["cost_common_arm"] == 2.0
    ls[3] = line("D", "all", 1, True, None)
    assert R.compare(ls, "all")["cost_common_arm"] is None


def test_percentiles_nearest_rank():
    assert R.percentile(list(range(1, 21)), 50) == 10
    assert R.percentile(list(range(1, 21)), 95) == 19
    assert R.percentile([], 50) is None
    assert R.percentile([None, 4], 50) == 4


def test_task_class():
    assert R.task_class([]) == "none"
    assert R.task_class([True, True]) == "solved"
    assert R.task_class([False, False]) == "failed"
    assert R.task_class([True, False]) == "split"


def test_replicate_range():
    ls = [line("A", "native", 0, True, 1.0, turns=4), line("A", "native", 1, False, 3.0, turns=9),
          line("B", "native", 0, True, None)]
    rr = R.replicate_range(ls)
    assert rr["A"]["native"] == {"outcomes": "1/2", "cost": [1.0, 3.0], "turns": [4, 9]}
    assert rr["B"]["native"]["cost"] is None
    text = R.render(ls)
    assert "Replicate range" in text
    assert "variance" not in text.lower()


def test_reconcile_lists_missing_failed_unmetered():
    plan = {"order_seed": 1, "slots": [{"slot": 0, "run_id": "A__native__r0"},
                                       {"slot": 1, "run_id": "A__native__r1"},
                                       {"slot": 2, "run_id": "A__all__r0"}]}
    ls = [line("A", "native", 0, True, 1.0),
          line("A", "native", 1, False, None, timed_out=True,
               status="unknown: killed by wall limit")]
    r = R.reconcile(ls, plan)
    assert r["planned"] == 3
    assert r["recorded"] == 2
    assert r["missing"] == ["A__all__r0"]
    assert r["failed"] == ["A__native__r1"]
    assert r["unmetered"] == [["A__native__r1", "unknown: killed by wall limit"]]
    assert r["contaminated"] == []


def test_render_has_sections_and_six_pitfalls():
    ls = [line("A", "native", 0, True, 1.0, slot=0), line("A", "native", 1, False, 2.0, slot=1),
          line("A", "all", 0, True, 1.5, slot=2), line("A", "all", 1, True, 1.5, slot=3)]
    plan = {"order_seed": 42, "slots": [{"slot": i, "run_id": x["run_id"]}
                                        for i, x in enumerate(ls)]}
    text = R.render(ls, plan)
    heads = ["# Path B A/B report", "## Per arm", "## Tasks vs native", "## Per-task outcomes",
             "## Replicate range", "## Slot reconciliation",
             "## Six-pitfall checklist (arXiv 2612.15434)"]
    pos = [text.index(h) for h in heads]
    assert pos == sorted(pos)
    rows = text.splitlines()
    for n in range(1, 7):
        assert any(r.startswith(f"{n}. ") for r in rows)
    assert "order seed 42" in text
    assert "no A/A arm" in text
    assert "not shown: no plan recorded." in R.render(ls, None)


def test_smoke_problems():
    bad = line("A", "all", 0, True, 1.0, transcript=None, models_seen=["claude-sonnet-5-5"],
               edited_files=[], hook_events=0)
    fine = line("A", "native", 0, True, 1.0, transcript="/t", models_seen=["claude-opus-5-5"],
                edited_files=["src/m.py"], hook_events=None)
    probs = R.smoke_problems([bad, fine], "claude-opus-5-5")
    assert len(probs) == 4
    assert all(p.startswith("A__all__r0") for p in probs)
    for frag in ("transcript not found", "model claude-opus-5-5 not seen",
                 "no edit in the workspace", "no hook events"):
        assert any(frag in p for p in probs)
    assert R.smoke_problems([fine], "claude-opus-5-5") == []
