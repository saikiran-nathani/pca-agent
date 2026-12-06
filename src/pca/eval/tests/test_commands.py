"""`pca eval ...` through the real CLI entry point: error paths, exit codes, text rendering."""

from __future__ import annotations

import io
import json
from argparse import Namespace

import pytest

from pca import cli
from pca.eval import commands
from pca.eval import labelled as L


def run(argv):
    buf = io.StringIO()
    code = cli.main(argv, out=buf)
    return code, buf.getvalue()


def test_recall_and_oracle_say_when_there_are_no_items(tmp_path, monkeypatch):
    monkeypatch.setattr(L, "DATA_DIR", tmp_path / "empty")
    for sub in ("recall", "oracle"):
        code, out = run(["eval", sub, "--json"])
        d = json.loads(out)
        assert code == 2 and d["eval_command"] == sub and "pca eval harvest" in d["error"]


def test_harvest_refuses_a_directory_that_is_not_a_clone(tmp_path):
    code, out = run(["eval", "harvest", "--upstream", str(tmp_path), "--repo", "a/b", "--licence", "MIT", "--json"])
    assert code == 2 and "not a git clone" in json.loads(out)["error"]


def test_report_on_an_empty_store_is_an_error_not_an_empty_report(tmp_path, monkeypatch):
    from pca.eval import store
    monkeypatch.setattr(store, "STORE", tmp_path / "none.jsonl")
    code, out = run(["eval", "report", "--json"])
    assert code == 2 and "empty" in json.loads(out)["error"]


def test_text_rendering_summarises_instead_of_dumping_rows():
    recall = {"eval_command": "recall", "split": "dev", "missed_at_largest_budget": {"dropped for budget": 2},
              "summary": [{"budget": 2048, "items": 22, "full_recall": 20, "hunk_recall": "34/40", "mean_tokens": 1528}],
              "rows": [{"huge": "x" * 500}]}
    text = commands.render(recall)
    assert "2048 tok   20/22 items · hunks 34/40" in text and "2 x dropped for budget" in text and "xxxx" not in text
    oracle = {"eval_command": "oracle", "items": 22, "delivered": 20, "by_layer": {"delivered": 20, "context: x": 2},
              "rows": [{"item": "a", "status": "exhausted", "layer": "context: x"}]}
    assert "20/22 delivered" in commands.render(oracle) and "2 x context: x" in commands.render(oracle)
    runr = {"eval_command": "run", "model": "m", "split": "dev", "items": 1, "fixed": 0,
            "rows": [{"item": "a", "status": "exhausted", "scores": ["fail:1/2", "repeat:0/0"]}]}
    assert "0/1 fixed" in commands.render(runr) and "fail:1/2 repeat:0/0" in commands.render(runr)


# Every scorer that takes --split, with the module and function `commands.handle` dispatches it to.
SCORERS = [("recall", "pca.eval.recall", "cmd_recall"), ("aider-map", "pca.eval.aider_map", "cmd_aider_map"),
           ("rivals", "pca.board.rivals", "cmd_rivals"), ("oracle", "pca.eval.oracle", "cmd_oracle"),
           ("sites", "pca.eval.sites", "cmd_sites"), ("candidates", "pca.eval.candidates", "cmd_candidates"),
           ("selection", "pca.eval.selection", "cmd_selection"), ("intent", "pca.eval.intent_bench", "cmd_intent"),
           ("pure", "pca.eval.pure_bench", "cmd_pure"), ("fim", "pca.eval.fim", "cmd_fim")]


@pytest.mark.parametrize(("sub", "module", "fn"), SCORERS)
def test_only_eval_run_scores_the_held_out_half(sub, module, fn, monkeypatch):
    """PLAN 5.4: the held-out half is scored once, by `pca eval run --held-out-once`. The guard was in
    cmd_run alone, so `pca eval recall --split held-out` scored it and check_env failed afterwards."""
    calls = []
    monkeypatch.setattr(f"{module}.{fn}", lambda a, log, *rest, **kw: (calls.append(a.split), ({}, 0))[1])
    out, code = commands.handle(Namespace(eval_command=sub, split="held-out"), lambda m: None)
    assert code == commands.EXIT_ERROR and calls == []
    assert out["error"] == (f"the held-out half is scored once, by `pca eval run --split held-out "
                            f"--held-out-once` (PLAN 5.4): `pca eval {sub}` does not score it")
    assert commands.handle(Namespace(eval_command=sub, split="dev"), lambda m: None) == ({}, 0)
    assert calls == ["dev"]


def test_run_and_harvest_still_take_the_held_out_split(monkeypatch):
    """run is the one scorer of the held-out half; harvest's --split says where new items go."""
    for name in ("cmd_run", "cmd_harvest"):
        monkeypatch.setattr(commands, name, lambda a, log, _n=name: ({"called": _n}, 0))
    assert commands.handle(Namespace(eval_command="run", split="held-out"), lambda m: None) == \
        ({"called": "cmd_run"}, 0)
    assert commands.handle(Namespace(eval_command="harvest", split="held-out"), lambda m: None) == \
        ({"called": "cmd_harvest"}, 0)
