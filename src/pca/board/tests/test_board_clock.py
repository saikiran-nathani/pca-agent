"""H4 (review C3 and C4, invariant 7): PCA's board run is handed the cap as rivals are held to it; every
board row names its clock (wall time, deadline, within it or not); a cell is counted from one code
version, with the others listed apart."""

from __future__ import annotations

import inspect
import json
import time
import types
from contextlib import contextmanager

import pytest

from pca.board import leaderboard as lb
from pca.eval import store
from pca.plan import loopstep
from pca.plan.graph import Node
from pca.plan.run import StepInput

M30 = "qwen3-coder:30b"


def _run_pca(monkeypatch, tmp_path, *, solver_s: float, status: str = "fixed"):
    import pca.agent.bridge as bridge
    import pca.board.proxy as proxy
    import pca.board.rivals as rivals
    import pca.cli as cli
    import pca.model.client as client

    clock = {"t": 1000.0}
    monkeypatch.setattr(rivals, "time", types.SimpleNamespace(monotonic=lambda: clock["t"], time=lambda: clock["t"]))
    seen = {}

    def fake_ftp(repo, selector, propose, verifier, run_dir, **kw):
        seen["kw"] = kw
        clock["t"] += solver_s
        return types.SimpleNamespace(status=status, final_patch="--- a/x\n+++ b/x\n")

    class FakeVerifier:
        image = "img"

        def __init__(self, work):
            pass

    @contextmanager
    def fake_proxy(*a, **k):
        yield "http://proxy"

    monkeypatch.setattr(loopstep, "fix_then_plan", fake_ftp)
    monkeypatch.setattr(bridge, "ContainerVerifier", FakeVerifier)
    monkeypatch.setattr(cli, "model_propose", lambda *a, **k: (lambda *x, **y: None))
    monkeypatch.setattr(client, "OllamaClient", lambda *a, **k: None)
    monkeypatch.setattr(proxy, "LoggingProxy", fake_proxy)
    monkeypatch.setattr(proxy, "summarize", lambda p: {})
    monkeypatch.setattr(rivals, "prepare_workspace", lambda c, o: (tmp_path / "w", None, None))
    monkeypatch.setattr(rivals, "protected_patch", lambda c, p: p)
    monkeypatch.setattr(rivals, "_score", lambda c, s, p: ({"fixed": bool(p)}, {}))
    item = types.SimpleNamespace(id="insta-x", selector=["t"])
    row = rivals.run_pca(item, tmp_path, "m", tmp_path / "out", timeout_s=300)
    return row, seen["kw"]


def test_pca_run_is_handed_the_cap_as_a_deadline(monkeypatch, tmp_path):
    row, kw = _run_pca(monkeypatch, tmp_path, solver_s=120.0)
    assert kw["deadline"] == 1000.0 + 300
    assert row["fixed"] is True and row["solved"] is True and row["within_deadline"] is True


def test_a_late_fix_is_solved_but_not_within_the_deadline(monkeypatch, tmp_path):
    row, _ = _run_pca(monkeypatch, tmp_path, solver_s=497.3)
    assert row["solved"] is True and row["within_deadline"] is False and row["timed_out"] is True
    assert row["fixed"] is False  # scored timed out, as a rival's is
    assert row["wall_s"] == 497.3 and row["deadline_s"] == 300
    assert row["verifier_cpu_s"] is None and "not measured" in row["cpu_note"] and "verifier_s" in row


def test_every_board_row_producer_carries_the_clock_fields(monkeypatch, tmp_path):
    """Cross-path (invariant 7): both producers of a board row, run_pca and run_rival, build their clock
    from clock_fields; run_pca's row has every one of its keys."""
    import pca.board.rivals as rivals
    row, _ = _run_pca(monkeypatch, tmp_path, solver_s=10.0)
    keys = set(rivals.clock_fields(1.0, 300, False))
    assert keys == {"seconds", "wall_s", "deadline_s", "timeout_s", "timed_out", "within_deadline"}
    assert keys <= set(row) and "solved" in row and "image_key" in row and "version" in row
    for producer in (rivals.run_pca, rivals.run_rival):
        src = inspect.getsource(producer)
        assert "**clock_fields(seconds, timeout_s, timed_out)" in src and '"solved":' in src, producer.__name__


def test_fix_then_plan_passes_the_deadline_and_starts_no_plan_after_it(monkeypatch, tmp_path):
    seen = {}

    def fake_fix(repo, selector, propose, verifier, run_dir, **kw):
        seen.update(kw)
        (tmp_path / "run" / "state.json").write_text(json.dumps({"max_attempts": 4}))
        return types.SimpleNamespace(status="exhausted", attempts=[], best=None)

    monkeypatch.setattr(loopstep, "fix", fake_fix)
    monkeypatch.setattr(loopstep, "fix_with_plan", lambda *a, **k: (_ for _ in ()).throw(AssertionError("plan ran")))
    r = loopstep.fix_then_plan(str(tmp_path), ["t"], None, None, str(tmp_path / "run"),
                               deadline=time.monotonic() - 1)
    assert "deadline" in seen
    assert r.fallback["plan_status"] == "skipped" and "deadline" in r.fallback["plan_detail"]


def test_a_plan_node_after_the_deadline_asks_nothing(tmp_path):
    (tmp_path / "pyproject.toml").write_text("[project]\nname = 'x'\n")

    def boom(*a, **k):
        raise AssertionError("called after the deadline")

    step = loopstep.make_step(str(tmp_path), ["t"], boom, boom, deadline=time.monotonic() - 1)
    res = step(StepInput(nodes=[Node("n1", "edit", path="a.py", symbol="f", start=1, end=2)],
                         files={}, budget=2048, retry=0))
    assert res.ok is True and res.files == {} and "deadline" in res.detail


def test_loop_fix_takes_a_deadline():
    from pca.agent.loop import fix
    assert inspect.signature(fix).parameters["deadline"].default is None


@pytest.mark.parametrize(("solver_s", "within"), [(299.96, True), (300.0, False), (300.04, False)])
def test_pca_compares_the_cap_on_the_unrounded_clock(monkeypatch, tmp_path, solver_s, within):
    """H4 (design review D13): 299.96 s is within a 300 s cap although its recorded seconds read 300.0."""
    row, _ = _run_pca(monkeypatch, tmp_path, solver_s=solver_s)
    assert row["within_deadline"] is within and row["timed_out"] is (not within)
    assert row["fixed"] is within and row["seconds"] == round(solver_s, 1)


def _run_rival(monkeypatch, tmp_path, *, run_s: float):
    """run_rival with docker, git, the proxy and the scorer faked; the rival's container takes `run_s`."""
    import subprocess

    import pca.agent.env as env
    import pca.board.proxy as proxy
    import pca.board.rivals as rivals
    import pca.eval.aider_map as aider_map

    clock = {"t": 1000.0}
    monkeypatch.setattr(rivals, "time", types.SimpleNamespace(monotonic=lambda: clock["t"], time=lambda: clock["t"]))

    def fake_run(argv, **kw):
        clock["t"] += run_s
        return subprocess.CompletedProcess(argv, 0, "", "")

    @contextmanager
    def fake_proxy(*a, **k):
        yield "http://proxy"

    monkeypatch.setattr(env, "image_for", lambda checkout: ("key", "img"))
    monkeypatch.setattr(aider_map, "failure_text", lambda item, checkout: "tests/test_a.py::t\nAssertionError")
    monkeypatch.setattr(proxy, "summarize", lambda p: {})
    monkeypatch.setattr(rivals, "prepare_workspace", lambda c, o: (tmp_path / "w", tmp_path / "g", "base"))
    monkeypatch.setattr(rivals, "ensure_network", lambda: None)
    monkeypatch.setattr(rivals, "proxy_container", fake_proxy)
    monkeypatch.setattr(rivals, "rival_args", lambda *a, **k: ["run"])
    monkeypatch.setattr(rivals.subprocess, "run", fake_run)
    monkeypatch.setattr(rivals, "_tree", lambda *a: "after")
    monkeypatch.setattr(rivals, "diff_trees", lambda *a: "")
    monkeypatch.setattr(rivals, "patch_filter", lambda c: None)
    monkeypatch.setattr(rivals, "split_patch", lambda raw, f: ("--- a/x\n+++ b/x\n", []))
    monkeypatch.setattr(rivals, "protected_patch", lambda c, p: p)
    monkeypatch.setattr(rivals, "_score", lambda c, s, p: ({"fixed": True}, {}))
    rival = types.SimpleNamespace(name="goose", version="1", pin_temperature=None,
                                  launch=lambda *a: types.SimpleNamespace(env={}, forward=False, files={}))
    item = types.SimpleNamespace(id="insta-x", selector=["t"])
    return rivals.run_rival(rival, item, tmp_path, "m", tmp_path / "out", timeout_s=300)


@pytest.mark.parametrize(("run_s", "within"), [(299.96, True), (300.0, False), (300.04, False)])
def test_the_rivals_runner_compares_the_cap_on_the_unrounded_clock(monkeypatch, tmp_path, run_s, within):
    """H4 (design review D13): the rivals' rule is the same unrounded comparison as PCA's."""
    row = _run_rival(monkeypatch, tmp_path, run_s=run_s)
    assert row["within_deadline"] is within and row["timed_out"] is (not within)
    assert row["fixed"] is within and row["seconds"] == round(run_s, 1)


# ---------------------------------------------------------------- C4

def _row(item, code, **kw):
    return {"kind": "rival", "model": M30, "agent": "pca", "image_key": "i", "set": "v1", "item": item,
            "code": code, "seconds": 1.0, "fixed": True, "proxy": {}, **kw}


def test_latest_keeps_board_rows_of_two_code_versions():
    recs = [_row("b", "old"), _row("b", "new")]
    assert [r["code"] for r in store.latest(recs)] == ["old", "new"]


def test_a_cell_is_counted_from_the_newest_complete_code_version():
    """The proof's input: a@old, b@old, b@new. Only old covers both items, so old is counted and new is
    listed apart; nothing is combined."""
    recs = [_row("a", "old"), _row("b", "old"), _row("b", "new")]
    cell = lb.cells(recs, expected_items=2)[(M30, "pca")]
    assert cell["code"] == "old" and cell["items"] == 2 and cell["complete"] is True
    assert cell["older"] == [{"code": "new", "items": 1, "fixed": 1}]
    assert cell["mixed"] == []


def test_the_newest_version_wins_once_it_is_complete():
    recs = [_row("a", "old"), _row("b", "old"), _row("a", "new"), _row("b", "new", fixed=False)]
    cell = lb.cells(recs, expected_items=2)[(M30, "pca")]
    assert cell["code"] == "new" and cell["fixed"] == 1
    assert cell["older"] == [{"code": "old", "items": 2, "fixed": 2}]


def test_no_complete_version_counts_the_newest_alone():
    recs = [_row("a", "old"), _row("b", "new")]
    cell = lb.cells(recs, expected_items=2)[(M30, "pca")]
    assert cell["code"] == "new" and cell["items"] == 1 and cell["complete"] is False


def test_every_agent_cell_is_built_from_one_version():
    """Cross-path (invariant 7): PCA's column and a rival's are cut by the same rule."""
    recs = [_row("a", "old", agent=a) for a in ("pca", "goose")] + [_row("b", "new", agent=a) for a in ("pca", "goose")]
    for agent in ("pca", "goose"):
        cell = lb.cells(recs, expected_items=2)[(M30, agent)]
        assert cell["items"] == 1 and len({cell["code"], *(o["code"] for o in cell["older"])}) == 2


def _kill_row(item, code, survived):
    return {"kind": "rival-kill", "model": M30, "agent": "pca", "set": "v1", "item": item, "code": code,
            "survived": survived}


def test_the_kill_cell_reads_only_the_counted_code_version():
    """H4 (design review D12): the cell is counted from b@new, so its kill statistic is b@new's outcome,
    and a later kill outcome at b@old neither replaces it nor joins it."""
    recs = [_row("b", "new"), _kill_row("b", "new", True), _kill_row("b", "old", False)]
    cell = lb.cells(recs, expected_items=1)[(M30, "pca")]
    assert cell["code"] == "new" and cell["kill"] == "yes 1/1"


def test_a_kill_outcome_of_another_code_version_is_not_measured():
    recs = [_row("b", "new"), _kill_row("b", "old", False)]
    assert lb.cells(recs, expected_items=1)[(M30, "pca")]["kill"] == "not measured"
