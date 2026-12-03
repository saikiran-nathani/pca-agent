"""T30: TypeScript table tests (it.each / test.each / describe.each) and Vitest scratch-path frames.

Measured in .orchestrate/phase8/t15-measure.md section 11: htmlparser2's failing id is the expanded title
'... for a</b ' of an it.each whose source title is '... for %s'; the fix run ended unseeded.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from pca.context.spans import Index, index_source, span_for_nodeid
from pca.lang import for_name
from pca.lang.typescript import TYPESCRIPT, title_matches
from pca.lang.typescript_syntax import spans

# htmlparser2 src/Tokenizer.spec.ts:225-239 (the it.each the failing ids come from), renumbered: it starts at
# line 8 here, so its failing `.toEqual` line, 235 in htmlparser2, is line 18.
SPEC = '''import { describe, expect, it } from "vitest";

describe("Tokenizer", () => {
    it("should ignore empty closing tags", () => {
        expect(tokenize("</>")).toMatchSnapshot();
    });

    it.each(["a</b ", "a<b /"])(
        "should not emit text for an unfinished tag at EOF for %s",
        (input) => {
            for (let split = 0; split <= input.length; split++) {
                expect(
                    tokenize((tokenizer) => {
                        tokenizer.write(input.slice(0, split));
                        tokenizer.write(input.slice(split));
                        tokenizer.end();
                    }).filter(([event]) => event === "ontext"),
                ).toEqual([["ontext", 0, 1]]);
            }
        },
    );

    it.each(["script", "style"])("should reset after an unclosed %s tag", (tag) => {
        expect(tokenize(tag)).toMatchSnapshot();
    });
});

describe.each([{ a: 1 }, { a: 2 }])("table $a", ({ a }) => {
    test.skip.each`
        x    | y
        ${1} | ${2}
    `("adds $x and $y", ({ x, y }) => {
        expect(x + y + a).toBe(3);
    });
    it("plain", () => {});
});
'''
PATH = "src/Tokenizer.spec.ts"
EACH = "Tokenizer > should not emit text for an unfinished tag at EOF for %s"
# The measured Vitest failure text (run parent-20261202-064308, baseline.json), its line renumbered to 18.
REAL_FAILURE = (
    "\nAssertionError: expected [ [ 'ontext', +0, 1 ], …(1) ] to deeply equal [ [ 'ontext', +0, 1 ] ]\n\n"
    "- Expected\n+ Received\n\n@@ -2,6 +2,11 @@\n    [\n      \"ontext\",\n      0,\n      1,\n    ],\n"
    "+   [\n+     \"ontext\",\n+     -1,\n+     5,\n+   ],\n  ]\n\n"
    " \u276f src/Tokenizer.spec.ts:18:19\n            "
)


def _index(path: str, src: str) -> Index:
    idx = Index("/nonexistent-repo", lang="typescript")
    index_source(path, src.encode(), idx)
    return idx


def test_each_spans_named_by_template():
    out, had_error = spans(PATH, SPEC.encode())
    assert not had_error
    assert [(s.name, s.start, s.end) for s in out if s.kind == "test"] == [
        ("Tokenizer > should ignore empty closing tags", 4, 6),
        (EACH, 8, 21),
        ("Tokenizer > should reset after an unclosed %s tag", 23, 25),
        ("table $a > adds $x and $y", 29, 34),
        ("table $a > plain", 35, 35),
    ]
    each = next(s for s in out if s.name == EACH)
    assert each.text.startswith('    it.each(["a</b ", "a<b /"])(\n')
    assert {"tokenize", "expect", "toEqual"} <= each.calls


def test_each_top_level_is_not_module():
    out, _ = spans("a.test.ts", b"it.each([1])(\"n %d\", (n) => {});\n")
    assert [(s.kind, s.name, s.start, s.end) for s in out] == [("test", "n %d", 1, 1)]


@pytest.mark.parametrize(
    ("template", "title", "expected"),
    [
        ("emits %s", "emits a</b ", True),
        ("emits %s", "emits ", False),  # a placeholder matches one or more characters
        ("a.b(%d)", "axb(1)", False),  # everything but placeholders is literal
        ("100%% of $0", "100% of x", True),
        ("%# row %j", '0 row {"a":1}', True),
        ("$a.b is %o", "1 is {}", True),
        ("plain", "plain", True),
        ("plain", "plainer", False),  # anchored at the end
        ("T > emits %s", "T > emits a > b", True),
    ],
)
def test_title_matches(template: str, title: str, expected: bool):
    assert title_matches(template, title) is expected
    assert TYPESCRIPT.title_matches(template, title) is expected


def test_span_for_nodeid_each_ids():
    idx = _index(PATH, SPEC)
    ids = {
        f"{PATH}::Tokenizer > should not emit text for an unfinished tag at EOF for a</b ": 8,
        f"{PATH}::Tokenizer > should not emit text for an unfinished tag at EOF for a<b /": 8,
        f"{PATH}::table 1 > adds 1 and 2": 29,
        f"{PATH}::table 2 > plain": 35,
        f"{PATH}::Tokenizer > should reset after an unclosed script tag": 23,
    }
    for nodeid, start in ids.items():
        s = span_for_nodeid(idx, nodeid)
        assert s is not None and s.kind == "test" and s.start == start, nodeid


def test_span_for_nodeid_no_match():
    idx = _index(PATH, SPEC)
    assert span_for_nodeid(idx, f"{PATH}::Tokenizer > nope") is None
    assert span_for_nodeid(idx, f"{PATH}::Tokenizer > should not emit text for an unfinished tag at EOF for ") is None
    assert span_for_nodeid(idx, "src/other.spec.ts::Tokenizer > should reset after an unclosed script tag") is None
    assert span_for_nodeid(idx, PATH) is None


def test_span_for_nodeid_exact_name_wins():
    src = 'it("emits %s", () => {});\nit.each(["x"])("emits %s", (v) => {});\nit("emits x", () => {});\n'
    idx = _index("a.spec.ts", src)
    assert span_for_nodeid(idx, "a.spec.ts::emits %s").start == 1  # exact, first in source order
    assert span_for_nodeid(idx, "a.spec.ts::emits x").start == 3  # exact beats the template match
    assert span_for_nodeid(idx, "a.spec.ts::emits y").start == 1  # template: first matching test span


def test_frames_scratch_paths(tmp_path: Path):
    text = (
        "\nAssertionError: x\n\n"
        " \u276f /tmp/pca-verify-ab12/repo/src/a.spec.ts:12:7\n"
        "    at f (/private/tmp/pca-verify-q/repo/src/b.ts:3:9)\n"
        "    at /var/folders/xy/z_1/T/pca-verify-r/repo/node_modules/v/i.js:1:1\n"
        " \u276f src/Tokenizer.spec.ts:18:19\n"
    )
    # tmp_path is empty: none of these files exists on disk, so only the scratch pattern can map them.
    assert TYPESCRIPT.frames(text, str(tmp_path)) == [
        ("src/a.spec.ts", 12), ("src/b.ts", 3), ("src/Tokenizer.spec.ts", 18)]
    assert TYPESCRIPT.frames("", str(tmp_path)) == []


def test_frames_vitest_function_names(tmp_path: Path):
    text = (
        "\nAssertionError: x\n\n"
        " \u276f src/Tokenizer.spec.ts:18:19\n"
        " \u276f Tokenizer.write src/Tokenizer.ts:3:9\n"
        " \u276f async Parser.end /tmp/pca-verify-z/repo/src/Parser.ts:7:2\n"
        " \u276f Object.<anonymous> node_modules/v/x.js:1:1\n"
    )
    # The spec frame and the function-named source frames, in text order; node_modules dropped.
    assert TYPESCRIPT.frames(text, str(tmp_path)) == [
        ("src/Tokenizer.spec.ts", 18), ("src/Tokenizer.ts", 3), ("src/Parser.ts", 7)]
    # The forms matched before this change still match.
    assert TYPESCRIPT.frames(" \u276f src/a.ts:3:9\n \u276f fn (src/b.ts:4:1)\n", str(tmp_path)) == [
        ("src/a.ts", 3), ("src/b.ts", 4)]


def test_real_failure_seeds(tmp_path: Path):
    idx = _index(PATH, SPEC)
    fr = TYPESCRIPT.frames(REAL_FAILURE, str(tmp_path))
    assert fr == [(PATH, 18)]
    s = idx.enclosing(*fr[0])
    assert s is not None and (s.name, s.start) == (EACH, 8)
    scratch = REAL_FAILURE.replace(" src/Tokenizer", " /tmp/pca-verify-k9/repo/src/Tokenizer")
    assert TYPESCRIPT.frames(scratch, str(tmp_path)) == [(PATH, 18)]


def test_python_and_rust_have_no_title_matches(tmp_path: Path):
    assert not hasattr(for_name("python"), "title_matches")
    assert not hasattr(for_name("rust"), "title_matches")
    idx = Index(str(tmp_path), lang="python")
    index_source("t/test_m.py", b"def test_a():\n    assert 1\n", idx)
    assert span_for_nodeid(idx, "t/test_m.py::test_a").name == "test_a"
    assert span_for_nodeid(idx, "t/test_m.py::test_b") is None
