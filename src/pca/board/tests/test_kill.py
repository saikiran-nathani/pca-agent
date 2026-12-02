"""The kill column: argv for first and resumed runs, and the run itself with fakes (no Docker)."""

from __future__ import annotations

import contextlib
import json
import subprocess
from argparse import Namespace
from pathlib import Path

from pca.board import kill as K
from pca.board import rivals as R

PX = "http://px:8080"


def test_goose_first_names_a_session_and_resume_continues_it():
    first = K.first_argv("goose", "m", "do it", PX, 300)
    assert "--no-session" not in first and first[first.index("-n") + 1] == "pca-board"
    assert first[-1] == "do it"
    assert K.resume_argv("goose", "m", PX, 255, None) == [
        "/opt/rivals/goose", "run", "-n", "pca-board", "-r", "--no-profile", "--with-builtin",
        "developer", "--max-turns", "60", "-t", K.CONTINUE]


def test_opencode_resume_puts_c_right_after_run():
    assert K.first_argv("opencode", "m", "do it", PX, 300) == \
        R.RIVALS["opencode"].launch("m", PX, "do it", 300).argv
    argv = K.resume_argv("opencode", "m", PX, 255, None)
    assert argv[argv.index("run") + 1] == "-c" and argv[-1] == K.CONTINUE


def test_cline_resume_needs_a_session_and_gets_the_remaining_time():
    assert K.resume_argv("cline", "m", PX, 255, None) is None
    argv = K.resume_argv("cline", "m", PX, 255, "abc")
    assert argv[-3:] == ["--id", "abc", K.CONTINUE]
    assert argv[argv.index("-t") + 1] == "255"
    assert K.first_argv("cline", "m", "p", PX, 300)[-3:] == ["-t", "300", "p"]


def test_session_id():
    assert K.session_id("cline", 'x {"taskId": "abc", "n": 1}') == "abc"
    assert K.session_id("cline", "nothing here") is None


class Item:
    id = "it-1"
    selector = ("t.py::test_x",)


def _setup(monkeypatch, tmp_path, scores):
    import pca.agent.env as env
    import pca.eval.aider_map as am
    checkout = tmp_path / "co"
    checkout.mkdir()
    (checkout / "a.py").write_text("x = 1\n")
    monkeypatch.setattr(env, "image_for", lambda p: (None, "img"))
    monkeypatch.setattr(am, "failure_text", lambda item, co: "t.py::test_x\nboom")
    monkeypatch.setattr(R, "ensure_network", lambda: None)
    monkeypatch.setattr(R, "_docker", lambda *a, **k: type("P", (), {"stdout": ""})())

    @contextlib.contextmanager
    def fake_proxy(log_dir, tag, force_temperature=None):
        yield PX

    monkeypatch.setattr(R, "proxy_container", fake_proxy)
    monkeypatch.setattr(R, "score_patch", lambda co, sel, patch: scores.append(patch) or {"fixed": True})
    return checkout


def test_a_killed_rival_that_is_resumed_and_fixes_survives(monkeypatch, tmp_path):
    scores: list[str] = []
    checkout = _setup(monkeypatch, tmp_path, scores)
    calls = []

    def docker(cmd, **kw):
        calls.append((cmd, kw["timeout"]))
        if len(calls) == 1:
            raise subprocess.TimeoutExpired(cmd, kw["timeout"], output=b"started")
        (Path(next(a for a in cmd if a.endswith(":/work")).split(":")[0]) / "a.py").write_text("x = 2\n")
        return subprocess.CompletedProcess(cmd, 0, "", "")

    row = K.run_killed("goose", Item(), checkout, "m", tmp_path / "out", kill_after_s=45,
                       timeout_s=300, docker=docker)
    assert row["survived"] is True and row["fixed"] is True and row["patch_lines"] > 0
    assert [t for _, t in calls] == [45, 255]
    assert any(a.endswith(":/home/runner") for a in calls[1][0])
    assert "-n pca-board -r " in calls[1][0][-1] and "x = 2" in scores[0]
    assert json.loads((tmp_path / "out" / "row.json").read_text())["survived"] is True


def test_a_rival_that_ends_before_the_kill_proves_nothing(monkeypatch, tmp_path):
    checkout = _setup(monkeypatch, tmp_path, [])
    row = K.run_killed("goose", Item(), checkout, "m", tmp_path / "out",
                       docker=lambda cmd, **kw: subprocess.CompletedProcess(cmd, 0, "", ""))
    assert row["survived"] is None and row["reason"] == "finished before the kill"


def test_cline_without_a_session_id_cannot_be_resumed(monkeypatch, tmp_path):
    checkout = _setup(monkeypatch, tmp_path, [])

    def docker(cmd, **kw):
        raise subprocess.TimeoutExpired(cmd, 1, output=b"no id")

    row = K.run_killed("cline", Item(), checkout, "m", tmp_path / "out", docker=docker)
    assert row["survived"] is None and row["reason"] == "no session to resume"


def _kill_setup(monkeypatch, tmp_path, recs):
    from pca.eval import labelled as L
    from pca.eval import store
    items = [type("I", (), {"id": i})() for i in ("b", "a", "c", "d")]
    monkeypatch.setattr(L, "load_all", lambda split: items)
    monkeypatch.setattr(L, "checkout_path", lambda i, root: tmp_path / "co")
    monkeypatch.setattr(store, "STORE", tmp_path / "store.jsonl")
    for kind, item, payload in recs:
        store.record(kind, item, payload)
    monkeypatch.setattr("pca.cli.RUNS_ROOT", tmp_path / "runs")


def test_cmd_kill_refuses_on_battery(monkeypatch, tmp_path):
    monkeypatch.setattr(R, "on_battery", lambda: True)
    out, code = K.cmd_kill(Namespace(agents="goose", model="m"), log=lambda m: None)
    assert code == 2 and "battery" in out["error"]


def test_cmd_kill_picks_fixed_items_of_that_agent_and_model(monkeypatch, tmp_path):
    rec = lambda item, agent, model, fixed: ("rival", item, {"agent": agent, "model": model, "fixed": fixed})  # noqa: E731
    _kill_setup(monkeypatch, tmp_path, [
        rec("b", "goose", "m", True), rec("a", "goose", "m", True), rec("c", "goose", "m", True),
        rec("d", "goose", "m", False), rec("d", "opencode", "m", True), rec("a", "goose", "other", True)])
    monkeypatch.setattr(R, "on_battery", lambda: False)
    seen = []

    def fake(agent, item, checkout, model, out, *, kill_after_s, timeout_s):
        seen.append((agent, item.id, kill_after_s, timeout_s))
        return {"agent": agent, "model": model, "item": item.id, "survived": item.id == "a",
                "reason": "x"}

    monkeypatch.setattr(K, "run_killed", fake)
    logs: list[str] = []
    out, code = K.cmd_kill(Namespace(agents="goose,cline", model="m", per_agent=2, kill_after=10,
                                     timeout=60, allow_battery=False), log=logs.append)
    assert code == 0 and seen == [("goose", "a", 10, 60), ("goose", "b", 10, 60)]
    assert out["summary"] == {"goose": {"tested": 2, "survived": 1}}
    assert any("cline" in m and "skipped" in m for m in logs)
    from pca.eval import store
    kinds = [r for r in store.load() if r["kind"] == "rival-kill"]
    assert [r["item"] for r in kinds] == ["a", "b"] and "survived" in kinds[0]
