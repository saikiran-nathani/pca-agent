"""pca eval recall over every set by the loop's two attempts; --expect; on_decision (phase 9 T1)."""

from __future__ import annotations

import argparse
import difflib
import json
import resource
import sys
from pathlib import Path

import pytest

from pca.context import spans as S
from pca.eval import labelled as L
from pca.eval import recall as R
from pca.eval import store
from pca.eval.oracle import cmd_oracle, expect_verdict, load_expect

REPO = Path(__file__).resolve().parents[4]


def write(root: Path, files: dict[str, str]) -> Path:
    for rel, text in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
    return root


def unified(path: str, before: str, after: str) -> str:
    return "".join(difflib.unified_diff(before.splitlines(keepends=True), after.splitlines(keepends=True),
                                        f"a/{path}", f"b/{path}"))


def body(name: str, n: int, last: str) -> str:
    """A function of n filler lines, then `last`: its size decides where the packer can show it."""
    return f"def {name}(x):\n" + "".join(f"    y{i} = x + {i}\n" for i in range(n)) + f"    {last}\n"


def py_item(root: Path, item_id: str, before: str, after: str, test: str, test_src: str,
            tb: str) -> tuple[L.Item, Path]:
    """An item whose checkout is root/item_id, with one failing test and a hand-written baseline failure."""
    home = write(root / item_id, {"pkg/__init__.py": "", "pkg/m.py": before, "tests/test_m.py": test_src})
    item = L.Item(id=item_id, repo="me/x", url="u", licence="MIT", commit="c" * 40, parent="p" * 40,
                  title="t", src_patch=unified("pkg/m.py", before, after), test_patch="",
                  src_files=["pkg/m.py"], test_files=["tests/test_m.py"], selector=[f"tests/test_m.py::{test}"],
                  fail_to_pass=["x"], baseline_failures=[{"test": f"tests.test_m::{test}", "kind": "failure",
                                                           "message": "AssertionError", "text": tb}])
    return item, home


def only_at_4096(root: Path, item_id: str = "big-0000001") -> tuple[L.Item, Path]:
    """big (372 lines, 2,559 tokens) is dropped for budget at 2,048 and shown whole at 4,096."""
    return py_item(root, item_id, body("big", 370, "return x - 1"), body("big", 370, "return x"), "test_big",
                   "from pkg.m import big\n\n\ndef test_big():\n    assert big(1) == 1\n",
                   "tests/test_m.py:5: in test_big\n    assert big(1) == 1\nE   AssertionError")


def halves(root: Path) -> tuple[L.Item, Path]:
    """big (1-428, 2,953 tokens) fits only at 4,096; small (431-645, 1,456 tokens) only at 2,048, because at
    4,096 big comes first (same score, earlier line) and leaves too little. The fix edits both."""
    before = body("big", 426, "return x - 1") + "\n\n" + body("small", 213, "return x - 1")
    after = body("big", 426, "return x") + "\n\n" + body("small", 213, "return x")
    return py_item(root, "halves-0000001", before, after, "test_both",
                   "from pkg.m import big, small\n\n\ndef test_both():\n    assert big(1) + small(1) == 2\n",
                   "tests/test_m.py:5: in test_both\n    assert big(1) + small(1) == 2\nE   AssertionError")


def window_only(root: Path) -> tuple[L.Item, Path]:
    """huge (1-1003) raises at line 502, the line the fix deletes. At a 46-token budget it is shown
    only as a read-only window, 502-502 (42 tokens): the part around line 502 costs 51 tokens even
    without its margin, so it does not fit, and the window, with a shorter header, does."""
    before = ("def huge(x):\n" + "".join(f"    y{i} = x + {i}\n" for i in range(500)) + "    raise ValueError(x)\n"
              + "".join(f"    z{i} = x + {i}\n" for i in range(500)) + "    return x\n")
    after = before.replace("    raise ValueError(x)\n", "")
    return py_item(root, "window-0000001", before, after, "test_huge",
                   "from pkg.m import huge\n\n\ndef test_huge():\n    assert huge(1) == 1\n",
                   "tests/test_m.py:5: in test_huge\n    assert huge(1) == 1\n"
                   "pkg/m.py:502: in huge\n    raise ValueError(x)\nE   ValueError: 1")


TS_REPO = {
    "package.json": "{}\n",
    "src/plugin/tz.js": "export default (o, c, d) => {\n  const proto = c.prototype;\n  proto.tz = function (t) {\n"
                        "    return t;\n  };\n};\n",
    "src/plugin/utc.js": "export default (o, c, d) => {\n  const proto = c.prototype;\n  proto.utc = function (t) {\n"
                         "    return t;\n  };\n};\n",
    "test/tz.test.js": "import tz from '../src/plugin/tz';\nimport utc from '../src/plugin/utc';\n\n"
                       "it('converts', () => {\n  expect(day().tz('UTC').utc()).toBe(1);\n});\n",
}


def ns(**kw) -> argparse.Namespace:
    base = {"split": "dev", "set": None, "budgets": "2048", "attempts": 1, "expect": None,
            "require_gain": False, "budget": 2048, "items": "", "feature": []}
    return argparse.Namespace(**{**base, **kw})


def decisions(rec: dict) -> list[str]:
    return [s["decision"] for s in rec["sites"]]


def test_a_fix_visible_only_at_4096_needs_the_second_attempt(tmp_path):
    item, root = only_at_4096(tmp_path)
    one = R.score(item, root, 2048, attempts=1)
    assert not one.shown and one.shown_at is None and len(one.per_attempt) == 1
    two = R.score(item, root, 2048, attempts=2)
    assert two.shown and two.shown_at == 2
    assert [p["budget"] for p in two.per_attempt] == [2048, 4096]
    assert [p["sees"] for p in two.per_attempt] == [False, True]
    for p in two.per_attempt:
        assert [s["span"] for s in p["sites"]] == ["pkg/m.py:1-372 big"]
    assert [decisions(p)[0] for p in two.per_attempt] == ["dropped: budget", "whole"]


def test_two_halves_seen_in_different_attempts_are_not_shown(tmp_path):
    item, root = halves(tmp_path)
    r = R.score(item, root, 2048, attempts=2)
    assert not r.shown
    assert [p["sees"] for p in r.per_attempt] == [False, False]
    for p in r.per_attempt:
        assert [s["span"] for s in p["sites"]] == ["pkg/m.py:1-428 big", "pkg/m.py:431-645 small"]
    assert decisions(r.per_attempt[0]) == ["dropped: budget", "whole"]
    assert decisions(r.per_attempt[1]) == ["whole", "dropped: budget"]


def test_a_fix_line_only_in_a_read_only_window_is_not_shown(tmp_path):
    item, root = window_only(tmp_path)
    r = R.score(item, root, 46, attempts=1)
    assert not r.shown
    assert [p["sees"] for p in r.per_attempt] == [False]
    for p in r.per_attempt:
        assert [s["span"] for s in p["sites"]] == ["pkg/m.py:1-1003 huge"]
        assert p["sites"][0]["decision"] == "window" and p["sites"][0]["final"] == "window"


def test_an_unseeded_first_attempt_ends_the_item(tmp_path):
    item, root = only_at_4096(tmp_path)
    item.baseline_failures = []
    r = R.score(item, root, 2048, attempts=2)
    assert not r.shown
    assert len(r.per_attempt) == 1 and r.per_attempt[0]["seeded"] is False


def test_on_decision_reports_every_candidate_in_rank_order(tmp_path):
    idx = S.index(str(write(tmp_path, TS_REPO)))
    events: list[tuple] = []
    ctx = S.build_context(idx, nodeid="test/tz.test.js::converts", budget=2048,
                          extra_seeds=[("src/plugin/utc.js", 2)], on_decision=lambda *e: events.append(e))
    assert [(e[0], e[1], e[2]) for e in events] == [
        (1, ("src/plugin/utc.js", 1), "whole"), (2, ("test/tz.test.js", 4), "whole"),
        (3, ("src/plugin/tz.js", 3), "whole"), (4, ("src/plugin/utc.js", 3), "dropped: inside a chosen span"),
        (5, ("test/tz.test.js", 1), "whole"), (6, ("src/plugin/tz.js", 1), "whole, replaced 1 contained")]
    assert events[0][3] == 0
    assert events[1][3] == events[0][4]
    assert events[2][3] == events[0][4] + events[1][4]
    assert events[3][4] is None
    assert len(events) == len(ctx.chosen) + len(ctx.dropped)


def test_on_decision_changes_nothing(tmp_path):
    idx = S.index(str(write(tmp_path, TS_REPO)))
    kw = {"nodeid": "test/tz.test.js::converts", "budget": 2048, "extra_seeds": [("src/plugin/utc.js", 2)]}
    a = S.build_context(idx, **kw)
    b = S.build_context(idx, **kw, on_decision=lambda *e: None)
    assert a.text == b.text and a.dropped == b.dropped
    assert ([(c.span.key, c.start, c.end, c.why) for c in a.chosen]
            == [(c.span.key, c.start, c.end, c.why) for c in b.chosen])


def test_expect_names_lost_ids_and_ids_with_no_row(tmp_path):
    f = tmp_path / "e.json"
    f.write_text(json.dumps({"keep": {"v1": ["a", "b", "c"]}}))
    report, failed = expect_verdict({"a"}, {"a", "b"}, f, "v1", False)
    assert failed and report["lost"] == ["b", "c"] and report["no_row"] == ["c"] and report["kept"] == 1


def test_require_gain_only_where_gains_are_keyed(tmp_path):
    f = tmp_path / "e.json"
    f.write_text(json.dumps({"keep": {"v1": ["a"], "v2-ts": ["t"], "v2-rust": ["r"]},
                             "gain": {"v2-rust": ["g1", "g2"]}}))
    assert not expect_verdict({"a"}, {"a"}, f, "v1", True)[1]
    assert not expect_verdict({"t"}, {"t"}, f, "v2-ts", True)[1]
    rep, failed = expect_verdict({"r", "g1"}, {"r", "g1", "g2"}, f, "v2-rust", True)
    assert failed and rep["unshown_gains"] == ["g2"] and rep["gained"] == ["g1"]
    assert not expect_verdict({"r", "g1"}, {"r", "g1", "g2"}, f, "v2-rust", False)[1]


def test_expect_refuses_a_set_with_no_keep_ids(tmp_path):
    f, g, h = tmp_path / "f.json", tmp_path / "g.json", tmp_path / "h.json"
    f.write_text(json.dumps({"keep": {"v1": ["a"]}}))
    g.write_text(json.dumps({"keep": {"v1": []}}))
    h.write_text(json.dumps([1, 2]))
    with pytest.raises(ValueError):
        load_expect(f, "v3")
    with pytest.raises(ValueError):
        load_expect(g, "v1")
    with pytest.raises(ValueError):
        load_expect(h, "v1")


def test_the_baseline_file_lists_todays_delivered_ids():
    path = REPO / "results" / "21-phase9-baseline.json"
    got = {s: load_expect(path, s) for s in ("v1", "v2-ts", "v2-rust")}
    assert [len(got[s][0]) for s in ("v1", "v2-ts", "v2-rust")] == [22, 8, 2]
    assert got["v2-rust"] == (["fd-ed47664", "insta-24f32aa"], ["fd-8e7a1ab", "fd-cffdbfe"])
    assert got["v1"][1] == [] and got["v2-ts"][1] == []


def test_cmd_recall_expect_exits_2_naming_what_it_does_not_show(tmp_path, monkeypatch):
    item, _ = only_at_4096(tmp_path)
    monkeypatch.setattr(L, "load_all", lambda *a, **k: [item])
    monkeypatch.setenv("PCA_LABELLED_ROOT", str(tmp_path))
    monkeypatch.setattr(store, "STORE", tmp_path / "records.jsonl")
    f = tmp_path / "e.json"
    f.write_text(json.dumps({"keep": {"v1": ["big-0000001", "ghost-0000001"]}}))
    out, code = R.cmd_recall(ns(expect=str(f), attempts=1), print)
    assert code == 2 and out["expect"]["lost"] == ["big-0000001", "ghost-0000001"]
    assert out["expect"]["no_row"] == ["ghost-0000001"]
    out, code = R.cmd_recall(ns(expect=str(f), attempts=2), print)
    assert code == 2 and out["expect"]["lost"] == ["ghost-0000001"]
    g = tmp_path / "g.json"
    g.write_text(json.dumps({"keep": {"v1": ["big-0000001"]}}))
    out, code = R.cmd_recall(ns(expect=str(g), attempts=2), print)
    assert code == 0 and out["expect"]["extra"] == []
    recs = [json.loads(line) for line in (tmp_path / "records.jsonl").read_text().splitlines()]
    assert recs and all(r["failures_from"] == R.FAILURES_FROM and r["set"] == "v1" and r["kind"] == "recall"
                        for r in recs)


def test_cmd_recall_refuses_bad_expect_use(tmp_path, monkeypatch):
    def boom(*a, **k):
        raise AssertionError("items must not load")

    monkeypatch.setattr(L, "load_all", boom)
    f = tmp_path / "e.json"
    f.write_text(json.dumps({"keep": {"v1": ["a"]}}))
    for args in (ns(require_gain=True), ns(expect=str(f), budgets="2048,4096"),
                 ns(expect=str(tmp_path / "none.json"))):
        out, code = R.cmd_recall(args, print)
        assert code == 2 and out["error"]


def test_cmd_oracle_expect_exits_2_without_a_container(tmp_path, monkeypatch):
    a, _ = only_at_4096(tmp_path / "src", "keep-0000001")
    b, _ = only_at_4096(tmp_path / "src", "keep-0000002")
    monkeypatch.setattr(L, "load_all", lambda *x, **k: [a, b])
    monkeypatch.setenv("PCA_LABELLED_ROOT", str(tmp_path / "none"))
    monkeypatch.setattr(store, "STORE", tmp_path / "records.jsonl")
    f = tmp_path / "e.json"
    f.write_text(json.dumps({"keep": {"v1": ["keep-0000001", "keep-0000002"]}}))
    out, code = cmd_oracle(ns(expect=str(f)), print)
    assert code == 2 and out["expect"]["lost"] == ["keep-0000001", "keep-0000002"]
    assert all(r["status"] == "missing checkout" for r in out["rows"])


def test_scaling_one_index_per_item_and_bounded_memory(tmp_path, monkeypatch):
    items = [py_item(tmp_path, f"gen-{i:07d}", body("f", 40, "return x - 1"), body("f", 40, "return x"),
                     "test_f", "from pkg.m import f\n\n\ndef test_f():\n    assert f(1) == 1\n",
                     "tests/test_m.py:5: in test_f\n    assert f(1) == 1\nE   AssertionError")[0]
             for i in range(22)]
    calls: list[str] = []
    real = R.index
    monkeypatch.setattr(R, "index", lambda repo, *a, **k: (calls.append(repo), real(repo, *a, **k))[1])
    monkeypatch.setattr(store, "STORE", tmp_path / "records.jsonl")
    rows, missing = R.run_items(items, tmp_path, [1024, 2048], attempts=2)
    assert missing == [] and len(rows) == 44
    assert all(r.shown and r.shown_at == 1 for r in rows)
    assert len(calls) == 22 == len(set(calls))
    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    mb = peak / (1024 * 1024) if sys.platform == "darwin" else peak / 1024
    print(f"SCALING recall items=22 index_calls={len(calls)} peak_rss_mb={mb:.0f}")
    assert mb < 500


HUGE_TEST = "from pkg.m import huge\n\n\ndef test_huge():\n    assert huge(1) == 1\n"


def huge_without(tmp_path: Path, item_id: str, drop) -> tuple[L.Item, Path]:
    """window_only's huge, with a fix that deletes the line numbers in `drop` instead of only 502."""
    base, home = window_only(tmp_path / "base")
    before = (home / "pkg/m.py").read_text()
    after = "".join(ln for n, ln in enumerate(before.splitlines(keepends=True), 1) if n not in drop)
    return py_item(tmp_path, item_id, before, after, "test_huge", HUGE_TEST,
                   base.baseline_failures[0]["text"])


def test_a_fix_site_shown_only_as_parts_is_final_parts(tmp_path):
    item, root = window_only(tmp_path)
    r = R.score(item, root, 512, attempts=1)
    assert r.shown and r.shown_at == 1
    site = r.per_attempt[0]["sites"][0]
    assert site["span"] == "pkg/m.py:1-1003 huge"
    assert site["decision"].startswith("parts: ") and site["final"] == "parts"


def test_whole_and_windowed_sites_keep_their_final(tmp_path):
    item, root = only_at_4096(tmp_path / "w")
    whole = R.score(item, root, 4096, attempts=1).per_attempt[0]["sites"][0]
    assert (whole["decision"], whole["final"]) == ("whole", "whole")
    item, root = window_only(tmp_path / "v")
    win = R.score(item, root, 46, attempts=1).per_attempt[0]["sites"][0]
    assert (win["decision"], win["final"]) == ("window", "window")


def test_a_hunk_outside_every_shown_part_is_outside_the_shown_parts(tmp_path):
    item, root = huge_without(tmp_path, "far-0000001", (100, 502))
    r = R.score(item, root, 512, attempts=1)
    assert r.missed == ["pkg/m.py:97 — outside the shown parts"]


def test_a_hunk_starting_inside_a_shown_part_is_partly_outside_them(tmp_path):
    item, root = huge_without(tmp_path, "near-0000001", range(502, 511))
    r = R.score(item, root, 512, attempts=1)
    assert r.missed == ["pkg/m.py:499 — partly outside the shown parts"]


def test_cmd_recall_expect_on_a_set_with_no_items_names_every_lost_id(tmp_path, monkeypatch):
    monkeypatch.setattr(L, "load_all", lambda *a, **k: [])
    monkeypatch.setattr(store, "STORE", tmp_path / "records.jsonl")
    f = tmp_path / "e.json"
    f.write_text(json.dumps({"keep": {"v1": ["a-0000001", "b-0000001"]}, "gain": {"v1": ["g-0000001"]}}))
    out, code = R.cmd_recall(ns(expect=str(f), require_gain=True), print)
    assert code == 2 and out["error"].endswith("; run `pca eval harvest` first")
    assert out["expect"]["lost"] == ["a-0000001", "b-0000001"]
    assert out["expect"]["unshown_gains"] == ["g-0000001"] and out["expect"]["require_gain"] is True
    assert out["expect"]["no_row"] == ["a-0000001", "b-0000001", "g-0000001"]
    out, code = R.cmd_recall(ns(expect=str(f)), print)
    assert code == 2 and out["expect"]["lost"] == ["a-0000001", "b-0000001"]
    assert out["expect"]["require_gain"] is False
    assert not (tmp_path / "records.jsonl").exists()


def test_cmd_recall_without_expect_on_an_empty_set_is_only_an_error(monkeypatch):
    monkeypatch.setattr(L, "load_all", lambda *a, **k: [])
    out, code = R.cmd_recall(ns(), print)
    assert code == 2 and set(out) == {"error"}
    assert out["error"].startswith("no dev items in ")
    assert out["error"].endswith("; run `pca eval harvest` first")
