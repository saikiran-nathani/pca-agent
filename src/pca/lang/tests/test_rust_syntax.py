"""rust_syntax: spans, analysis, syntax errors and in-file test ranges for Rust."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

from pca.context.spans import ELIDED, Span, elide
from pca.lang.rust_syntax import (
    PARSER,
    analyse,
    binary_package,
    compile_error,
    defined_name,
    defines,
    first_error,
    grammar_for,
    is_cli_struct,
    module_name,
    parser_for,
    restore_docstring,
    spans,
    string_match,
    syntax_error,
)

# Imported under another name: pytest would collect a module-level `test_ranges` as a test.
from pca.lang.rust_syntax import test_ranges as ranges_of
from pca.lang.rust_syntax import test_strings as strings_of

REPO = Path(__file__).resolve().parents[4]

DOC_FN = "/// Adds one.\n/// Calls g.\n#[inline]\npub fn f(x: i32) -> i32 {\n    g(x) + S::new().v\n}\n"
IMPL = "impl S {\n    fn new() -> Self {\n        S\n    }\n\n    fn m(&self) {}\n}\n"
TRAIT_IMPL = (
    "impl fmt::Display for S {\n    fn fmt(&self, f: &mut fmt::Formatter) -> fmt::Result {\n"
    "        write!(f, \"s\")\n    }\n}\n"
)
TESTS = "#[cfg(test)]\nmod tests {\n    #[test]\n    fn it_works() {}\n}\n"
TRAIT = "trait Tr {\n    const K: u8;\n    fn req(&self) -> i32;\n\n    /// Default.\n    fn dflt(&self) -> i32 {\n        self.req() + 1\n    }\n}\n"
LIB = (
    "pub fn add(a: i32, b: i32) -> i32 {\n    a + b\n}\n\n#[cfg(test)]\nmod tests {\n    use super::*;\n\n"
    "    #[test]\n    fn adds() {\n        assert_eq!(add(1, 2), 3);\n    }\n}\n"
)
IT = "use demo::add;\n\nmod tests {\n    #[test]\n    fn adds() {\n        assert_eq!(demo::add(2, 2), 4);\n    }\n}\n"
MIXED = (
    "//! Crate doc.\nuse std::fmt::{self, Display};\nextern crate alloc;\n\nconst C: u8 = 1;\n"
    "static S: &str = \"x\";\n\n/** Point. */\n#[derive(Debug)]\nstruct P {\n    x: i32,\n}\n\nenum E {\n    A,\n}\n"
    "type T = u8;\nmacro_rules! m {\n    () => {};\n}\nthread_local! { static X: u8 = 1; }\nuse late::Thing;\n"
)
NESTED = (
    "mod a {\n    use super::*;\n    const X: u8 = 1;\n\n    pub fn f() {}\n\n    const Y: u8 = 2;\n\n"
    "    mod b {\n        impl S {\n            fn m() {}\n        }\n    }\n}\n"
)
LONG_DOC = (
    "/// Adds two numbers.\n///\n/// # Examples\n///\n/// ```\n/// assert_eq!(add(1, 2), 3);\n/// ```\n"
    "pub fn add(a: i32, b: i32) -> i32 {\n    a + b\n}\n"
)
DUP = "fn f() {}\n\nfn f() {}\n"


def _rows(path: str, src: str) -> list[tuple]:
    out, _ = spans(path, src.encode())
    return [(s.kind, s.name, s.start, s.end) for s in out]


def test_grammar_and_parser():
    assert grammar_for("src/lib.rs") == grammar_for("") == "rust"
    assert parser_for("src/lib.rs") is parser_for("x") is PARSER


def test_spans_function_with_doc_and_attribute():
    out, err = spans("src/lib.rs", DOC_FN.encode())
    assert (out, err) == ([Span("src/lib.rs", "function", "f", 1, 6, DOC_FN.rstrip("\n"),
                                frozenset({"g", "new"}), (0, 26))], False)
    s = out[0]
    assert s.text[s.doc[0]:s.doc[1]] == "/// Adds one.\n/// Calls g."


def test_spans_impl_methods():
    out, err = spans("src/s.rs", IMPL.encode())
    assert [(s.kind, s.name, s.start, s.end) for s in out] == [
        ("class", "S", 1, 1), ("method", "S.new", 2, 4), ("method", "S.m", 6, 6)]
    assert [s.text for s in out] == ["impl S {", "    fn new() -> Self {\n        S\n    }", "    fn m(&self) {}"]
    assert err is False


def test_spans_trait_impl_methods():
    out, _ = spans("src/s.rs", TRAIT_IMPL.encode())
    assert [(s.kind, s.name, s.start, s.end) for s in out] == [
        ("class", "Display for S", 1, 1), ("method", "S.fmt", 2, 4)]
    assert out[1].calls == frozenset({"write"})


def test_spans_generic_impl_without_members():
    assert _rows("src/s.rs", "impl<T> Tr for Vec<T> {}\n") == [("class", "Tr for Vec", 1, 1)]


def test_spans_cfg_test_module():
    out, err = spans("src/lib.rs", TESTS.encode())
    assert [(s.kind, s.name, s.start, s.end) for s in out] == [
        ("class", "tests", 1, 2), ("function", "tests::it_works", 3, 4)]
    assert out[1].text == "    #[test]\n    fn it_works() {}"
    assert err is False


def test_spans_trait_signature_and_default_method():
    out, _ = spans("src/t.rs", TRAIT.encode())
    assert [(s.kind, s.name, s.start, s.end) for s in out] == [
        ("class", "Tr", 1, 2), ("method", "Tr.req", 3, 3), ("method", "Tr.dflt", 5, 8)]
    assert out[0].text == "trait Tr {\n    const K: u8;"
    assert out[2].calls == frozenset({"req"})
    assert out[2].text[out[2].doc[0]:out[2].doc[1]] == "/// Default."


def test_spans_imports_module_runs_types():
    assert _rows("src/lib.rs", MIXED) == [
        ("imports", "<imports>", 2, 3),
        ("module", "<module>", 5, 6),
        ("module", "<module>", 17, 22),
        ("class", "P", 8, 12),
        ("class", "E", 14, 16),
    ]


def test_spans_nested_modules():
    assert _rows("src/lib.rs", NESTED) == [
        ("class", "a", 1, 3),
        ("module", "<module>", 7, 7),
        ("function", "a::f", 5, 5),
        ("class", "a::b", 9, 9),
        ("class", "a::b::S", 10, 10),
        ("method", "a::b::S.m", 11, 11),
    ]


def test_spans_empty_and_comment_only():
    assert spans("src/lib.rs", b"") == ([], False)
    assert spans("src/lib.rs", b"// just a note\n") == ([], False)


def test_spans_duplicate_names():
    assert _rows("src/lib.rs", DUP) == [("function", "f", 1, 1), ("function", "f", 3, 3)]


def test_spans_parse_error():
    out, err = spans("src/lib.rs", b"fn f( {")
    assert err is True
    assert [(s.kind, s.text) for s in out] == [("module", "fn f( {")]


def test_two_targets_same_test_name_round_trip():
    files = {"src/lib.rs": LIB, "tests/it.rs": IT}
    nodeids = ["src/lib.rs::tests::adds", "tests/it.rs::tests::adds"]  # TARGET::TEST (D10)
    found = []
    for nodeid in nodeids:
        path, name = nodeid.split("::", 1)
        out, _ = spans(path, files[path].encode())
        hits = [s for s in out if s.name == name]
        assert len(hits) == 1
        found.append((hits[0].path, hits[0].start, hits[0].end))
    assert found == [("src/lib.rs", 9, 12), ("tests/it.rs", 4, 7)]


def test_fold_and_restore_doc_comment():
    (s,), _ = spans("src/lib.rs", LONG_DOC.encode())
    a, b = s.doc
    assert s.text[a:b].count("\n") + 1 == 7
    folded = elide(s)
    assert folded == ELIDED + s.text[b:]
    assert folded.replace(ELIDED, s.text[a:b]) == s.text
    dropped = s.text[b:].lstrip("\n")
    assert defines(dropped, s.short, "src/lib.rs")
    assert restore_docstring(dropped, s.text[a:b], "src/lib.rs") == s.text


def test_test_ranges_cfg_test_module():
    src = "fn f() {\n    1;\n}\n\n#[cfg(test)]\nmod tests {\n    #[test]\n    fn t() {}\n}\n"
    assert ranges_of(src) == [(5, 9)]
    assert ranges_of(src.encode()) == [(5, 9)]


def test_test_ranges_none():
    assert ranges_of("fn f() {}\nmod a {\n    fn g() {}\n}\n") == []
    assert ranges_of("") == []


def test_test_ranges_test_functions_merge_and_nest():
    src = (
        "#[test]\nfn a() {}\n#[test]\n#[ignore]\nfn b() {}\n\nfn helper() {}\n\n/// Doc.\n#[tokio::test]\n"
        "async fn c() {}\nmod inner {\n    #[cfg(test)]\n    mod tests {}\n}\n"
    )
    assert ranges_of(src) == [(1, 5), (9, 11), (13, 14)]


def test_analyse_use_list():
    imports, refs, messages = analyse(b"use std::fmt::{self, Display};", "src/a.rs")
    assert imports == [("src/a.rs", "std::fmt", "self", "", 1), ("src/a.rs", "std::fmt", "Display", "", 1)]
    assert messages == []
    assert [r[0] for r in refs] == ["Display", "fmt", "std"]


def test_analyse_other_imports_and_messages():
    data = (
        b"use a::{b::{c, d as e}, f, *};\nuse crate::x::y as z;\nuse super::*;\nuse self::m;\nuse foo;\n"
        b"extern crate alloc;\nextern crate core as kore;\n"
        b"fn go(v: Option<u8>) -> u8 {\n    if bad() { panic!(\"BadThing happened: {}\", 1); }\n"
        b"    v.expect(\"NoValue here\")\n}\n"
    )
    imports, refs, messages = analyse(data, "src/a.rs")
    assert imports == [
        ("src/a.rs", "a::b", "c", "", 1),
        ("src/a.rs", "a::b", "d", "e", 1),
        ("src/a.rs", "a", "f", "", 1),
        ("src/a.rs", "a", "*", "", 1),
        ("src/a.rs", "crate::x", "y", "z", 2),
        ("src/a.rs", "super", "*", "", 3),
        ("src/a.rs", "self", "m", "", 4),
        ("src/a.rs", "foo", "", "", 5),
        ("src/a.rs", "alloc", "", "", 6),
        ("src/a.rs", "core", "", "kore", 7),
    ]
    assert messages == [(9, "bad thing happened"), (10, "no value here")]
    assert ("go", "src/a.rs", 8) not in refs
    assert ("expect", "src/a.rs", 10) in refs


def test_analyse_empty():
    assert analyse(b"", "src/a.rs") == ([], [], [])


def test_syntax_error():
    assert syntax_error("fn f( {") == "line 1"
    assert syntax_error("fn f() {}\nfn g( {\n", "src/lib.rs") == "line 2"
    assert syntax_error("fn f() {}\n") == ""
    assert syntax_error("") == ""


def test_first_error():
    bad = PARSER.parse(b"fn f( {").root_node
    assert first_error(bad).start_point[0] == 0
    assert first_error(PARSER.parse(b"fn f() {}").root_node) is None


def test_compile_error_is_empty():
    assert compile_error("fn f( {", "src/lib.rs") == ""


def test_defined_name_and_defines():
    snippets = [
        "pub fn go() {}\n",
        "    /// Doc.\n    fn m(&self) -> i32 { 1 }\n",
        "    fn req(&self) -> i32;\n",
        "#[derive(Debug)]\nstruct P;\n",
        "impl<T> Tr for Vec<T> {}\n",
        "trait Tr {}\n",
        "mod tests {}\n",
        "const C: u8 = 1;\n",
        "",
    ]
    assert [defined_name(s) for s in snippets] == ["go", "m", "req", "P", "Vec", "Tr", "tests", "", ""]
    assert defines("    #[test]\n    fn it_works() {}\n", "tests::it_works", "src/lib.rs")
    assert defines("    fn m(&self) {}\n", "S.m")
    assert not defines("fn g() {}\n", "f")


def test_restore_docstring():
    assert restore_docstring("fn f() {}\n", "/// Doc.") == "/// Doc.\nfn f() {}\n"
    assert restore_docstring("    #[inline]\n    fn m(&self) {}\n", "/// Doc.\n    /// More.") == (
        "    /// Doc.\n    /// More.\n    #[inline]\n    fn m(&self) {}\n")
    assert restore_docstring("/// Old.\n#[inline]\nfn f() {}\n", "/// New.") == "/// New.\n#[inline]\nfn f() {}\n"
    assert restore_docstring("const C: u8 = 1;\n", "/// Doc.") is None


def test_module_name():
    assert [module_name(p) for p in ("src/lib.rs", "src/main.rs", "src/a/mod.rs", "src/a/b.rs",
                                      "crates/x/src/a.rs", "tests/it.rs")] == [
        ("crate", True), ("crate", True), ("crate::a", True), ("crate::a::b", False),
        ("crate::a", False), ("tests/it", False)]


def test_import_does_not_load_project_index():
    r = subprocess.run(
        [sys.executable, "-c", "import sys, pca.lang.rust_syntax; print('pca.index.project' in sys.modules)"],
        capture_output=True,
        text=True,
        env={**os.environ, "PYTHONPATH": str(REPO / "src")},
        check=True,
    )
    assert r.stdout.strip() == "False"


# -- T24-context: a binary driven from tests/ ------------------------------------------------------


def _touch(root: Path, *rels: str) -> str:
    for rel in rels:
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text("")
    return str(root)


def test_binary_package(tmp_path):
    root = _touch(tmp_path / "bin", "src/main.rs", "crates/x/src/main.rs", "crates/y/src/main.rs", "crates/y/src/lib.rs")
    assert binary_package("tests/tests.rs", root) == ""
    assert binary_package("tests/testenv/mod.rs", root) == ""
    assert binary_package("crates/x/tests/a.rs", root) == "crates/x/"
    assert binary_package("crates/y/tests/a.rs", root) is None  # has a library
    assert binary_package("src/main.rs", root) is None  # not an integration test
    assert binary_package("tests.rs", root) is None
    lib = _touch(tmp_path / "lib", "src/main.rs", "src/lib.rs")
    assert binary_package("tests/tests.rs", lib) is None


def test_is_cli_struct():
    assert is_cli_struct("#[derive(Debug, Parser)]\npub struct Opts {}")
    assert is_cli_struct("#[derive(Args)]\nstruct Common {}")
    assert is_cli_struct("pub struct Opts {\n    #[arg(long)]\n    pub hidden: bool,\n}")
    assert is_cli_struct('#[command(name = "fd")]\nstruct O {}')
    assert not is_cli_struct("#[derive(Debug, Clone)]\nstruct ParserState {}")
    assert not is_cli_struct("fn parse() {}")


def test_test_strings():
    text = (
        '#[test_case(&["-u", "--no-hidden"], &["--hidden"] ; "u ignore")]\n'
        'fn t(flag: &str) {\n'
        '    te.assert_output(&["--glob", "c.foo*"], "one/two/C.Foo2");\n'
        '    let r = r"raw/x";\n'
        '    f("ab", "--glob");\n'
        '}\n'
    )
    assert strings_of(text) == ["-u", "--no-hidden", "--hidden", "u ignore", "--glob", "c.foo*", "one/two/C.Foo2", "raw/x"]


def test_string_match():
    clap = "#[derive(Parser)]\npub struct Opts {\n    #[arg(long)]\n    pub no_hidden: bool,\n}"
    assert string_match("--no-hidden", clap) == 2
    assert string_match("--no-hidden", 'Arg::new("x").long("no-hidden")') == 2
    assert string_match("--no-hidden", 'if arg == "--no-hidden" {}') == 1
    assert string_match("--no-hidden", 'overrides_with = "no-hidden"') == 1
    assert string_match("--no-hidden", "if opts.no_hidden {}") == 0  # a bare identifier outside clap
    assert string_match("-u", "#[arg(short = 'u', long)]") == 2
    assert string_match("-u", "match c { 'u' => 1 }") == 1
    assert string_match("-u", "let x = a-u;") == 0
    assert string_match("one/two", 'let p = "one/two/three";') == 1
    assert string_match("one/two", "fn f() {}") == 0
