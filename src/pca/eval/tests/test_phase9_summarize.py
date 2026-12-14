"""results/21-phase9/summarize.py prints an error row fixsites.py wrote as one line and goes on (phase 9 finding P13)."""

from __future__ import annotations

import json
import runpy
import sys
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[4] / "results/21-phase9/summarize.py"
FULL = {"set": "v1", "id": "humanize-08cf2c3", "lang": "python", "status": "fixed", "delivered_at": 1, "needs": 3,
        "new_files": [], "uncovered_needs": 0, "nodeid_resolves": True,
        "ctx_2048": {"tokens": 1742, "chosen": 9, "candidates": 9, "candidate_tokens": 1745, "seeded": True},
        "sites": [{"name": "fractional", "kind": "function", "alt_only": False, "span_lines": 67,
                   "whole_tokens": 462, "needed_spread": 6, "window_tokens": 229, "clusters": 1,
                   "cluster_window_tokens": 229, "evidence_to_fix_lines": None, "if_resolved_to_fix_lines": None,
                   "b2048": {"rank": 2, "of": 9, "outcome": "whole", "used_ahead": 331,
                             "evidence_window_covers": None},
                   "b4096": {"rank": 2, "of": 9, "outcome": "dropped: budget", "used_ahead": 331,
                             "evidence_window_covers": "1/3"}}],
        "all_needs_whole_2048": True, "all_needs_whole_4096": False, "need_whole": 462, "need_window": 229,
        "need_clusters": 229}
FULL_LINES = [
    "v1      humanize-08cf2c3  OK    needs=3 unc=0 new=0 at=1 nid=Y cand=9 candtok=1745 need W/w/c=462/229/229 "
    "recall2k/4k=Y/N",
    "   fractional                         functi L  67 tok=  462 spread=  6 win= 229 cl=1/ 229 | "
    "2k r2/9 W          ahead= 331 ev=None | 4k r2/9 x:budget   ahead= 331 ev=1/3 evd=None if=None",
]
MEASURE_ERROR = {"set": "v1", "id": "x-1", "lang": "python", "error": "no checkout"}  # fixsites.py:115-120
CRASH_ERROR = {"set": "v2-rust", "id": "ripgrep-2610", "error": "KeyError: 'a'"}  # fixsites.py:273


def summarize(tmp_path: Path, monkeypatch, capsys, rows: list[dict]) -> list[str]:
    """The lines summarize.py prints for `rows`, written as a fixsites json under tmp_path."""
    path = tmp_path / "fixsites.json"
    path.write_text(json.dumps(rows, indent=1) + "\n")
    monkeypatch.setattr(sys, "argv", [str(SCRIPT), str(path)])
    runpy.run_path(str(SCRIPT), run_name="__main__")
    return capsys.readouterr().out.splitlines()


def test_an_error_row_prints_one_line_and_the_full_row_after_it_prints(tmp_path, monkeypatch, capsys):
    out = summarize(tmp_path, monkeypatch, capsys, [MEASURE_ERROR, FULL])
    assert out == ["v1      x-1               ERROR no checkout", *FULL_LINES]


def test_both_kinds_of_error_row(tmp_path, monkeypatch, capsys):
    out = summarize(tmp_path, monkeypatch, capsys, [CRASH_ERROR, FULL, MEASURE_ERROR])
    assert out == ["v2-rust ripgrep-2610      ERROR KeyError: 'a'", *FULL_LINES,
                   "v1      x-1               ERROR no checkout"]


def test_a_full_row_prints_as_before(tmp_path, monkeypatch, capsys):
    assert summarize(tmp_path, monkeypatch, capsys, [FULL]) == FULL_LINES


def test_no_rows_print_nothing(tmp_path, monkeypatch, capsys):
    assert summarize(tmp_path, monkeypatch, capsys, []) == []
