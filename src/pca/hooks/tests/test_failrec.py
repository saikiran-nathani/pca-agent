"""The compact failure record: pytest output in, a short structured record out, None for anything else."""

from dataclasses import FrozenInstanceError

import pytest

from pca.hooks.failrec import MIN_CHARS, Counts, Failure, Record, compact

REPO = "/home/dev/my proj"
SITE = REPO + "/.venv/lib/python3.12/site-packages"
SEP = "_ " * 40


def _bar(title, ch="="):
    pad = 80 - len(title) - 2
    return f"{ch * (pad // 2)} {title} {ch * (pad - pad // 2)}"


def _assert_section(name, actual, expected, path="tests/test_m.py", line=7, func="test_x"):
    return [
        _bar(name, "_"),
        "",
        f"    def {func}():",
        f">       assert add(1, 2) == {expected}",
        f"E       assert {actual} == {expected}",
        f"E        +  where {actual} = add(1, 2)",
        "",
        f"{path}:{line}: AssertionError",
    ]


def _deep_section(name="test_total"):
    """test -> pkg/calc.py -> site-packages -> back into pkg/calc.py, where the assert fails."""
    return [
        _bar(name, "_"),
        "",
        f"    def {name}():",
        ">       compute([1, 2, 3, 3])",
        "",
        "tests/test_m.py:20: ",
        SEP,
        "pkg/calc.py:14: in compute",
        "    return somelib.run(values, _check)",
        f"{SITE}/somelib/core.py:88: in run",
        "    callback(sum(values))",
        SEP,
        "",
        "total = 9",
        "",
        "    def _check(total):",
        ">       assert total == 10",
        "E       assert 9 == 10",
        "",
        "pkg/calc.py:22: AssertionError",
    ]


def _string_diff_section():
    return [
        _bar("TestK.test_s", "_"),
        "",
        "self = <test_k.TestK object at 0x108ce3ad0>",
        "",
        "    def test_s(self):",
        r'>       assert "hello\nworld" == "hello\nthere"',
        r"E       AssertionError: assert 'hello\nworld' == 'hello\nthere'",
        "E         ",
        "E           hello",
        "E         - there",
        "E         + world",
        "",
        "tests/test_k.py:15: AssertionError",
    ]


def _lib_section():
    """The raise point is in site-packages (inside REPO/.venv) after a stdlib frame outside REPO."""
    return [
        _bar("test_lib", "_"),
        "",
        "    def test_lib():",
        '>       simplejson.loads("{bad")',
        "",
        "tests/test_m.py:19: ",
        SEP,
        "/usr/lib/python3.12/json/__init__.py:346: in loads",
        "    return _default_decoder.decode(s)",
        SEP,
        "",
        "    def raw_decode(self, s, idx=0):",
        ">       obj, end = self.scan_once(s, idx)",
        "E       simplejson.errors.JSONDecodeError: Expecting property name: line 1 column 2 (char 1)",
        "",
        f"{SITE}/simplejson/decoder.py:354: JSONDecodeError",
    ]


def _log(failures=(), errors=(), shorts=(), summary=None, pad=0, quiet=False):
    """A pytest log: optional session header, `pad` progress lines, ERRORS and FAILURES, short summary, summary."""
    lines = []
    if not quiet:
        lines += [
            _bar("test session starts"),
            "platform linux -- Python 3.12.13, pytest-9.2.0, pluggy-1.7.0",
            f"rootdir: {REPO}",
            "configfile: pyproject.toml",
            "plugins: timeout-2.4.0",
            "collected 1200 items",
            "",
        ]
    lines += [f"tests/test_mod_{i:03d}.py " + "." * 50 + f" [{i % 100:3d}%]" for i in range(pad)]
    lines.append("")
    if errors:
        lines.append(_bar("ERRORS"))
        for section in errors:
            lines += section
    if failures:
        lines.append(_bar("FAILURES"))
        for section in failures:
            lines += section
    if shorts:
        lines.append(_bar("short test summary info"))
        lines += shorts
    if summary is not None:
        lines.append(summary if quiet else _bar(summary))
    return "\n".join(lines) + "\n"


def _three(summary="3 failed, 1197 passed in 0.52s", pad=530):
    return _log(
        failures=[_assert_section("test_x", "3", "4"), _deep_section(), _string_diff_section()],
        shorts=[
            "FAILED tests/test_m.py::test_x - assert 3 == 4",
            "FAILED tests/test_m.py::test_total - assert 9 == 10",
            r"FAILED tests/test_k.py::TestK::test_s - AssertionError: assert 'hello\nworld'...",
        ],
        summary=summary,
        pad=pad,
    )


def _same_message(n, distinct=False):
    sections = [
        _assert_section(f"test_case_{i}", str(i) if distinct else "3", "4", line=10 + i, func=f"test_case_{i}")
        for i in range(n)
    ]
    shorts = [f"FAILED tests/test_m.py::test_case_{i} - assert 3 == 4" for i in range(n)]
    return _log(failures=sections, shorts=shorts, summary=f"{n} failed, 5 passed in 1.02s", pad=40)


# Captured from `python -m pytest -q -ra` on pytest 9.2.0 (4 failing tests, one passing), repo paths kept,
# the interpreter path renamed to /usr/lib/python3.12. Each item is one output line.
REAL_Q_LINES = [
    'FFFF.                                                                    [100%]',
    '=================================== FAILURES ===================================',
    '____________________________________ test_x ____________________________________',
    '',
    '    def test_x():',
    '>       assert add(1, 2) == 4 - 1 + 0',
    'E       assert 4 == ((4 - 1) + 0)',
    'E        +  where 4 = add(1, 2)',
    '',
    'tests/test_m.py:7: AssertionError',
    '__________________________________ test_list ___________________________________',
    '',
    '    def test_list():',
    '>       assert [1, 2, 3] == [1, 2, 4]',
    'E       assert [1, 2, 3] == [1, 2, 4]',
    'E         ',
    'E         At index 2 diff: 3 != 4',
    'E         Use -v to get more diff',
    '',
    'tests/test_m.py:11: AssertionError',
    '__________________________________ test_parse __________________________________',
    '',
    '    def test_parse():',
    '>       assert parse("abc") == 1',
    '               ^^^^^^^^^^^^',
    '',
    'tests/test_m.py:15: ',
    '_ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ ',
    '',
    "s = 'abc'",
    '',
    '    def parse(s):',
    '>       return int(s)',
    '               ^^^^^^',
    "E       ValueError: invalid literal for int() with base 10: 'abc'",
    '',
    'pkg/calc.py:6: ValueError',
    '___________________________________ test_lib ___________________________________',
    '',
    '    def test_lib():',
    '>       json.loads("{bad")',
    '',
    'tests/test_m.py:19: ',
    '_ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ ',
    '/usr/lib/python3.12/json/__init__.py:346: in loads',
    '    return _default_decoder.decode(s)',
    '           ^^^^^^^^^^^^^^^^^^^^^^^^^^',
    '/usr/lib/python3.12/json/decoder.py:338: in decode',
    '    obj, end = self.raw_decode(s, idx=_w(s, 0).end())',
    '               ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^',
    '_ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ ',
    '',
    "self = <json.decoder.JSONDecoder object at 0x7f3a2c1d5e90>, s = '{bad', idx = 0",
    '',
    '    def raw_decode(self, s, idx=0):',
    '        """Decode a JSON document from ``s`` (a ``str`` beginning with',
    '        a JSON document) and return a 2-tuple of the Python',
    '        representation and the index in ``s`` where the document ended.',
    '    ',
    '        This can be used to decode a JSON document from a string that may',
    '        have extraneous data at the end.',
    '    ',
    '        """',
    '        try:',
    '>           obj, end = self.scan_once(s, idx)',
    '                       ^^^^^^^^^^^^^^^^^^^^^^',
    'E           json.decoder.JSONDecodeError: Expecting property name enclosed in double quotes: line 1 column 2 (char 1)',
    '',
    '/usr/lib/python3.12/json/decoder.py:354: JSONDecodeError',
    '=========================== short test summary info ============================',
    'FAILED tests/test_m.py::test_x - assert 4 == ((4 - 1) + 0)',
    'FAILED tests/test_m.py::test_list - assert [1, 2, 3] == [1, 2, 4]',
    'FAILED tests/test_m.py::test_parse - ValueError: invalid literal for int() wi...',
    'FAILED tests/test_m.py::test_lib - json.decoder.JSONDecodeError: Expecting pr...',
    '4 failed, 1 passed in 0.69s',
]


def test_three_failures_in_a_40kb_log():
    text = _three()
    assert len(text) >= 40_000
    rec = compact(text, repo=REPO)
    assert rec is not None
    assert rec.tool == "pytest"
    assert rec.counts == Counts(failed=3, passed=1197, errors=0, skipped=0)
    assert [(f.test, f.first_project_frame, f.actual, f.expected) for f in rec.failures] == [
        ("tests/test_m.py::test_x", "tests/test_m.py:7 in test_x", "3", "4"),
        ("tests/test_m.py::test_total", "pkg/calc.py:22 in _check", "9", "10"),
        ("tests/test_k.py::TestK::test_s", "tests/test_k.py:15 in test_s", r"'hello\nworld'", r"'hello\nthere'"),
    ]
    assert [f.error_line for f in rec.failures] == [
        "assert 3 == 4",
        "assert 9 == 10",
        r"AssertionError: assert 'hello\nworld' == 'hello\nthere'",
    ]
    out = rec.render()
    assert len(out) <= 1500
    assert out.splitlines()[0] == "pytest: 3 failed, 1197 passed, 0 errors, 0 skipped"
    assert "at: pkg/calc.py:22 in _check" in out
    assert "site-packages" not in out
    assert "more" not in out
    assert "cause" not in out.lower()


def test_render_exact_for_one_failure():
    rec = compact(_log(failures=[_assert_section("test_x", "3", "4")],
                       shorts=["FAILED tests/test_m.py::test_x - assert 3 == 4"],
                       summary="1 failed, 10 passed in 0.52s", pad=40), repo=REPO)
    assert rec.render() == (
        "pytest: 1 failed, 10 passed, 0 errors, 0 skipped\n"
        "- assert 3 == 4\n"
        "  expected: 4\n"
        "  actual: 3\n"
        "  at: tests/test_m.py:7 in test_x\n"
        "  tests: tests/test_m.py::test_x"
    )


def test_quiet_summary_line_without_bars():
    rec = compact(_three(), repo=REPO)
    quiet = compact(_log(failures=[_assert_section("test_x", "3", "4")], summary="1 failed, 2 passed in 0.10s",
                         pad=40, quiet=True), repo=REPO)
    assert rec is not None and quiet is not None
    assert quiet.counts == Counts(failed=1, passed=2, errors=0, skipped=0)


def test_missing_summary_gives_none_counts_not_zero():
    rec = compact(_three(summary=None), repo=REPO)
    assert rec is not None
    assert rec.counts == Counts(failed=None, passed=None, errors=None, skipped=None)
    assert rec.to_dict()["counts"] == {"failed": None, "passed": None, "errors": None, "skipped": None}
    assert rec.render().splitlines()[0] == "pytest: ? failed, ? passed, ? errors, ? skipped"
    assert len(rec.failures) == 3


def test_summary_present_absent_kinds_are_zero():
    rec = compact(_three(summary="3 failed in 0.52s"), repo=REPO)
    assert rec.counts == Counts(failed=3, passed=0, errors=0, skipped=0)


def test_short_log_is_none():
    text = _log(failures=[_assert_section("test_x", "3", "4")], summary="1 failed in 0.10s", quiet=True)
    assert len(text) < MIN_CHARS
    assert compact(text, repo=REPO) is None
    assert compact("", repo=REPO) is None


def test_length_boundary():
    base = _log(failures=[_assert_section("test_x", "3", "4")], summary="1 failed in 0.10s", quiet=True)
    under = "x" * (MIN_CHARS - 1 - len(base) - 1) + "\n" + base
    exact = "x" * (MIN_CHARS - len(base) - 1) + "\n" + base
    assert len(under) == MIN_CHARS - 1 and len(exact) == MIN_CHARS
    assert compact(under, repo=REPO) is None
    assert compact(exact, repo=REPO) is not None


CARGO = "\n".join(
    [
        "   Compiling demo v0.1.0 (/home/dev/demo)",
        "    Finished `test` profile [unoptimized + debuginfo] target(s) in 0.61s",
        "     Running unittests src/lib.rs (target/debug/deps/demo-1a2b3c)",
        "",
        "running 61 tests",
        "test tests::adds ... FAILED",
        *[f"test tests::case_{i:02d} ... ok" for i in range(60)],
        "",
        "failures:",
        "",
        "---- tests::adds stdout ----",
        "",
        "thread 'tests::adds' panicked at src/lib.rs:12:9:",
        "assertion `left == right` failed",
        "  left: 3",
        " right: 4",
        "note: run with `RUST_BACKTRACE=1` environment variable to display a backtrace",
        "",
        "failures:",
        "    tests::adds",
        "",
        "test result: FAILED. 60 passed; 1 failed; 0 ignored; 0 measured; 0 filtered out; finished in 0.00s",
        "",
        "error: test failed, to rerun pass `--lib`",
    ]
)

JEST = "\n".join(
    [
        *[f" PASS  src/mod_{i:02d}.test.js" for i in range(80)],
        " FAIL  src/sum.test.js",
        "  * sum > adds",
        "",
        "    expect(received).toBe(expected) // Object.is equality",
        "",
        "    Expected: 4",
        "    Received: 3",
        "",
        "      at Object.toBe (src/sum.test.js:4:21)",
        "",
        "Tests:       1 failed, 80 passed, 81 total",
        "Snapshots:   0 total",
        "Time:        0.512 s",
        "Ran all test suites.",
    ]
)

UNITTEST = "\n".join(
    [
        "." * 70,
        "F" + "." * 40,
        "=" * 70,
        "FAIL: test_adds (tests.test_m.TestM.test_adds)",
        "-" * 70,
        "Traceback (most recent call last):",
        '  File "/home/dev/my proj/tests/test_m.py", line 7, in test_adds',
        "    self.assertEqual(add(1, 2), 4)",
        "AssertionError: 3 != 4",
        "",
        "-" * 70,
        *[f"test_case_{i} (tests.test_n.TestN.test_case_{i}) ... ok" for i in range(40)],
        "Ran 111 tests in 0.002s",
        "",
        "FAILED (failures=1)",
    ]
)


def test_non_pytest_output_is_none():
    for text in (CARGO, JEST, UNITTEST):
        assert len(text) >= MIN_CHARS
        assert compact(text, repo=REPO) is None


def test_twenty_identical_messages_grouped():
    rec = compact(_same_message(20), repo=REPO)
    assert rec is not None
    assert len(rec.failures) == 1
    only = rec.failures[0]
    assert only.count == 20
    assert only.tests == tuple(f"tests/test_m.py::test_case_{i}" for i in range(20))
    assert only.first_project_frame == "tests/test_m.py:10 in test_case_0"
    assert rec.total == 20
    out = rec.render()
    assert "- [20x] assert 3 == 4" in out
    assert "  tests: " + ", ".join(f"tests/test_m.py::test_case_{i}" for i in range(5)) in out
    assert "test_case_5" not in out
    assert out.splitlines()[-1] == "and 15 more"
    assert len(out) <= 1500


def test_twenty_distinct_messages_list_five():
    rec = compact(_same_message(20, distinct=True), repo=REPO)
    assert len(rec.failures) == 20
    out = rec.render()
    assert out.count("\n- ") == 5
    assert out.splitlines()[-1] == "and 15 more"


def test_budget_drops_blocks_then_truncates():
    rec = compact(_same_message(20, distinct=True), repo=REPO, budget=400)
    assert rec.budget == 400
    out = rec.render()
    assert len(out) <= 400
    assert out.startswith("pytest: 20 failed, 5 passed, 0 errors, 0 skipped\n- assert 0 == 4")
    assert out.splitlines()[-1].startswith("and ") and out.splitlines()[-1].endswith(" more")
    tiny = rec.render(budget=30)
    assert len(tiny) == 30 and tiny.endswith("...")
    assert len(rec.render(budget=1500)) > 400


def test_innermost_project_frame_skips_site_packages_and_outside_paths():
    rec = compact(_log(failures=[_lib_section()], summary="1 failed, 9 passed in 0.30s", pad=40), repo=REPO)
    (only,) = rec.failures
    assert only.test == "test_lib"
    assert only.first_project_frame == "tests/test_m.py:19 in test_lib"
    assert only.error_line == "simplejson.errors.JSONDecodeError: Expecting property name: line 1 column 2 (char 1)"
    assert only.expected is None and only.actual is None


def test_absolute_frame_inside_repo_is_made_relative():
    section = _assert_section("test_x", "3", "4", path=REPO + "/tests/test_m.py")
    rec = compact(_log(failures=[section], summary="1 failed in 0.30s", pad=40), repo=REPO + "/")
    assert rec.failures[0].first_project_frame == "tests/test_m.py:7 in test_x"


def test_diff_lines_when_no_equality_assert():
    section = [
        _bar("test_payload", "_"),
        "",
        "    def test_payload():",
        ">       check_payload(build())",
        "E       AssertionError: payload mismatch",
        "E         - {'b': 3}",
        "E         + {'b': 2}",
        "",
        "tests/test_m.py:30: AssertionError",
    ]
    rec = compact(_log(failures=[section], summary="1 failed in 0.30s", pad=40), repo=REPO)
    (only,) = rec.failures
    assert (only.expected, only.actual) == ("{'b': 3}", "{'b': 2}")
    assert only.error_line == "AssertionError: payload mismatch"


def test_where_explanation_is_not_a_diff():
    section = [
        _bar("test_ok", "_"),
        "",
        "    def test_ok():",
        ">       assert is_ok(3)",
        "E       assert False",
        "E        +  where False = is_ok(3)",
        "",
        "tests/test_m.py:40: AssertionError",
    ]
    rec = compact(_log(failures=[section], summary="1 failed in 0.30s", pad=40), repo=REPO)
    (only,) = rec.failures
    assert only.error_line == "assert False"
    assert only.expected is None and only.actual is None


def test_error_at_setup_and_class_ids():
    error = [
        _bar("ERROR at setup of test_err", "_"),
        "",
        "    @pytest.fixture",
        "    def broken():",
        '>       raise RuntimeError("db down")',
        "E       RuntimeError: db down",
        "",
        "tests/test_k.py:6: RuntimeError",
    ]
    text = _log(
        errors=[error],
        failures=[_string_diff_section()],
        shorts=[
            "SKIPPED [1] tests/test_k.py:22: unconditional skip",
            "ERROR tests/test_k.py::test_err - RuntimeError: db down",
            r"FAILED tests/test_k.py::TestK::test_s - AssertionError: assert 'hello\nworld'...",
        ],
        summary="1 failed, 1 skipped, 1 error in 0.20s",
        pad=40,
    )
    rec = compact(text, repo=REPO)
    assert rec.counts == Counts(failed=1, passed=0, errors=1, skipped=1)
    assert [(f.test, f.first_project_frame) for f in rec.failures] == [
        ("tests/test_k.py::test_err", "tests/test_k.py:6 in broken"),
        ("tests/test_k.py::TestK::test_s", "tests/test_k.py:15 in test_s"),
    ]


def test_summary_only_failures_without_sections():
    text = _log(
        shorts=["FAILED tests/test_m.py::test_a - assert 1 == 2", "FAILED tests/test_m.py::test_b - KeyError: 'k'"],
        summary="2 failed, 3 passed in 0.10s",
        pad=40,
    )
    rec = compact(text, repo=REPO)
    assert [(f.test, f.first_project_frame, f.error_line) for f in rec.failures] == [
        ("tests/test_m.py::test_a", None, "assert 1 == 2"),
        ("tests/test_m.py::test_b", None, "KeyError: 'k'"),
    ]


def test_all_passing_log_is_none():
    assert compact(_log(summary="1200 passed in 3.10s", pad=40), repo=REPO) is None


def test_long_values_are_clipped():
    rec = compact(_log(failures=[_assert_section("test_x", "x" * 5000, "4")], summary="1 failed in 0.1s", pad=40),
                  repo=REPO)
    (only,) = rec.failures
    assert len(only.actual) == 200 and only.actual.endswith("...")
    assert len(rec.render()) <= 1500


def test_real_pytest_q_output():
    rec = compact("\n".join(REAL_Q_LINES) + "\n", repo=REPO)
    assert rec.counts == Counts(failed=4, passed=1, errors=0, skipped=0)
    assert [(f.test, f.first_project_frame, f.actual, f.expected) for f in rec.failures] == [
        ("tests/test_m.py::test_x", "tests/test_m.py:7 in test_x", "4", "((4 - 1) + 0)"),
        ("tests/test_m.py::test_list", "tests/test_m.py:11 in test_list", "[1, 2, 3]", "[1, 2, 4]"),
        ("tests/test_m.py::test_parse", "pkg/calc.py:6 in parse", None, None),
        ("tests/test_m.py::test_lib", "tests/test_m.py:19 in test_lib", None, None),
    ]
    assert rec.failures[2].error_line == "ValueError: invalid literal for int() with base 10: 'abc'"


def test_to_dict_and_frozen():
    rec = compact(_same_message(6), repo=REPO)
    d = rec.to_dict()
    assert d["tool"] == "pytest" and d["total"] == 6
    assert d["counts"] == {"failed": 6, "passed": 5, "errors": 0, "skipped": 0}
    assert d["failures"][0]["count"] == 6 and len(d["failures"][0]["tests"]) == 6
    assert set(d["failures"][0]) == {"tests", "count", "first_project_frame", "expected", "actual", "error_line"}
    assert isinstance(rec, Record) and isinstance(rec.failures[0], Failure)
    with pytest.raises(FrozenInstanceError):
        rec.tool = "x"
