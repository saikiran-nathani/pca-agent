"""Hardening H3 (review 2026-12-12, findings B1-B5; invariant 4): one test-file rule per language, used by
every component that decides "test or source", and one candidate ranking shared by the context builder and
the fallback planner. No docker, no model, no network: fixtures in tmp_path, fake verifiers and proposers."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

import pca
import pca.lang as LANG
from pca.agent.edits import build_patch
from pca.context import spans as S
from pca.eval import recall as R
from pca.eval.oracle import parse_spans
from pca.eval.tests import test_parts_e2e as E2E
from pca.lang.typescript import TypeScriptAdapter
from pca.plan import fixplan
from pca.plan.fixplan import plan_fix
from pca.plan.loopstep import fix_with_plan
from pca.sandbox.verify import Report


@pytest.fixture(autouse=True)
def _default_features(monkeypatch):
    monkeypatch.delenv("PCA_FEATURES", raising=False)


def _write(root: Path, files: dict[str, str]) -> str:
    for rel, text in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
    return str(root)


# ---------------------------------------------------------------- B2 / invariant 4: one test-file rule
def test_no_module_outside_sandbox_and_lang_decides_test_ness_with_a_regex_of_its_own():
    """Static: outside pca.sandbox (the container side) and pca.lang (the rules themselves), no module names
    TEST_PATH. Every other component asks pca.lang.is_test_path(path, lang)."""
    root = Path(pca.__file__).parent
    scanned, offenders = 0, []
    for f in sorted(root.rglob("*.py")):
        rel = f.relative_to(root).as_posix()
        if rel.startswith(("sandbox/", "lang/")) or "/tests/" in f"/{rel}":
            continue
        scanned += 1
        if re.search(r"\bTEST_PATH\b", f.read_text()):
            offenders.append(rel)
    assert scanned > 50  # zero files scanned is not a pass
    assert offenders == []


def test_the_one_rule_is_the_adapters_rule():
    assert LANG.is_test_path("src/core.spec.ts", "typescript") and not LANG.is_test_path("src/core.ts", "typescript")
    assert LANG.is_test_path("tests/t.rs", "rust") and not LANG.is_test_path("src/lib.rs", "rust")
    assert LANG.is_test_path("tests/test_a.py", "python") and not LANG.is_test_path("src/core.spec.ts", "python")
    assert LANG.is_test_path("benches/b.rs", LANG.for_name("rust"))  # an Adapter is accepted too


VITEST = {
    "package.json": '{"name": "v", "devDependencies": {"vitest": "^1.0.0"}}\n',
    "src/core.ts": "export function add(a: number, b: number): number {\n  return a - b;\n}\n",
    "src/core.spec.ts": (
        "import { describe, it, expect } from 'vitest';\n"
        "import { add } from './core';\n"
        "\n"
        "describe('core', () => {\n"
        "  it('adds', () => {\n"
        "    expect(add(1, 2)).toBe(3);\n"
        "  });\n"
        "});\n"
    ),
}
V_ID = "src/core.spec.ts::core > adds"
V_TRACE = "AssertionError: expected -1 to be 3\n ❯ src/core.spec.ts:6:23\n"  # noqa: RUF001  (vitest prints this arrow)


def test_every_component_agrees_a_spec_file_is_not_editable(tmp_path):
    """Cross-component: the planner, the context builder, the oracle, recall and the patch builder all give
    the same answer for src/core.spec.ts (a test) and src/core.ts (source). A new component that decides
    test-ness must be added here."""
    repo = _write(tmp_path / "v", VITEST)
    idx = S.index(repo)
    assert idx.lang == "typescript"
    ctx = S.build_context(idx, nodeid=V_ID, traceback=V_TRACE, budget=2048)
    plan = plan_fix(idx, selector=[V_ID], nodeid=V_ID, traceback=V_TRACE)
    shown = parse_spans("CODE:\n\n" + ctx.text)
    n = next(i for i, c in enumerate(ctx.chosen, 1) if c.span.path == "src/core.spec.ts" and c.span.kind != "imports")
    refused = build_patch(repo, ctx.chosen, [(n, ctx.chosen[n - 1].text.replace("toBe(3)", "toBe(-1)"))])
    editable = {
        "planner": {nd.path for nd in plan.nodes if nd.kind == "edit"},
        "context": {c.span.path for c in ctx.chosen if not S.in_tests(idx, c.span.path)},
        "oracle": {s.path for s in shown if s.editable},
        "recall": set(R.visible(ctx.chosen, idx.lang)),
    }
    for component, paths in editable.items():
        assert "src/core.spec.ts" not in paths, component
        assert "src/core.ts" in paths, component
    assert {s.path for s in shown} >= {"src/core.spec.ts", "src/core.ts"}  # shown, read-only
    assert not refused.ok and "test file" in refused.detail  # the patch builder's guard is kept


# ---------------------------------------------------------------- B1: the fallback planner ranks like the context
def test_the_planner_seeds_from_the_context_ranking_on_the_rust_opts_fixture(tmp_path):
    _, root = E2E.make_item_and_checkout(tmp_path)
    plan = plan_fix(S.index(str(root)), selector=[E2E.TEST_ID], nodeid=E2E.TEST_ID, traceback=E2E.PANIC)
    edits = {(nd.path, nd.symbol) for nd in plan.nodes if nd.kind == "edit"}
    assert edits & {("src/config.rs", "construct_config"), ("src/cli.rs", "Opts")}, plan.nodes
    assert all(not p.startswith("tests/") for p, _ in edits)
    assert not any("No code site" in q for q in plan.questions)
    assert all(nd.why.startswith("ranked by the context builder") for nd in plan.nodes if nd.kind == "edit")


def test_fix_with_plan_calls_the_model_on_the_rust_opts_fixture(tmp_path):
    _, root = E2E.make_item_and_checkout(tmp_path)
    calls = []

    def propose(prompt, n):
        calls.append(n)
        return ""  # an empty answer: the node fails, the run goes on

    def verifier(patch, selector):
        return Report(status="fail", applied=True, failed=1, total=1, failures=[E2E.FAILURE])

    r = fix_with_plan(str(root), [E2E.TEST_ID], propose, verifier, str(tmp_path / "run"))
    assert r.status != "unseeded" and calls


def test_a_plan_with_its_own_sites_never_consults_the_context_ranking(tmp_path, monkeypatch):
    """Python's v1 plans are unchanged: the ranking is only the fallback when the planner's own evidence is empty."""
    repo = _write(tmp_path / "p", {
        "pyproject.toml": '[project]\nname = "p"\nversion = "0"\n',
        "calc.py": "def total(xs):\n    return sum(xs) - 1\n",
        "tests/test_calc.py": "from calc import total\n\n\ndef test_total():\n    assert total([1, 2]) == 3\n",
    })

    def boom(*a, **k):
        raise AssertionError("the context ranking was consulted")

    monkeypatch.setattr(fixplan, "build_context", boom)
    trace = 'tests/test_calc.py:5: in test_total\n    assert total([1, 2]) == 3\nE   assert 2 == 3\n'
    plan = plan_fix(S.index(repo), selector=["tests/test_calc.py::test_total"],
                    nodeid="tests/test_calc.py::test_total", traceback=trace)
    assert next((nd.path, nd.symbol) for nd in plan.nodes if nd.kind == "edit") == ("calc.py", "total")


# ---------------------------------------------------------------- B3: NodeNext `.js` specifiers
@pytest.mark.parametrize("spec, expected", [
    ("./src/config.js", ["src/config.ts", "src/config.tsx", "src/config.js"]),
    ("./src/config.jsx", ["src/config.tsx", "src/config.jsx"]),
    ("./src/config.mjs", ["src/config.mts", "src/config.mjs"]),
    ("./src/config.cjs", ["src/config.cts", "src/config.cjs"]),
    ("./src/config.ts", ["src/config.ts"]),
])
def test_a_js_specifier_offers_its_typescript_source_first(spec, expected):
    assert TypeScriptAdapter().module_files(spec) == expected


def _ts_config_repo(root: Path, spec: str) -> str:
    return _write(root, {
        "package.json": '{"name": "c", "type": "module"}\n',
        "src/config.ts": "export const settings = {\n  retries: 2,\n  verbose: false,\n};\n",
        "test/config.test.ts": (
            f"import {{ settings }} from '{spec}';\n"
            "\n"
            "it('retries three times', () => {\n"
            "  expect(settings.retries).toBe(3);\n"
            "});\n"
        ),
    })


def test_a_js_import_backed_by_a_ts_file_reaches_the_source(tmp_path):
    idx = S.index(_ts_config_repo(tmp_path / "b", "../src/config.js"))
    assert S._imported_files(idx, "test/config.test.ts") == ["src/config.ts"]
    nid = "test/config.test.ts::retries three times"
    trace = "AssertionError: expected 2 to be 3\n ❯ test/config.test.ts:4:28\n"  # noqa: RUF001
    assert "src/config.ts" in {c.span.path for c in S.build_context(idx, nodeid=nid, traceback=trace,
                                                                       budget=2048).chosen}


# ---------------------------------------------------------------- B4: Rust path calls
CARGO = '[package]\nname = "b"\nversion = "0.1.0"\n'
NORM = "pub fn normalize(s: &str) -> String {\n    s.trim().to_string()\n}\n"
RUN_TEST = "use b::run;\n\n#[test]\nfn trims() {\n    assert_eq!(run(\" x \"), \"x\");\n}\n"
R_ID, R_TRACE = "tests/t.rs::trims", "thread 'trims' panicked at tests/t.rs:5:5:\nassertion `left == right` failed\n"


def _paths_and_plan(repo: str):
    idx = S.index(repo)
    ctx = S.build_context(idx, nodeid=R_ID, traceback=R_TRACE, budget=2048)
    plan = plan_fix(idx, selector=[R_ID], nodeid=R_ID, traceback=R_TRACE)
    return ({(c.span.path, c.span.name) for c in ctx.chosen},
            {(n.path, n.symbol) for n in plan.nodes if n.kind == "edit"})


def test_a_span_short_name_drops_a_rust_module_path_and_a_class_prefix():
    assert S.Span("src/lib.rs", "function", "util::normalize", 1, 3, "").short == "normalize"
    assert S.Span("a.py", "method", "Parser.parse", 1, 3, "").short == "parse"
    assert S.Span("src/lib.rs", "method", "tests::T.it", 1, 3, "").short == "it"


def test_an_inline_module_function_reached_by_path_is_found(tmp_path):
    ctx, plan = _paths_and_plan(_write(tmp_path / "r", {
        "Cargo.toml": CARGO, "tests/t.rs": RUN_TEST,
        "src/lib.rs": ("pub mod util {\n    pub fn normalize(s: &str) -> String {\n        s.trim().to_string()\n"
                       "    }\n}\n\npub fn run(s: &str) -> String {\n    util::normalize(s)\n}\n"),
    }))
    assert ("src/lib.rs", "util::normalize") in ctx and ("src/lib.rs", "util::normalize") in plan


@pytest.mark.parametrize("home", ["src/util.rs", "src/util/mod.rs"])
def test_the_path_picks_one_of_many_same_named_functions(tmp_path, home):
    files = {"Cargo.toml": CARGO, "tests/t.rs": RUN_TEST, home: NORM,
             "src/lib.rs": "pub mod util;\npub mod a;\npub mod c;\npub mod d;\n\npub fn run(s: &str) -> String {\n"
                           "    util::normalize(s)\n}\n"}
    files.update({f"src/{m}.rs": NORM for m in ("a", "c", "d")})  # 4 > MAX_DEFS_PER_NAME same-named fns
    ctx, plan = _paths_and_plan(_write(tmp_path / "r", files))
    assert (home, "normalize") in ctx and (home, "normalize") in plan
    assert not {("src/a.rs", "normalize"), ("src/c.rs", "normalize"), ("src/d.rs", "normalize")} & (ctx | plan)


def test_an_unqualified_common_name_is_still_skipped(tmp_path):
    files = {"Cargo.toml": CARGO, "tests/t.rs": RUN_TEST, "src/util.rs": NORM,
             "src/lib.rs": "pub mod util;\npub mod a;\npub mod c;\npub mod d;\nuse util::normalize;\n\n"
                           "pub fn run(s: &str) -> String {\n    normalize(s)\n}\n"}
    files.update({f"src/{m}.rs": NORM for m in ("a", "c", "d")})
    ctx, plan = _paths_and_plan(_write(tmp_path / "r", files))
    assert not {p for p, n in ctx | plan if n == "normalize"}


# ---------------------------------------------------------------- B5: recall reports parts
def test_recall_reports_a_parent_shown_as_parts(tmp_path):
    item, root = E2E.make_item_and_checkout(tmp_path)
    rec = R.score(item, root, 2048)
    assert rec.shown and rec.missed == [] and rec.covered == rec.hunks  # the overall score is unchanged
    rows = {row["span"]: row for row in rec.per_attempt[0]["sites"]}
    config = next(r for s, r in rows.items() if s.startswith("src/config.rs:3-") and "construct_config" in s)
    opts = next(r for s, r in rows.items() if s.startswith("src/cli.rs:4-") and "Opts" in s)
    # B5: a definition shown as parts is reported on its own row (phase 9's P10/P14 format), never "not shown"
    assert config["final"] == "parts", config
    assert opts["final"] == "parts", opts
