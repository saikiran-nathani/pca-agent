"""Site recall and candidate recall, on the hand-built item -- no container, no model."""

from __future__ import annotations

import argparse
from dataclasses import replace

import pytest

from pca.eval import candidates as C
from pca.eval import labelled as L
from pca.eval import sites as SI
from pca.eval import store as S
from pca.eval.tests.test_oracle_recall import make_item_and_checkout, unified
from pca.index.project import ProjectIndex


@pytest.fixture
def item_and_checkout(tmp_path):
    return make_item_and_checkout(tmp_path)


def test_the_real_site_is_the_span_holding_the_changed_line(item_and_checkout):
    item, checkout = item_and_checkout
    sites = SI.real_sites(item, checkout)
    assert [(s.path, s.name, s.gap) for s in sites] == [("pkg/calc.py", "total", None)]


def test_a_traceback_frame_becomes_a_node_and_site_recall_is_full(item_and_checkout):
    item, checkout = item_and_checkout
    r = SI.score(item, checkout, cap=6)
    assert (r.sites, r.matched, r.missed) == (1, 1, []) and r.full and r.nodes >= 1


def test_a_new_file_is_a_site_no_plan_names_yet(item_and_checkout):
    item, checkout = item_and_checkout
    new = item.src_patch + unified("pkg/extra.py", "", "def extra():\n    return 1\n").replace(
        "--- a/pkg/extra.py", "--- /dev/null")
    r = SI.score(replace(item, src_patch=new), checkout, cap=6)
    assert r.sites == 2 and r.matched == 1 and "a new file" in r.missed[0]


def test_cmd_sites_and_cmd_candidates_summarise_and_record(item_and_checkout, tmp_path, monkeypatch):
    item, checkout = item_and_checkout
    monkeypatch.setattr(L, "load_all", lambda split=None: [item])
    monkeypatch.setattr(L, "checkout_path", lambda it, root: checkout)
    monkeypatch.setattr(S, "STORE", tmp_path / "s.jsonl")
    out, rc = SI.cmd_sites(argparse.Namespace(split="dev", caps="1,6"), lambda m: None)
    assert rc == 0 and [s["site_recall"] for s in out["summary"]] == ["1/1", "1/1"]
    out, rc = C.cmd_candidates(argparse.Namespace(split="dev", ks="1,3"), lambda m: None)
    assert rc == 0 and out["summary"][0]["recall@1"] == 1  # "Fix total()" finds total first
    kinds = [r["kind"] for r in S.load(tmp_path / "s.jsonl")]
    assert kinds.count("sites") == 2 and kinds.count("candidates") == 2


def test_a_title_that_names_nothing_in_the_code_finds_no_site(item_and_checkout, tmp_path):
    item, checkout = item_and_checkout
    pi = ProjectIndex.open(str(checkout), str(tmp_path / "i.sqlite"))
    pi.update()
    rows = C.score(replace(item, title="Update the changelog", body=""), checkout, pi, [1, 3])
    pi.close()
    assert all(r.first_hit is None and r.found_at == {"1": 0, "3": 0} for r in rows)


def test_a_change_outside_every_span_is_a_missed_site_not_a_dropped_one(tmp_path):
    # A class attribute after the first method: the class head span ends at the method (spans.py).
    code = "class K:\n    def m(self):\n        return 1\n    x = 1\n"
    (tmp_path / "pkg").mkdir()
    (tmp_path / "pkg" / "k.py").write_text(code)
    item = L.Item(id="out-0000000", repo="me/o", url="u", licence="MIT", commit="c" * 40, parent="p" * 40,
                  title="t", src_patch=unified("pkg/k.py", code, code.replace("x = 1", "x = 2")), test_patch="",
                  src_files=["pkg/k.py"], test_files=[], selector=["t.py"], fail_to_pass=[], baseline_failures=[])
    sites = SI.real_sites(item, tmp_path)
    assert len(sites) == 1 and sites[0].start == -1
    r = SI.score(item, tmp_path, cap=6)
    assert (r.sites, r.matched) == (1, 0) and "outside any span" in r.missed[0]
    assert C.site_keys(item, tmp_path) == set()  # no span, so no candidate can ever hit it


def test_the_report_keeps_every_cap_and_query_and_both_code_versions_of_a_model_run(tmp_path, monkeypatch):
    store = tmp_path / "s.jsonl"
    for cap, matched in ((3, 1), (6, 2)):
        S.record("sites", "x", {"cap": cap, "sites": 2, "matched": matched, "nodes": cap, "missed": []}, store)
    for q in ("title", "title+body"):
        S.record("candidates", "x", {"query": q, "sites": 1, "first_hit": 1, "found_at": {"1": 1}}, store)
    monkeypatch.setattr(S, "_CODE", "aaaaaaaaaaaa")
    S.record("model", "x", {"model": "m", "status": "exhausted", "attempts": 4, "seconds": 9.0}, store)
    monkeypatch.setattr(S, "_CODE", "bbbbbbbbbbbb")
    S.record("model", "x", {"model": "m", "status": "fixed", "attempts": 1, "seconds": 3.0}, store)
    text = S.render(S.load(store))
    assert "| 3 | 1 | 1/2 |" in text and "| 6 | 1 | 2/2 |" in text  # both caps, not the last one only
    assert "| title | 1 |" in text and "| title+body | 1 |" in text
    assert "`m @aaaaaa`" in text and "`m @bbbbbb`" in text  # the earlier code's run is still shown
