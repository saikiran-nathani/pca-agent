"""Imports follow and member uses (phase 9 T5; the default since T9): a file's imports follow its
first edited span; a span that reads a member a failing test's flag names ranks as evidence."""

from __future__ import annotations

import statistics
import time
from pathlib import Path

import pytest

from pca.context import spans as S
from pca.lang import rust_syntax as R

CARGO = '[package]\nname = "b"\nversion = "0.1.0"\n'
FOLLOW = "whole, imports of a file being edited"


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


def main_rs(helpers: int) -> str:
    """src/main.rs: `<module>` 1, `<imports>` 3, `main` 5-7, `run` 9-..; `run` calls helper_0 .. helper_<n-1>."""
    calls = "".join(f"    helper_{i}(1);\n" for i in range(helpers))
    defs = "".join(f"\nfn helper_{i}(x: i32) -> i32 {{\n    x + {i}\n}}\n" for i in range(helpers))
    return ("mod cli;\n\nuse crate::cli::Opts;\n\nfn main() {\n    std::process::exit(run());\n}\n\n"
            f"fn run() -> i32 {{\n{calls}    0\n}}\n{defs}")


TEST_A = '#[test_case(&["--foo"] ; "a")]\nfn test_x(args: &[&str]) {\n    assert!(args.is_empty());\n}\n'


def repo_a(tmp_path: Path) -> S.Index:
    """Rust: 40 helpers of `run` (43 each) push both import blocks (40) past a 1,024 budget."""
    return S.index(str(write(tmp_path / "a", {"Cargo.toml": CARGO, "src/main.rs": main_rs(40),
                                              "src/cli.rs": opts_rs(3, 1), "tests/t.rs": TEST_A})))


def repo_py(tmp_path: Path) -> S.Index:
    """Python: m.py `<imports>` 1-4 and `seed` 7-20, which calls 12 helpers of h.py (9 lines each)."""
    h = "".join(f"def helper_{i}(x):\n" + "".join(f"    x = x + {j}\n" for j in range(8)) + "    return x\n\n\n"
                for i in range(12))
    m = ("import os\nimport sys\n\nfrom h import " + ", ".join(f"helper_{i}" for i in range(12))
         + "\n\n\ndef seed(x):\n" + "".join(f"    x = helper_{i}(x)\n" for i in range(12))
         + "    return os.path.join(sys.prefix, str(x))\n")
    return S.index(str(write(tmp_path / "py", {"m.py": m, "h.py": h})))


MAIN_B = ("mod cli;\nmod config;\n\nuse crate::cli::Opts;\n\nfn main() {\n    std::process::exit(run());\n}\n\n"
          "fn run() -> i32 {\n    config::construct_config(0)\n}\n")
TEST_B = ('#[test]\nfn test_x() {\n    let o = helper();\n    fd(&["--foo"]);\n}\n\n'
          "fn helper() -> bool {\n    opts.foo\n}\n")


def config_rs() -> str:
    """src/config.rs: `construct_config` 3-122, 120 lines; line 70 reads `opts.foo`."""
    out = ["use crate::cli::Opts;", "", "pub fn construct_config(opts: &Opts) -> i32 {"]
    out += ["    let h = opts.foo;" if ln == 70 else f"    let v{ln} = {ln} + 1;" for ln in range(4, 121)]
    return "\n".join([*out, "    0", "}", ""])


def repo_b(tmp_path: Path, flag: str = "--foo", name: str = "b") -> tuple[Path, S.Index]:
    root = write(tmp_path / name, {"Cargo.toml": CARGO, "src/main.rs": MAIN_B, "src/cli.rs": opts_rs(3, 1),
                                   "src/config.rs": config_rs(), "tests/t.rs": TEST_B.replace("--foo", flag)})
    return root, S.index(str(root))


KW_B = {"nodeid": "tests/t.rs::test_x", "extra_seeds": [("tests/t.rs", 4)], "budget": 1024}
KW_FRAME = {"nodeid": "tests/t.rs::test_x", "extra_seeds": [("tests/t.rs", 4), ("src/config.rs", 10)], "budget": 512}


def build(monkeypatch, idx: S.Index, **kw) -> tuple[S.Context, list]:
    monkeypatch.delenv("PCA_FEATURES", raising=False)
    events: list = []
    ctx = S.build_context(idx, on_decision=lambda *e: events.append(e), **kw)
    return ctx, events


def view(ctx: S.Context) -> list:
    return [(c.span.key, c.start, c.end, c.score, c.why, c.part, c.truncated) for c in ctx.chosen]


def file_lines(root: Path, rel: str, a: int, b: int) -> str:
    return "".join((root / rel).read_text().splitlines(keepends=True)[a - 1:b])


def test_imports_follow_the_first_edited_span(tmp_path, monkeypatch):
    idx = repo_a(tmp_path)
    on, ev_on = build(monkeypatch, idx, extra_seeds=[("tests/t.rs", 3)], budget=1024)
    assert [(e[0], e[1], e[2]) for e in ev_on[:5]] == [
        (1, ("tests/t.rs", 1), "whole"), (2, ("src/cli.rs", 3), "whole"), (45, ("src/cli.rs", 1), FOLLOW),
        (3, ("src/main.rs", 5), "whole"), (46, ("src/main.rs", 3), FOLLOW)]
    assert ev_on[2][3:] == (400, 36) and ev_on[4][3:] == (481, 38)
    assert sorted(e[0] for e in ev_on) == list(range(1, 48))  # every candidate reported once
    imports = [(c.span.key, c.score, c.why) for c in on.chosen if c.span.kind == "imports"]
    assert imports == [(("src/cli.rs", 1), 40, "imports of a file being edited"),
                       (("src/main.rs", 3), 40, "imports of a file being edited")]
    assert not any("<imports>" in label for label, _ in on.dropped)
    assert ("src/main.rs:73-75 helper_5", "budget") in on.dropped


def test_imports_follow_in_python_where_m_is_empty(tmp_path, monkeypatch):
    idx = repo_py(tmp_path)
    on, ev_on = build(monkeypatch, idx, extra_seeds=[("m.py", 8)], budget=800)
    assert ev_on[:2] == [(1, ("m.py", 7), "whole", 0, 130), (14, ("m.py", 1), FOLLOW, 130, 86)]
    assert [label for label, _ in on.dropped] == [f"h.py:{85 + 12 * i}-{94 + 12 * i} helper_{7 + i}" for i in range(5)]


def test_imports_that_do_not_fit_after_the_span_stay_dropped(tmp_path, monkeypatch):
    idx = repo_a(tmp_path)

    def count(text: str) -> int:  # an import block never fits
        return 10**6 if "<imports>" in text.split("\n", 1)[0] else S.estimate_tokens(text)

    kw = {"extra_seeds": [("tests/t.rs", 3)], "budget": 1024, "count": count}
    on, ev_on = build(monkeypatch, idx, **kw)
    assert not any(e[2] == FOLLOW for e in ev_on)
    assert [d for d in on.dropped if "<imports>" in d[0]] == [
        ("src/cli.rs:1-1 <imports>", "budget"), ("src/main.rs:3-3 <imports>", "budget")]


def test_member_uses_ranks_a_reader_at_60_and_shows_the_reading_lines(tmp_path, monkeypatch):
    root, idx = repo_b(tmp_path)
    on, ev_on = build(monkeypatch, idx, **KW_B)
    (e,) = [e for e in ev_on if e[1] == ("src/config.rs", 3)]
    assert (e[0], e[2]) == (2, "parts: 1 chosen, 0 units, owner 2657 bytes")
    (c,) = [c for c in on.chosen if c.span.name == "construct_config"]
    assert (c.part, c.start, c.end, c.score) == (True, 67, 73, 60)
    assert c.why == ("reads a member the failing test names, line 70; "
                     "part of construct_config 3-122, an EDIT replaces only these lines")
    assert c.span.text == file_lines(root, "src/config.rs", 67, 73)


def test_a_frame_that_reads_a_member_keeps_100_and_gains_a_part(tmp_path, monkeypatch):
    _, idx = repo_b(tmp_path)
    why = "raised here; part of construct_config 3-122, an EDIT replaces only these lines"

    def config(ctx):
        return [(c.start, c.end, c.score, c.why, c.part) for c in ctx.chosen if c.span.name == "construct_config"]

    on, _ = build(monkeypatch, idx, **KW_FRAME)
    assert config(on) == [(7, 13, 100, why, True), (67, 73, 100, why, True)]


def test_a_test_span_reading_a_member_is_not_rescored(tmp_path, monkeypatch):
    _, idx = repo_b(tmp_path)
    ctx, _ = build(monkeypatch, idx, **KW_B)
    (c,) = [c for c in ctx.chosen if c.span.name == "helper"]
    assert (c.span.path, c.score, c.why) == ("tests/t.rs", 50, "called by test_x")


def test_evidence_members():
    one_line = "#[derive(Parser)]\npub struct Opts {\n    pub foo: bool, pub bar: bool,\n    pub baz: bool,\n}"
    s = S.Span("src/cli.rs", "class", "Opts", 1, 5, one_line)
    assert S.evidence_members([s], ["--foo"], R) == (["bar", "foo"], {("src/cli.rs", 1)})
    assert S.evidence_members([s], ["--baz", "x.txt"], R) == (["baz"], {("src/cli.rs", 1)})
    assert S.evidence_members([s], ["--zzz"], R) == ([], set())
    assert S.evidence_members([s], [], R) == ([], set())
    plain = S.Span("src/c.rs", "class", "Config", 1, 3, "pub struct Config {\n    pub foo: bool,\n}")
    assert S.evidence_members([plain], ["--foo"], R) == ([], set())  # no clap: `foo:` is not a 2
    f = S.Span("src/a.rs", "function", "f", 1, 1, "fn f() { opts.foo }")
    assert S.evidence_members([f], ["--foo"], R) == ([], set())


def test_member_pattern_and_lines():
    assert S.member_pattern([]) is None
    pat = S.member_pattern(["foo"])
    text = "x.foobar foobar: barfoo: a.foo b.foo() foo: foo::bar Self { foo : 1 } y.foo_1"
    assert [m.group() for m in pat.finditer(text)] == [".foo", ".foo", "foo:", "foo :"]
    s = S.Span("src/a.rs", "function", "f", 10, 14, "a\nopts.foo\nb\nfoo: 1, x.foo\n")
    assert S.member_lines(s, pat) == [11, 13]
    pat2 = S.member_pattern(["a.b", "foo"])  # escaped: the dot is literal
    assert S.member_lines(S.Span("p", "function", "g", 1, 2, "x.aXb\nx.a.b\n"), pat2) == [2]


def names(k: int) -> list[str]:
    """k member names sharing the prefix `foo`: foo, foo_1 .. foo_<k-1>."""
    return ["foo"] + [f"foo_{i}" for i in range(1, k)]


FILLER = "    let value_{i} = other.foobar + compute(barfoo, {i});\n"
HIT = "    let h = opts.{n} + 1; Config {{ {n}: true }};\n"


def corpus(kb: int, dense: bool, k: int) -> tuple[list[S.Span], list[int]]:
    """About `kb` KB of Rust split into 81 spans (fewer when dense), and the file lines that read a member:
    every line when dense, else one line in 100. Filler reads `foobar` and `barfoo`, never a name."""
    nm, lines, hits, size = names(k), [], [], 0
    while size < kb * 1024:
        i = len(lines)
        if dense or i % 100 == 50:
            lines.append(HIT.format(n=nm[i % k]))
            hits.append(i + 1)
        else:
            lines.append(FILLER.format(i=i))
        size += len(lines[-1])
    per = len(lines) // 81 + 1
    spans = [S.Span("src/a.rs", "function", f"f{j}", j + 1, j + len(lines[j:j + per]), "".join(lines[j:j + per]))
             for j in range(0, len(lines), per)]
    return spans, hits


def per_call(spans: list[S.Span], pat, calls: int, repeats: int = 5) -> float:
    """Seconds per scan of every span, the median of `repeats` timed runs of `calls` scans each."""
    runs = []
    for _ in range(repeats):
        start = time.perf_counter()
        for _ in range(calls):
            for s in spans:
                S.member_lines(s, pat)
        runs.append((time.perf_counter() - start) / calls)
    return statistics.median(runs)


@pytest.mark.parametrize("dense", [False, True])
@pytest.mark.parametrize("k", [1, 5, 58])
def test_scaling_member_lines(k, dense):
    pat = S.member_pattern(names(k))
    small, hits = corpus(90, dense, k)
    large, _ = corpus(720, dense, k)
    assert [ln for s in small for ln in S.member_lines(s, pat)] == hits  # exact lines; foo never in foobar
    t90, t720 = per_call(small, pat, calls=40), per_call(large, pat, calls=5)
    ratio = t720 / t90
    print(f"SCALING member_lines k={k} dense={dense} ratio={ratio:.1f} t90={t90 * 1000:.2f}ms "
          f"t720={t720 * 1000:.2f}ms spans={len(small)}")
    assert t90 * 40 >= 0.020  # a timed run lasts at least 20 ms
    assert t90 < 0.010  # the op's budget: under 10 ms per build at about 90 KB
    assert ratio < 20  # linear gives about 8; a quadratic accident about 64
