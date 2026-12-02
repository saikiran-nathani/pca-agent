"""`pca eval aider-map`: Aider's mention rules, the map parser, and the scoring plumbing.

The runner itself needs Aider's venv; these tests do not. The one test that touches a real labelled
checkout swaps Aider for a fake map, so it checks PCA's side and the parser end to end."""

from __future__ import annotations

from argparse import Namespace
from pathlib import Path
from types import SimpleNamespace

import pytest

from pca.context.spans import BYTES_PER_TOKEN, Span, estimate_tokens
from pca.eval import aider_map as A
from pca.eval import aider_runner as R
from pca.eval import labelled as L


def test_runner_counts_tokens_exactly_like_pca():
    assert R.BYTES_PER_TOKEN == BYTES_PER_TOKEN
    for text in ["", "abc", "héllo wörld ✓", "x" * 1000]:
        assert R._Model().token_count(text) == estimate_tokens(text)


REL = ["src/humanize/time.py", "src/humanize/number.py", "tests/test_time.py", "docs/number.py",
       "docs/Makefile", "scripts/run", "README"]


@pytest.mark.parametrize(("text", "found"), [
    ("see src/humanize/time.py, then", {"src/humanize/time.py"}),       # trailing comma stripped
    ("in `tests/test_time.py`", {"tests/test_time.py"}),                # backticks stripped
    ("tests/test_time.py:141: in test_naturaldelta", set()),            # pytest's ':141' stays
    ("number.py", set()),                                               # basename not unique
    ("time.py", {"src/humanize/time.py"}),                              # unique basename
    ("run the Makefile", set()),                     # basenames without '.', '_' or '-' never match
    ("see README", {"README"}),                      # ...but a word equal to the whole path does
])
def test_file_mentions_follow_aiders_rules(text, found):
    assert A.file_mentions(text, REL) == found


def test_ident_mentions_are_word_runs():
    words = A.ident_mentions("assert humanize.naturaldelta(x) == '3 years'")
    assert {"assert", "humanize", "naturaldelta", "x", "3", "years"} <= words


def _write(root: Path, rel: str, text: str) -> None:
    (root / rel).parent.mkdir(parents=True, exist_ok=True)
    (root / rel).write_text(text)


def test_parse_map_maps_rows_back_to_lines(tmp_path):
    _write(tmp_path, "a.py", "import os\n\ndef f(\n    y,\n):\n    return 1\n\nclass C:\n"
                             "    def m(self):\n        return 2\n")
    text = "\na.py:\n⋮\n│def f(\n│    y,\n⋮\n│class C:\n│    def m(self):\n⋮\n\nREADME.md\n"
    files, shown = A.parse_map(text, tmp_path)
    assert files == {"a.py", "README.md"}
    assert shown == {"a.py": {3, 4, 8, 9}}


def test_parse_map_takes_the_next_line_for_contiguous_rows(tmp_path):
    _write(tmp_path, "b.py", "def g(\n    a,\n)\ndef h(\n    b,\n)\n")
    _, shown = A.parse_map("\nb.py:\n⋮\n│def h(\n│    b,\n│)\n⋮\n", tmp_path)
    assert shown == {"b.py": {4, 5, 6}}


def test_parse_map_matches_a_row_aider_cut_at_100_characters(tmp_path):
    long = "x = '" + "a" * 140 + "'"
    _write(tmp_path, "c.py", f"import os\n{long}\n")
    row = ("│" + long)[: A.MAP_ROW_CHARS]
    _, shown = A.parse_map(f"\nc.py:\n⋮\n{row}\n⋮\n", tmp_path)
    assert shown == {"c.py": {2}}


def test_enclosing_def_finds_the_def_line_below_decorators():
    f = Span(path="m.py", kind="function", name="f", start=3, end=6,
             text="@dec\ndef f():\n    x = 1\n    return x")
    imports = Span(path="m.py", kind="imports", name="<imports>", start=1, end=1, text="import os")
    idx = SimpleNamespace(by_path={"m.py": [imports, f]})
    assert A.enclosing_def(idx, "m.py", 5) == 4
    assert A.enclosing_def(idx, "m.py", 1) is None  # import blocks are not definitions
    assert A.enclosing_def(idx, "m.py", 9) is None


def test_summarize_counts_items_complete_per_side():
    rows = [
        {"budget": 512, "hunks": 2, "defs": 2, "files": 1,
         "pca": {"line": 2, "def": 2, "file": 1, "tokens": 500},
         "aider": {"line": 0, "def": 1, "file": 1, "tokens": 480}},
        {"budget": 512, "hunks": 1, "defs": 0, "files": 1,
         "pca": {"line": 0, "def": 0, "file": 1, "tokens": 300},
         "aider": {"line": 1, "def": 0, "file": 0, "tokens": 520}},
    ]
    (s,) = A.summarize(rows, [512])
    assert s["line_full"] == {"pca": 1, "aider": 1}
    assert s["def_full"] == {"pca": 1, "aider": 0, "of": 1}
    assert s["file_full"] == {"pca": 2, "aider": 1, "of": 2}
    assert s["mean_tokens"] == {"pca": 400, "aider": 500}


def test_missing_aider_is_an_error_not_a_zero(monkeypatch, tmp_path):
    monkeypatch.setattr(A, "AIDER_PYTHON", tmp_path / "no-such-python")
    out, code = A.cmd_aider_map(Namespace(split="dev", budgets="512"), log=lambda m: None)
    assert code == 2 and "no Aider" in out["error"]


def test_score_item_end_to_end_with_a_map_that_shows_every_changed_line(tmp_path):
    items = {i.id: i for i in L.load_all(split="dev")}
    item = items.get("humanize-392aef7")
    checkout = L.checkout_path(item, L.default_root()) if item else None
    if checkout is None or not checkout.exists():
        pytest.skip("needs the labelled dev checkouts (pca eval harvest)")
    from pca.eval import recall

    changed = sorted({h.path for h in L.parse_patch(item.src_patch)})

    def fake_run(root, budget, other_files, fnames, idents):
        assert all(Path(f).is_absolute() for f in other_files)
        rows = []
        for rel in changed:
            body = (root / rel).read_text(encoding="utf-8").split("\n")
            rows.append(f"\n{rel}:\n" + "".join(f"│{line}\n" for line in body))
        return {"map": "".join(rows), "tokens": 7}

    rel_files = A._tracked(checkout)
    r = A.score_item(item, checkout, 2048, checkout, rel_files, run=fake_run)
    assert r["pca"]["line"] == recall.score(item, checkout, 2048).covered
    assert r["hunks"] > 0
    assert (r["aider"]["line"], r["aider"]["def"], r["aider"]["file"]) == (r["hunks"], r["defs"], r["files"])
    assert r["aider"]["tokens"] == 7 and r["aider"]["network_denied"] is False
