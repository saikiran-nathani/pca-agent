"""parse_spans reads paths and names with spaces (P5); an empty oracle run still reports --expect (P6)."""

from __future__ import annotations

import argparse
import json
from types import SimpleNamespace

from pca.context import spans as S
from pca.eval import labelled as L
from pca.eval import store
from pca.eval.oracle import cmd_oracle, parse_spans


def ns(**kw) -> argparse.Namespace:
    base = {"split": "dev", "set": None, "expect": None, "require_gain": False, "budget": 2048, "items": ""}
    return argparse.Namespace(**{**base, **kw})


def two_items(tmp_path, monkeypatch, items):
    monkeypatch.setattr(L, "load_all", lambda *x, **k: items)
    monkeypatch.setenv("PCA_LABELLED_ROOT", str(tmp_path / "none"))
    monkeypatch.setattr(store, "STORE", tmp_path / "records.jsonl")
    f = tmp_path / "e.json"
    f.write_text(json.dumps({"keep": {"v1": ["keep-0000001", "keep-0000002"]}}))
    return f


ITEMS = [SimpleNamespace(id="keep-0000001"), SimpleNamespace(id="keep-0000002")]


def test_a_rendered_path_with_a_space_parses_back():
    chunk = S._chunk("src/my module.py", 1, 2, "f", "raised here", "def f():\n    return 1\n", 1)
    got = parse_spans("CODE:\n\n" + chunk)
    assert [(s.path, s.start, s.end, s.editable) for s in got] == [("src/my module.py", 1, 2, True)]


def test_a_path_without_spaces_parses_as_before():
    chunk = S._chunk("src/m.py", 3, 5, "g", "called by f, docstring folded", "def g():\n    pass\n", 2)
    got = parse_spans("CODE:\n\n" + chunk)
    assert [(s.n, s.path, s.start, s.end, s.name, s.why) for s in got] == [
        (2, "src/m.py", 3, 5, "g", "called by f, docstring folded")]
    assert got[0].text == "def g():\n    pass"


def test_a_name_with_spaces_and_a_windowed_span():
    chunk = S._chunk("a b/c d.py", 10, 20, "impl Foo for Bar", "raised here, windowed", "x = 1\n", 3)
    (got,) = parse_spans("CODE:\n\n" + chunk)
    assert (got.path, got.start, got.end, got.name) == ("a b/c d.py", 10, 20, "impl Foo for Bar")
    assert got.why == "raised here, windowed" and not got.editable


def test_spans_with_and_without_spaces_keep_their_order():
    prompt = ("CODE:\n\n" + S._chunk("src/my module.py", 1, 2, "f", "raised here", "a = 1\n", 1)
              + S._chunk("src/m.py", 4, 9, "g", "called by f", "b = 2\n", 2))
    got = parse_spans(prompt)
    assert [(s.n, s.path, s.start, s.end) for s in got] == [
        (1, "src/my module.py", 1, 2), (2, "src/m.py", 4, 9)]


def test_expect_with_an_items_filter_that_selects_nothing(tmp_path, monkeypatch):
    f = two_items(tmp_path, monkeypatch, ITEMS)
    out, code = cmd_oracle(ns(expect=str(f), items="other-0000001"), print)
    assert code == 2
    assert out["expect"]["lost"] == ["keep-0000001", "keep-0000002"]
    assert out["expect"]["no_row"] == ["keep-0000001", "keep-0000002"]
    assert "the --items filter selected none of the 2 dev items" in out["error"]
    assert "harvest" not in out["error"]
    assert not (tmp_path / "records.jsonl").exists()


def test_expect_on_a_set_with_no_items(tmp_path, monkeypatch):
    f = two_items(tmp_path, monkeypatch, [])
    out, code = cmd_oracle(ns(expect=str(f), require_gain=True), print)
    assert code == 2
    assert out["expect"]["lost"] == ["keep-0000001", "keep-0000002"] and out["expect"]["require_gain"]
    assert out["error"].startswith("no dev items in ")
    assert out["error"].endswith("; run `pca eval harvest` first")


def test_without_expect_an_empty_selection_is_only_an_error(tmp_path, monkeypatch):
    two_items(tmp_path, monkeypatch, ITEMS)
    out, code = cmd_oracle(ns(items="other-0000001"), print)
    assert code == 2 and set(out) == {"error"}
    assert "the --items filter selected none of the 2 dev items" in out["error"]
