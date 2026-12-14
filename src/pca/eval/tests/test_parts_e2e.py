"""End to end with no model (phase 9, T6): parts, imports that follow their file and member uses,
the default since T9, feed the oracle and the patch builder on a hand-built Rust repository. No
cargo, no container, no model: the verifier is a fake that passes only when the patch gives exactly
the human fix."""

from __future__ import annotations

import difflib
from dataclasses import asdict
from pathlib import Path

import pytest

from pca.agent.loop import fix
from pca.context import spans as S
from pca.eval import labelled as L
from pca.eval.oracle import Oracle, layer, parse_spans
from pca.sandbox.verify import Failure, Report

N_FIELDS = 60
ALPHA_AT, BETA_AT = 20, 41  # the field indices named `alpha` and `beta`
N_FILLERS, FILLER_LINES = 15, 24  # 15 callees of `run`, 275-287 tokens each
N_TINY = 8  # 38 tokens each: they soak up what the fillers leave, so no 42-token import block fits after them
CARGO = '[package]\nname = "b"\nversion = "0.1.0"\n'
TEST_ID = "tests/t.rs::test_x::a"
ATTR, ATTR_FIXED = "    #[arg(long)]", "    #[arg(long, action = ArgAction::SetTrue)]"
IMPORT, IMPORT_FIXED = "use clap::Parser;", "use clap::{ArgAction, Parser};"


def field_name(i: int) -> str:
    return {ALPHA_AT: "alpha", BETA_AT: "beta"}.get(i, f"field_{i}")


def cli_rs(fixed: bool = False) -> str:
    """src/cli.rs: `<imports>` 1-2, `Opts` 4-307 (6,532 tokens whole). Field i is five lines (three doc lines,
    the attribute, the field) at 6+5i .. 10+5i: `alpha` is 106-110, `beta` 211-215."""
    out = ["use std::path::PathBuf;", IMPORT_FIXED if fixed else IMPORT, "", "#[derive(Parser)]",
           "pub struct Opts {"]
    for i in range(N_FIELDS):
        name = field_name(i)
        out += [f"    /// Field {i}: this switch changes one behaviour of the search in a documented way.",
                "    /// It is off by default, and the command line turns it on for one run only.",
                f"    /// See the manual page, section {i}, for the long description of what it does.",
                ATTR_FIXED if fixed and name in ("alpha", "beta") else ATTR,
                f"    pub {name}: bool,"]
    out += ["    pub path: Option<PathBuf>,", "}", ""]
    return "\n".join(out)


def config_rs(fixed: bool = False) -> str:
    """src/config.rs: `construct_config` 3-122 (4,319 tokens whole); line 60 reads `opts.alpha`, line 64
    `opts.beta`, so member-uses makes the part 57-67. The human fix deletes line 57 and inserts a line after
    line 67: the first and the last line of that part."""
    out = ["use crate::cli::Opts;", "",
           "pub fn construct_config(opts: &Opts, settings: &Settings, defaults: &[i32]) -> i32 {"]
    for ln in range(4, 121):
        if ln == 60:
            out.append("    let a = opts.alpha;")
        elif ln == 64:
            out.append("    let b = opts.beta;")
        elif ln == 57 and fixed:
            continue
        else:
            out.append(f'    let v{ln} = settings.value_for("section_{ln}.entry", defaults[{ln}])'
                       f".unwrap_or(FALLBACK_VALUE) + {ln};")
        if ln == 67 and fixed:
            out.append("    let v67 = v67 + i32::from(a && b);")
    return "\n".join([*out, "    v67", "}", ""])


def main_rs() -> str:
    """src/main.rs: `main` 7-9 and `run` 11-37 (score 45, the binary's entry); `run` calls filler_00 .. filler_14
    (39-457) and tiny_0 .. tiny_7 (459-489), all score 43, and `construct_config` (score 41, 60 with member-uses)."""
    calls = "".join(f"    filler_{i:02d}(1);\n" for i in range(N_FILLERS))
    calls += "".join(f"    tiny_{i}(1);\n" for i in range(N_TINY))
    fillers = "".join(
        f"\nfn filler_{i:02d}(x: i32) -> i32 {{\n"
        + "".join(f"    let y{j} = x * {j + 3} + {i * 7 + j};\n" for j in range(FILLER_LINES))
        + "    " + " + ".join(f"y{j}" for j in range(0, FILLER_LINES, 6)) + "\n}\n"
        for i in range(N_FILLERS))
    tiny = "".join(f"\nfn tiny_{i}(x: i32) -> i32 {{\n    x + {i}\n}}\n" for i in range(N_TINY))
    return ("mod cli;\nmod config;\n\nuse crate::cli::Opts;\nuse clap::Parser;\n\n"
            "fn main() {\n    std::process::exit(run());\n}\n\n"
            f"fn run() -> i32 {{\n    let opts = Opts::parse();\n{calls}"
            "    config::construct_config(&opts, &Settings::load(), &[0; 128])\n}\n"
            f"{fillers}{tiny}")


TEST = ('use test_case::test_case;\n\n#[test_case(&["--alpha", "--beta"] ; "a")]\nfn test_x(args: &[&str]) {\n'
        '    let out = std::process::Command::new(env!("CARGO_BIN_EXE_b")).args(args).output().unwrap();\n'
        "    assert!(out.status.success());\n}\n")
PANIC = "thread 'test_x::a' panicked at tests/t.rs:6:5:\nassertion failed: out.status.success()\n"
FAILURE = Failure(test=TEST_ID, kind="failure", message="assertion failed", text=PANIC)
SRC = {"src/cli.rs": (cli_rs(), cli_rs(True)), "src/config.rs": (config_rs(), config_rs(True))}


def unified(path: str, before: str, after: str) -> str:
    return "".join(difflib.unified_diff(before.splitlines(keepends=True), after.splitlines(keepends=True),
                                        f"a/{path}", f"b/{path}"))


def make_item_and_checkout(tmp_path: Path) -> tuple[L.Item, Path]:
    root = tmp_path / "b-abc1234"
    files = {"Cargo.toml": CARGO, "src/main.rs": main_rs(), "src/cli.rs": cli_rs(), "src/config.rs": config_rs(),
             "tests/t.rs": TEST}
    for rel, text in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
    item = L.Item(id="b-abc1234", repo="me/b", url="u", licence="MIT", commit="c" * 40, parent="p" * 40,
                  title="Flags alpha and beta", src_patch="".join(unified(p, a, b) for p, (a, b) in SRC.items()),
                  test_patch="", src_files=sorted(SRC), test_files=["tests/t.rs"], selector=[TEST_ID],
                  fail_to_pass=[TEST_ID], baseline_failures=[asdict(FAILURE)], lang="rust")
    return item, root


class Verify:
    """Passes only when the patch, applied to the original files, gives exactly the human fix."""

    def __call__(self, patch, selector):
        if patch:
            got = {p: a for p, (a, _) in SRC.items()}
            hunks = L.parse_patch(patch)
            if any(h.path not in got for h in hunks):
                return Report(status="fail", applied=True, failed=1, total=1, failures=[FAILURE])
            for path in {h.path for h in hunks}:
                dels: set[int] = set()
                ins: dict[int, list[str]] = {}
                for h in hunks:
                    if h.path == path:
                        d, i = h.ops()
                        dels.update(d)
                        for k, v in i.items():
                            ins.setdefault(k, []).extend(v)
                got[path] = L.apply_ops(got[path], dels, ins)
            if all(got[p] == b for p, (_, b) in SRC.items()):
                return Report(status="pass", applied=True, passed=1, total=1, fraction=1.0)
        return Report(status="fail", applied=True, failed=1, total=1, failures=[FAILURE])


def code_lines(diff: str) -> list[str]:
    return [ln for ln in diff.splitlines() if ln[:1] in "+-" and ln[:3] not in ("+++", "---")]


def shown(run: Path, attempt: int) -> list[tuple[str, int, int, str, bool]]:
    """The spans attempt `attempt`'s prompt shows outside src/main.rs, as the oracle parsed them."""
    prompt = (run / f"attempt-{attempt:02d}" / "prompt.txt").read_text()
    return [(s.path, s.start, s.end, s.name, s.editable) for s in parse_spans(prompt) if s.path != "src/main.rs"]


IMPORTS = ("src/cli.rs", 1, 2, "<imports>", True)
ALPHA = ("src/cli.rs", 106, 110, "Opts.alpha", True)
BETA = ("src/cli.rs", 211, 215, "Opts.beta", True)
CONFIG = ("src/config.rs", 57, 67, "construct_config", True)
THE_TEST = ("tests/t.rs", 3, 7, "test_x", False)
SHOWN = [IMPORTS, ALPHA, BETA, CONFIG, THE_TEST]  # the spans outside src/main.rs the prompt shows


@pytest.mark.parametrize("budget", [2048, 4096])
def test_each_fix_site_is_shown(tmp_path, monkeypatch, budget):
    _, root = make_item_and_checkout(tmp_path)
    monkeypatch.delenv("PCA_FEATURES", raising=False)
    ctx = S.build_context(S.index(str(root)), nodeid=TEST_ID, traceback=PANIC, budget=budget)
    got = [(c.span.path, c.start, c.end, c.span.name, c.span.path != "tests/t.rs") for c in ctx.chosen
           if c.span.path != "src/main.rs"]
    assert sorted(got) == sorted(SHOWN)


def test_the_default_fixes_it_with_the_human_fix(tmp_path, monkeypatch):
    item, root = make_item_and_checkout(tmp_path)
    monkeypatch.delenv("PCA_FEATURES", raising=False)
    oracle = Oracle(item, root)
    r = fix(str(root), item.selector, oracle, Verify(), str(tmp_path / "run"), max_attempts=2, budget=2048)
    assert r.status == "fixed" and len(r.attempts) == 1
    assert oracle.covered == [True] and oracle.expressible == [True]
    assert layer(oracle, r) == ("delivered", "")
    assert shown(tmp_path / "run", 1) == SHOWN
    assert code_lines(r.final_patch) == code_lines(item.src_patch)
    assert (tmp_path / "run" / "final.diff").read_text() == r.final_patch
    assert "-    let v57 = " in r.final_patch  # the part's first line, deleted
    assert "+    let v67 = v67 + i32::from(a && b);" in r.final_patch  # inserted after the part's last line
    answer = (tmp_path / "run" / "attempt-01" / "answer.txt").read_text()
    assert [ln for ln in answer.splitlines() if ln.startswith("EDIT ")] == ["EDIT 1", "EDIT 2", "EDIT 3", "EDIT 4"]


def test_the_parametrised_id_resolves_to_the_test_span(tmp_path, monkeypatch):
    """Member uses builds its members from the test the node id names: `tests/t.rs::test_x::a`
    resolves to `test_x` through the node-id fallback for parametrised Rust tests, so the config
    reader is lifted to 60."""
    _, root = make_item_and_checkout(tmp_path)
    monkeypatch.delenv("PCA_FEATURES", raising=False)
    ctx = S.build_context(S.index(str(root)), nodeid=TEST_ID, traceback=PANIC, budget=4096)
    assert ctx.detail == ""
    assert [(c.start, c.end, c.score) for c in ctx.chosen if c.span.path == "src/config.rs"] == [(57, 67, 60)]
