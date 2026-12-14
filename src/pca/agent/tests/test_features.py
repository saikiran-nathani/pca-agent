"""Opt-in features: off by default, on when asked, recorded with every result -- and the ones a
measurement promoted to the default (results/13), which are always on."""

from __future__ import annotations

import io
import json
from pathlib import Path

import pytest

from pca import cli
from pca.agent import features
from pca.agent.edits import build_patch
from pca.agent.loop import build_prompt, fix
from pca.agent.tests.conftest import SELECTOR
from pca.agent.tests.test_loop import FakeVerifier, scripted
from pca.context.spans import build_context, index


@pytest.fixture(autouse=True)
def no_features(monkeypatch):
    # setenv, not delenv: delenv of an absent variable records nothing to restore, so a CLI test that
    # turned a feature on (by setting PCA_FEATURES, as the real CLI does) leaked it into later tests.
    monkeypatch.setenv("PCA_FEATURES", "")


def test_unknown_features_are_errors_not_silence(monkeypatch):
    monkeypatch.setenv("PCA_FEATURES", "advertise-create, typo-feature")
    with pytest.raises(ValueError, match="typo-feature"):
        features.active()
    monkeypatch.setenv("PCA_FEATURES", "")
    assert features.turn_on(["advertise-create"]) == ["advertise-create"] and features.enabled("advertise-create")


@pytest.mark.parametrize("name", sorted(features.PROMOTED))
def test_asking_for_a_promoted_feature_says_it_is_the_default(name):
    with pytest.raises(ValueError, match=f"'{name}' is the default since 2026-1[12]-"):
        features.turn_on([name])


@pytest.mark.parametrize("name", ["context-parts", "imports-follow", "member-uses"])
def test_the_phase_9_features_are_the_default(monkeypatch, name):
    match = f"'{name}' is the default since 2026-12-10"
    with pytest.raises(ValueError, match=match):
        features.enabled(name)
    with pytest.raises(ValueError, match=match):
        features.turn_on([name])
    monkeypatch.setenv("PCA_FEATURES", name)
    with pytest.raises(ValueError, match=match):
        features.active()
    monkeypatch.delenv("PCA_FEATURES", raising=False)
    assert features.active() == []


# -- lenient-docstring -------------------------------------------------------------------------

LONG = 'def f(x):\n    """Doc.\n\n    a\n    b\n    c\n    d\n    """\n    return x - 1\n'


def folded_ctx(tmp_path):
    (tmp_path / "m.py").write_text(LONG)
    ctx = build_context(index(str(tmp_path)), traceback="m.py:9: AssertionError")
    n = next(i for i, c in enumerate(ctx.chosen, 1) if c.span.name == "f")
    assert ctx.chosen[n - 1].elided
    return ctx, n


@pytest.mark.parametrize("rewrite", [
    "def f(x):\n    return x + 1",                                  # the docstring line dropped
    'def f(x):\n    """My own shorter doc."""\n    return x + 1',   # the docstring rewritten
])
def test_a_dropped_docstring_marker_gets_the_original_back(tmp_path, rewrite):
    ctx, n = folded_ctx(tmp_path)
    pr = build_patch(str(tmp_path), ctx.chosen, [(n, rewrite)])
    assert pr.ok, pr.detail
    assert pr.after["m.py"] == LONG.replace("x - 1", "x + 1")  # the original docstring, untouched


# -- import-seeds -------------------------------------------------------------------------------

def test_import_errors_bring_in_the_module_they_name(tmp_path):
    pkg = tmp_path / "src" / "pkg"
    pkg.mkdir(parents=True)
    (pkg / "__init__.py").write_text('"""Pkg."""\n\nfrom pkg.core import a\n\n__all__ = ["a"]\n')
    (pkg / "core.py").write_text("def a():\n    return 1\n")
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_b.py").write_text("from pkg import b\n\n\ndef test_b():\n    assert b() == 2\n")
    tb = (f"ImportError while importing test module '{tmp_path}/tests/test_b.py'.\n"
          f"tests/test_b.py:1: in <module>\n    from pkg import b\n"
          f"E   ImportError: cannot import name 'b' from 'pkg' ({tmp_path}/src/pkg/__init__.py)")

    def names():
        ctx = build_context(index(str(tmp_path)), nodeid="tests/test_b.py::test_b", traceback=tb)
        return {(c.span.path, c.span.kind): c.why for c in ctx.chosen}

    got = names()
    assert got[("src/pkg/__init__.py", "module")] == "named in an import error"  # where __all__ lives
    assert got[("src/pkg/__init__.py", "imports")] == "imports of a file being edited"


# -- advertise-create and widen-retry --------------------------------------------------------------

def test_advertise_create_is_in_the_prompt_only_when_on(monkeypatch):
    assert "CREATE" not in build_prompt("", "", [])
    monkeypatch.setenv("PCA_FEATURES", "advertise-create")
    assert "the word CREATE and the new file's" in build_prompt("", "", [])


def test_a_retry_gets_twice_the_budget(repo, baseline, tmp_path):
    run = tmp_path / "run"
    fix(repo, SELECTOR, scripted("no", "no"), FakeVerifier(baseline), str(run), budget=1024, max_attempts=2)
    budgets = [json.loads((run / f"attempt-0{i}" / "context.json").read_text())["budget"] for i in (1, 2)]
    assert budgets == [1024, 2048]


# -- the CLI and the store ---------------------------------------------------------------------------

def test_the_cli_refuses_an_unknown_feature_and_reports_the_known_ones(repo, baseline, tmp_path, monkeypatch):
    from pca.agent.tests.test_cli import FIX_ANSWER, FakeClient
    monkeypatch.setattr(cli, "RUNS_ROOT", tmp_path / "runs")
    buf = io.StringIO()
    assert cli.main(["fix", *SELECTOR, "--repo", repo, "--feature", "nope", "--json"], out=buf) == 2
    assert "unknown PCA feature" in json.loads(buf.getvalue())["error"]
    buf = io.StringIO()
    d = cli.Deps(make_client=lambda m, u: FakeClient([FIX_ANSWER]), make_verifier=lambda r: FakeVerifier(baseline))
    assert cli.main(["fix", *SELECTOR, "--repo", repo, "--feature", "advertise-create", "--json"], deps=d, out=buf) == 0
    assert json.loads(buf.getvalue())["features"] == ["advertise-create"]


def test_every_store_record_says_which_features_were_on(tmp_path, monkeypatch):
    from pca.eval import store
    monkeypatch.setenv("PCA_FEATURES", "advertise-create")
    rec = store.record("recall", "x", {"budget": 1}, tmp_path / "s.jsonl")
    assert rec["features"] == ["advertise-create"]
    assert json.loads(Path(tmp_path / "s.jsonl").read_text())["features"] == ["advertise-create"]


def test_a_missing_module_attribute_seeds_the_module_too(tmp_path):
    # humanize d7f5dc5's real failure: the test calls humanize.natural_list(...).
    pkg = tmp_path / "src" / "pkg"
    pkg.mkdir(parents=True)
    (pkg / "__init__.py").write_text('from pkg.core import a\n\n__all__ = ["a"]\n')
    (pkg / "core.py").write_text("def a():\n    return 1\n")
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_b.py").write_text("import pkg\n\n\ndef test_b():\n    assert pkg.b() == 2\n")
    tb = ("tests/test_b.py:5: in test_b\n    assert pkg.b() == 2\n"
          "E   AttributeError: module 'pkg' has no attribute 'b'. Did you mean: 'a'?")
    ctx = build_context(index(str(tmp_path)), nodeid="tests/test_b.py::test_b", traceback=tb)
    got = {(c.span.path, c.span.kind): c.why for c in ctx.chosen}
    assert got[("src/pkg/__init__.py", "imports")] == "named in an import error"


def test_the_prompt_puts_what_changes_last():
    from pca.agent.loop import Attempt
    hist = [Attempt(1, "fail", "AssertionError", [2], ["a.py"], "sha", 0, 1)]
    p1 = build_prompt("[01] a.py:1-2 f\n", "FAILING: 1 of 1", [])
    p2 = build_prompt("[01] a.py:1-2 f\n", "FAILING: 2 of 2", hist)
    assert p1.index("CODE:") < p1.index("FAILING")
    # Two attempts share everything up to the failure: the part a model server can reuse.
    shared = len(p1[: p1.index("FAILING")])
    assert p2[:shared] == p1[:shared] and shared > len(p1) // 2


def test_the_fallback_is_the_default_and_asking_for_it_says_so(monkeypatch):
    monkeypatch.setenv("PCA_FEATURES", "multi-node-fallback")
    with pytest.raises(ValueError, match="'multi-node-fallback' is the default since 2026-11-30"):
        features.active()
    monkeypatch.setenv("PCA_FEATURES", "multi-node")
    with pytest.raises(ValueError, match="is the default since"):
        features.turn_on(["multi-node-fallback"])
    assert features.active() == ["multi-node"]  # a refused request changes nothing


def test_switches_that_replace_the_same_step_are_still_refused_together(monkeypatch):
    # Both would replace the same step: with both on, one of them would measure nothing.
    monkeypatch.setattr(features, "KNOWN", {**features.KNOWN, "x-one": "", "x-two": ""})
    monkeypatch.setattr(features, "EXCLUSIVE", [("x-one", "x-two")])
    monkeypatch.setenv("PCA_FEATURES", "x-one,x-two")
    with pytest.raises(ValueError, match="x-one and x-two cannot both be on"):
        features.active()
    monkeypatch.setenv("PCA_FEATURES", "x-one")
    with pytest.raises(ValueError, match="cannot both be on"):
        features.turn_on(["x-two"])
    assert features.active() == ["x-one"]  # a refused request changes nothing
