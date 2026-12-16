"""Tests for the board leaderboard generator, on synthetic records."""

from __future__ import annotations

import itertools
import json

from pca.board import leaderboard as lb

_ts = itertools.count(1)
M7 = "qwen2.5-coder:7b"
M30 = "qwen3-coder:30b"
M15 = "qwen2.5-coder:1.5b"


def row(**kw):
    r = {
        "kind": "rival",
        "ts": f"2026-11-30T10:00:{next(_ts):02d}",
        "model": M7,
        "agent": "pca",
        "item": "a-1",
        "fixed": True,
        "seconds": 50.0,
        "timed_out": False,
        "touched_tests": [],
        "sites": 2,
        "proxy": {
            "prompt_tokens": 900,
            "completion_tokens": 100,
            "model_calls": 3,
            "tokens_missing": 0,
            "temperatures": [0.0],
        },
    }
    r.update(kw)
    return r


def toks(p, c):
    return {
        "prompt_tokens": p,
        "completion_tokens": c,
        "model_calls": 3,
        "tokens_missing": 0,
        "temperatures": [0.0],
    }


def test_newest_run_wins():
    recs = [row(fixed=False), row(fixed=True)]
    c = lb.cells(recs)[(M7, "pca")]
    assert c["fixed"] == 1
    assert c["items"] == 1


def test_tokens_per_fix_and_median():
    recs = [
        row(item="a", seconds=100.0, sites=3, proxy=toks(9000, 1000)),
        row(item="b", seconds=50.0, sites=5, proxy=toks(18000, 2000)),
        row(item="c", fixed=False, seconds=300.0, sites=9, proxy=toks(39000, 1000)),
    ]
    c = lb.cells(recs)[(M7, "pca")]
    assert c["tokens_per_fix"] == 35000
    assert c["median_fix_s"] == 75.0
    assert c["largest_fixed"] == 5


def test_crashed_row():
    crash = row(item="x", fixed=False, error="boom")
    del crash["seconds"], crash["proxy"]
    c = lb.cells([row(item="y"), crash])[(M7, "pca")]
    assert c["fixed"] == 1
    assert c["crashed"] == ["x"]
    assert c["by_item"]["x"] == "crash"


def test_offline():
    zero = toks(1, 1) | {"model_calls": 0}
    assert lb.cells([row(proxy=zero)])[(M7, "pca")]["offline"] == "no"
    assert lb.cells([row(proxy=zero), row(item="b")])[(M7, "pca")]["offline"] == "yes"


def test_headline():
    recs = [
        row(item="a", seconds=57.0, proxy=toks(20000, 6000)),
        row(item="a", agent="goose", model=M30, seconds=90.5, proxy=toks(200000, 35000)),
    ]
    text = lb.render(recs, generated="T", expected_items=1)
    assert "| pca · `qwen2.5-coder:7b` | 1/1 | 26k | 57.0 s |" in text
    assert "| goose · `qwen3-coder:30b` | 1/1 | 235k | 90.5 s |" in text
    assert text.index("pca · `") < text.index("goose · `")
    none = lb.render([row(model=M15)], generated="T")
    assert "The headline cells have not run yet." in none


def test_every_cell_ordering():
    recs = [
        row(agent="cline", model=M30),
        row(agent="pca", model=M15),
        row(agent="goose", model=M7),
    ]
    text = lb.render(recs, generated="T")
    table = text.split("## Every cell")[1].split("## Item by item")[0]
    a, b, c = table.index(f"`{M15}`"), table.index(f"`{M7}`"), table.index(f"`{M30}`")
    assert a < b < c


def test_item_matrix():
    recs = [
        row(item="i1"),
        row(item="i2", fixed=False, timed_out=True),
        row(item="i3", fixed=False),
        row(item="i4", agent="goose", model=M30),
    ]
    crash = row(item="i5", fixed=False, error="e")
    recs.append(crash)
    text = lb.render(recs, generated="T")
    m = text.split("## Item by item")[1].split("## Notes")[0]
    assert "pca @ 7b | goose @ 30b" in m
    assert "| `i1` | **fixed** | — |" in m
    assert "| `i2` | cap | — |" in m
    assert "| `i3` | no | — |" in m
    assert "| `i4` | — | **fixed** |" in m
    assert "| `i5` | crash | — |" in m


def test_notes():
    miss = toks(1, 1) | {"tokens_missing": 1}
    recs = [
        row(agent="cline", model=M30, proxy=miss, temperature_pinned=0.0),
        row(agent="opencode", item="h-aaa", fixed=False, error="x"),
        row(agent="opencode", item="h-bbb", fixed=False, error="x"),
        row(agent="goose", model=M30, touched_tests=["t.py"]),
    ]
    text = lb.render(recs, generated="T", expected_items=2)
    notes = text.split("## Notes")[1]
    assert "cline at `qwen3-coder:30b` 1." in notes
    assert "cline at `qwen3-coder:30b` to 0.0." in notes
    assert "opencode at `qwen2.5-coder:7b`: h-aaa, h-bbb." in notes
    assert "goose at `qwen3-coder:30b` 1." in notes
    assert "Incomplete cells (fewer than 2 items)" in notes
    clean = lb.render([r | {"cpu_s": 1.0} for r in _full(1)], generated="T", expected_items=1)
    assert clean.split("## Notes")[1].strip() == "- None."
    assert clean.endswith("\n")
    assert not clean.endswith("\n\n")


def test_cpu_note():
    """A blank CPU column must say it is blank: no CPU time is not zero CPU time."""
    some = [row(item="a", cpu_s=10.0), row(agent="goose", item="a")]
    notes = lb.render(some, generated="T", expected_items=1).split("## Notes")[1]
    assert (
        "- Cells with no CPU time recorded, so their CPU column is blank, not zero: "
        "goose at `qwen2.5-coder:7b`." in notes
    )
    none = [row(item="a"), row(agent="goose", item="a")]
    notes = lb.render(none, generated="T", expected_items=1).split("## Notes")[1]
    assert "blank, not zero: all 2." in notes
    every = [row(item="a", cpu_s=1.0), row(agent="goose", item="a", cpu_s=2.0)]
    notes = lb.render(every, generated="T", expected_items=1).split("## Notes")[1]
    assert "CPU time" not in notes


def test_kfmt():
    assert lb.kfmt(None) == "—"
    assert lb.kfmt(950) == "950"
    assert lb.kfmt(1500) == "2k"
    assert lb.kfmt(26000) == "26k"


def test_cmd_leaderboard(tmp_path):
    src = tmp_path / "s.jsonl"
    src.write_text("\n".join(json.dumps(r) for r in [row(item="a"), row(item="b")]) + "\n")
    out = tmp_path / "out" / "lb.md"
    logs = []
    res, code = lb.cmd_leaderboard(None, logs.append, out_path=out, store_path=src)
    assert code == 1  # eleven cells are missing
    assert out.read_text().startswith("# The board:")
    assert res["cells"] == 1
    empty = tmp_path / "e.jsonl"
    empty.write_text(json.dumps({"kind": "model", "ts": "t"}) + "\n")
    res, code = lb.cmd_leaderboard(None, logs.append, out_path=out, store_path=empty)
    assert code == 2
    assert res["error"] == "no board runs in the store: run `pca eval rivals` first"


def _full(n=22):
    return [
        row(model=m, agent=a, item=f"i{i}") for m in lb.MODELS for a in lb.AGENTS for i in range(n)
    ]


def _run(tmp_path, recs):
    src = tmp_path / "s.jsonl"
    src.write_text("\n".join(json.dumps(r) for r in recs) + "\n")
    return lb.cmd_leaderboard(None, lambda _m: None, out_path=tmp_path / "o.md", store_path=src)


def test_format_gate(tmp_path):
    res, code = _run(tmp_path, [row(item=f"i{i}") for i in range(22)])
    assert code == 1
    assert len(res["missing"]) == 11
    assert "pca at qwen2.5-coder:7b" not in res["missing"]
    assert res["missing"][0] == "pca at qwen2.5-coder:1.5b"
    res, code = _run(tmp_path, _full())
    assert (res["missing"], code) == ([], 0)


def test_cpu_column():
    recs = [row(item="a", cpu_s=10.0), row(item="b", cpu_s=20.0), row(item="c")]
    recs.append(row(item="d", agent="goose", model=M30))
    cs = lb.cells(recs)
    assert cs[(M7, "pca")]["cpu_s"] == 15.0
    assert cs[(M30, "goose")]["cpu_s"] is None
    text = lb.render(recs, generated="T")
    table = text.split("## Every cell")[1].split("## Item by item")[0]
    assert "CPU s per item" in table
    assert "| 15.0 |" in table
    assert "| — |" in table


def test_kill_column():
    kills = [
        {
            "kind": "rival-kill",
            "ts": f"t{i}",
            "agent": "goose",
            "model": M30,
            "item": f"i{i}",
            "survived": s,
        }
        for i, s in enumerate([True, False, None])
    ]
    recs = [row(agent="goose", model=M30), *kills]
    assert lb.cells(recs)[(M30, "goose")]["kill"] == "partly 1/2"
    assert lb.cells([row(agent="goose", model=M30)])[(M30, "goose")]["kill"] == "not measured"


def _lad(item, status, seconds, fixed_by, ts):
    return {
        "kind": "model",
        "ts": ts,
        "item": item,
        "status": status,
        "seconds": seconds,
        "procedure": "ladder[qwen2.5-coder:7b,qwen3-coder:30b] loop+plan-3",
        "model": M15,
        "ladder": {"tried": [], "fixed_by": fixed_by},
    }


def _cmp(item, status, seconds, ts):
    return {
        "kind": "model",
        "ts": ts,
        "item": item,
        "status": status,
        "seconds": seconds,
        "procedure": "loop+plan-3",
        "model": M30,
    }


def test_ladder_section():
    recs = [
        row(),
        _lad("a", "fixed", 40.0, M30, "t1"),
        _lad("b", "exhausted", 100.0, None, "t2"),
        _cmp("a", "fixed", 30.0, "t3"),
        _cmp("b", "exhausted", 90.0, "t4"),
    ]
    text = lb.render(recs, generated="T", expected_items=1)
    sec = text.split("## The model ladder (PLAN 5.3)")[1].split("## Notes")[0]
    assert (
        "| `ladder[qwen2.5-coder:7b,qwen3-coder:30b] loop+plan-3` from `qwen2.5-coder:1.5b` "
        "| 1/2 | 40.0 s | 70.0 s | qwen3-coder:30b 1 |"
    ) in sec
    assert "| `qwen3-coder:30b` alone | 1/2 | 30.0 s | 60.0 s | — |" in sec
    assert text.index("## Item by item") < text.index("## The model ladder")
    assert "## The model ladder" not in lb.render([row()], generated="T")


def test_cells_not_run_bullet():
    text = lb.render([row()], generated="T", expected_items=1)
    notes = text.split("## Notes")[1]
    assert "Cells not run: pca at `qwen2.5-coder:1.5b`; goose at `qwen2.5-coder:1.5b`" in notes
    assert "pca at `qwen2.5-coder:7b`;" not in notes


def test_the_ceiling_section_shows_pca_on_the_subscription_model():
    recs = [{"kind": "model", "ts": f"2026-12-01T10:00:0{i}", "item": f"i{i}", "model": "claude-cli:opus",
             "procedure": "loop+plan-3", "status": s, "seconds": sec,
             "tokens": {"prompt": 900, "completion": 100}} for i, (s, sec) in enumerate(
                 [("fixed", 10.0), ("fixed", 30.0), ("exhausted", 60.0)])]
    text = lb.render(recs, generated="now")
    assert "## The frontier ceiling" in text
    assert "| `claude-cli:opus` | 2/3 | 2k | 20.0 s | 33.3 s |" in text
    assert "## The frontier ceiling" not in lb.render([], generated="now")


def test_the_held_out_section_and_a_dev_only_ladder_comparison():
    base = {"kind": "model", "model": "qwen3-coder:30b", "procedure": "loop+plan-3", "seconds": 10.0}
    recs = [{**base, "ts": "2026-12-01T10:00:00", "item": "a-1", "status": "fixed"},
            {**base, "ts": "2026-12-01T11:00:00", "item": "a-1", "status": "exhausted"},  # newer wins
            {**base, "ts": "2026-12-01T12:00:00", "item": "mm-1", "status": "fixed", "held_out_run": "r1"},
            {**base, "ts": "2026-12-01T12:00:01", "item": "mm-2", "status": "exhausted", "held_out_run": "r1"},
            {"kind": "model", "ts": "2026-12-01T09:00:00", "item": "a-1", "model": "s",
             "procedure": "ladder[b] loop+plan-3", "status": "fixed", "seconds": 5.0,
             "ladder": {"tried": [], "fixed_by": "b"}}]
    text = lb.render(recs, generated="now")
    assert "| `qwen3-coder:30b` alone | 0/1 |" in text  # dev only, newest run per item
    assert "| mm | 1/2 | 10.0 s |" in text and "| **all** | **1/2** |" in text


def _kill(i, survived):
    return {"kind": "rival-kill", "ts": f"k{i}", "agent": "opencode", "model": M30, "item": f"i{i}",
            "survived": survived}


def test_the_kill_cell_says_no_when_nothing_survived():
    """results/leaderboard.md showed OpenCode as "yes 0/1": the cell said yes whatever the count was."""
    base = [row(agent="opencode", model=M30)]
    assert lb.cells([*base, _kill(0, False)])[(M30, "opencode")]["kill"] == "no 0/1"
    assert lb.cells([*base, _kill(0, True), _kill(1, True)])[(M30, "opencode")]["kill"] == "yes 2/2"
    assert lb.cells([*base, _kill(0, True), _kill(1, False)])[(M30, "opencode")]["kill"] == "partly 1/2"


def test_missing_cells_follow_the_sets_grid():
    """5a: v1 expects MODELS x AGENTS; a new language's set expects qwen3-coder:30b x AGENTS (PLAN 8.6)."""
    recs = [row(model=M30, agent=a, item=f"i{i}") for a in lb.AGENTS for i in range(2)]
    cs = lb.cells(recs, 2)
    assert lb.missing_cells(cs, "v2-ts") == []
    assert lb.missing_cells(cs, "v2-rust") == []
    v1 = lb.missing_cells(cs, "v1")
    assert len(v1) == 8 and "pca at qwen2.5-coder:1.5b" in v1 and "cline at qwen2.5-coder:7b" in v1
    assert lb.missing_cells(cs) == v1  # no set named: v1, as before
    assert lb.missing_cells(lb.cells(recs[:-1], 2), "v2-ts") == ["cline at qwen3-coder:30b"]  # incomplete
    notes = lb.render(recs, generated="T", expected_items=2, set_name="v2-ts").split("## Notes")[1]
    assert "Cells not run" not in notes


def test_a_cell_counts_one_code_version_and_names_images_and_older_versions_in_the_notes():
    """5c, as H4 changed it (review C4): a cell is counted from one code version (the newest complete one,
    else the newest) and the rows of other versions are listed apart, never combined. Images inside the
    counted version are still named, with their row counts."""
    recs = [
        row(model=M30, agent="goose", item="a", code="aaaa11112222", image_key="pca-node-env:1"),
        row(model=M30, agent="goose", item="b", code="bbbb33334444", image_key="pca-node-env:1"),
        row(model=M30, agent="goose", item="c", code="bbbb33334444", image_key="pca-node-env:2"),
        row(model=M30, agent="cline", item="a", code="aaaa11112222", image_key="pca-node-env:1"),
        row(model=M30, agent="cline", item="b", code="aaaa11112222"),
    ]
    cs = lb.cells(recs, 3)
    goose = cs[(M30, "goose")]
    assert goose["code"] == "bbbb33334444" and goose["items"] == 2  # no version has all three: the newest
    assert goose["older"] == [{"code": "aaaa11112222", "items": 1, "fixed": 1}]
    assert goose["mixed"] == ["image pca-node-env:1 (1), pca-node-env:2 (1)"]
    assert cs[(M30, "cline")]["mixed"] == ["image pca-node-env:1 (1), unrecorded (1)"]
    assert cs[(M30, "cline")]["older"] == []
    notes = lb.render(recs, generated="T", expected_items=3).split("## Notes")[1]
    assert ("- Cells whose rows mix images (each item's newest row counts; none is dropped): "
            "goose at `qwen3-coder:30b`: image pca-node-env:1 (1), pca-node-env:2 (1); "
            "cline at `qwen3-coder:30b`: image pca-node-env:1 (1), unrecorded (1).") in notes
    assert ("- Cells counted from one code version; the rows of other versions are listed here, never "
            "combined: goose at `qwen3-coder:30b`: bbbb33334444 counted; aaaa11112222 (1 items, 1 fixed).") in notes
    same = [row(item="a", code="c1"), row(item="b", code="c1")]  # one code, no image anywhere: no note
    assert lb.cells(same, 2)[(M7, "pca")]["mixed"] == []
    assert "mix images" not in lb.render(same, generated="T", expected_items=2)
    assert "Cells counted from one code version" not in lb.render(same, generated="T", expected_items=2)


def test_items_in_their_own_images_are_not_a_mix_but_a_stale_image_is():
    """Each item of a set may have its own dependency image, one per commit or repository (D45). Given the
    items' current keys, distinct images are no mix; a row measured in an image its item no longer has is.
    Before, every Rust cell read as mixed because its six items have six images."""
    keys = {"a": "ka", "b": "kb"}
    own = [row(model=M30, agent="goose", item="a", code="c1", image_key="pca-rust-env:ka"),
           row(model=M30, agent="goose", item="b", code="c1", image_key="pca-rust-env:kb")]
    assert lb.cells(own, 2, keys)[(M30, "goose")]["mixed"] == []
    assert lb.cells(own, 2)[(M30, "goose")]["mixed"] == ["image pca-rust-env:ka (1), pca-rust-env:kb (1)"]  # no keys: as before
    stale = [*own[:1], row(model=M30, agent="goose", item="b", code="c1", image_key="pca-rust-env:old")]
    assert lb.cells(stale, 2, keys)[(M30, "goose")]["mixed"] == [
        "image not the item's current one: b (pca-rust-env:old, now kb)"]
    notes = lb.render(stale, generated="T", expected_items=2, item_keys=keys).split("## Notes")[1]
    assert "b (pca-rust-env:old, now kb)" in notes
