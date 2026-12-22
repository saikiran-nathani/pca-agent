"""`pca extract-failure` and pca.failure: raw test output -> one compact failure record.

Host-only: no Docker, no model, no network. Each fixture is a file in tmp_path; the repository the
frames map into is a few empty files in tmp_path too.
"""

from __future__ import annotations

import io
import json

from pca import cli, failure
from pca.lang.junit import Failure

# pytest --junitxml: two tests fail on the same raise in calc.py:3 (one --tb=short, one long format).
PYTEST_JUNIT_SHARED = """<?xml version="1.0" encoding="utf-8"?>
<testsuites><testsuite name="pytest" errors="0" failures="2" skipped="0" tests="3" time="0.05">
<testcase classname="tests.test_calc" name="test_add" time="0.001">
<failure message="ValueError: bad sum">tests/test_calc.py:5: in test_add
    assert calc.add(2, 2) == 4
calc.py:3: in add
    raise ValueError("bad sum")
E   ValueError: bad sum</failure></testcase>
<testcase classname="tests.test_calc" name="test_add_again" time="0.001">
<failure message="ValueError: bad sum">def test_add_again():
&gt;       assert calc.add(1, 1) == 2

tests/test_calc.py:9:
_ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _

a = 1, b = 1

    def add(a, b):
&gt;       raise ValueError("bad sum")
E       ValueError: bad sum

calc.py:3: ValueError</failure></testcase>
<testcase classname="tests.test_calc" name="test_ok" time="0.001"/>
</testsuite></testsuites>
"""

# pytest --junitxml: a test module that fails to import (a collection error).
PYTEST_JUNIT_IMPORT = """<?xml version="1.0" encoding="utf-8"?>
<testsuites><testsuite name="pytest" errors="1" failures="0" skipped="0" tests="1" time="0.02">
<testcase classname="" name="tests.test_imp" time="0.000">
<error message="collection failure">ImportError while importing test module '/work/repo/tests/test_imp.py'.
Hint: make sure your test modules/packages have valid Python names.
Traceback:
tests/test_imp.py:1: in &lt;module&gt;
    from calc.missing import thing
E   ModuleNotFoundError: No module named 'calc.missing'</error></testcase>
</testsuite></testsuites>
"""

# jest with jest-junit (JEST_JUNIT_CLASSNAME="{filepath}"): one failure thrown in src/sum.ts.
JEST_JUNIT = """<?xml version="1.0" encoding="UTF-8"?>
<testsuites name="jest tests" tests="2" failures="1" errors="0" time="0.5">
  <testsuite name="src/sum.test.ts" errors="0" failures="1" skipped="0" timestamp="2026-12-21T10:00:00" time="0.4" tests="2">
    <testcase classname="src/sum.test.ts" name="sum adds two numbers" time="0.002">
      <failure message="TypeError: Cannot read properties of undefined (reading 'value')">TypeError: Cannot read properties of undefined (reading 'value')
    at add (/work/repo/src/sum.ts:3:11)
    at Object.&lt;anonymous&gt; (/work/repo/src/sum.test.ts:5:16)
    at Promise.then.completed (/work/repo/node_modules/jest-circus/build/utils.js:298:28)</failure>
    </testcase>
    <testcase classname="src/sum.test.ts" name="sum handles zero" time="0.001"/>
  </testsuite>
</testsuites>
"""

EMPTY_JUNIT = '<?xml version="1.0" encoding="utf-8"?>\n<testsuites><testsuite name="pytest" errors="0" failures="0" skipped="0" tests="0" time="0.01"/></testsuites>\n'

GARBAGE = "Segmentation fault (core dumped)\n<<< not xml at all {{{\n"

PYTEST_STDOUT = """============================= test session starts ==============================
collected 3 items

tests/test_calc.py F.F                                                   [100%]

=================================== FAILURES ===================================
___________________________________ test_add ___________________________________
tests/test_calc.py:5: in test_add
    assert calc.add(2, 2) == 4
calc.py:3: in add
    raise ValueError("bad sum")
E   ValueError: bad sum
______________________________ TestCalc.test_sub _______________________________
tests/test_calc.py:12: in test_sub
    assert calc.sub(5, 3) == 2
E   assert 8 == 2
=========================== short test summary info ============================
FAILED tests/test_calc.py::test_add - ValueError: bad sum
FAILED tests/test_calc.py::TestCalc::test_sub - assert 8 == 2
========================= 2 failed, 1 passed in 0.05s ==========================
"""

CARGO_STDOUT = """   Compiling calc v0.1.0 (/work/repo)
    Finished `test` profile [unoptimized + debuginfo] target(s) in 0.50s
     Running unittests src/lib.rs (target/debug/deps/calc-1234abcd)

running 2 tests
test tests::adds ... FAILED
test tests::subs ... ok

failures:

---- tests::adds stdout ----

thread 'tests::adds' panicked at src/lib.rs:3:5:
assertion `left == right` failed
  left: 1
 right: 4
note: run with `RUST_BACKTRACE=1` environment variable to display a backtrace


failures:
    tests::adds

test result: FAILED. 1 passed; 1 failed; 0 ignored; 0 measured; 0 filtered out; finished in 0.00s

"""


def _repo(tmp_path, files):
    repo = tmp_path / "repo"
    for rel in files:
        (repo / rel).parent.mkdir(parents=True, exist_ok=True)
        (repo / rel).write_text("")
    return str(repo)


def _file(tmp_path, name, text):
    p = tmp_path / name
    p.write_text(text)
    return str(p)


PY_FILES = ["pyproject.toml", "calc.py", "tests/__init__.py", "tests/test_calc.py", "tests/test_imp.py"]


def test_two_failures_with_one_cause_are_one_group(tmp_path):
    repo = _repo(tmp_path, PY_FILES)
    out, code = failure.extract(lang=None, repo=repo, stdout=None, junit=_file(tmp_path, "r.xml", PYTEST_JUNIT_SHARED))
    assert code == 0
    assert out["lang"] == "python" and out["source"] == "junit" and out["status"] == "failed"
    assert out["fallback_to_raw"] is False and out["reason"] == "" and out["raw_excerpt"] == ""
    assert out["counts"] == {"total": 3, "passed": 1, "failed": 2, "errored": 0, "skipped": 0,
                             "groups": 1, "groups_omitted": 0}
    [g] = out["failure_groups"]
    assert g["error_class"] == "ValueError" and g["kind"] == "failure" and g["message"] == "ValueError: bad sum"
    assert g["tests"] == ["tests/test_calc.py::test_add", "tests/test_calc.py::test_add_again"]
    assert g["tests_total"] == 2
    assert g["frames"] == [{"path": "calc.py", "line": 3, "function": "add"}]
    assert g["import_modules"] == []
    assert g["excerpt"].endswith("E   ValueError: bad sum")
    assert out["summary"].startswith("FAILING: 2 of 3 selected tests\n- tests/test_calc.py::test_add: ValueError: bad sum")


def test_an_import_error_names_its_class_and_module(tmp_path):
    repo = _repo(tmp_path, PY_FILES)
    out, code = failure.extract(lang="python", repo=repo, stdout=None, junit=_file(tmp_path, "r.xml", PYTEST_JUNIT_IMPORT))
    assert code == 0 and out["status"] == "failed"
    assert out["counts"]["errored"] == 1 and out["counts"]["total"] == 1
    [g] = out["failure_groups"]
    assert g["error_class"] == "ModuleNotFoundError" and g["kind"] == "error"
    assert g["tests"] == ["tests.test_imp"]  # a collection error has no `::`, so it stays the report name
    assert g["frames"] == [{"path": "tests/test_imp.py", "line": 1, "function": "<module>"}]  # only a test frame
    assert g["import_modules"] == ["calc"]


def test_a_jest_failure_maps_v8_frames_into_the_repo(tmp_path):
    repo = _repo(tmp_path, ["package.json", "src/sum.ts", "src/sum.test.ts"])
    out, code = failure.extract(lang=None, repo=repo, stdout=None, junit=_file(tmp_path, "junit.xml", JEST_JUNIT))
    assert code == 0 and out["lang"] == "typescript" and out["status"] == "failed"
    assert out["counts"]["total"] == 2 and out["counts"]["failed"] == 1 and out["counts"]["passed"] == 1
    [g] = out["failure_groups"]
    assert g["error_class"] == "TypeError"
    assert g["tests"] == ["src/sum.test.ts::sum adds two numbers"]
    assert g["frames"] == [{"path": "src/sum.ts", "line": 3, "function": "add"}]  # test file and node_modules left out


def test_an_empty_report_is_no_tests_never_success(tmp_path):
    out, code = failure.extract(lang="python", repo=None, stdout=None, junit=_file(tmp_path, "r.xml", EMPTY_JUNIT))
    assert code == 1
    assert out["status"] == "no_tests" and out["fallback_to_raw"] is True
    assert out["counts"]["total"] == 0 and out["failure_groups"] == [] and out["summary"] == ""
    assert "zero tests is never a pass" in out["reason"]
    assert "<testsuites>" in out["raw_excerpt"]


def test_garbage_falls_back_to_raw(tmp_path):
    out, code = failure.extract(lang="python", repo=None, stdout=None, junit=_file(tmp_path, "r.xml", GARBAGE))
    assert code == 1
    assert out["status"] == "parse_error" and out["fallback_to_raw"] is True
    assert out["reason"].startswith("ParseError: ")
    assert out["failure_groups"] == [] and out["counts"]["total"] == 0
    assert "Segmentation fault" in out["raw_excerpt"]
    out2, code2 = failure.extract(lang="python", repo=None, stdout=_file(tmp_path, "o.txt", GARBAGE), junit=None)
    assert code2 == 1 and out2["status"] == "parse_error" and out2["source"] == "stdout"
    assert "no pytest summary line" in out2["reason"]


def test_secrets_are_redacted_before_they_are_clipped(tmp_path):
    token = "sk-" + "A1b2C3d4" * 3  # matches the gateway's sk-[A-Za-z0-9_-]{20,} rule
    junit = PYTEST_JUNIT_SHARED.replace('message="ValueError: bad sum"', f'message="ValueError: bad key {token}"', 1)
    junit = junit.replace('raise ValueError("bad sum")', 'api_key = "hunter2hunter2"', 1)
    repo = _repo(tmp_path, PY_FILES)
    out, code = failure.extract(lang="python", repo=repo, stdout=None, junit=_file(tmp_path, "r.xml", junit))
    blob = json.dumps(out)
    assert code == 0
    assert token not in blob and "hunter2hunter2" not in blob
    assert "[REDACTED]" in out["failure_groups"][0]["message"]
    assert 'api_key = "[REDACTED]' in out["failure_groups"][0]["excerpt"]
    assert "[REDACTED]" in out["summary"]
    assert out["redactions"] >= 2


def test_pytest_stdout_gives_counts_and_one_group_per_cause(tmp_path):
    repo = _repo(tmp_path, PY_FILES)
    out, code = failure.extract(lang="python", repo=repo, stdout=_file(tmp_path, "o.txt", PYTEST_STDOUT), junit=None)
    assert code == 0 and out["source"] == "stdout"
    assert out["counts"] == {"total": 3, "passed": 1, "failed": 2, "errored": 0, "skipped": 0,
                             "groups": 2, "groups_omitted": 0}
    first, second = out["failure_groups"]
    assert first["error_class"] == "ValueError" and first["frames"] == [{"path": "calc.py", "line": 3, "function": "add"}]
    assert second["error_class"] == "AssertionError" and second["tests"] == ["tests/test_calc.py::TestCalc::test_sub"]
    assert second["frames"] == [{"path": "tests/test_calc.py", "line": 12, "function": "test_sub"}]


def test_cargo_stdout_is_read_by_the_rust_adapter(tmp_path):
    out, code = failure.extract(lang="rust", repo=None, stdout=_file(tmp_path, "o.txt", CARGO_STDOUT), junit=None)
    assert code == 0 and out["status"] == "failed"
    assert out["counts"]["total"] == 2 and out["counts"]["failed"] == 1
    [g] = out["failure_groups"]
    assert g["error_class"] == "panic" and g["message"] == "assertion `left == right` failed"
    assert g["tests"] == ["src/lib.rs::tests::adds"]
    assert g["frames"] == [{"path": "src/lib.rs", "line": 3, "function": ""}]


def test_typescript_stdout_alone_is_not_guessed(tmp_path):
    out, code = failure.extract(lang="typescript", repo=None, stdout=_file(tmp_path, "o.txt", "FAIL src/a.test.ts\n"),
                                junit=None)
    assert code == 1 and out["status"] == "parse_error" and out["fallback_to_raw"] is True
    assert "--junit" in out["reason"]


def test_bad_arguments_exit_2_with_an_error(tmp_path):
    junit = _file(tmp_path, "r.xml", EMPTY_JUNIT)
    cases = [
        {"lang": "python", "repo": None, "stdout": None, "junit": None},
        {"lang": "python", "repo": None, "stdout": None, "junit": str(tmp_path / "missing.xml")},
        {"lang": "python", "repo": str(tmp_path / "nope"), "stdout": None, "junit": junit},
        {"lang": None, "repo": None, "stdout": None, "junit": junit},
    ]
    for kwargs in cases:
        out, code = failure.extract(**kwargs)
        assert code == 2 and set(out) == {"error"}, kwargs
    assert failure.EXIT_BAD_ARGS == cli.EXIT_ERROR
    assert set(failure.EXIT_CODES.values()) == {cli.EXIT_DONE, cli.EXIT_NOT_DONE}


def test_the_cli_flags_and_pca_call_print_the_same_record(tmp_path):
    repo = _repo(tmp_path, PY_FILES)
    junit = _file(tmp_path, "r.xml", PYTEST_JUNIT_SHARED)
    flags, call = io.StringIO(), io.StringIO()
    code = cli.main(["extract-failure", "--repo", repo, "--junit", junit, "--json"], out=flags)
    request = {"command": "extract-failure", "repo": repo, "junit": junit}
    code2 = cli.main(["call", json.dumps(request)], out=call)
    assert code == code2 == 0
    assert flags.getvalue() == call.getvalue()
    result = json.loads(flags.getvalue())
    assert result["command"] == "extract-failure" and result["counts"]["groups"] == 1
    bad = io.StringIO()
    assert cli.main(["call", json.dumps({"command": "extract-failure", "lang": "cobol", "junit": junit})], out=bad) == 2


def test_the_loop_failure_text_is_unchanged(tmp_path):
    # Golden strings produced by pca.agent.loop._failure_text at main 793783b, before the move.
    from pca.agent.loop import _failure_text
    from pca.plan.loopstep import _failure_text as loopstep_failure_text
    from pca.sandbox.verify import Report
    assert _failure_text is failure.failure_text and loopstep_failure_text is failure.failure_text
    text = "\n".join(f"/tmp/pca-verify-abc123/repo/src/calc.py:{i}: in add" for i in range(1, 21))
    r = Report(status="fail", applied=True, failed=2, total=3, skipped=1,
               failures=[Failure("tests/test_calc.py::test_add", "failure", "ValueError: bad sum\nsecond line", text),
                         Failure("tests/test_calc.py::test_sub", "failure", "", "x")])
    head = ("FAILING: 2 of 2 selected tests\n- tests/test_calc.py::test_add: ValueError: bad sum\n"
            "- tests/test_calc.py::test_sub: \n\nFIRST FAILURE IN DETAIL:\n")
    assert _failure_text(r) == head + "\n".join(f"src/calc.py:{i}: in add" for i in range(7, 21))
    assert _failure_text(r, limit=300) == (head + "p/pca-verify-abc123/repo/src/calc.py:17: in add\n"
                                           "src/calc.py:18: in add\nsrc/calc.py:19: in add\nsrc/calc.py:20: in add")
    crash = Report(status="crash", applied=False, detail="no report at /private/tmp/pca-verify-zz/repo/x")
    assert _failure_text(crash) == "status crash: no report at x"
