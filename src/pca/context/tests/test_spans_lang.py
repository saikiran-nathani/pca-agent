"""spans through the language adapter.

A Python repository indexes exactly what it did before phase 8 (checked against the frozen legacy
walk over a snapshot of PCA itself). A second, fake `toy` language proves that the adapter -- not
spans.py -- decides which files are read, how they parse, which directories are pruned, and how
node ids, traceback frames and import errors map onto the index.
"""

from __future__ import annotations

import os
import shutil
import statistics
import time
import types
from pathlib import Path

import pytest

import pca.lang as lang
from pca.context import spans as S
from pca.context.spans import (
    MAX_FILE_BYTES,
    Index,
    Span,
    _import_error_targets,
    frames,
    index,
    index_source,
    span_for_nodeid,
)
from pca.lang.base import Adapter
from pca.lang.tests.test_python_syntax import _legacy_index_source, _LegacyIndex
from pca.sandbox.verify import IGNORE

REPO = Path(__file__).resolve().parents[4]


def _write(root: Path, files: dict[str, str]) -> str:
    for rel, text in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
    return str(root)


# -- a fake second language -----------------------------------------------------------------------


def _toy_spans(path: str, src: bytes) -> tuple[list[Span], bool]:
    """`fn NAME` at a line's start is a one-line function span; `!!` anywhere is a parse error."""
    out = []
    for i, line in enumerate(src.decode().splitlines(), 1):
        if line.startswith("fn "):
            out.append(Span(path, "function", line[3:].split()[0], i, i, line))
    return out, b"!!" in src


class _Toy(Adapter):
    name = "toy"
    extensions = (".toy",)
    ignore = ("node_modules", "target")

    def syntax(self):
        return types.SimpleNamespace(spans=_toy_spans)

    def span_ref(self, nodeid):
        path, _, name = nodeid.partition("#")
        return (path, name) if name else None

    def frames(self, text, repo):
        return [(p, int(n)) for p, n in (w.split("@") for w in text.split() if "@" in w)]

    def import_error_modules(self, text):
        return [line.split()[-1] for line in text.splitlines() if line.startswith("missing ")]

    def module_files(self, dotted):
        base = dotted.replace(".", "/")
        return [f"{base}.toy", f"{base}/mod.toy"]


TOY = _Toy()


@pytest.fixture
def toy(monkeypatch):
    monkeypatch.setitem(lang.REGISTRY, "toy", TOY)
    monkeypatch.setattr(S, "for_repo", lambda repo, override=None: TOY)
    return TOY


# -- Python: exactly today's index ----------------------------------------------------------------


def _py_only(d: str, names: list[str]) -> set[str]:
    return IGNORE(d, names) | {n for n in names if os.path.isfile(os.path.join(d, n)) and not n.endswith(".py")}


def _legacy_walk(root: str) -> tuple[_LegacyIndex, list[str]]:
    """FROZEN copy of spans.index's walk as of commit 026216b, without the overlay. NEVER EDIT."""
    idx, skipped = _LegacyIndex(), []
    for dirpath, dirnames, filenames in os.walk(root):
        ignored = IGNORE(dirpath, dirnames + filenames)
        dirnames[:] = sorted(d for d in dirnames if d not in ignored)
        for fn in sorted(filenames):
            if not fn.endswith(".py") or fn in ignored:
                continue
            full = os.path.join(dirpath, fn)
            rel = os.path.relpath(full, root).replace(os.sep, "/")
            try:
                if os.path.islink(full) or os.path.getsize(full) > MAX_FILE_BYTES:
                    skipped.append(rel)
                    continue
                with open(full, "rb") as fh:
                    src = fh.read()
            except OSError:
                skipped.append(rel)
                continue
            _legacy_index_source(rel, src, idx)
    return idx, skipped


def test_python_index_matches_the_legacy_walk_over_pca_itself(tmp_path):
    # A snapshot of the repository's .py files, so files other work edits mid-test cannot differ
    # between the two walks.
    copy = tmp_path / "pca"
    shutil.copytree(REPO, copy, symlinks=True, ignore=_py_only)
    old, skipped = _legacy_walk(str(copy))
    new = index(str(copy))
    assert new.lang == "python"
    assert len({s.path for s in old.spans}) >= 100, "too few files to compare: the snapshot is wrong"
    assert new.spans == old.spans
    assert list(new.by_path) == list(dict.fromkeys(s.path for s in old.spans))
    assert new.parse_errors == old.parse_errors
    assert new.skipped == skipped


def test_index_source_on_a_bare_index_parses_python():
    idx = Index("/nowhere")
    assert idx.lang == "python"
    index_source("m.py", b"def f():\n    return 1\n", idx)
    index_source("bad.py", b"def g(:\n", idx)
    assert [s.name for s in idx.by_path["m.py"]] == ["f"]
    assert idx.parse_errors == ["bad.py"]


def test_python_walk_still_enters_target_and_skips_node_modules(tmp_path):
    body = "def f():\n    pass\n"
    repo = _write(tmp_path, {"a.py": body, "target/t.py": body, "node_modules/n.py": body})
    assert sorted(index(repo).by_path) == ["a.py", "target/t.py"]


def test_span_for_nodeid_python_strips_parameters(tmp_path):
    repo = _write(tmp_path, {"t/test_m.py": "class TestX:\n    def test_y(self):\n        assert 1\n"})
    idx = index(repo)
    assert span_for_nodeid(idx, "t/test_m.py::TestX::test_y[2-3]").name == "TestX.test_y"
    assert span_for_nodeid(idx, "t/test_m.py") is None
    assert span_for_nodeid(idx, "t/test_m.py::TestX::test_gone") is None


def test_frames_python_pairs_unchanged(tmp_path):
    tb = (
        "pkg/m.py:3: in f\n"
        "    return g()\n"
        'File "/usr/lib/python3.12/site-packages/q.py", line 2, in g\n'
        f'File "{tmp_path}/pkg/m.py", line 7, in h\n'
        "pkg/m.py:3: in f\n"
        "pkg/m.py:9: AssertionError\n"
    )
    assert frames(tb, str(tmp_path)) == [("pkg/m.py", 3), ("pkg/m.py", 7), ("pkg/m.py", 9)]


def test_import_error_targets_python(tmp_path):
    body = "def a():\n    pass\n"
    repo = _write(tmp_path, {"pkg/__init__.py": body, "pkg/mod.py": body,
                             "src/other/__init__.py": body, "unrelated.py": body})
    tb = (
        f"ImportError: cannot import name 'x' from 'pkg.mod' ({tmp_path}/pkg/mod.py)\n"
        f"ImportError: cannot import name 'z' from 'pkg.mod' ({tmp_path}/pkg/mod.py)\n"
        "ModuleNotFoundError: No module named 'pkg.missing'\n"
        "ModuleNotFoundError: No module named 'nothere.sub'\n"
        "AttributeError: module 'other' has no attribute 'y'\n"
    )
    assert _import_error_targets(tb, index(repo)) == ["pkg/mod.py", "pkg/__init__.py", "src/other/__init__.py"]


def test_spans_keeps_its_importable_names_and_drops_tree_sitter():
    names = ("BYTES_PER_TOKEN", "ELIDED", "MAX_DEFS_PER_NAME", "MAX_FILE_BYTES", "ZOOM_RESERVE",
             "Chosen", "Context", "Index", "Span", "_chunk", "_failing_line_calls",
             "_import_error_targets", "build_context", "elide", "estimate_tokens", "frames", "index",
             "index_source", "signature_line", "span_for_nodeid")
    assert [n for n in names if not hasattr(S, n)] == []
    assert "tree_sitter" not in Path(S.__file__).read_text()


# -- the toy language: the adapter decides --------------------------------------------------------


def test_toy_index_reads_only_its_sources_and_stores_its_spans(tmp_path, toy):
    repo = _write(tmp_path, {"a.toy": "fn alpha\nfn beta\n", "b.py": "def f():\n    pass\n",
                             "notes.txt": "fn nope\n", "sub/c.toy": "fn gamma\n!!\n"})
    idx = index(repo)
    assert idx.lang == "toy"
    assert sorted(idx.by_path) == ["a.toy", "sub/c.toy"]
    assert [(s.path, s.name, s.start) for s in idx.spans] == [
        ("a.toy", "alpha", 1), ("a.toy", "beta", 2), ("sub/c.toy", "gamma", 1)]
    assert idx.parse_errors == ["sub/c.toy"]


def test_toy_walk_never_enters_node_modules_or_target(tmp_path, toy, monkeypatch):
    repo = _write(tmp_path, {"a.toy": "fn alpha\n", "node_modules/pkg/x.toy": "fn hidden\n",
                             "target/debug/y.toy": "fn built\n", "src/target_list.toy": "fn kept\n"})
    real, entered = os.walk, []

    def spy(top, *a, **k):
        for t in real(top, *a, **k):
            entered.append(os.path.relpath(t[0], top))
            yield t

    monkeypatch.setattr(os, "walk", spy)
    idx = index(repo)
    assert sorted(idx.by_path) == ["a.toy", "src/target_list.toy"]
    assert sorted(entered) == [".", "src"]


def test_toy_overlay_indexes_only_its_sources(tmp_path, toy):
    repo = _write(tmp_path, {"a.toy": "fn alpha\n"})
    idx = index(repo, {"a.toy": "fn changed\n", "new.toy": "fn fresh\n", "new.py": "def f():\n    pass\n"})
    assert sorted(idx.by_path) == ["a.toy", "new.toy"]
    assert [s.name for s in idx.by_path["a.toy"]] == ["changed"]


def test_span_for_nodeid_through_the_toy_adapter(tmp_path, toy):
    idx = index(_write(tmp_path, {"a.toy": "fn alpha\nfn beta\n"}))
    assert span_for_nodeid(idx, "a.toy#beta").name == "beta"
    assert span_for_nodeid(idx, "a.toy") is None
    assert span_for_nodeid(idx, "a.toy#nope") is None
    assert span_for_nodeid(idx, "zzz.toy#alpha") is None


def test_frames_through_the_toy_adapter(tmp_path, toy):
    assert frames("a.toy@3 then lib/util.toy@1", str(tmp_path)) == [("a.toy", 3), ("lib/util.toy", 1)]


def test_import_error_targets_through_the_toy_adapter(tmp_path, toy):
    repo = _write(tmp_path, {"a.toy": "fn alpha\n", "lib/util.toy": "fn u\n"})
    text = (f"missing file {tmp_path}/a.toy\n"
            "missing module lib.util\nmissing module lib.util\nmissing module ghost\n")
    assert _import_error_targets(text, index(repo)) == ["a.toy", "lib/util.toy"]


# -- scaling: one index(repo, overlay) call is a full rebuild, linear in the files -----------------

FUNC = '''

def func_{i}_{j}(items, limit=10):
    """Return the first `limit` items that pass check_{j}."""
    out = []
    for item in items:
        if check_{j}(item) and len(out) < limit:
            out.append(transform(item, {j}))
    return out
'''

CLASS = '''

class Model{i}:
    """A model with a few methods."""

    size: int = {i}

    def load(self, path):
        with open(path) as fh:
            return fh.read()

    def run(self, rows):
        return [self.load(r) for r in rows if r]
'''


def _module(i: int) -> str:
    """About 2.2 KB: an import block, 8 functions, a class header and 2 methods (12 spans)."""
    head = "import os\nimport re\nfrom collections import defaultdict\n"
    return head + "".join(FUNC.format(i=i, j=j) for j in range(8)) + CLASS.format(i=i)


def _make_repo(root: Path, m: int) -> str:
    repo = root / f"r{m}"
    if not repo.exists():
        for i in range(m):
            d = repo / f"pkg{i // 50}"
            d.mkdir(parents=True, exist_ok=True)
            (d / f"mod{i}.py").write_text(_module(i))
    return str(repo)


def _rebuild(repo: str) -> Index:
    return index(repo, {"pkg0/mod0.py": _module(0) + "\n\ndef extra():\n    return 1\n"})


def growth(fn, make_input, n, k=8, repeats=5):
    """t(k*n) / t(n), each the median of `repeats` runs."""
    def t(m):
        data = make_input(m)
        runs = []
        for _ in range(repeats):
            start = time.perf_counter()
            fn(data)
            runs.append(time.perf_counter() - start)
        return statistics.median(runs)
    return t(k * n) / t(n)


def test_scaling_index_rebuild(tmp_path):
    ratio = growth(_rebuild, lambda m: _make_repo(tmp_path, m), n=250, k=8, repeats=3)
    print(f"SCALING index ratio={ratio:.1f}")  # the phase-end review reads this through `profile`
    assert ratio < 20  # O(files): about 8 to 10; a quadratic accident gives about 64

    repo = _make_repo(tmp_path, 2000)
    idx = _rebuild(repo)
    assert len(idx.by_path) == 2000 and len(idx.spans) == 2000 * 12 + 1
    runs = []
    for _ in range(3):
        start = time.perf_counter()
        _rebuild(repo)
        runs.append(time.perf_counter() - start)
    took = statistics.median(runs)
    print(f"SCALING index files=2000 seconds={took:.2f}")
    assert took < 2.5  # the approved budget for one rebuild at 2,000 files on the Mac


# -- T23: TS/JS context follows a seed's relative imports; Python's context is unchanged ------------

LOCALE_REPO = {
    "package.json": "{}\n",
    "src/locale/ar.js": (
        "import dayjs from 'dayjs';\n"
        "\n"
        "const locale = {\n"
        "  name: 'ar',\n"
        "  months: 'a_b'.split('_'),\n"
        "};\n"
        "\n"
        "dayjs.locale(locale, null, true);\n"
        "\n"
        "export default locale;\n"
    ),
    "test/locale/ar.test.js": (
        "import dayjs from 'dayjs';\n"
        "import '../../src/locale/ar';\n"
        "\n"
        "it('formats', () => {\n"
        "  expect(dayjs().locale('ar').format()).toBe('x');\n"
        "});\n"
    ),
}
PLUGIN_REPO = {
    "package.json": "{}\n",
    "src/plugin/tz.js": (
        "export default (o, c, d) => {\n"
        "  const proto = c.prototype;\n"
        "  proto.tz = function (t) {\n"
        "    return t;\n"
        "  };\n"
        "};\n"
    ),
    "test/tz.test.js": (
        "import tz from '../src/plugin/tz';\n"
        "\n"
        "it('converts', () => {\n"
        "  expect(day().tz('UTC')).toBe(1);\n"
        "});\n"
    ),
}
PY_REPO = {
    "pyproject.toml": "[project]\nname = 'p'\n",
    "src/p/m.py": "import os\n\nLIMIT = 3\n\n\ndef helper(x):\n    return x + LIMIT\n\n\ndef f(x):\n    return helper(x) * 2\n",
    "tests/test_m.py": "from p.m import f\n\n\ndef test_f():\n    assert f(1) == 8\n",
}
PY_CONTEXT = (
    "[01] src/p/m.py:6-7 helper  (called by f, two hops)\n```python\ndef helper(x):\n    return x + LIMIT\n```\n\n"
    "[02] src/p/m.py:10-11 f  (called by test_f)\n```python\ndef f(x):\n    return helper(x) * 2\n```\n\n"
    "[03] tests/test_m.py:1-1 <imports>  (imports of a seed file)\n```python\nfrom p.m import f\n```\n\n"
    "[04] tests/test_m.py:4-5 test_f  (the failing test)\n```python\ndef test_f():\n    assert f(1) == 8\n```\n\n"
)


def test_index_records_relative_imports_for_typescript(tmp_path):
    idx = index(_write(tmp_path, LOCALE_REPO))
    assert idx.lang == "typescript"
    assert idx.imports == {"test/locale/ar.test.js": ("../../src/locale/ar",)}


def test_context_offers_module_code_of_a_file_a_seed_imports(tmp_path):
    idx = index(_write(tmp_path, LOCALE_REPO))
    ctx = S.build_context(idx, nodeid="test/locale/ar.test.js::formats", budget=2048)
    got = [(c.span.path, c.span.kind, c.start, c.end, c.why) for c in ctx.chosen]
    assert ("src/locale/ar.js", "module", 3, 10, "module code of a file a seed imports") in got


def test_context_shows_a_containing_span_instead_of_the_span_inside_it(tmp_path):
    idx = index(_write(tmp_path, PLUGIN_REPO))
    assert [(s.kind, s.name, s.start, s.end) for s in idx.by_path["src/plugin/tz.js"]] == [
        ("module", "<module>", 1, 6), ("method", "proto.tz", 3, 5)]
    ctx = S.build_context(idx, nodeid="test/tz.test.js::converts", budget=2048)
    plugin = [(c.span.name, c.start, c.end) for c in ctx.chosen if c.span.path == "src/plugin/tz.js"]
    assert plugin == [("<module>", 1, 6)]
    assert ("src/plugin/tz.js:3-5 proto.tz", "inside a chosen span") in ctx.dropped


def test_python_context_is_unchanged(tmp_path):
    idx = index(_write(tmp_path, PY_REPO))
    assert idx.lang == "python"
    assert idx.imports == {}
    ctx = S.build_context(idx, nodeid="tests/test_m.py::test_f", budget=1024)
    assert ctx.text == PY_CONTEXT
    assert ctx.dropped == []


# -- T23: the code fence follows the index's language ------------------------------------------------

RUST_REPO = {
    "Cargo.toml": "[package]\nname = \"r\"\nversion = \"0.1.0\"\n",
    "src/lib.rs": "pub fn add(a: i32, b: i32) -> i32 {\n    a + b\n}\n",
}


def test_fence_for():
    assert [S.fence_for(n) for n in ("python", "typescript", "rust", "cobol")] == ["python", "ts", "rust", "python"]


def test_typescript_context_is_fenced_ts(tmp_path):
    idx = index(_write(tmp_path, LOCALE_REPO))
    ctx = S.build_context(idx, nodeid="test/locale/ar.test.js::formats", budget=2048)
    assert "\n```ts\n" in ctx.text
    assert "```python" not in ctx.text


def test_rust_context_is_fenced_rust(tmp_path):
    idx = index(_write(tmp_path, RUST_REPO))
    assert idx.lang == "rust"
    ctx = S.build_context(idx, extra_seeds=[("src/lib.rs", 2)], budget=1024)
    assert "\n```rust\npub fn add(a: i32, b: i32) -> i32 {\n" in ctx.text
    assert "```python" not in ctx.text


# -- T23-context-2: module code ranks by need; aliases are names; one fence table ---------------------

CALLED_REPO = {
    "package.json": "{}\n",
    "src/a.ts": (
        "import { g } from './b';\n"
        "\n"
        "const TABLE = { one: 1, two: 2 };\n"
        "\n"
        "export function f(x: number): number {\n"
        "  return g(x) + TABLE.one;\n"
        "}\n"
    ),
    "src/b.ts": "export function g(x: number): number {\n  return x * 2;\n}\n",
    "test/a.test.ts": (
        "import { f } from '../src/a';\n"
        "\n"
        "it('doubles', () => {\n"
        "  expect(f(1)).toBe(3);\n"
        "});\n"
    ),
}
ALIAS_REPO = {
    "package.json": "{}\n",
    "src/index.js": (
        "const wrapper = (date, instance) => {\n"
        "  return make(date, instance);\n"
        "};\n"
        "\n"
        "const Utils = {};\n"
        "Utils.w = wrapper;\n"
        "Utils.n = notAFunction;\n"
        "\n"
        "export default Utils;\n"
    ),
    "test/w.test.js": (
        "import Utils from '../src/index';\n"
        "\n"
        "it('wraps', () => {\n"
        "  expect(Utils.w(1, 2)).toBe(1);\n"
        "});\n"
    ),
}
PY_MODULE_REPO = {
    "pyproject.toml": "[project]\nname = 'p'\n",
    "src/p/m.py": "LIMIT = 3\n\n\ndef helper(x):\n    return x + LIMIT\n\n\ndef f(x):\n    return helper(x) * 2\n\n\nf.alias = helper\n",
    "tests/test_m.py": "from p.m import f\n\n\ndef test_f():\n    assert f(1) == 8\n",
}


def _scores(ctx) -> list[tuple[str, str, int, str]]:
    return [(c.span.path, c.span.name, c.score, c.why) for c in ctx.chosen]


def test_module_code_of_an_imported_file_whose_function_a_seed_calls_ranks_below_two_hops(tmp_path):
    idx = index(_write(tmp_path, CALLED_REPO))
    ctx = S.build_context(idx, nodeid="test/a.test.ts::doubles", budget=2048)
    got = _scores(ctx)
    assert ("src/a.ts", "f", S.S_CALLEE, "called by doubles") in got
    assert ("src/b.ts", "g", S.S_CALLEE2, "called by f, two hops") in got
    assert ("src/a.ts", "<module>", S.S_CALLEE2 - 5, "module code of a file a seed imports") in got


def test_module_code_of_a_seed_file_whose_function_a_seed_calls_ranks_below_two_hops(tmp_path):
    idx = index(_write(tmp_path, CALLED_REPO))
    ctx = S.build_context(idx, nodeid="test/a.test.ts::doubles", extra_seeds=[("src/a.ts", 6)], budget=2048)
    assert ("src/a.ts", "<module>", S.S_CALLEE2 - 5, "module code of a seed file") in _scores(ctx)


def test_module_code_of_a_data_file_a_seed_imports_keeps_its_score(tmp_path):
    idx = index(_write(tmp_path, LOCALE_REPO))
    ctx = S.build_context(idx, nodeid="test/locale/ar.test.js::formats", budget=2048)
    assert ("src/locale/ar.js", "<module>", S.S_HEADER - 5, "module code of a file a seed imports") in _scores(ctx)


def test_python_module_code_of_a_seed_file_keeps_its_score(tmp_path):
    idx = index(_write(tmp_path, PY_MODULE_REPO))
    ctx = S.build_context(idx, nodeid="tests/test_m.py::test_f", extra_seeds=[("src/p/m.py", 9)], budget=1024)
    assert ("src/p/m.py", "<module>", S.S_HEADER - 5, "module code of a seed file") in _scores(ctx)
    assert "alias" not in idx.by_name


def test_index_finds_a_function_under_its_alias(tmp_path):
    idx = index(_write(tmp_path, ALIAS_REPO))
    wrapper = idx.by_name["wrapper"]
    assert [(s.path, s.kind, s.name, s.start, s.end) for s in wrapper] == [("src/index.js", "function", "wrapper", 1, 3)]
    assert idx.by_name["w"] == wrapper
    assert "n" not in idx.by_name
    assert [s.kind for s in idx.spans if s.path == "src/index.js"].count("function") == 1


def test_context_follows_a_call_through_an_alias(tmp_path):
    idx = index(_write(tmp_path, ALIAS_REPO))
    ctx = S.build_context(idx, nodeid="test/w.test.js::wraps", budget=2048)
    assert ("src/index.js", "wrapper", S.S_CALLEE, "called by wraps") in _scores(ctx)


def test_edits_uses_the_fence_table_of_spans():
    from pca.agent import edits

    assert edits.fence_for is S.fence_for
    assert not hasattr(edits, "FENCE_TAGS")
    assert [S.fence_for(types.SimpleNamespace(name=n)) for n in ("python", "typescript", "rust", "go")] == [
        "python", "ts", "rust", "python"]


# -- T24-context: a binary driven from tests/, the strings a test passes, a cut raise site -----------

BIN_REPO = {
    "Cargo.toml": "[package]\nname = \"b\"\nversion = \"0.1.0\"\n",
    "src/main.rs": (
        "mod cli;\n"
        "mod walk;\n"
        "\n"
        "use crate::cli::Opts;\n"
        "\n"
        "fn main() {\n"
        "    let code = run();\n"
        "    std::process::exit(code);\n"
        "}\n"
        "\n"
        "fn run() -> i32 {\n"
        "    let opts = Opts::parse_args();\n"
        "    set_working_dir(&opts);\n"
        "    0\n"
        "}\n"
        "\n"
        "fn set_working_dir(opts: &Opts) {\n"
        "    if opts.hidden {\n"
        "        println!(\"hidden\");\n"
        "    }\n"
        "}\n"
    ),
    "src/cli.rs": (
        "use clap::Parser;\n"
        "\n"
        "#[derive(Parser)]\n"
        "pub struct Opts {\n"
        "    #[arg(long, short = 'H')]\n"
        "    pub hidden: bool,\n"
        "    #[arg(long)]\n"
        "    pub no_hidden: bool,\n"
        "}\n"
        "\n"
        "impl Opts {\n"
        "    pub fn parse_args() -> Opts {\n"
        "        Opts::parse()\n"
        "    }\n"
        "}\n"
    ),
    "src/walk.rs": (
        "pub struct Buffer {\n"
        "    items: Vec<u8>,\n"
        "}\n"
        "\n"
        "impl Buffer {\n"
        "    pub fn push(&mut self, b: u8) {\n"
        "        self.items.push(b);\n"
        "    }\n"
        "}\n"
        "\n"
        "pub fn colour() -> &'static str {\n"
        "    \"always-colour\"\n"
        "}\n"
    ),
    "tests/testenv/mod.rs": (
        "pub struct TestEnv {\n"
        "    args: Vec<String>,\n"
        "}\n"
        "\n"
        "impl TestEnv {\n"
        "    pub fn new() -> TestEnv {\n"
        "        TestEnv { args: Vec::new() }\n"
        "    }\n"
        "\n"
        "    pub fn assert_output(&mut self, args: &[&str], expected: &str) {\n"
        "        for a in args {\n"
        "            self.args.push(a.to_string());\n"
        "        }\n"
        "        assert_eq!(expected, \"\");\n"
        "    }\n"
        "}\n"
    ),
    "tests/tests.rs": (
        "mod testenv;\n"
        "\n"
        "use crate::testenv::TestEnv;\n"
        "\n"
        "#[test]\n"
        "fn test_no_hidden() {\n"
        "    let mut te = TestEnv::new();\n"
        "    te.assert_output(&[\"--no-hidden\", \"always-colour\"], \"a.txt\");\n"
        "}\n"
        "\n"
        "#[test]\n"
        "fn test_push() {\n"
        "    let mut v: Vec<u8> = Vec::new();\n"
        "    assert_eq!(v.push(1), ());\n"
        "}\n"
    ),
}
BIN_NODEID = "tests/tests.rs::test_no_hidden"


def _offered(ctx) -> set[str]:
    """Every span the context considered, chosen or dropped, as 'path name' (a dropped label is
    'path:start-end name')."""
    chosen = {f"{c.span.path} {c.span.name}" for c in ctx.chosen}
    return chosen | {f"{label.split(':', 1)[0]} {label.split(' ', 1)[1]}" for label, _ in ctx.dropped}


def test_binary_test_offers_the_entry_and_the_command_line(tmp_path):
    idx = index(_write(tmp_path, BIN_REPO))
    got = _scores(S.build_context(idx, nodeid=BIN_NODEID, budget=4096))
    assert ("src/main.rs", "main", S.S_ENTRY, "entry of the binary the test runs") in got
    assert ("src/main.rs", "run", S.S_ENTRY, "entry of the binary the test runs") in got
    assert ("src/main.rs", "set_working_dir", S.S_ENTRY - 2, "called by run") in got
    assert ("src/cli.rs", "Opts.parse_args", S.S_ENTRY - 2, "called by run") in got
    assert ("src/main.rs", "<imports>", S.S_HEADER, "imports of a file being edited") in got
    assert ("src/cli.rs", "<imports>", S.S_HEADER, "imports of a file being edited") in got


def test_binary_test_offers_the_spans_holding_its_strings(tmp_path):
    idx = index(_write(tmp_path, BIN_REPO))
    got = _scores(S.build_context(idx, nodeid=BIN_NODEID, budget=4096))
    assert ("src/cli.rs", "Opts", S.S_ENTRY + 1, "holds '--no-hidden', which the test passes") in got
    assert ("src/walk.rs", "colour", S.S_ENTRY, "holds 'always-colour', which the test passes") in got


def test_binary_test_follows_no_short_name_call_into_src(tmp_path):
    idx = index(_write(tmp_path, BIN_REPO))
    ctx = S.build_context(idx, nodeid=BIN_NODEID, budget=4096)
    assert ("tests/testenv/mod.rs", "TestEnv.assert_output", S.S_CALLEE, "called by test_no_hidden") in _scores(ctx)
    assert "src/walk.rs Buffer.push" not in _offered(ctx)


def test_binary_test_failing_line_calls_no_src_method(tmp_path):
    idx = index(_write(tmp_path, BIN_REPO))
    ctx = S.build_context(idx, nodeid="tests/tests.rs::test_push", extra_seeds=[("tests/tests.rs", 14)], budget=4096)
    assert ("tests/tests.rs", "test_push", S.S_INNERMOST, "raised here") in _scores(ctx)
    assert "src/walk.rs Buffer.push" not in _offered(ctx)


def test_library_crate_test_keeps_todays_resolution(tmp_path):
    idx = index(_write(tmp_path, {**BIN_REPO, "src/lib.rs": "pub mod walk;\n"}))
    got = _scores(S.build_context(idx, nodeid=BIN_NODEID, budget=4096))
    assert ("src/walk.rs", "Buffer.push", S.S_CALLEE2, "called by assert_output, two hops") in got
    assert not [g for g in got if g[3].startswith(("entry of", "command line of", "holds "))]

