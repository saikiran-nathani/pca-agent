"""typescript_syntax: spans, analysis and syntax errors for TypeScript, TSX and JavaScript."""

from __future__ import annotations

import os
import statistics
import subprocess
import sys
import time
from pathlib import Path

from pca.context.spans import ELIDED, Span, elide
from pca.lang.typescript_syntax import (
    PARSERS,
    analyse,
    compile_error,
    defined_name,
    defines,
    first_error,
    grammar_for,
    module_name,
    parser_for,
    restore_docstring,
    spans,
    syntax_error,
)

REPO = Path(__file__).resolve().parents[4]

EXPORT_FN = "export function f(x: number): number {\n  return g(x) + obj.m(x);\n}\n"
ARROW = "export const h = async (y) => {\n  return y;\n};\n"
CLASS = "class K {\n  x = 1;\n\n  constructor() {\n    this.x = 2;\n  }\n\n  m() {\n    return this.x;\n  }\n}\n"
TEST = "describe('math', () => {\n  const one = 1;\n  it('adds', () => {\n    expect(add(one, 2)).toBe(3);\n  });\n});\n"
NESTED = (
    "import { add } from './add';\n\ndescribe('math', () => {\n  describe('nested', () => {\n"
    "    it('adds', () => {\n      expect(add(1, 2)).toBe(3);\n    });\n    test.skip(`subs`, () => {});\n  });\n});\n"
)
JS = "import a from 'a';\nimport { b } from \"b\";\n\nconst LIMIT = 3;\n\nfunction f() {\n  return LIMIT;\n}\n"
DOC_FN = (
    "/**\n * Adds two numbers.\n *\n * @param a first\n * @param b second\n * @returns the sum\n */\n"
    "export function add(a: number, b: number): number {\n  return a + b;\n}\n"
)
REQ = "'use strict';\nconst fs = require('fs');\nconst { join, sep: s } = require(\"path\");\n// note\nvar x = 1;\nimport late from 'late';\n"
MIX = "/** K doc */\nexport class K {\n  /** m doc */\n  m() {}\n}\ninterface I { a: number }\ntype T = string;\nenum E { A }\n"
DUP = "function f() {}\n\nfunction f() {}\n"
OTHER_IMPORTS = (
    b"import d, * as ns from 'y';\nimport 'z';\nimport q = require('r');\nconst fs = require('fs');\n"
    b"const { join, sep: s } = require('path');\nfunction go() { throw new Error(`BadThing happened`); }\n"
)


def _rows(path: str, src: str) -> list[tuple]:
    out, _ = spans(path, src.encode())
    return [(s.kind, s.name, s.start, s.end) for s in out]


def test_grammar_for():
    assert [grammar_for(p) for p in ("a.ts", "a.mts", "a.cts", "a.tsx", "a.js", "a.jsx", "a.mjs", "a.cjs", "a.MTS", "", "Makefile")] == [
        "typescript", "typescript", "typescript", "tsx", "javascript", "javascript", "javascript", "javascript",
        "typescript", "typescript", "typescript"]


def test_one_parser_per_grammar():
    assert sorted(PARSERS) == ["javascript", "tsx", "typescript"]
    assert parser_for("a.ts") is parser_for("b.mts") is PARSERS["typescript"]
    assert parser_for("a.jsx") is PARSERS["javascript"]


def test_spans_export_function():
    out, err = spans("a.ts", EXPORT_FN.encode())
    assert (out, err) == ([Span("a.ts", "function", "f", 1, 3, EXPORT_FN.rstrip("\n"), frozenset({"g", "m"}))], False)


def test_spans_export_arrow():
    assert _rows("a.ts", ARROW) == [("function", "h", 1, 3)]


def test_spans_class_tsx():
    out, err = spans("a.tsx", CLASS.encode())
    assert [(s.kind, s.name, s.start, s.end) for s in out] == [
        ("class", "K", 1, 2), ("method", "K.constructor", 4, 6), ("method", "K.m", 8, 10)]
    assert [s.text for s in out] == ["class K {\n  x = 1;", "  constructor() {\n    this.x = 2;\n  }", "  m() {\n    return this.x;\n  }"]
    assert err is False


def test_spans_test_block():
    out, _ = spans("a.test.ts", TEST.encode())
    assert out == [Span("a.test.ts", "test", "math > adds", 3, 5,
                        "  it('adds', () => {\n    expect(add(one, 2)).toBe(3);\n  });", frozenset({"add", "expect", "toBe"}))]


def test_spans_js_imports_module_function():
    out, _ = spans("a.js", JS.encode())
    assert [(s.kind, s.name, s.start, s.end) for s in out] == [
        ("imports", "<imports>", 1, 2), ("module", "<module>", 4, 4), ("function", "f", 6, 8)]
    assert out[1].text == "const LIMIT = 3;"


def test_spans_require_imports():
    out, _ = spans("a.js", REQ.encode())
    assert [(s.kind, s.start, s.end, s.text) for s in out] == [
        ("imports", 2, 3, "const fs = require('fs');\nconst { join, sep: s } = require(\"path\");"),
        ("module", 1, 1, "'use strict';"),
        ("module", 4, 6, "// note\nvar x = 1;\nimport late from 'late';")]


def test_spans_empty():
    assert spans("a.ts", b"") == ([], False)


def test_spans_duplicate_names():
    assert _rows("a.ts", DUP) == [("function", "f", 1, 1), ("function", "f", 3, 3)]


def test_spans_parse_error():
    out, err = spans("a.ts", b"function f( {")
    assert err is True
    assert [(s.kind, s.name, s.start, s.end, s.text) for s in out] == [("module", "<module>", 1, 1, "function f( {")]


def test_spans_jsdoc_attached():
    (s,), _ = spans("a.ts", DOC_FN.encode())
    assert (s.kind, s.name, s.start, s.end, s.doc) == ("function", "add", 1, 10, (0, 88))
    assert s.text == DOC_FN.rstrip("\n")
    assert s.text[0:88] == DOC_FN[: DOC_FN.index("*/") + 2]


def test_spans_jsdoc_not_attached_across_blank_line():
    out, _ = spans("a.ts", b"/** x */\n\nfunction f() {}\n")
    assert [(s.kind, s.name, s.start, s.end, s.doc) for s in out] == [("function", "f", 3, 3, None)]


def test_spans_member_jsdoc():
    out, _ = spans("a.ts", MIX.encode())
    assert [(s.kind, s.name, s.start, s.end, s.text, s.doc) for s in out] == [
        ("module", "<module>", 6, 8, "interface I { a: number }\ntype T = string;\nenum E { A }", None),
        ("class", "K", 1, 2, "/** K doc */\nexport class K {", None),
        ("method", "K.m", 3, 4, "  /** m doc */\n  m() {}", (2, 14))]


def test_nested_jest_nodeid_resolves():
    ancestor_titles, title = ["math", "nested"], "adds"  # Jest's assertionResults fields (D25)
    nodeid = "src/a.test.ts::" + " > ".join([*ancestor_titles, title])
    path, name = nodeid.split("::", 1)
    out, _ = spans(path, NESTED.encode())
    hits = [s for s in out if s.name == name]
    assert [(s.kind, s.start, s.end) for s in hits] == [("test", 5, 7)]
    assert [s.name for s in out if s.kind == "test"] == ["math > nested > adds", "math > nested > subs"]


def test_fold_and_restore_exported_jsdoc():
    (s,), _ = spans("a.ts", DOC_FN.encode())
    a, b = s.doc
    folded = elide(s)
    assert folded == ELIDED + s.text[b:]
    assert folded.replace(ELIDED, s.text[a:b], 1) == s.text
    dropped = folded.replace(ELIDED + "\n", "", 1)
    assert dropped.startswith("export function add(")
    assert restore_docstring(dropped, s.text[a:b], path="a.ts") == s.text


def test_analyse_named_imports():
    imports, refs, messages = analyse(b'import { a, b as c } from "./x"', "src/m.ts")
    assert imports == [("src/m.ts", "./x", "a", "", 1), ("src/m.ts", "./x", "b", "c", 1)]
    assert refs == [("a", "src/m.ts", 1), ("b", "src/m.ts", 1), ("c", "src/m.ts", 1)]
    assert messages == []


def test_analyse_other_imports_and_throw():
    imports, refs, messages = analyse(OTHER_IMPORTS, "src/m.ts")
    assert imports == [
        ("src/m.ts", "path", "join", "", 5), ("src/m.ts", "path", "sep", "s", 5), ("src/m.ts", "fs", "", "fs", 4),
        ("src/m.ts", "r", "", "q", 3), ("src/m.ts", "z", "", "", 2), ("src/m.ts", "y", "default", "d", 1),
        ("src/m.ts", "y", "", "ns", 1)]
    assert messages == [(6, "bad thing happened")]
    assert ("Error", "src/m.ts", 6) in refs
    assert ("go", "src/m.ts", 6) not in refs
    assert len(refs) == 10


def test_analyse_empty():
    assert analyse(b"", "a.ts") == ([], [], [])


def test_syntax_error():
    assert syntax_error("function f( {") == "line 1"
    assert syntax_error("x = 1\ny = (\n", path="a.js") == "line 2"
    assert syntax_error("const el = <div>{x}</div>;\n", path="a.tsx") == ""
    assert syntax_error("const el = <div>{x}</div>;\n", path="a.jsx") == ""
    assert syntax_error("", path="a.ts") == ""


def test_syntax_error_ts_vs_tsx():
    src = "const n = <number>x;\n"
    assert syntax_error(src, path="a.ts") == ""
    assert syntax_error(src, path="a.tsx") == "line 1"
    assert syntax_error("const el = <div>{x}</div>;\n", path="a.ts") == "line 1"


def test_first_error():
    hit = first_error(PARSERS["typescript"].parse(b"function f( {").root_node)
    assert hit is not None and hit.start_point[0] == 0
    assert first_error(PARSERS["typescript"].parse(b"const x = 1;\n").root_node) is None


def test_defined_name_and_defines():
    cases = [
        ("async function go(x) {}", "go"), ("export const h = (y) => y;", "h"), ("export default class Z {}", "Z"),
        ("abstract class A {}", "A"), ("function* gen() {}", "gen"), ("  m(): void {\n    this.n();\n  }", "m"),
        ("/** d */\n  m() { return 1; }", "m"), ("const x = 1;", ""), ("", "")]
    assert [defined_name(code, path="a.ts") for code, _ in cases] == [want for _, want in cases]
    assert defines("class K {}", "K", path="a.ts") is True
    assert defines("function KK() {}", "K", path="a.ts") is False
    assert defines("  m() {}", "m", path="a.ts") is True


def test_restore_docstring():
    want = "/** old */\nfunction f() {\n  return 1;\n}\n"
    assert restore_docstring("function f() {\n  return 1;\n}\n", "/** old */", path="a.ts") == want
    assert restore_docstring("/** new */\nfunction f() {\n  return 1;\n}\n", "/** old */", path="a.ts") == want
    method = "  /** old */\n  m() {\n    return 1;\n  }"
    assert restore_docstring("  m() {\n    return 1;\n  }", "/** old */", path="a.ts") == method
    assert restore_docstring("  /** new */\n  m() {\n    return 1;\n  }", "/** old */", path="a.ts") == method
    assert restore_docstring("const x = 1;\n", "/** old */", path="a.ts") is None


def test_module_name():
    assert module_name("src/util/index.ts") == ("src/util", True)
    assert module_name("src/m.ts") == ("src/m", False)
    assert module_name("index.js") == ("", True)


def test_compile_error_is_empty():
    assert compile_error("function f( {", "a.ts") == ""


def test_import_does_not_load_project_index():
    r = subprocess.run(
        [sys.executable, "-c", "import sys, pca.lang.typescript_syntax; print('pca.index.project' in sys.modules)"],
        capture_output=True,
        text=True,
        env={**os.environ, "PYTHONPATH": str(REPO / "src")},
        check=True,
    )
    assert r.stdout.strip() == "False"


_SOURCE = (
    "import { a } from './a';\n"
    "import b from 'b';\n"
    "\n"
    "const LIMIT = 3;\n"
    "\n"
    "/**\n"
    " * Doubles x.\n"
    " */\n"
    "export function f{k}(x) {\n"
    "  return a(x) + b.m(x) * 2;\n"
    "}\n"
    "\n"
    "export const g{k} = async (y) => {\n"
    "  const z = await f{k}(y);\n"
    "  return z + LIMIT;\n"
    "};\n"
    "\n"
    "export class K{k} {\n"
    "  field = 1;\n"
    "\n"
    "  constructor(v) {\n"
    "    this.v = v;\n"
    "  }\n"
    "\n"
    "  /** Gets v. */\n"
    "  get() {\n"
    "    return this.v;\n"
    "  }\n"
    "\n"
    "  set(v) {\n"
    "    this.v = check(v);\n"
    "  }\n"
    "}\n"
)
_TEST = (
    "import { f{k} } from './m{k}';\n"
    "\n"
    "describe('outer {k}', () => {\n"
    "  describe('inner', () => {\n"
    "    it('adds', () => {\n"
    "      expect(f{k}(1)).toBe(2);\n"
    "    });\n"
    "    test('subs', () => {\n"
    "      expect(f{k}(2)).toBe(4);\n"
    "    });\n"
    "  });\n"
    "  it.skip('later', () => {});\n"
    "});\n"
)
_EXTS = (".ts", ".tsx", ".js")

def make_files(n: int) -> list[tuple[str, bytes]]:
    """n (path, bytes) files, about 50 lines each; every 4th a test file with nested suites (4 blocks),
    every 100th a large source file (10 blocks, about 330 lines); extensions cycle .ts, .tsx, .js."""
    out = []
    for i in range(n):
        ext = _EXTS[i % 3]
        if i % 4 == 0:
            text = "".join(_TEST.replace("{k}", f"{i}_{j}") for j in range(4))
            out.append((f"src/m{i}.test{ext}", text.encode()))
        else:
            blocks = 10 if i % 100 == 1 else 2
            text = "".join(_SOURCE.replace("{k}", f"{i}_{j}") for j in range(blocks))
            out.append((f"src/m{i}{ext}", text.encode()))
    return out


def _span_all(files: list[tuple[str, bytes]]) -> int:
    total = 0
    for path, src in files:
        out, had_error = spans(path, src)
        assert not had_error, path
        total += len(out)
    return total


def _median_time(files: list[tuple[str, bytes]], repeats: int = 5) -> float:
    runs = []
    for _ in range(repeats):
        start = time.perf_counter()
        _span_all(files)
        runs.append(time.perf_counter() - start)
    return statistics.median(runs)


def test_scaling_spans():
    small, big = make_files(250), make_files(2000)
    assert _span_all(big) == 31620  # 2,000 files, every one parsed without error
    t_small, t_big = _median_time(small), _median_time(big)
    ratio = t_big / t_small
    print(f"SCALING typescript_syntax.spans files=2000 seconds={t_big:.3f} ratio={ratio:.1f}")
    assert ratio < 20  # linear: about 8; a quadratic accident gives about 64
    assert t_big < 2.0  # the design review's budget for 2,000 files on the Mac


# -- T23: two more shapes become named spans, and a file's relative imports --------------------------

WRAP_CONST = "export const wrap = _wrap((el) => {\n  uniqueSplice(el);\n});\n"
WRAP_FN_JS = "var w = wrap(1, function () {\n  go();\n});\nconst n = make(1, 2);\n"
PLUGIN = (
    "export default (o, c, d) => {\n"
    "  const proto = c.prototype;\n"
    "  proto.tz = function (t) {\n"
    "    return t;\n"
    "  };\n"
    "  d.tz = (x) => conv(x);\n"
    "};\n"
)
ASSIGN_IN_TEST = "it('x', () => {\n  Date.now = () => 1;\n});\n"
RELATIVE = (
    "import a from './a';\n"
    "import 'b';\n"
    "import '../locale/ar';\n"
    "export { x } from './x';\n"
    "const y = require('./y');\n"
    "require('../z');\n"
    "import c from 'pkg/c';\n"
    "import again from './a';\n"
)


def test_spans_const_bound_to_a_call_of_an_arrow():
    out, err = spans("a.ts", WRAP_CONST.encode())
    assert (out, err) == ([Span("a.ts", "function", "wrap", 1, 3, WRAP_CONST.rstrip("\n"),
                                frozenset({"_wrap", "uniqueSplice"}))], False)


def test_spans_const_bound_to_a_call_of_a_function_expression_js():
    out, _ = spans("a.js", WRAP_FN_JS.encode())
    assert [(s.kind, s.name, s.start, s.end, s.calls) for s in out] == [
        ("module", "<module>", 4, 4, frozenset()),
        ("function", "w", 1, 3, frozenset({"wrap", "go"}))]


def test_spans_member_assignment_of_a_function():
    out, err = spans("a.js", PLUGIN.encode())
    assert [(s.kind, s.name, s.short, s.start, s.end, s.calls) for s in out] == [
        ("module", "<module>", "<module>", 1, 7, frozenset()),
        ("method", "proto.tz", "tz", 3, 5, frozenset()),
        ("method", "d.tz", "tz", 6, 6, frozenset({"conv"}))]
    assert out[1].text == "  proto.tz = function (t) {\n    return t;\n  };"
    assert out[2].text == "  d.tz = (x) => conv(x);"
    assert err is False


def test_spans_member_assignment_inside_a_test_is_not_a_span():
    out, _ = spans("a.test.ts", ASSIGN_IN_TEST.encode())
    assert [(s.kind, s.name) for s in out] == [("test", "x")]


def test_relative_imports():
    from pca.lang.typescript_syntax import relative_imports

    assert relative_imports("t/m.test.js", RELATIVE.encode()) == ("./a", "../locale/ar", "./x", "./y", "../z")
    assert relative_imports("a.ts", b"") == ()


# -- T23-context-2: `X.P = ident` aliases --------------------------------------------------------------

ALIASES = (
    "const wrapper = (d) => d;\n"
    "const Utils = U;\n"
    "Utils.w = wrapper;\n"
    "exports.parse = parse;\n"
    "module.exports.p = parse;\n"
    "months.s = 'x';\n"
    "Utils.w = wrapper;\n"
    "it('t', () => {\n"
    "  X.y = helper;\n"
    "});\n"
)


def test_aliases():
    from pca.lang.typescript_syntax import aliases

    assert aliases("a.js", ALIASES.encode()) == (("w", "wrapper"), ("p", "parse"))
    assert aliases("a.ts", b"") == ()
