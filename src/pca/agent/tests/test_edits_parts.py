"""The patch builder edits a part (phase 9 T4): an EDIT on a part replaces exactly its displayed lines."""

from __future__ import annotations

import difflib
from pathlib import Path

from pca.agent.edits import build_patch
from pca.context import spans as S

CARGO = '[package]\nname = "b"\nversion = "0.1.0"\n'
MAIN_RS = ("mod cli;\n\nuse crate::cli::Opts;\n\nfn main() {\n    std::process::exit(run());\n}\n\n"
           "fn run() -> i32 {\n    0\n}\n")
TEST_RS = ('#[test_case(&["--foo", "--bar"] ; "a")]\nfn test_x(args: &[&str]) {\n'
           "    assert!(args.is_empty());\n}\n")
NODEID = "tests/t.rs::test_x::a"
FRAME = ("tests/t.rs", 3)
NEW_FOO = "    /// Field 0, renamed.\n    /// Now a count.\n    pub foo: u8,"
NEW_BAR = "    /// Field 1.\n    /// Gone quiet.\n    pub bar: u16,"


def opts_rs(n: int = 60) -> str:
    """src/cli.rs: clap struct `Opts` (lines 3 .. 5+3n) of n fields, two doc lines each, so field i is file
    lines 5+3i .. 7+3i: `foo` is 5-7, `bar` is 8-10, the rest `field_<i>`."""
    out = ["use clap::Parser;", "", "#[derive(Parser)]", "pub struct Opts {"]
    for i in range(n):
        name = {0: "foo", 1: "bar"}.get(i, f"field_{i}")
        out += [f"    /// Field {i}: this switch changes one behaviour of the search in a documented way.",
                "    /// It is off by default, and the command line turns it on for one run only.",
                f"    pub {name}: bool,"]
    out += ["}", ""]
    return "\n".join(out)


def big_py() -> str:
    """m.py: `big` 1-302 (file line L holds `x = x + <L-2>`), `other` 305-306, `f` 309-317 whose 7-line
    docstring is folded."""
    src = "def big(x):\n" + "".join(f"    x = x + {i}\n" for i in range(300)) + "    return x\n"
    src += "\n\ndef other(x):\n    return x - 1\n"
    src += '\n\ndef f(x):\n    """Doc.\n\n    a\n    b\n    c\n    d\n    """\n    return x - 2\n'
    return src


def write(root: Path, files: dict[str, str]) -> Path:
    for rel, text in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
    return root


def rust_ctx(tmp_path: Path, monkeypatch, name: str = "r") -> tuple[Path, S.Context]:
    root = write(tmp_path / name, {"Cargo.toml": CARGO, "src/main.rs": MAIN_RS, "src/cli.rs": opts_rs(),
                                   "tests/t.rs": TEST_RS})
    monkeypatch.delenv("PCA_FEATURES", raising=False)
    return root, S.build_context(S.index(str(root)), nodeid=NODEID, extra_seeds=[FRAME], budget=2048)


def py_ctx(tmp_path: Path, monkeypatch) -> tuple[Path, S.Context]:
    root = write(tmp_path / "p", {"m.py": big_py()})
    monkeypatch.delenv("PCA_FEATURES", raising=False)
    seeds = [("m.py", 306), ("m.py", 317), ("m.py", 150)]  # the last is innermost: `big`, scored 100
    return root, S.build_context(S.index(str(root)), extra_seeds=seeds, budget=512)


def ids(ctx: S.Context) -> dict[str, int]:
    return {c.span.name: i for i, c in enumerate(ctx.chosen, 1)}


def replace_lines(text: str, a: int, b: int, new: str) -> str:
    """`text` with file lines a..b replaced by `new` plus a newline."""
    lines = text.splitlines(keepends=True)
    return "".join(lines[:a - 1]) + new + "\n" + "".join(lines[b:])


def changed_lines(before: str, after: str) -> set[int]:
    """1-based lines of `before` that a diff to `after` replaces or deletes."""
    sm = difflib.SequenceMatcher(a=before.splitlines(), b=after.splitlines(), autojunk=False)
    return {i + 1 for tag, i1, i2, _, _ in sm.get_opcodes() if tag != "equal" for i in range(i1, i2)}


def test_the_rust_fixture_shows_two_parts_of_one_owner(tmp_path, monkeypatch):
    root, ctx = rust_ctx(tmp_path, monkeypatch)
    parts = [(c.span.kind, c.span.name, c.start, c.end, c.part, c.truncated, c.elided) for c in ctx.chosen if c.part]
    assert parts == [("part", "Opts.foo", 5, 7, True, False, False), ("part", "Opts.bar", 8, 10, True, False, False)]
    lines = (root / "src/cli.rs").read_text().splitlines(keepends=True)
    for c in ctx.chosen:
        if c.part:
            assert c.span.text == c.text == "".join(lines[c.start - 1:c.end])
            assert (c.owner.name, c.owner.start, c.owner.end) == ("Opts", 3, 185)


def test_a_part_edit_changes_only_its_lines(tmp_path, monkeypatch, apply_check):
    root, ctx = rust_ctx(tmp_path, monkeypatch)
    n = ids(ctx)["Opts.foo"]
    before = (root / "src/cli.rs").read_text()
    pr = build_patch(str(root), ctx.chosen, [(n, NEW_FOO)])
    assert pr.ok, pr.detail
    assert (pr.files, pr.spans, pr.retargeted) == (["src/cli.rs"], [n], [])
    assert pr.after["src/cli.rs"] == replace_lines(before, 5, 7, NEW_FOO)
    assert changed_lines(before, pr.after["src/cli.rs"]) == {5, 6, 7}
    assert apply_check(str(root), pr.patch, "src/cli.rs") == pr.after["src/cli.rs"]


def test_a_dedented_part_is_reindented(tmp_path, monkeypatch):
    root, ctx = rust_ctx(tmp_path, monkeypatch)
    before = (root / "src/cli.rs").read_text()
    dedented = "\n".join(line.strip() for line in NEW_FOO.splitlines())
    pr = build_patch(str(root), ctx.chosen, [(ids(ctx)["Opts.foo"], dedented)])
    assert pr.ok and pr.after["src/cli.rs"] == replace_lines(before, 5, 7, NEW_FOO)


def test_two_parts_of_one_owner_are_both_applied(tmp_path, monkeypatch):
    root, ctx = rust_ctx(tmp_path, monkeypatch)
    foo, bar = ids(ctx)["Opts.foo"], ids(ctx)["Opts.bar"]
    before = (root / "src/cli.rs").read_text()
    pr = build_patch(str(root), ctx.chosen, [(foo, NEW_FOO), (bar, NEW_BAR)])
    assert pr.ok, pr.detail
    assert pr.spans == sorted([foo, bar])
    assert pr.after["src/cli.rs"] == replace_lines(replace_lines(before, 8, 10, NEW_BAR), 5, 7, NEW_FOO)
    assert changed_lines(before, pr.after["src/cli.rs"]) == set(range(5, 11))


def test_a_part_whose_lines_changed_is_refused_as_stale(tmp_path, monkeypatch):
    root, ctx = rust_ctx(tmp_path, monkeypatch)
    n = ids(ctx)["Opts.foo"]
    path = root / "src/cli.rs"
    path.write_text(path.read_text().replace("Field 0: this switch", "Field 0: the switch"))  # line 5
    pr = build_patch(str(root), ctx.chosen, [(n, NEW_FOO)])
    assert not pr.ok
    assert pr.detail == f"EDIT {n}: src/cli.rs changed since it was read; refusing a stale edit."


def test_a_line_inserted_above_a_part_makes_it_stale(tmp_path, monkeypatch):
    root, ctx = rust_ctx(tmp_path, monkeypatch)
    path = root / "src/cli.rs"
    path.write_text("// a note\n" + path.read_text())
    pr = build_patch(str(root), ctx.chosen, [(ids(ctx)["Opts.foo"], NEW_FOO)])
    assert not pr.ok and "changed since it was read" in pr.detail


def test_a_change_outside_the_part_is_not_stale(tmp_path, monkeypatch):
    root, ctx = rust_ctx(tmp_path, monkeypatch)
    path = root / "src/cli.rs"
    path.write_text(path.read_text().replace("Field 5: this switch", "Field 5: the switch"))  # line 20
    now = path.read_text()
    pr = build_patch(str(root), ctx.chosen, [(ids(ctx)["Opts.foo"], NEW_FOO)])
    assert pr.ok, pr.detail
    assert pr.after["src/cli.rs"] == replace_lines(now, 5, 7, NEW_FOO)


def test_a_part_rewrite_that_breaks_the_file_is_refused_with_the_line(tmp_path, monkeypatch):
    root, ctx = rust_ctx(tmp_path, monkeypatch)
    pr = build_patch(str(root), ctx.chosen, [(ids(ctx)["Opts.foo"], "    pub foo: bool,\n    }}")])
    assert not pr.ok
    assert pr.detail == ("the edited src/cli.rs does not parse (line 6). "
                         "Rewrite the whole span, keeping valid rust syntax.")


def test_the_python_fixture_shows_a_part_beside_a_folded_whole_span(tmp_path, monkeypatch):
    _, ctx = py_ctx(tmp_path, monkeypatch)
    got = [(c.span.kind, c.span.name, c.start, c.end, c.part, c.truncated, c.elided) for c in ctx.chosen]
    assert got == [("part", "big", 147, 153, True, False, False),
                   ("function", "other", 305, 306, False, False, False),
                   ("function", "f", 309, 317, False, False, True)]


def test_an_edit_on_a_part_is_never_retargeted(tmp_path, monkeypatch):
    root, ctx = py_ctx(tmp_path, monkeypatch)
    n = ids(ctx)["big"]  # the part: its code defines `other`, a whole span also shown
    pr = build_patch(str(root), ctx.chosen, [(n, "def other(x):\n    return 1")])
    assert pr.ok, pr.detail
    assert (pr.retargeted, pr.spans) == ([], [n])
    assert pr.after["m.py"] == replace_lines(big_py(), 147, 153, "    def other(x):\n        return 1")


def test_no_edit_is_retargeted_onto_a_part(tmp_path, monkeypatch):
    root, ctx = py_ctx(tmp_path, monkeypatch)
    o = ids(ctx)["other"]  # its code defines `big`; only a part of `big` is shown
    pr = build_patch(str(root), ctx.chosen, [(o, "def big(x):\n    return 0")])
    assert pr.ok, pr.detail
    assert (pr.retargeted, pr.spans) == ([], [o])
    rroot, rctx = rust_ctx(tmp_path, monkeypatch, "r2")
    run = ids(rctx)["run"]  # its code defines `foo`; the part Opts.foo is short-named `foo`
    pr = build_patch(str(rroot), rctx.chosen, [(run, "fn foo() -> i32 {\n    1\n}")])
    assert pr.ok, pr.detail
    assert (pr.retargeted, pr.spans) == ([], [run])


def test_a_folded_whole_span_beside_a_part_gets_its_docstring_back(tmp_path, monkeypatch):
    root, ctx = py_ctx(tmp_path, monkeypatch)
    f = ids(ctx)["f"]
    want = big_py().replace("    return x - 2\n", "    return x + 2\n")
    pr = build_patch(str(root), ctx.chosen, [(f, "def f(x):\n    return x + 2")])
    assert pr.ok and pr.after["m.py"] == want
    pr = build_patch(str(root), ctx.chosen, [(f, f"def f(x):\n    {S.ELIDED}\n    return x + 2")])
    assert pr.ok and pr.after["m.py"] == want


def test_a_part_and_a_folded_span_edited_together(tmp_path, monkeypatch):
    root, ctx = py_ctx(tmp_path, monkeypatch)
    f, n = ids(ctx)["f"], ids(ctx)["big"]
    part = "".join(f"    x = x + {i}\n" for i in range(145, 152)).replace("x + 148", "x * 2").rstrip("\n")
    pr = build_patch(str(root), ctx.chosen, [(f, "def f(x):\n    return x + 2"), (n, part)])
    assert pr.ok, pr.detail
    assert pr.spans == sorted([f, n])
    want = replace_lines(big_py(), 147, 153, part).replace("    return x - 2\n", "    return x + 2\n")
    assert pr.after["m.py"] == want


STRING_PY = 'def f():\n    return """\nhello\n"""\n'
END_PY = "def f():\n    x = 1\n    return x\n"


def string_part() -> S.Chosen:
    """The part `hello\\n`, line 3 of STRING_PY, cut from `f` (lines 1-4) as pick_parts cuts it."""
    owner = S.Span("m.py", "function", "f", 1, 4, STRING_PY)
    s = S.Span("m.py", "part", "f", 3, 3, "hello\n")
    return S.Chosen(s, 100, "raised here", s.text, 3, 3, 10, part=True, owner=owner)


def end_part(eol: str) -> S.Chosen:
    """The part `    return x`, END_PY's last line: as the index cuts it, its text has no line ending."""
    owner = S.Span("m.py", "function", "f", 1, 3, END_PY.replace("\n", eol).removesuffix(eol))
    s = S.Span("m.py", "part", "f", 3, 3, "    return x")
    return S.Chosen(s, 100, "raised here", s.text, 3, 3, 10, part=True, owner=owner)


def test_a_part_whose_last_line_gained_trailing_spaces_is_stale(tmp_path):
    (tmp_path / "m.py").write_text(STRING_PY.replace("hello\n", "hello  \n"))
    pr = build_patch(str(tmp_path), [string_part()], [(1, "world")])
    assert not pr.ok
    assert pr.detail == "EDIT 1: m.py changed since it was read; refusing a stale edit."


def test_an_unchanged_part_inside_a_string_is_edited(tmp_path):
    (tmp_path / "m.py").write_text(STRING_PY)
    pr = build_patch(str(tmp_path), [string_part()], [(1, "world")])
    assert pr.ok, pr.detail
    assert pr.after["m.py"] == STRING_PY.replace("hello\n", "world\n")


def test_a_part_ending_its_owner_has_no_newline_and_is_not_stale(tmp_path):
    (tmp_path / "m.py").write_text(END_PY)
    pr = build_patch(str(tmp_path), [end_part("\n")], [(1, "    return x + 1")])
    assert pr.ok, pr.detail
    assert pr.after["m.py"] == "def f():\n    x = 1\n    return x + 1\n"


def test_a_crlf_part_ending_its_owner_is_not_stale(tmp_path):
    (tmp_path / "m.py").write_bytes(END_PY.replace("\n", "\r\n").encode())
    pr = build_patch(str(tmp_path), [end_part("\r\n")], [(1, "    return x + 1")])
    assert pr.ok, pr.detail
    assert pr.after["m.py"] == "def f():\r\n    x = 1\r\n    return x + 1\n"


def test_a_part_ending_its_owner_with_trailing_spaces_added_is_stale(tmp_path):
    (tmp_path / "m.py").write_text(END_PY.replace("return x\n", "return x  \n"))
    pr = build_patch(str(tmp_path), [end_part("\n")], [(1, "    return x + 1")])
    assert not pr.ok and "changed since it was read" in pr.detail


def test_an_empty_edit_deletes_a_whole_part(tmp_path, monkeypatch):
    root, ctx = py_ctx(tmp_path, monkeypatch)
    n = ids(ctx)["big"]  # the part, lines 147-153
    lines = big_py().splitlines(keepends=True)
    want = "".join(lines[:146] + lines[153:])
    for code in ("", "  \n\n"):
        pr = build_patch(str(root), ctx.chosen, [(n, code)])
        assert pr.ok, pr.detail
        assert pr.after["m.py"] == want
        assert changed_lines(big_py(), pr.after["m.py"]) == set(range(147, 154))


def test_an_empty_edit_deletes_a_whole_span_without_a_blank_line(tmp_path, monkeypatch):
    root, ctx = py_ctx(tmp_path, monkeypatch)
    pr = build_patch(str(root), ctx.chosen, [(ids(ctx)["other"], "")])
    assert pr.ok, pr.detail
    assert pr.after["m.py"] == big_py().replace("def other(x):\n    return x - 1\n", "")


def test_an_empty_edit_deletes_a_folded_whole_span(tmp_path, monkeypatch):
    root, ctx = py_ctx(tmp_path, monkeypatch)
    pr = build_patch(str(root), ctx.chosen, [(ids(ctx)["f"], "")])
    assert pr.ok, pr.detail
    assert pr.after["m.py"] == big_py()[:big_py().index("def f(x):")]
