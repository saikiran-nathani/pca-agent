"""Parts: editable parts of spans too big to show whole (phase 9 T3; the default since T9)."""

from __future__ import annotations

import statistics
import time
from pathlib import Path

import pytest

from pca.context import spans as S
from pca.lang import rust_syntax as R
from pca.sandbox.verify import TEST_PATH

CARGO = "[package]\nname = \"b\"\nversion = \"0.1.0\"\n"
TEST_RS = (
    "#[test_case(&[\"--foo\"] ; \"a\")]\n"
    "fn test_x(args: &[&str]) {\n"
    "    assert!(args.is_empty());\n"
    "}\n"
    "\n"
    "#[test]\n"
    "fn test_plain() {\n"
    "    assert!(true);\n"
    "}\n"
)
NODEID = "tests/t.rs::test_x::a"
FRAME = ("tests/t.rs", 3)
TZ = "src/plugin/tz.js"


def opts_rs(n: int, foo_at: int = 30) -> str:
    """src/cli.rs: clap struct `Opts` of n bool fields whose ONLY clap marker is the owner's #[derive(Parser)].
    Field `foo_at` is `foo`, the others `field_<i>`; three doc lines each, so field i is file lines
    5+4i .. 8+4i and Opts is lines 3 .. 5+4n."""
    out = ["use clap::Parser;", "", "#[derive(Parser)]", "pub struct Opts {"]
    for i in range(n):
        name = "foo" if i == foo_at else f"field_{i}"
        out += [f"    /// Field {i}: this switch changes one behaviour of the search in a documented way.",
                "    /// It is off by default, and the command line turns it on for one run only.",
                f"    /// See the manual page, section {i}, for the long description of what it does.",
                f"    pub {name}: bool,"]
    out += ["}", ""]
    return "\n".join(out)


def main_rs(helpers: int = 0) -> str:
    """src/main.rs: `main` calls `run`; `run` calls helper_0 .. helper_<helpers-1>, defined below it."""
    calls = "".join(f"    helper_{i}(1);\n" for i in range(helpers))
    defs = "".join(f"\nfn helper_{i}(x: i32) -> i32 {{\n    x + {i}\n}}\n" for i in range(helpers))
    return ("mod cli;\n\nuse crate::cli::Opts;\n\nfn main() {\n    std::process::exit(run());\n}\n\n"
            f"fn run() -> i32 {{\n{calls}    0\n}}\n{defs}")


def write(root: Path, files: dict[str, str]) -> Path:
    for rel, text in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
    return root


def rust_repo(root: Path, fields: int, helpers: int = 0, foo_at: int = 30) -> Path:
    return write(root, {"Cargo.toml": CARGO, "src/main.rs": main_rs(helpers),
                        "src/cli.rs": opts_rs(fields, foo_at), "tests/t.rs": TEST_RS})


def big_py(n: int) -> str:
    """m.py: `def big(x):`, n lines `    x = x + <i>` (file line L holds i = L - 2), `    return x`: 1..n+2."""
    return "def big(x):\n" + "".join(f"    x = x + {i}\n" for i in range(n)) + "    return x\n"


def tz_overlap_js() -> str:
    """<module> 1-217 holds proto.tz 3-5, 200 filler lines 6-205 and proto.late 206-216."""
    lines = ["export default (o, c, d) => {", "  const proto = c.prototype;",
             "  proto.tz = function (t) {", "    return t;", "  };"]
    lines += [f"  const v{i} = {i};" for i in range(200)]
    lines.append("  proto.late = function (t) {")
    lines += [f"    t = t + {i};" for i in range(8)]
    lines += ["    return t;", "  };", "};", ""]
    return "\n".join(lines)


def tz_big_js() -> str:
    """<module> 1-126 holds proto.big 3-125."""
    lines = ["export default (o, c, d) => {", "  const proto = c.prototype;", "  proto.big = function (t) {"]
    lines += [f"    t = t + {i};" for i in range(120)]
    lines += ["    return t;", "  };", "};", ""]
    return "\n".join(lines)


ORDER = ('#[derive(Parser)]\npub struct Opts {\n    #[arg(long = "beta")]\n    pub beta: bool,\n'
         '    pub gamma: bool,\n    /// Default: "always".\n    pub colour: bool,\n    pub delta: bool,\n}')
FN = "fn f(a: &str) -> i32 {\n" + "".join(
    '    if a == "--foo" { return 1; }\n' if ln in (10, 50) else "    let x = 1;\n" for ln in range(2, 60)) + "}"


def build(monkeypatch, idx, **kw):
    monkeypatch.delenv("PCA_FEATURES", raising=False)
    return S.build_context(idx, **kw)


def file_lines(root: Path, rel: str, a: int, b: int) -> str:
    return "".join((root / rel).read_text().splitlines(keepends=True)[a - 1:b])


def P(c):
    return (c.span.kind, c.span.name, c.start, c.end, c.part, c.truncated)


def rw(owner: S.Span) -> str:
    return f"; part of {owner.name} {owner.start}-{owner.end}, an EDIT replaces only these lines"


def py_idx(tmp_path: Path, name: str, n: int = 300) -> tuple[Path, S.Index]:
    root = write(tmp_path / name, {"m.py": big_py(n)})
    return root, S.index(str(root))


def test_nodeid_resolves_a_parametrised_test(tmp_path, monkeypatch):
    idx = S.index(str(rust_repo(tmp_path / "r", 60)))
    monkeypatch.delenv("PCA_FEATURES", raising=False)
    t = S.span_for_nodeid(idx, NODEID)
    assert t is not None and (t.name, t.start, t.end) == ("test_x", 1, 4)
    assert S.span_for_nodeid(idx, "tests/t.rs::test_plain::a") is None
    t2 = S.span_for_nodeid(idx, "tests/t.rs::test_x")
    assert t2 is not None and t2.name == "test_x"


def test_a_clap_field_is_an_editable_part(tmp_path, monkeypatch):
    root = rust_repo(tmp_path / "r", 60)
    idx = S.index(str(root))
    ctx = build(monkeypatch, idx, nodeid=NODEID, extra_seeds=[FRAME], budget=2048)
    parts = [c for c in ctx.chosen if c.part]
    assert len(parts) == 1
    c = parts[0]
    assert P(c) == ("part", "Opts.foo", 125, 128, True, False)
    assert c.span.text == c.text == file_lines(root, "src/cli.rs", 125, 128)
    assert (c.owner.name, c.owner.start, c.owner.end) == ("Opts", 3, 245)
    assert c.score == 46
    assert c.why == ("holds '--foo', which the test passes; part of Opts 3-245, "
                     "an EDIT replaces only these lines")
    assert "src/cli.rs:125-128 Opts.foo  (holds '--foo'" in ctx.text
    assert not any("Opts" in label for label, _ in ctx.dropped)
    assert ctx.detail == ""


def test_parts_report_one_decision(tmp_path, monkeypatch):
    idx = S.index(str(rust_repo(tmp_path / "r", 60)))
    ev: list = []
    ctx = build(monkeypatch, idx, nodeid=NODEID, extra_seeds=[FRAME], budget=2048,
                on_decision=lambda *e: ev.append(e))
    opts = next(s for s in idx.by_path["src/cli.rs"] if s.name == "Opts")
    (e,) = [e for e in ev if e[1] == ("src/cli.rs", 3)]
    c = next(c for c in ctx.chosen if c.part)
    assert e[2] == f"parts: 1 chosen, 60 units, owner {len(opts.text.encode())} bytes"
    assert len(opts.text.encode()) == 16502
    assert e[4] == c.tokens


def test_a_seed_over_the_budget_gets_a_part_around_its_frame(tmp_path, monkeypatch):
    root, idx = py_idx(tmp_path, "p")
    ctx = build(monkeypatch, idx, extra_seeds=[("m.py", 150)], budget=512)
    (c,) = ctx.chosen
    assert P(c) == ("part", "big", 147, 153, True, False)
    assert c.span.text == file_lines(root, "m.py", 147, 153)
    assert c.why == "raised here; part of big 1-302, an EDIT replaces only these lines"


def test_the_margin_shrinks_to_zero_before_the_part_is_dropped(tmp_path, monkeypatch):
    _, idx = py_idx(tmp_path, "p")
    pwhy = "raised here; part of big 1-302, an EDIT replaces only these lines"
    budget = S.estimate_tokens(S._chunk("m.py", 150, 150, "big", pwhy, "    x = x + 148\n"))
    ctx = build(monkeypatch, idx, extra_seeds=[("m.py", 150)], budget=budget)
    assert [P(c) for c in ctx.chosen] == [("part", "big", 150, 150, True, False)]
    assert ctx.tokens == budget


def test_two_clusters_are_two_disjoint_parts(tmp_path, monkeypatch):
    root, idx = py_idx(tmp_path, "p", 400)
    ctx = build(monkeypatch, idx, extra_seeds=[("m.py", 100), ("m.py", 200)], budget=1024)
    assert [(c.start, c.end) for c in ctx.chosen] == [(97, 103), (197, 203)]
    for c in ctx.chosen:
        assert c.part and not c.truncated
        assert c.span.text == c.text == file_lines(root, "m.py", c.start, c.end)


def test_close_evidence_is_one_part(tmp_path, monkeypatch):
    _, idx = py_idx(tmp_path, "p", 400)
    ctx = build(monkeypatch, idx, extra_seeds=[("m.py", 100), ("m.py", 115)], budget=1024)
    assert [(c.part, c.start, c.end) for c in ctx.chosen] == [(True, 97, 118)]


def test_a_failing_test_keeps_its_readonly_window(tmp_path, monkeypatch):
    text = "def test_big():\n" + "".join(f"    x = {i}\n" for i in range(100)) + "    assert x\n"
    root = write(tmp_path / "p", {"tests/test_m.py": text})
    idx = S.index(str(root))
    ctx = build(monkeypatch, idx, extra_seeds=[("tests/test_m.py", 50)], budget=1024)
    assert [(c.span.name, c.start, c.end, c.why, c.truncated) for c in ctx.chosen] == [
        ("test_big", 50, 102, "raised here, windowed", True)]
    assert not any(c.part for c in ctx.chosen)


def test_a_nested_candidate_disjoint_from_a_part_is_packed_an_overlapping_one_is_not(tmp_path, monkeypatch):
    root = write(tmp_path / "t", {"package.json": "{}\n", TZ: tz_overlap_js()})
    idx = S.index(str(root))
    ctx = build(monkeypatch, idx, extra_seeds=[(TZ, 4), (TZ, 210), (TZ, 203)], budget=1024)
    assert [(c.span.name, c.start, c.end, c.part) for c in ctx.chosen] == [
        ("proto.tz", 3, 5, False), ("<module>", 200, 206, True)]
    assert ctx.dropped == [("src/plugin/tz.js:206-216 proto.late", "overlaps a chosen span")]
    assert ctx.chosen[1].why == "raised here; part of <module> 1-217, an EDIT replaces only these lines"


def test_a_containing_span_that_fits_replaces_a_part(tmp_path, monkeypatch):
    root = write(tmp_path / "t", {"package.json": "{}\n", TZ: tz_big_js()})
    idx = S.index(str(root))
    big = next(s for s in idx.by_path[TZ] if s.name == "proto.big")
    ev: list = []

    def count(t: str) -> int:
        return 10**6 if "src/plugin/tz.js:3-125 proto.big  (" in t else S.estimate_tokens(t)

    ctx = build(monkeypatch, idx, extra_seeds=[(TZ, 60)], budget=2048, count=count,
                on_decision=lambda *e: ev.append(e))
    assert [(c.span.name, c.start, c.end) for c in ctx.chosen] == [("<module>", 1, 126)]
    assert ("src/plugin/tz.js:57-63 proto.big", "inside a chosen span") in ctx.dropped
    by_key = {e[1]: e[2] for e in ev}
    assert by_key[(TZ, 3)] == f"parts: 1 chosen, 0 units, owner {len(big.text.encode())} bytes"
    assert by_key[(TZ, 1)] == "whole, replaced 1 contained"


def test_all_fit_with_a_parametrised_test_ranks_by_the_seed_evidence(tmp_path, monkeypatch):
    idx = S.index(str(rust_repo(tmp_path / "r", 3, foo_at=1)))
    ctx = build(monkeypatch, idx, nodeid=NODEID, extra_seeds=[FRAME], budget=2048)
    assert len(ctx.chosen) == 7 and not any(c.part for c in ctx.chosen)
    (opts,) = [c for c in ctx.chosen if c.span.name == "Opts"]
    assert (opts.score, opts.why) == (46, "holds '--foo', which the test passes")
    assert ctx.detail == ""


@pytest.mark.parametrize("budget", [512, 1024, 2048, 3072, 4096])
@pytest.mark.parametrize("case", ["rust", "py", "js"])
def test_every_budget_stays_within_and_editable_ranges_are_disjoint(tmp_path, monkeypatch, case, budget):
    if case == "rust":
        root = rust_repo(tmp_path / "r", 60)
        kw = {"nodeid": NODEID, "extra_seeds": [FRAME]}
    elif case == "py":
        root = write(tmp_path / "r", {"m.py": big_py(400)})
        kw = {"extra_seeds": [("m.py", 100), ("m.py", 200)]}
    else:
        root = write(tmp_path / "r", {"package.json": "{}\n", TZ: tz_overlap_js()})
        kw = {"extra_seeds": [(TZ, 4), (TZ, 210), (TZ, 203)]}
    ctx = build(monkeypatch, S.index(str(root)), budget=budget, **kw)
    assert S.estimate_tokens(ctx.text) <= budget
    ed = [c for c in ctx.chosen if not c.truncated and not TEST_PATH.search(c.span.path)]
    for i, a in enumerate(ed):
        for b in ed[i + 1:]:
            if a.span.path == b.span.path:
                assert a.end < b.start or b.end < a.start
    for c in ctx.chosen:
        if c.part:
            assert c.span.text == c.text == file_lines(root, c.span.path, c.start, c.end)


def test_part_evidence_orders_members_2_frame_1():
    s = S.Span("src/cli.rs", "class", "Opts", 1, 9, ORDER)
    got = S.part_evidence(s, R.parts(ORDER, 1), [5], ["--beta", "always"], R)
    assert got == [(3, 4, 3, 4, "Opts.beta"), (5, 5, 5, 5, "Opts.gamma"), (6, 7, 6, 7, "Opts.colour")]


def test_part_evidence_without_evidence():
    s = S.Span("src/cli.rs", "class", "Opts", 1, 9, ORDER)
    assert S.part_evidence(s, R.parts(ORDER, 1), [], [], R) == []
    assert S.part_evidence(s, R.parts(ORDER, 1), [50], [], R) == []


def test_part_evidence_windows():
    b = S.Span("m.py", "function", "big", 1, 302, big_py(300).rstrip("\n"))

    def ev(frames):
        return S.part_evidence(b, [], frames, [], None)

    assert ev([150]) == [(147, 153, 150, 150, "big")]
    assert ev([2]) == [(1, 5, 2, 2, "big")]
    assert ev([301]) == [(298, 302, 301, 301, "big")]
    assert ev([100, 120]) == [(97, 123, 100, 120, "big")]
    assert ev([100, 121]) == [(97, 103, 100, 100, "big"), (118, 124, 121, 121, "big")]
    assert ev([150, 150]) == [(147, 153, 150, 150, "big")]


def test_part_evidence_rust_string_lines():
    f = S.Span("src/a.rs", "function", "f", 1, 60, FN)
    assert S.part_evidence(f, [], [], ["--foo"], R) == [(7, 13, 10, 10, "f"), (47, 53, 50, 50, "f")]
    assert S.part_evidence(f, [], [52], ["--foo"], R) == [(47, 55, 50, 52, "f"), (7, 13, 10, 10, "f")]


STR8 = ["--foo", "--hidden", "--no-ignore", "-u", "-H", "always", "x.txt", "--max-depth"]


def owner(n: int) -> S.Span:
    text = "\n".join(opts_rs(n).split("\n")[2:-1])  # from #[derive(Parser)] to the closing brace
    return S.Span("src/cli.rs", "class", "Opts", 3, 5 + 4 * n, text)


def per_call(n: int, calls: int = 40, repeats: int = 5) -> float:
    """Seconds per evidence selection (parts + matching 8 strings) on an n-field Opts, warmed."""
    s = owner(n)
    S.part_evidence(s, R.parts(s.text, s.start), [], STR8, R)
    runs = []
    for _ in range(repeats):
        start = time.perf_counter()
        for _ in range(calls):
            S.part_evidence(s, R.parts(s.text, s.start), [], STR8, R)
        runs.append((time.perf_counter() - start) / calls)
    return statistics.median(runs)


def test_scaling_part_evidence():
    t58, t464 = per_call(58), per_call(464)
    ratio = t464 / t58
    print(f"SCALING part_evidence ratio={ratio:.1f} t58={t58 * 1000:.2f}ms t464={t464 * 1000:.2f}ms")
    assert t58 * 40 >= 0.020  # a timed run lasts at least 20 ms (measured proxy: 0.95 ms per call)
    assert ratio < 20  # linear gives about 8 (proxy measured 8.1); quadratic about 64


def median_build(monkeypatch, idx, repeats=5):
    monkeypatch.delenv("PCA_FEATURES", raising=False)
    S.build_context(idx, nodeid=NODEID, extra_seeds=[FRAME], budget=2048)  # warm
    runs = []
    for _ in range(repeats):
        start = time.perf_counter()
        S.build_context(idx, nodeid=NODEID, extra_seeds=[FRAME], budget=2048)
        runs.append(time.perf_counter() - start)
    return statistics.median(runs)


def test_scaling_build_context_with_parts(tmp_path, monkeypatch):
    idx = S.index(str(rust_repo(tmp_path / "r", 600, helpers=78)))  # one prebuilt index for both arms
    events = []
    monkeypatch.delenv("PCA_FEATURES", raising=False)
    ctx = S.build_context(idx, nodeid=NODEID, extra_seeds=[FRAME], budget=2048,
                          on_decision=lambda *e: events.append(e))
    assert len(events) >= 80 and any(c.part for c in ctx.chosen)
    on = median_build(monkeypatch, idx)
    test = next(s for s in idx.by_path["tests/t.rs"] if s.name == "test_x")
    strings = R.test_strings(test.text)
    start = time.perf_counter()
    for s in idx.spans:
        if not TEST_PATH.search(s.path):
            S.part_evidence(s, R.parts(s.text, s.start) if s.kind == "class" else [], [], strings, R)
    evidence = time.perf_counter() - start
    print(f"SCALING build_context parts on={on * 1000:.1f}ms evidence={evidence * 1000:.1f}ms "
          f"candidates={len(events)}")
    assert on < 0.100  # under 100 ms total on the 600-field, 85-candidate repo
    assert evidence < 0.020  # evidence selection over every non-test span, under 20 ms per build


LS = chr(0x2028)  # LINE SEPARATOR: str.splitlines splits on it, tree-sitter does not
SEP_OPTS = "#[derive(Parser)]\nstruct Opts {\n    // first" + LS + "second\n    foo: bool,\n}\n"


def test_physical_lines_split_only_on_newline():
    assert S.physical_lines("") == []
    assert S.physical_lines("a") == ["a"]
    assert S.physical_lines("a\nb\n") == ["a\n", "b\n"]
    assert S.physical_lines("a\n\nb") == ["a\n", "\n", "b"]
    assert S.physical_lines(f"a{LS}b\nc") == [f"a{LS}b\n", "c"]
    assert S.physical_lines("a\r\nb\x0bc\x0cd\x85e\n") == ["a\r\n", "b\x0bc\x0cd\x85e\n"]


def test_a_unicode_separator_in_a_comment_keeps_part_rows():
    owner = S.Span("src/cli.rs", "class", "Opts", 1, 5, SEP_OPTS)
    units = R.parts(SEP_OPTS, 1)
    assert units == [(4, 4, "foo")]
    assert S.part_evidence(owner, units, [], ["--foo"], R) == [(4, 4, 4, 4, "Opts.foo")]
    assert S.part_evidence(owner, units, [4], [], R) == [(4, 4, 4, 4, "Opts.foo")]


def test_evidence_members_reads_the_field_after_a_unicode_separator():
    owner = S.Span("src/cli.rs", "class", "Opts", 1, 5, SEP_OPTS)
    assert S.evidence_members([owner], ["--foo"], R) == (["foo"], {("src/cli.rs", 1)})


def count_opts_parts(monkeypatch) -> list[int]:
    """Replace R.parts with a wrapper that records the start line of every call on a text holding
    `struct Opts`; returns the list it appends to."""
    calls: list[int] = []
    real = R.parts

    def counted(text: str, start: int) -> list[tuple[int, int, str]]:
        if "struct Opts" in text:
            calls.append(start)
        return real(text, start)

    monkeypatch.setattr(R, "parts", counted)
    return calls


def test_evidence_members_fills_and_reuses_the_cache(monkeypatch):
    owner = S.Span("src/cli.rs", "class", "Opts", 1, 5, SEP_OPTS)
    cache: dict[tuple[str, int], list[tuple[int, int, str]]] = {}
    assert S.evidence_members([owner], ["--foo"], R, cache=cache) == (["foo"], {("src/cli.rs", 1)})
    assert cache == {("src/cli.rs", 1): [(4, 4, "foo")]}
    calls = count_opts_parts(monkeypatch)
    assert S.evidence_members([owner], ["--foo"], R, cache=cache) == (["foo"], {("src/cli.rs", 1)})
    assert calls == []
    assert S.evidence_members([owner], ["--foo"], R) == (["foo"], {("src/cli.rs", 1)})
    assert calls == [1]


def test_a_matched_oversized_owner_is_parsed_once_per_build(tmp_path, monkeypatch):
    idx = S.index(str(rust_repo(tmp_path / "r", 60)))
    calls = count_opts_parts(monkeypatch)
    ctx = build(monkeypatch, idx, nodeid=NODEID, extra_seeds=[FRAME], budget=2048)
    assert [c.span.name for c in ctx.chosen if c.part] == ["Opts.foo"]
    assert calls == [3]
    build(monkeypatch, idx, nodeid=NODEID, extra_seeds=[FRAME], budget=2048)
    assert calls == [3, 3]  # the cache lives for one build only


def test_a_part_after_a_unicode_separator_shows_its_own_lines(tmp_path, monkeypatch):
    cli = opts_rs(60).replace("    /// Field 0: this", f"    /// Field 0:{LS}this", 1)
    root = write(rust_repo(tmp_path / "r", 60), {"src/cli.rs": cli})
    ctx = build(monkeypatch, S.index(str(root)), nodeid=NODEID, extra_seeds=[FRAME], budget=2048)
    parts = [c for c in ctx.chosen if c.part]
    assert [(c.span.name, c.start, c.end) for c in parts] == [("Opts.foo", 125, 128)]
    assert parts[0].text == "".join(x + "\n" for x in cli.split("\n")[124:128])
    assert parts[0].text.endswith("    pub foo: bool,\n")
