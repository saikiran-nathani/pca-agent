"""The held-out gate: scored at most once, by PCA, in one marked run (PLAN 5.4)."""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[4]
_spec = importlib.util.spec_from_file_location("check_env", REPO / "scripts" / "check_env.py")
check_env = importlib.util.module_from_spec(_spec)
sys.modules["check_env"] = check_env
_spec.loader.exec_module(check_env)


def _root(tmp_path: Path, records: list[dict], held: bool = True) -> Path:
    d = tmp_path / "data" / "labelled" / "v1"
    d.mkdir(parents=True)
    if held:
        (d / "a.json").write_text(json.dumps({"id": "h1", "split": "held-out"}))
    (d / "b.json").write_text(json.dumps({"id": "d1", "split": "dev"}))
    s = tmp_path / "results" / "store"
    s.mkdir(parents=True)
    (s / "records.jsonl").write_text("".join(json.dumps(r) + "\n" for r in records))
    return tmp_path


def _model(item: str, run: str | None = "r1") -> dict:
    r = {"item": item, "kind": "model"}
    if run:
        r["held_out_run"] = run
    return r


def test_no_records_ok(tmp_path):
    res = check_env.check_held_out_scored_at_most_once(_root(tmp_path, []))
    assert res.ok
    assert "none scored yet" in res.detail


def test_one_run_ok(tmp_path):
    res = check_env.check_held_out_scored_at_most_once(
        _root(tmp_path, [_model("h1"), _model("h1")])
    )
    assert res.ok
    assert "r1" in res.detail


def test_two_runs_fail(tmp_path):
    res = check_env.check_held_out_scored_at_most_once(
        _root(tmp_path, [_model("h1", "r1"), _model("h1", "r2")])
    )
    assert not res.ok
    assert "scored 2 times" in res.detail


def test_missing_run_marker_fails(tmp_path):
    res = check_env.check_held_out_scored_at_most_once(_root(tmp_path, [_model("h1", None)]))
    assert not res.ok


def test_other_kind_fails(tmp_path):
    res = check_env.check_held_out_scored_at_most_once(
        _root(tmp_path, [{"item": "h1", "kind": "rival", "held_out_run": "r1"}])
    )
    assert not res.ok
    assert "rival" in res.detail


def test_dev_records_only_ok(tmp_path):
    res = check_env.check_held_out_scored_at_most_once(
        _root(tmp_path, [{"item": "d1", "kind": "rival"}])
    )
    assert res.ok


def test_no_held_out_items_fails(tmp_path):
    res = check_env.check_held_out_scored_at_most_once(_root(tmp_path, [], held=False))
    assert not res.ok


def test_a_module_that_fails_to_import_becomes_a_file_selector(tmp_path):
    """Seven held-out items failed at collection: junit names the module, and the selector was empty."""
    from pca.eval import labelled as L
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_cachedmethod.py").write_text("import nope\n")
    assert L._function_ids(["tests.test_cachedmethod"], str(tmp_path)) == ["tests/test_cachedmethod.py"]
    assert L._function_ids(["tests.test_missing"], str(tmp_path)) == []
