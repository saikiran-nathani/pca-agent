"""Span selection against a small fixture repository and a REAL pytest traceback.

The traceback is produced by running pytest on the fixture, not written by hand: a hand-written
traceback tests the regex against what the author believes pytest prints, which is the thing in
question. The fixture is our own code, so running it on the host is fine.
"""

from __future__ import annotations

import os
import subprocess
import sys
import textwrap

import pytest

from pca.context.spans import build_context, frames, index, span_for_nodeid

PARSER = '''\
import re
from dataclasses import dataclass


def tokenize(text):
    return re.findall(r"[{}]|[^{}\\s]+", text)


def run(x):
    return x


@dataclass
class Parser:
    """Nested-block parser."""

    depth_limit: int = 8

    def parse(self, text):
        return self._block(iter(tokenize(text)), 0)

    def _block(self, toks, depth):
        out = []
        for t in toks:
            if t == "{":
                out.append(self._block(toks, depth + 1))
            elif t == "}":
                return out
            else:
                out.append(t)
        raise ValueError("unbalanced block at depth %d" % depth)


def unrelated_report(rows):
    total = 0
    for r in rows:
        total += r
''' + "".join(f"    total += {i}  # padding line {i}\n" for i in range(60)) + "    return total\n"

TEST = '''\
from pkg.parser import Parser


def test_nested_blocks():
    assert Parser().parse("a { b } c") == ["a", ["b"], "c"]
'''

# Three definitions of `run` elsewhere: `run` becomes too ambiguous to follow by name.
OTHERS = {f"pkg/m{i}.py": f"def run(x):\n    return {i}\n" for i in range(3)}


@pytest.fixture(scope="module")
def repo(tmp_path_factory):
    root = tmp_path_factory.mktemp("fixture_repo")
    files = {"pkg/__init__.py": "", "pkg/parser.py": PARSER, "tests/test_parser.py": TEST, **OTHERS}
    for rel, src in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(src)
    return str(root)


@pytest.fixture(scope="module")
def tb(repo):
    r = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "--tb=long", "-p", "no:cacheprovider",
         "tests/test_parser.py::test_nested_blocks"],
        cwd=repo, capture_output=True, text=True, timeout=60,
        env={**os.environ, "PYTHONPATH": repo, "PYTHONDONTWRITEBYTECODE": "1"},
    )
    assert r.returncode == 1, r.stdout + r.stderr  # the fixture must actually fail
    return r.stdout


NODE = "tests/test_parser.py::test_nested_blocks"


# -- the index ---------------------------------------------------------------------------------

def test_index_finds_every_kind_of_span(repo):
    idx = index(repo)
    names = {(s.path, s.kind, s.name) for s in idx.spans}
    assert ("pkg/parser.py", "imports", "<imports>") in names
    assert ("pkg/parser.py", "function", "tokenize") in names
    assert ("pkg/parser.py", "class", "Parser") in names
    assert ("pkg/parser.py", "method", "Parser._block") in names
    assert ("tests/test_parser.py", "function", "test_nested_blocks") in names
    assert not idx.parse_errors


def test_decorated_class_span_starts_at_the_decorator(repo):
    cls = next(s for s in index(repo).spans if s.name == "Parser" and s.kind == "class")
    assert cls.text.startswith("@dataclass") and "depth_limit" in cls.text and "def parse" not in cls.text


def test_method_text_keeps_its_indentation(repo):
    m = next(s for s in index(repo).spans if s.name == "Parser.parse")
    assert m.text.startswith("    def parse") and m.calls >= {"_block", "tokenize"}


def test_nodeid_resolves_to_the_test_function(repo):
    assert span_for_nodeid(index(repo), NODE).name == "test_nested_blocks"
    assert span_for_nodeid(index(repo), NODE + "[case-1]").name == "test_nested_blocks"


# -- seeds from a real traceback ------------------------------------------------------------------

def test_real_traceback_frames_are_found_in_order(repo, tb):
    fr = frames(tb, repo)
    paths = [p for p, _ in fr]
    assert paths[0] == "tests/test_parser.py" and paths[-1] == "pkg/parser.py"
    raising_line = PARSER.splitlines().index('        raise ValueError("unbalanced block at depth %d" % depth)') + 1
    assert fr[-1] == ("pkg/parser.py", raising_line)


def test_context_picks_the_raiser_the_test_and_the_callee(repo, tb):
    ctx = build_context(index(repo), nodeid=NODE, traceback=tb, budget=1024)
    why = {c.span.name: c.why for c in ctx.chosen}
    assert ctx.seeded
    assert why["Parser._block"] == "raised here"
    assert why["test_nested_blocks"] == "the failing test"
    # tokenize() is called ON a traceback line (`return self._block(iter(tokenize(text)), 0)`),
    # so it ranks as code on the failing path, above an ordinary callee.
    assert why["tokenize"] == "called on the failing line"
    assert "unrelated_report" not in why  # never called on the failing path


def test_ambiguous_names_are_not_followed(repo, tb):
    ctx = build_context(index(repo), nodeid=NODE, traceback=tb, budget=4096)
    assert not any(c.span.path.startswith("pkg/m") for c in ctx.chosen)


@pytest.mark.parametrize("budget", [64, 128, 256, 512, 1024, 2048])
def test_render_never_exceeds_the_budget(repo, tb, budget):
    ctx = build_context(index(repo), nodeid=NODE, traceback=tb, budget=budget)
    assert ctx.tokens <= budget


def test_tiny_budget_shows_the_raiser_as_a_part_around_the_failing_line(repo, tb):
    ctx = build_context(index(repo), nodeid=NODE, traceback=tb, budget=96)  # < the ~125-token method
    raiser = next(c for c in ctx.chosen if c.span.name == "Parser._block")
    got = (raiser.span.kind, raiser.part, raiser.truncated, raiser.start, raiser.end)
    assert got == ("part", True, False, 31, 31)
    assert "raise ValueError" in raiser.text
    assert ctx.dropped  # and what did not fit is listed


def test_render_has_headers_and_no_line_number_prefixes(repo, tb):
    ctx = build_context(index(repo), nodeid=NODE, traceback=tb, budget=1024)
    assert ctx.text.startswith("[01] pkg/parser.py:")
    body = [ln for ln in ctx.text.splitlines() if ln and not ln.startswith(("[", "```"))]
    assert not any(ln.split(maxsplit=1)[0].isdigit() for ln in body)


# -- absence is never a context ---------------------------------------------------------------------

def test_no_evidence_is_unseeded_and_empty(repo):
    ctx = build_context(index(repo), budget=1024)
    assert not ctx.seeded and ctx.text == "" and ctx.chosen == [] and ctx.detail


def test_wrong_nodeid_and_foreign_traceback_say_so(repo):
    tb = 'File "/usr/lib/python3.12/json/decoder.py", line 355, in raw_decode\n'
    ctx = build_context(index(repo), nodeid="tests/test_parser.py::test_gone", traceback=tb)
    assert not ctx.seeded
    assert "matched no span" in ctx.detail and "no traceback frame" in ctx.detail


# -- path mapping -----------------------------------------------------------------------------------

def test_scratch_copy_paths_map_back_to_the_repo(repo):
    # verify() runs tests in a copy, so its traceback paths are the copy's, not the repo's.
    tb = 'File "/tmp/pca-verify-xyz/tree/pkg/parser.py", line 30, in _block\n'
    assert frames(tb, repo) == [("pkg/parser.py", 30)]


def test_site_packages_frames_are_dropped(repo):
    tb = 'File "/x/.venv/lib/python3.12/site-packages/pkg/parser.py", line 30, in f\n'
    assert frames(tb, repo) == []


def test_index_skips_what_verify_would_not_copy(tmp_path):
    (tmp_path / ".venv" / "lib").mkdir(parents=True)
    (tmp_path / ".venv" / "lib" / "big.py").write_text("def f():\n    pass\n")
    (tmp_path / "a.py").write_text(textwrap.dedent("def g():\n    pass\n"))
    assert [s.path for s in index(str(tmp_path)).spans] == ["a.py"]


def test_a_span_containing_backticks_is_fenced_longer(tmp_path):
    from pca.context.spans import _chunk
    text = 'def f():\n    """\n        ```pycon\n        >>> f()\n        ```\n    """\n'
    out = _chunk("a.py", 1, 6, "f", "raised here", text, 1)
    assert "\n````python\n" in out and out.rstrip().endswith("````")
    assert "\n```python\n" in _chunk("a.py", 1, 2, "g", "x", "def g():\n    pass\n", 1)


# -- docstring folding and the failing-line callee (humanize #354, results/10) ------------------

LONG_DOC = '''def fractional(value):
    """Convert to a fraction.

    Line three.
    Line four.
    Line five.
    Line six.
    """
    whole = int(value)
    return str(whole)
'''

TEST_FRAC = '''from mod import fractional


def test_fractional():
    assert fractional(2.9999) == "3"
'''


def test_long_docstrings_are_folded_and_short_ones_kept(tmp_path):
    from pca.context.spans import ELIDED, elide
    (tmp_path / "mod.py").write_text(LONG_DOC + "\n\ndef short():\n    \"\"\"One line.\"\"\"\n    return 1\n")
    idx = index(str(tmp_path))
    frac = next(s for s in idx.spans if s.name == "fractional")
    short = next(s for s in idx.spans if s.name == "short")
    folded = elide(frac)
    assert ELIDED in folded and "Line four" not in folded and "whole = int(value)" in folded
    assert elide(short) is None


def test_the_function_on_the_failing_line_outranks_the_rest_and_is_folded(tmp_path):
    (tmp_path / "mod.py").write_text(LONG_DOC)
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_frac.py").write_text(TEST_FRAC)
    tb = "tests/test_frac.py:5: in test_fractional\n    assert fractional(2.9999) == \"3\"\nE   AssertionError"
    ctx = build_context(index(str(tmp_path)), nodeid="tests/test_frac.py::test_fractional", traceback=tb)
    c = next(c for c in ctx.chosen if c.span.name == "fractional")
    assert c.why == "called on the failing line, docstring folded" and c.elided


def test_an_overlay_is_indexed_instead_of_the_file(tmp_path):
    (tmp_path / "m.py").write_text("def f():\n    return 1\n")
    idx = index(str(tmp_path), overlay={"m.py": "def f():\n    return 2\n"})
    assert next(s for s in idx.spans if s.name == "f").text == "def f():\n    return 2"
    assert (tmp_path / "m.py").read_text() == "def f():\n    return 1\n"  # the file is untouched


def test_module_level_code_gets_its_own_spans(tmp_path):
    (tmp_path / "m.py").write_text(
        "from typing import TYPE_CHECKING\n\nif TYPE_CHECKING:\n    from x import Y\n\n__all__ = ['f']\n\n\n"
        "def f():\n    return 1\n\n\nLIMIT = 3\n")
    spans = [(s.kind, s.start, s.end) for s in index(str(tmp_path)).spans]
    assert ("imports", 1, 1) in spans and ("module", 3, 6) in spans and ("module", 13, 13) in spans
    assert all(k != "module" or s != 9 for k, s, _ in spans)  # the def is not swallowed


def test_a_large_failing_test_is_windowed_so_the_code_under_test_fits(tmp_path):
    # results/12: the failing test's own parametrize table took ~half the budget and pushed out the
    # function to fix. Read-only and already summarised in FAILING, it is windowed to a quarter.
    (tmp_path / "mod.py").write_text("def target(x):\n" + "".join(f"    y{i} = x + {i}\n" for i in range(40))
                                     + "    return x\n")
    rows = "".join(f"    ({i}, {i}),\n" for i in range(120))
    (tmp_path / "test_mod.py").write_text(
        "import pytest\nfrom mod import target\n\n\n@pytest.mark.parametrize('a,b', [\n" + rows
        + "])\ndef test_target(a, b):\n    assert target(a) == b + 1\n")
    tb = "test_mod.py:128: in test_target\n    assert target(a) == b + 1\nE   AssertionError"
    for budget in (1024, 2048, 4096):
        ctx = build_context(index(str(tmp_path)), nodeid="test_mod.py::test_target", traceback=tb, budget=budget)
        why = {c.span.name: c for c in ctx.chosen}
        assert "target" in why and not why["target"].truncated, budget  # the code under test, whole
        t = why["test_target"]
        assert t.tokens <= budget // 4 + 16, budget  # never more than its share of the budget
        assert t.truncated == (budget < 4096), budget  # windowed only when its full text exceeds that share
        assert "assert target(a) == b + 1" in t.text  # and always around the failing line


def test_a_file_that_exists_only_in_the_overlay_is_indexed(tmp_path):
    (tmp_path / "m.py").write_text("def f():\n    return 1\n")
    idx = index(str(tmp_path), overlay={"pkg/new.py": "def created():\n    return 2\n"})
    assert any(s.path == "pkg/new.py" and s.name == "created" for s in idx.spans)
    assert not (tmp_path / "pkg").exists()
