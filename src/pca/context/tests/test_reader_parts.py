"""Member uses, amended (phase 9 T5b; the default since T9): readers are functions and methods
only, and a lifted reader whose whole cost exceeds READER_SHARE of the budget is shown as the parts
around its reading lines."""

from __future__ import annotations

from pathlib import Path

from pca.context import spans as S

CARGO = '[package]\nname = "r"\nversion = "0.1.0"\n'
CONFIG = ("src/config.rs", 3)  # `config`, 3-122, 2,647 bytes; reads opts.foo at line 70
SHOW = ("src/config.rs", 124)  # `show`, 124-129; reads opts.foo at line 127
COLORS = ("src/main.rs", 6)  # `<module>` 6-6: the const COLORS, whose string holds `*.foo=1`
OTHER = ("src/main.rs", 8)  # `Other` 8-11, a plain struct declaring `foo: bool`
LIFTED_WHY = "reads a member the failing test names, line 70"
PART_WHY = LIFTED_WHY + "; part of config 3-122, an EDIT replaces only these lines"


def write(root: Path, files: dict[str, str]) -> Path:
    for rel, text in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
    return root


def opts_rs(n: int, foo_at: int) -> str:
    """src/cli.rs: clap struct `Opts` of n bool fields; field `foo_at` is `foo`, the others `field_<i>`; three
    doc lines each, so field i is file lines 5+4i .. 8+4i and Opts is lines 3 .. 5+4n."""
    out = ["use clap::Parser;", "", "#[derive(Parser)]", "pub struct Opts {"]
    for i in range(n):
        name = "foo" if i == foo_at else f"field_{i}"
        out += [f"    /// Field {i}: this switch changes one behaviour of the search in a documented way.",
                "    /// It is off by default, and the command line turns it on for one run only.",
                f"    /// See the manual page, section {i}, for the long description of what it does.",
                f"    pub {name}: bool,"]
    out += ["}", ""]
    return "\n".join(out)


MAIN = ("mod cli;\nmod config;\n\nuse crate::cli::Opts;\n\n"
        'const COLORS: &str = "di=34:ln=36:*.foo=1:*.bar=2";\n\n'
        'pub struct Other {\n    /// Not the flag "--foo": a second switch of the same name.\n    pub foo: bool,\n}\n\n'
        "fn main() {\n    std::process::exit(run());\n}\n\n"
        "fn run() -> i32 {\n    config::config(0) + config::show(0) + COLORS.len() as i32\n}\n")
TEST = '#[test]\nfn test_x() {\n    fd(&["--foo"]);\n}\n'


def config_rs() -> str:
    """src/config.rs: `config` 3-122 (120 lines; line 70 reads `opts.foo`) and `show` 124-129 (line 127)."""
    out = ["use crate::cli::Opts;", "", "pub fn config(opts: &Opts) -> i32 {"]
    out += ["    let h = opts.foo;" if ln == 70 else f"    let v{ln} = {ln} + 1;" for ln in range(4, 121)]
    out += ["    0", "}", "", "pub fn show(opts: &Opts) -> bool {", "    let a = 1;", "    let b = 2;",
            "    let h = opts.foo;", "    h && a < b", "}", ""]
    return "\n".join(out)


def repo(tmp_path: Path) -> tuple[Path, S.Index]:
    root = write(tmp_path / "r", {"Cargo.toml": CARGO, "src/main.rs": MAIN, "src/cli.rs": opts_rs(3, 1),
                                  "src/config.rs": config_rs(), "tests/t.rs": TEST})
    return root, S.index(str(root))


KW = {"nodeid": "tests/t.rs::test_x", "extra_seeds": [("tests/t.rs", 3)]}
KW_FRAME = {"nodeid": "tests/t.rs::test_x", "extra_seeds": [("tests/t.rs", 3), ("src/config.rs", 10)]}


def build(monkeypatch, idx: S.Index, **kw) -> tuple[S.Context, dict]:
    """The context, and each candidate's on_decision event (rank, key, decision, before, tokens) by key."""
    monkeypatch.delenv("PCA_FEATURES", raising=False)
    events: list = []
    ctx = S.build_context(idx, on_decision=lambda *e: events.append(e), **kw)
    return ctx, {e[1]: e for e in events}


def whole(ctx: S.Context, key: tuple[str, int]) -> S.Chosen:
    (c,) = [c for c in ctx.chosen if c.span.key == key]
    return c


def file_lines(root: Path, rel: str, a: int, b: int) -> str:
    return "".join((root / rel).read_text().splitlines(keepends=True)[a - 1:b])


def test_reader_share_is_one_eighth():
    assert S.READER_SHARE == 0.125


def test_module_code_is_not_a_reader(tmp_path, monkeypatch):
    _, idx = repo(tmp_path)
    on, _ = build(monkeypatch, idx, budget=8192, **KW)
    assert (whole(on, COLORS).score, whole(on, COLORS).why) == (35, "module code of a seed file")
    c = whole(on, CONFIG)
    assert (c.score, c.why, c.part, c.start, c.end) == (60, LIFTED_WHY, False, 3, 122)
    assert (whole(on, SHOW).score, whole(on, SHOW).why) == (60, "reads a member the failing test names, line 127")


def test_a_non_owner_struct_is_not_a_reader(tmp_path, monkeypatch):
    _, idx = repo(tmp_path)
    on, _ = build(monkeypatch, idx, budget=8192, **KW)
    why = "holds '--foo', which the test passes"
    assert (whole(on, OTHER).score, whole(on, OTHER).why) == (45, why)
    assert not any("reads a member" in c.why for c in on.chosen if c.span.path == "src/main.rs")


def test_a_big_lifted_reader_is_shown_as_its_reading_parts(tmp_path, monkeypatch):
    root, idx = repo(tmp_path)
    ctx, ev = build(monkeypatch, idx, budget=4096, **KW)
    assert ev[CONFIG] == (2, CONFIG, "parts: 1 chosen, 0 units, owner 2647 bytes", 37, 114)
    (c,) = [c for c in ctx.chosen if c.span.path == "src/config.rs" and c.span.name == "config"]
    assert (c.part, c.start, c.end, c.score, c.why, c.tokens) == (True, 67, 73, 60, PART_WHY, 114)
    assert c.owner is not None and c.owner.key == CONFIG
    assert c.span.text == file_lines(root, "src/config.rs", 67, 73)
    assert not any(c.span.key == CONFIG for c in ctx.chosen)  # never whole
    assert ev[SHOW][2] == "whole"


def test_a_small_lifted_reader_stays_whole(tmp_path, monkeypatch):
    _, idx = repo(tmp_path)
    ctx, ev = build(monkeypatch, idx, budget=4096, **KW)
    assert ev[SHOW] == (3, SHOW, "whole", 151, 75)
    c = whole(ctx, SHOW)
    assert (c.part, c.start, c.end, c.score) == (False, 124, 129, 60)


def test_the_share_boundary(tmp_path, monkeypatch):
    _, idx = repo(tmp_path)  # `config` costs 1,016 tokens whole with its lifted reason
    monkeypatch.setattr(S, "READER_SHARE", 1016 / 4096)  # int(4096 * share) == 1016: not over, so whole
    _, ev = build(monkeypatch, idx, budget=4096, **KW)
    assert ev[CONFIG] == (2, CONFIG, "whole", 37, 1016)
    monkeypatch.setattr(S, "READER_SHARE", 1015 / 4096)  # 1,016 > 1,015: parts
    _, ev = build(monkeypatch, idx, budget=4096, **KW)
    assert ev[CONFIG][2] == "parts: 1 chosen, 0 units, owner 2647 bytes"


def test_a_big_reader_with_no_part_that_fits_goes_on_whole(tmp_path, monkeypatch):
    _, idx = repo(tmp_path)

    def count(text: str) -> int:  # a part never fits; everything else is priced as usual
        return 10**6 if "an EDIT replaces only these lines" in text.split("\n", 1)[0] else S.estimate_tokens(text)

    ctx, ev = build(monkeypatch, idx, budget=4096, count=count, **KW)
    assert ev[CONFIG] == (2, CONFIG, "whole", 37, 1016)
    assert whole(ctx, CONFIG).why == LIFTED_WHY


def test_a_frame_reader_is_not_lifted_and_stays_whole(tmp_path, monkeypatch):
    _, idx = repo(tmp_path)
    ctx, ev = build(monkeypatch, idx, budget=4096, **KW_FRAME)
    assert ev[CONFIG] == (1, CONFIG, "whole", 0, 1003)
    c = whole(ctx, CONFIG)
    assert (c.part, c.start, c.end, c.score, c.why) == (False, 3, 122, 100, "raised here")
