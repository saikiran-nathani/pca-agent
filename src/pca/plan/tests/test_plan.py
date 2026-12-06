"""The task graph, the journal and the runner: order, resume after a kill, conflicts, blocking."""

from __future__ import annotations

import json
import threading

import pytest

from pca.context.spans import index
from pca.plan import bench
from pca.plan.fixplan import plan_fix
from pca.plan.graph import Node, Plan
from pca.plan.journal import Journal, JournalCorrupt, replay
from pca.plan.run import StepResult, run_plan


def edit(nid, path, deps=(), budget=2048):
    return Node(nid, "edit", path, nid, 1, 1, "test", tuple(deps), budget)


# -- the graph ------------------------------------------------------------------------------------

def test_same_file_nodes_are_chained_and_independent_files_run_together():
    p = Plan({"kind": "t"}, [edit("a", "x.py"), edit("b", "y.py"), edit("c", "x.py"), edit("d", "z.py", ["b"])])
    assert p.edges()["c"] == {"a"}  # same file as a: after it, though nothing was declared
    assert p.batches() == [["a", "b"], ["c", "d"]]
    assert p.order() == ["a", "b", "c", "d"]


def test_the_same_file_chain_follows_declared_dependencies():
    # b is first in plan order but waits for c; the x.py chain must not put b before c.
    p = Plan({"kind": "t"}, [edit("b", "x.py", ["c"]), edit("c", "x.py")])
    assert p.order() == ["c", "b"] and p.edges()["b"] == {"c"}


@pytest.mark.parametrize("nodes,match", [
    ([edit("a", "x.py", ["b"]), edit("b", "y.py", ["a"])], "cycle"),
    ([edit("a", "x.py", ["zz"])], "unknown dependencies"),
    ([edit("a", "x.py"), edit("a", "y.py")], "duplicate"),
    ([Node("a", "think")], "unknown node kind"),
])
def test_bad_plans_are_refused_when_built(nodes, match):
    with pytest.raises(ValueError, match=match):
        Plan({"kind": "t"}, nodes)


def test_a_plan_round_trips_and_renders_in_run_order():
    p = Plan({"kind": "fix"}, [edit("n02", "b.py", ["n01"]), edit("n01", "a.py")], ["which one?"])
    assert Plan.from_dict(json.loads(json.dumps(p.to_dict()))).to_dict() == p.to_dict()
    text = p.render()
    assert text.index("n01 edit") < text.index("n02 edit") and "after n01" in text and "QUESTION: which one?" in text


# -- the journal ------------------------------------------------------------------------------------

def test_a_torn_last_line_is_dropped_and_cut_before_the_next_append(tmp_path):
    j = Journal(tmp_path / "j.jsonl")
    j.append("plan", plan={"x": 1})
    with open(j.path, "a") as fh:
        fh.write('{"event": "start", "st')  # the kill landed mid-write
    assert [e["event"] for e in j.events()] == ["plan"]
    assert j.repair() and j.path.read_text().endswith("\n")
    j.append("finished")
    assert [e["event"] for e in j.events()] == ["plan", "finished"]


def test_an_unreadable_line_in_the_middle_is_corruption(tmp_path):
    j = Journal(tmp_path / "j.jsonl")
    j.append("plan", plan={})
    with open(j.path, "a") as fh:
        fh.write("garbage\n")
    j.append("finished")
    with pytest.raises(JournalCorrupt, match=":2:"):
        j.events()


# -- the runner ---------------------------------------------------------------------------------------

def test_a_plan_runs_in_order_and_the_files_accumulate(tmp_path):
    calls = []
    p = Plan({"kind": "t"}, [edit("a", "x.py"), edit("b", "x.py", ["a"]), edit("c", "y.py")])
    s = run_plan(p, bench.fake_step(0, 0, calls), tmp_path / "j.jsonl", max_size=1)
    assert s.status == "finished" and s.done == ["a", "b", "c"]  # b is ready once a is done, and earlier
    assert s.files == {"x.py": "# a\n# b\n", "y.py": "# c\n"}
    assert calls == [["a"], ["b"], ["c"]]


def test_the_step_size_grows_after_successes_and_drops_after_a_failure(tmp_path):
    p = Plan({"kind": "t"}, [edit(f"n{i}", f"f{i}.py") for i in range(1, 8)])
    sizes, fail_once = [], {"n4"}

    def step(inp):
        sizes.append(len(inp.nodes))
        if any(n.id in fail_once for n in inp.nodes):
            fail_once.clear()
            return StepResult(False, detail="no")
        return StepResult(True, {n.path: "x" for n in inp.nodes})

    s = run_plan(p, step, tmp_path / "j.jsonl", max_size=4)
    assert s.status == "finished" and sizes == [1, 2, 4, 1, 2, 1]  # n4..n7 failed together, then 1 again


def test_a_retry_gets_a_wider_context(tmp_path):
    budgets = []

    def step(inp):
        budgets.append(inp.budget)
        return StepResult(len(budgets) > 1, {"a.py": "x"})

    run_plan(Plan({"kind": "t"}, [edit("a", "a.py", budget=1024)]), step, tmp_path / "j.jsonl")
    assert budgets == [1024, 2048]


def test_a_node_that_keeps_failing_blocks_its_dependents(tmp_path):
    ran = []

    def step(inp):
        ran.append(inp.nodes[0].id)
        return StepResult(inp.nodes[0].id != "a", {inp.nodes[0].path: "x"}, detail="still red")

    p = Plan({"kind": "t"}, [edit("a", "a.py"), edit("b", "b.py", ["a"]), edit("c", "c.py")])
    s = run_plan(p, step, tmp_path / "j.jsonl", max_size=1)
    assert s.status == "blocked" and s.blocked == "a" and "still red" in s.detail
    assert ran == ["a", "c", "a"]  # c (independent) ran before a's retry; b (dependent) never did
    assert replay(Journal(tmp_path / "j.jsonl").events()).end == "blocked"


def test_a_crashing_step_is_a_failed_step(tmp_path):
    def step(inp):
        raise RuntimeError("boom")

    s = run_plan(Plan({"kind": "t"}, [edit("a", "a.py")]), step, tmp_path / "j.jsonl")
    assert s.status == "blocked" and "RuntimeError: boom" in s.detail


def test_parallel_steps_that_write_the_same_file_conflict_and_rerun(tmp_path):
    # a and b edit different files by plan, but both steps also rewrite shared.py.
    gate = threading.Barrier(2)

    def step(inp):
        if len(calls) < 2:
            calls.append(inp.nodes[0].id)
            gate.wait(timeout=5)  # both in flight on the same snapshot
        return StepResult(True, {"shared.py": inp.files.get("shared.py", "") + inp.nodes[0].id + "\n"})

    calls: list = []
    p = Plan({"kind": "t"}, [edit("a", "a.py"), edit("b", "b.py")])
    s = run_plan(p, step, tmp_path / "j.jsonl", workers=2, max_size=1)
    assert s.status == "finished"
    assert sorted(s.files["shared.py"].split()) == ["a", "b"]  # neither edit was lost
    failed = [e for e in Journal(tmp_path / "j.jsonl").events() if e["event"] == "failed"]
    assert len(failed) == 1 and "conflict: shared.py" in failed[0]["detail"]


def test_resume_never_reruns_finished_steps_and_refuses_another_plan(tmp_path):
    p = Plan({"kind": "t"}, [edit("a", "a.py"), edit("b", "b.py", ["a"])])
    j = Journal(tmp_path / "j.jsonl")
    j.append("plan", plan=p.to_dict())
    j.append("start", step=1, nodes=["a"], budget=2048)
    j.append("done", step=1, nodes=["a"], files={"a.py": "A"}, tokens=5, seconds=1.0)
    j.append("start", step=2, nodes=["b"], budget=2048)  # killed while b ran
    calls = []
    s = run_plan(p, bench.fake_step(0, 0, calls), j.path)
    assert calls == [["b"]] and s.rerun_done == 0 and s.lost_in_flight == 1 and s.resumed_steps == 1
    assert s.files == {"a.py": "A", "b.py": "# b\n"} and s.tokens == 105
    other = Plan({"kind": "t"}, [edit("z", "z.py")])
    assert run_plan(other, bench.fake_step(0, 0), j.path).status == "refused"
    assert run_plan(p, bench.fake_step(0, 0), j.path).status == "finished"  # already done: no work


def test_a_real_sigkill_loses_no_finished_work(tmp_path):
    r = bench.kill_trial(str(tmp_path), seed=3, kill_after=0.25, per_call=0.03, per_node=0.02)
    assert r["status"] == "finished" and r["redone"] == [] and r["files_match"], r


def test_parallel_and_adaptive_runs_are_faster_with_a_fixed_speed_model():
    serial = bench.tasks_per_hour(3, workers=1, max_size=1)
    assert bench.tasks_per_hour(3, workers=4, max_size=4) > serial


# -- planning a fix -----------------------------------------------------------------------------------

def test_plan_fix_turns_a_traceback_into_ordered_sites(tmp_path):
    (tmp_path / "pkg").mkdir()
    (tmp_path / "pkg" / "calc.py").write_text(
        "def helper(x):\n    return x - 1\n\n\ndef total(xs):\n    return sum(helper(x) for x in xs)\n")
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_calc.py").write_text(
        "from pkg.calc import total\n\n\ndef test_total():\n    assert total([1, 2]) == 5\n")
    tb = ("tests/test_calc.py:5: in test_total\n    assert total([1, 2]) == 5\n"
          "pkg/calc.py:6: in total\n    return sum(helper(x) for x in xs)\n"
          "pkg/calc.py:2: in helper\n    return x - 1\nE   AssertionError")
    p = plan_fix(index(str(tmp_path)), selector=["tests/test_calc.py"], nodeid="tests/test_calc.py::test_total",
                 traceback=tb)
    edits = [n for n in p.nodes if n.kind == "edit"]
    assert [(n.symbol, n.why) for n in edits] == [("helper", "traceback frame"), ("total", "traceback frame")]
    assert edits[1].deps == (edits[0].id,)  # total calls helper: the callee first
    assert p.nodes[-1].kind == "check" and set(p.nodes[-1].deps) == {n.id for n in edits}
    assert p.order() == ["n01", "n02", "check"]


def test_plan_fix_with_no_evidence_asks_instead_of_guessing(tmp_path):
    (tmp_path / "a.py").write_text("x = 1\n")
    p = plan_fix(index(str(tmp_path)), selector=["t.py"], traceback="E   something odd")
    assert [n.kind for n in p.nodes] == ["check"] and "which function should change" in p.questions[0]


# -- review findings (results/13) -------------------------------------------------------------------

def test_a_node_that_already_failed_too_often_blocks_on_resume(tmp_path):
    # Killed between the second `failed` event and the `blocked` event: the verdict must survive.
    p = Plan({"kind": "t"}, [edit("n01", "a.py")])
    j = Journal(tmp_path / "j.jsonl")
    j.append("plan", plan=p.to_dict())
    for k in (1, 2):
        j.append("start", step=k, nodes=["n01"], budget=2048)
        j.append("failed", step=k, nodes=["n01"], detail="still red", tokens=0, seconds=0.0)
    calls = []
    s = run_plan(p, bench.fake_step(0, 0, calls), j.path, max_failures=2)
    assert s.status == "blocked" and s.blocked == "n01" and calls == []


def test_a_resumed_blocked_run_still_names_the_node(tmp_path):
    def step(inp):
        return StepResult(False, detail="no")

    p = Plan({"kind": "t"}, [edit("a", "a.py")])
    assert run_plan(p, step, tmp_path / "j.jsonl").blocked == "a"
    again = run_plan(p, step, tmp_path / "j.jsonl")
    assert again.status == "blocked" and again.blocked == "a"


def test_repair_completes_a_line_that_only_lost_its_newline(tmp_path):
    # events() keeps a complete last line without its newline; repair() must agree, not cut it.
    j = Journal(tmp_path / "j.jsonl")
    j.append("plan", plan={})
    with open(j.path, "a") as fh:
        fh.write('{"event": "finished"}')
    assert [e["event"] for e in j.events()] == ["plan", "finished"]
    assert j.repair() and j.path.read_text().endswith('{"event": "finished"}\n')
    assert [e["event"] for e in j.events()] == ["plan", "finished"]


def test_a_fatal_error_stops_the_run_instead_of_counting_as_a_failed_step(tmp_path):
    # An outage (model server or container down) is not the node's fault: it must not be journaled as a
    # failed step -- two of those would "block" a node because a server was off.
    def step(inp):
        raise KeyError("server down")

    p = Plan({"kind": "t"}, [edit("a", "a.py")])
    with pytest.raises(KeyError):
        run_plan(p, step, tmp_path / "j.jsonl", fatal=(KeyError,))
    st = replay(Journal(tmp_path / "j.jsonl").events())
    assert st.failures == {} and st.in_flight == {1}  # dispatched, never completed: re-run on resume
    assert run_plan(p, bench.fake_step(0, 0), tmp_path / "j.jsonl").status == "finished"


def _two_parsers(tmp_path, a_src):
    (tmp_path / "pkg").mkdir()
    (tmp_path / "pkg" / "a.py").write_text(a_src)
    (tmp_path / "pkg" / "b.py").write_text("def parse(s):\n    return s.upper()\n")
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_a.py").write_text(
        'from pkg import b\nfrom pkg.a import load\n\n\ndef test_load():\n    assert load(" x ") == b.parse("x") + "!"\n')
    tb = 'tests/test_a.py:6: in test_load\n    assert load(" x ") == b.parse("x") + "!"\nE   AssertionError'
    p = plan_fix(index(str(tmp_path)), selector=["tests/test_a.py"], nodeid="tests/test_a.py::test_load",
                 traceback=tb)
    return {(n.path, n.symbol): n for n in p.nodes if n.kind == "edit"}


def test_a_call_to_a_name_the_callers_file_defines_waits_only_for_that_files_definition(tmp_path):
    # a.load calls a.parse; b.parse shares the short name and must not become load's callee (FX7).
    nodes = _two_parsers(tmp_path, 'def parse(s):\n    return s.strip()\n\n\ndef load(s):\n    return parse(s) + "!"\n')
    assert set(nodes) == {("pkg/a.py", "load"), ("pkg/a.py", "parse"), ("pkg/b.py", "parse")}
    assert nodes[("pkg/a.py", "load")].deps == (nodes[("pkg/a.py", "parse")].id,)


def test_a_call_to_a_name_the_callers_file_does_not_define_still_waits_across_files(tmp_path):
    nodes = _two_parsers(tmp_path, 'from pkg.b import parse\n\n\ndef load(s):\n    return parse(s) + "!"\n')
    assert nodes[("pkg/a.py", "load")].deps == (nodes[("pkg/b.py", "parse")].id,)
