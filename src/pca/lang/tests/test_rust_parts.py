"""rust_syntax.parts, string_match's cli and is_parametrised (phase 9 T2)."""

from __future__ import annotations

import statistics
import time

from pca.context.spans import Span, evidence_members
from pca.lang import rust_syntax
from pca.lang.rust_syntax import is_parametrised, parts, string_match

OPTS3 = (
    "#[derive(Parser)]\n"
    "pub struct Opts {\n"
    "    /// Show hidden files.\n"
    "    #[arg(long, short = 'H')]\n"
    "    pub hidden: bool,\n"
    "\n"
    "    /// Respect no ignore files.\n"
    "    #[arg(\n"
    '        long = "no-ignore",\n'
    "        short = 'I',\n"
    "    )]\n"
    "    pub no_ignore: bool,\n"
    "    #[arg(long)]\n"
    "    pub glob: bool,\n"
    "}\n"
)
COLOR = (
    "#[derive(Clone, ValueEnum)]\n"
    "pub enum Color {\n"
    "    /// Never colour.\n"
    "    Never,\n"
    '    #[value(alias = "on")]\n'
    "    Always,\n"
    "}\n"
)


def make_struct(n: int) -> str:
    """An fd-Opts-shaped clap struct of n fields: two doc lines each, and every third field (i % 3 == 0)
    with a four-line #[arg(...)] attribute, the others with a one-line one."""
    out = ["/// Options.", "#[derive(Parser)]", '#[command(name = "fd")]', "pub struct Opts {"]
    for i in range(n):
        out.append(f"    /// Field {i} does one thing.")
        out.append("    /// It is documented twice.")
        if i % 3 == 0:
            out += ["    #[arg(", f'        long = "flag-{i}",', f'        help = "Help for flag {i}",', "    )]"]
        else:
            out.append(f'    #[arg(long, help = "Short help {i}")]')
        out.append(f"    pub field_{i}: bool,")
        out.append("")
    out.append("}")
    return "\n".join(out) + "\n"


def test_struct_fields_keep_their_attributes_and_docs():
    assert parts(OPTS3, 10) == [(12, 14, "hidden"), (16, 21, "no_ignore"), (22, 23, "glob")]


def test_enum_variants_with_an_attribute():
    assert parts(COLOR, 1) == [(3, 4, "Never"), (5, 6, "Always")]


def test_members_on_one_line_are_one_part():
    assert parts("enum E { A, B }\n", 7) == [(7, 7, "A+B")]
    src = "struct S {\n    a: i32, b: i32,\n    c: u8,\n}\n"
    assert parts(src, 1) == [(2, 2, "a+b"), (3, 3, "c")]


def test_a_plain_comment_is_not_a_part():
    src = "enum E {\n    A,\n    // plain\n    B(u8),\n    C { x: i32 },\n}\n"
    assert parts(src, 1) == [(2, 2, "A"), (4, 4, "B"), (5, 5, "C")]


def test_other_items_have_no_parts():
    for t in (
        "struct P(i32, i32);\n",
        "struct U;\n",
        "union U { a: u32 }\n",
        "fn f() {}\n",
        "impl S {\n    fn m(&self) {}\n}\n",
        "",
    ):
        assert parts(t, 1) == []


def test_an_fd_sized_struct_splits_into_sixty_disjoint_parts():
    text = make_struct(60)
    got = parts(text, 1)
    lines = text.split("\n")
    assert len(got) == 60
    assert [g[2] for g in got] == [f"field_{i}" for i in range(60)]
    for i in range(59):
        assert got[i][1] < got[i + 1][0]
    for i, (first, last, _name) in enumerate(got):
        assert lines[first - 1].strip() == f"/// Field {i} does one thing."
        assert lines[last - 1].strip() == f"pub field_{i}: bool,"
        assert last - first == (6 if i % 3 == 0 else 3)


def test_string_match_takes_the_owners_clap_status():
    assert string_match("--hidden", "pub hidden: bool,", cli=True) == 2
    assert string_match("--hidden", "pub hidden: bool,") == 0
    assert string_match("--hidden", "pub hidden: bool,", cli=False) == 0
    clap = "#[derive(Parser)]\npub struct Opts {\n    #[arg(long)]\n    pub no_hidden: bool,\n}"
    assert string_match("--no-hidden", clap, cli=False) == 0


def test_is_parametrised():
    assert is_parametrised('#[test_case(&["-u"] ; "u")]\nfn t() {}') is True
    two = '#[test_case(&["-u"] ; "u")]\n#[test_case(&["-H"] ; "h")]\nfn t(a: &[&str]) {}'
    assert is_parametrised(two) is True
    assert is_parametrised("#[test]\nfn t() {}") is False
    assert is_parametrised("#[rstest]\n#[case(1)]\nfn t(x: i32) {}") is False
    assert is_parametrised("") is False


def per_call(n: int, calls: int = 64, repeats: int = 5) -> float:
    """Seconds per parts() call on make_struct(n), warmed: the median of `repeats` runs of `calls` calls."""
    text = make_struct(n)
    parts(text, 1)  # warm the parser
    runs = []
    for _ in range(repeats):
        start = time.perf_counter()
        for _ in range(calls):
            parts(text, 1)
        runs.append((time.perf_counter() - start) / calls)
    return statistics.median(runs)


def test_scaling_parts():
    t58, t464, t600 = per_call(58), per_call(464), per_call(600)
    ratio = t464 / t58
    print(f"SCALING parts ratio={ratio:.1f} t58={t58 * 1000:.2f}ms t600={t600 * 1000:.2f}ms")
    assert t58 < 0.005  # under 5 ms for the fd-sized owner
    assert t600 < 0.050  # under 50 ms for 600 fields
    assert ratio < 12  # O(n) gives about 8 (measured 8.2); a quadratic accident gives about 64


def test_a_type_path_does_not_declare_a_flag():
    text = "#[derive(Parser)]\nstruct Opts {\n    other: foo::Mode,\n}\n"
    s = Span("src/cli.rs", "class", "Opts", 1, 4, text)
    assert evidence_members([s], ["--foo"], rust_syntax) == ([], set())
    assert string_match("--foo", "    other: foo::Mode,\n", cli=True) == 0
    assert string_match("--foo", "    other: foo :: Mode,\n", cli=True) == 0
    assert string_match("--foo", "    other: crate::foo::Mode,\n", cli=True) == 0


def test_a_field_name_still_declares_a_flag():
    text = "#[derive(Parser)]\nstruct Opts {\n    foo: bool,\n    other: foo::Mode,\n}\n"
    s = Span("src/cli.rs", "class", "Opts", 1, 5, text)
    assert evidence_members([s], ["--foo"], rust_syntax) == (["foo"], {("src/cli.rs", 1)})
    assert string_match("--foo", "    foo: bool,\n", cli=True) == 2
    assert string_match("--foo", "    pub foo : bool,\n", cli=True) == 2
    assert string_match("--no-foo", "    pub no_foo: bool,\n", cli=True) == 2
    assert string_match("--foo", '    #[arg(long = "foo")]\n    other: foo::Mode,\n', cli=True) == 2


def test_only_an_attribute_on_the_function_makes_it_parametrised():
    assert is_parametrised('#[test]\nfn plain() {\n    let example = "#[test_case(1)]";\n}\n') is False
    assert is_parametrised("#[test_case(1)]\nfn t(x: i32) {}\n") is True
    assert is_parametrised("// #[test_case(1)]\n#[test]\nfn t() {}\n") is False
    assert is_parametrised("#[test]\nfn t() {\n    // #[test_case(1)]\n}\n") is False
    assert is_parametrised("#[test]\nfn t() {\n    #[test_case(1)]\n    fn inner(x: i32) {}\n}\n") is False
    assert is_parametrised("#[test_case::test_case(1)]\nfn t(x: i32) {}\n") is True
    assert is_parametrised("#[test_case(1)]\n/// Doc.\nfn t(x: i32) {}\n") is True
    assert is_parametrised("    #[test_case(1)]\n    fn t(x: i32) {}\n") is True
