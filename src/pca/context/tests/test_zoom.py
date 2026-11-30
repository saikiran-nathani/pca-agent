import re

import pytest

from pca.agent.loop import build_prompt
from pca.context.spans import Span, build_context, estimate_tokens, index, signature_line
from pca.eval.oracle import parse_spans

BUD = 360


def _repo(tmp_path):
    body = "".join(f"    v{i} = x + {i}\n" for i in range(14))
    src = "def seed(x):\n    a = helper_a(x)\n    b = helper_b(x)\n    c = helper_c(x)\n    return a + b + c\n\n\n"
    for n in "abc":
        src += f"def helper_{n}(x):\n    \"\"\"Helper {n}.\"\"\"\n{body}    return x\n\n\n"
    (tmp_path / "m.py").write_text(src)
    return index(tmp_path), "m.py:2: AssertionError"


def _ctx(tmp_path, budget):
    idx, tb = _repo(tmp_path)
    return build_context(idx, traceback=tb, budget=budget)


def _headers(text):
    return re.findall(r"^\[\d\d\] .*$", text, re.M)


def test_signatures_listed(tmp_path, monkeypatch):
    monkeypatch.setenv("PCA_FEATURES", "")
    off = _ctx(tmp_path, BUD)
    monkeypatch.setenv("PCA_FEATURES", "zoom-signatures")
    on = _ctx(tmp_path, BUD)
    assert any(w == "budget" for _, w in on.dropped)
    assert "SIGNATURES (read-only" in on.text
    assert on.signatures
    for line in on.signatures:
        assert re.match(r"m\.py:\d+ def helper_", line)
        assert line + "\n" in on.text
    assert _headers(on.text) == _headers(off.text)


def test_feature_off(tmp_path, monkeypatch):
    monkeypatch.setenv("PCA_FEATURES", "")
    ctx = _ctx(tmp_path, BUD)
    assert "SIGNATURES" not in ctx.text
    assert ctx.signatures == []


@pytest.mark.parametrize("budget", [300, 450, 600, 900, 1200])
def test_within_budget(tmp_path, monkeypatch, budget):
    monkeypatch.setenv("PCA_FEATURES", "zoom-signatures")
    ctx = _ctx(tmp_path, budget)
    assert estimate_tokens(ctx.text) <= budget


def test_signature_line_joins():
    text = '@cache\ndef long(\n    a,\n    b,\n) -> int:\n    """Add them.\n\n    More."""\n    return a + b\n'
    span = Span("m.py", "function", "long", 1, 9, text, frozenset(), (text.index('"""'), text.index('."""') + 4))
    assert signature_line(span) == "m.py:1 def long( a, b, ) -> int: # Add them."


def test_not_mistaken_for_span(tmp_path, monkeypatch):
    monkeypatch.setenv("PCA_FEATURES", "zoom-signatures")
    ctx = _ctx(tmp_path, BUD)
    assert ctx.signatures
    got = parse_spans(build_prompt(ctx.text, "FAILING: 1 of 1", []))
    assert [(g.path, g.start, g.end) for g in got] == [(c.span.path, c.start, c.end) for c in ctx.chosen]


def test_zoom_reserves_room_for_signatures_so_they_actually_appear(tmp_path, monkeypatch):
    # Measured on dev: without a reserve the greedy packer left room for a signature in 1 attempt of 69. At a
    # budget of 300 the spans alone take 299 tokens -- no room -- unless part of the budget is kept back.
    from pca.context import spans as S
    monkeypatch.setenv("PCA_FEATURES", "")
    off = _ctx(tmp_path, 300)
    monkeypatch.setenv("PCA_FEATURES", "zoom-signatures")
    on = _ctx(tmp_path, 300)
    assert on.signatures, "the reserve must leave room for at least one signature line"
    assert sum(c.tokens for c in on.chosen) <= int(300 * (1 - S.ZOOM_RESERVE))  # spans packed into the rest
    assert estimate_tokens(on.text) <= 300 and len(on.chosen) <= len(off.chosen)
