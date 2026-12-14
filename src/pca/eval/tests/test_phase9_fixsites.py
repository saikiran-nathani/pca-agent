"""results/21-phase9/fixsites.py counts the packer's decisions as its ranked candidates, and reports a fix-site
span shown as parts as `parts` (phase 9 finding P12)."""

from __future__ import annotations

import runpy
from pathlib import Path
from types import SimpleNamespace as NS

from pca.context import spans as S

SCRIPT = Path(__file__).resolve().parents[4] / "results/21-phase9/fixsites.py"
BIG = "def f(x):\n" + "    x += 1\n" * 1600 + "    return x\n"  # 1,602 lines: shown as a part at 2,048
SMALL = "def f(x):\n    x += 1\n    return x\n"  # 3 lines: shown whole


def measure_on(tmp_path: Path, monkeypatch, src: str, line: int):
    """fixsites.measure for one Python item whose repo is m.py = `src`, failing at m.py:`line` inside `f`,
    the fix changing that line; and the on_decision events of the same context at 2,048 tokens."""
    monkeypatch.delenv("PCA_FEATURES", raising=False)
    monkeypatch.setattr(S, "Chosen", S.Chosen)  # undoes the script's module-level S.Chosen = LogChosen after the test
    measure = runpy.run_path(str(SCRIPT))["measure"]
    g = measure.__globals__
    (tmp_path / "m.py").write_text(src)
    (tmp_path / "state.json").write_text("{}")
    trace = f"m.py:{line}: in f\n    x += 1\n"
    monkeypatch.setattr(g["L"], "checkout_path", lambda *args: tmp_path)
    monkeypatch.setattr(g["L"], "default_root", lambda: tmp_path)
    monkeypatch.setitem(g, "latest_run", lambda item_id: tmp_path)
    monkeypatch.setitem(g, "_read_report", lambda path: NS(failures=[NS(test="t", text=trace)]))
    monkeypatch.setitem(g, "nodeid_from_junit", lambda *args: "")
    monkeypatch.setitem(g, "Oracle", lambda *args: NS(required=[("m.py", [line], [])], blank={"m.py": set()},
                                                       new_files={}))
    events: list[tuple] = []
    S.build_context(S.index(str(tmp_path)), traceback=trace, budget=2048, on_decision=lambda *e: events.append(e))
    return measure(NS(id="sample", lang="python"), "v1"), events


def test_a_site_shown_as_parts_is_one_candidate_and_reported_as_parts(tmp_path, monkeypatch):
    row, events = measure_on(tmp_path, monkeypatch, BIG, 150)
    assert len(events) == 1 and events[0][2].startswith("parts: 1 chosen")
    assert row["ctx_2048"]["candidates"] == len(events) == 1
    assert row["ctx_2048"]["chosen"] == 1
    site = row["sites"][0]
    assert (site["name"], site["lines"]) == ("f", [1, 1602])
    assert row["ctx_2048"]["candidate_tokens"] == site["whole_tokens"]
    b = site["b2048"]
    assert (b["rank"], b["of"], b["outcome"], b["used_ahead"], b["all_ahead"]) == (1, 1, "parts", 0, 0)
    assert row["all_needs_whole_2048"] is False


def test_a_site_shown_whole_is_one_candidate_and_reported_whole(tmp_path, monkeypatch):
    row, events = measure_on(tmp_path, monkeypatch, SMALL, 2)
    assert [e[2] for e in events] == ["whole"]
    assert row["ctx_2048"]["candidates"] == 1
    b = row["sites"][0]["b2048"]
    assert (b["rank"], b["of"], b["outcome"], b["used_ahead"]) == (1, 1, "whole", 0)
    assert row["ctx_2048"]["candidate_tokens"] == row["sites"][0]["whole_tokens"] == events[0][4]
    assert row["all_needs_whole_2048"] is True


def test_the_script_patches_chosen_only_while_a_test_runs(tmp_path, monkeypatch):
    measure_on(tmp_path, monkeypatch, SMALL, 2)
    assert S.Chosen.__name__ == "LogChosen"  # patched while the test runs
