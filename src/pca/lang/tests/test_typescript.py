"""Phase 8 T8: the TypeScript/JavaScript adapter: runner resolution, argv, Jest and Vitest reports.

The canned reports are trimmed from real runs (class-validator under Jest, htmlparser2 under Vitest,
measured 2026-12-01). No test here starts node, npm, vitest or jest.
"""

from __future__ import annotations

import json
import os
import re
import statistics
import time
import tracemalloc
from pathlib import Path
from typing import Any

import pytest

import pca.lang.typescript as ts
from pca.lang import for_name, for_repo
from pca.lang.junit import Failure, parse_junit
from pca.lang.typescript import TYPESCRIPT, Runner, RunnerError, jest_report_path, js_regex

# Trimmed from class-validator's real `jest --ci --runInBand --json` report (keys, nesting and
# escaping kept; @ROOT@ is the tree). One test failed, one is pending, one passed.
JEST_JSON = r"""{"numFailedTestSuites":1,"numFailedTests":1,"numPassedTestSuites":0,"numPassedTests":1,"numPendingTestSuites":0,"numPendingTests":1,"numRuntimeErrorTestSuites":0,"numTodoTests":0,"numTotalTestSuites":1,"numTotalTests":3,"openHandles":[],"startTime":1796186527445,"success":false,"wasInterrupted":false,"testResults":[{"assertionResults":[{"ancestorTitles":["IsDefined"],"duration":2,"failureDetails":[],"failureMessages":[],"fullName":"IsDefined should not fail if validator.validate said that its valid","invocations":1,"location":null,"numPassingAsserts":8,"retryReasons":[],"status":"passed","title":"should not fail if validator.validate said that its valid"},{"ancestorTitles":[],"duration":3,"failureDetails":[{}],"failureMessages":["Error: \u001b[2mexpect(\u001b[22m\u001b[31mreceived\u001b[39m\u001b[2m).\u001b[22mtoBe\u001b[2m(\u001b[22m\u001b[32mexpected\u001b[39m\u001b[2m)\u001b[22m\n\nExpected: \u001b[32m3\u001b[39m\nReceived: \u001b[31m-1\u001b[39m\n    at Object.<anonymous> (@ROOT@/src/a.test.ts:7:15)\n    at Promise.then.completed (@ROOT@/node_modules/jest-circus/build/utils.js:298:28)"],"fullName":"suite works","invocations":1,"location":null,"numPassingAsserts":0,"retryReasons":[],"status":"failed","title":"suite works"},{"ancestorTitles":["IsDefined"],"duration":null,"failureDetails":[],"failureMessages":[],"fullName":"IsDefined should fail if validator.validate said that its invalid","invocations":1,"location":null,"numPassingAsserts":0,"retryReasons":[],"status":"pending","title":"should fail if validator.validate said that its invalid"}],"endTime":1796186528363,"message":"\u001b[1m\u001b[31m  \u001b[1m● \u001b[22m\u001b[1msuite works\u001b[39m\u001b[22m","name":"@ROOT@/src/a.test.ts","startTime":1796186527463,"status":"failed","summary":""}]}"""

# The same three tests in the documented testResultsProcessor shape.
JEST_PROCESSOR = r"""{"numFailedTests":1,"numPassedTests":1,"numPendingTests":1,"numTodoTests":0,"numRuntimeErrorTestSuites":0,"numTotalTests":3,"success":false,"testResults":[{"failureMessage":"  ● suite works","numFailingTests":1,"numPassingTests":1,"numPendingTests":1,"numTodoTests":0,"skipped":false,"testFilePath":"@ROOT@/src/a.test.ts","testResults":[{"ancestorTitles":["IsDefined"],"duration":2,"failureMessages":[],"fullName":"IsDefined should not fail if validator.validate said that its valid","status":"passed","title":"should not fail if validator.validate said that its valid"},{"ancestorTitles":[],"duration":3,"failureMessages":["Error: \u001b[2mexpect(\u001b[22m\u001b[31mreceived\u001b[39m\u001b[2m).\u001b[22mtoBe\u001b[2m(\u001b[22m\u001b[32mexpected\u001b[39m\u001b[2m)\u001b[22m\n\nExpected: \u001b[32m3\u001b[39m\nReceived: \u001b[31m-1\u001b[39m\n    at Object.<anonymous> (@ROOT@/src/a.test.ts:7:15)\n    at Promise.then.completed (@ROOT@/node_modules/jest-circus/build/utils.js:298:28)"],"fullName":"suite works","status":"failed","title":"suite works"},{"ancestorTitles":["IsDefined"],"duration":null,"failureMessages":[],"fullName":"IsDefined should fail if validator.validate said that its invalid","status":"pending","title":"should fail if validator.validate said that its invalid"}]}]}"""

# A file that failed to load, in both shapes: --json gives status failed, no tests and a message;
# the processor shape gives testExecError.
JEST_EXEC_ERROR_JSON = r"""{"numFailedTestSuites":1,"numFailedTests":0,"numPassedTests":0,"numPendingTests":0,"numRuntimeErrorTestSuites":1,"numTotalTests":0,"success":false,"testResults":[{"assertionResults":[],"coverage":{},"endTime":0,"message":"\u001b[1m\u001b[31m  \u001b[1m● \u001b[22m\u001b[1mTest suite failed to run\u001b[39m\u001b[22m\n\n    Cannot find module './missing' from 'src/a.test.ts'","name":"@ROOT@/src/a.test.ts","startTime":0,"status":"failed","summary":""}]}"""
JEST_EXEC_ERROR_PROCESSOR = r"""{"numFailedTests":0,"numRuntimeErrorTestSuites":1,"numTotalTests":0,"success":false,"testResults":[{"failureMessage":null,"numFailingTests":0,"numPassingTests":0,"numPendingTests":0,"testExecError":{"message":"Cannot find module './missing' from 'src/a.test.ts'","stack":"Error: Cannot find module './missing' from 'src/a.test.ts'\n    at Resolver._throwModNotFoundError (@ROOT@/node_modules/jest-resolve/build/resolver.js:427:11)"},"testFilePath":"@ROOT@/src/a.test.ts","testResults":[]}]}"""

# Trimmed from htmlparser2's real Vitest JUnit report (indentation, &gt; and &lt; escaping kept).
# The <failure> element follows Vitest's documented reporter; no failing run was measured.
VITEST_XML = """\
<?xml version="1.0" encoding="UTF-8" ?>
<testsuites name="vitest tests" tests="5" failures="1" errors="0" time="0.0829188">
    <testsuite name="src/FeedHandler.spec.ts" timestamp="2026-12-02T04:44:30.053Z" hostname="c344ec7ef902" tests="3" failures="1" errors="0" skipped="1" time="0.007688406">
        <testcase classname="src/FeedHandler.spec.ts" name="parseFeed &gt; (rssFeed)" time="0.005446826">
        </testcase>
        <testcase classname="src/FeedHandler.spec.ts" name="parseFeed &gt; (atomFeed)" time="0.001">
            <failure message="expected 1 to be 2 // Object.is equality" type="AssertionError">
AssertionError: expected 1 to be 2 // Object.is equality
 \u276f src/FeedHandler.spec.ts:14:22
            </failure>
        </testcase>
        <testcase classname="src/FeedHandler.spec.ts" name="parseFeed &gt; (rdfFeed)" time="0">
            <skipped/>
        </testcase>
    </testsuite>
    <testsuite name="src/Parser.events.spec.ts" timestamp="2026-12-02T04:44:30.054Z" hostname="c344ec7ef902" tests="2" failures="0" errors="0" skipped="0" time="0.013841606">
        <testcase classname="src/Parser.events.spec.ts" name="Events &gt; &lt;/title&gt; in &lt;script&gt; (#745)" time="0.0001">
        </testcase>
        <testcase classname="src/Parser.events.spec.ts" name="Events &gt; Start &amp; end indices from domhandler" time="0.0001">
        </testcase>
    </testsuite>
</testsuites>
"""


def jest_test(
    ancestors: list[str], title: str, status: str = "passed", messages: tuple[str, ...] = ()
) -> dict[str, Any]:
    """One per-test record with the real `--json` key set."""
    return {
        "ancestorTitles": list(ancestors), "duration": 1, "failureDetails": [{}] if messages else [],
        "failureMessages": list(messages), "fullName": " ".join([*ancestors, title]),
        "invocations": 1, "location": None, "numPassingAsserts": 0, "retryReasons": [],
        "status": status, "title": title,
    }


def jest_report(root: str, files: dict[str, list[dict[str, Any]]]) -> dict[str, Any]:
    """A `--json` report: `files` maps a repo-relative path to its per-test records."""
    return {
        "numTotalTests": sum(len(t) for t in files.values()), "success": True,
        "testResults": [
            {"assertionResults": tests, "endTime": 1, "message": "", "name": f"{root}/{rel}",
             "startTime": 0, "status": "passed", "summary": ""}
            for rel, tests in files.items()
        ],
    }


def _pkg(root: Path, data: dict[str, Any]) -> str:
    """Write package.json into `root` and return `root` as a string."""
    root.mkdir(parents=True, exist_ok=True)
    (root / "package.json").write_text(json.dumps(data))
    return str(root)


def _jest_file(tmp: Path, text: str) -> tuple[str, str]:
    """Write a Jest report for the tree tmp/repo under the name test_command gives it.

    Returns (report path, tree); every @ROOT@ in `text` becomes the tree's real path.
    """
    tree = os.path.realpath(str(tmp)) + "/repo"
    os.makedirs(tree, exist_ok=True)
    (tmp / "out").mkdir(parents=True, exist_ok=True)
    path = jest_report_path(str(tmp / "out"), tree)
    Path(path).write_text(text.replace("@ROOT@", tree))
    return path, tree


def _write_jest(tmp: Path, files: dict[str, list[dict[str, Any]]]) -> tuple[str, str]:
    """Write jest_report(files) where test_command would name it; return (path, tree)."""
    tree = os.path.realpath(str(tmp)) + "/repo"
    os.makedirs(tree, exist_ok=True)
    (tmp / "out").mkdir(parents=True, exist_ok=True)
    path = jest_report_path(str(tmp / "out"), tree)
    Path(path).write_text(json.dumps(jest_report(tree, files)))
    return path, tree


def _vitest_pkg(root: Path, test: str = "vitest run") -> str:
    return _pkg(root, {"scripts": {"test": test}})


def _jest_pkg(root: Path) -> str:
    return _pkg(root, {"scripts": {"test": "jest"}})


ENV = {"PATH": "/usr/local/bin:/usr/bin:/bin", "HOME": "/h", "TMPDIR": "/h", "LC_ALL": "C.UTF-8",
       "LANG": "C.UTF-8", "CI": "true", "NO_COLOR": "1", "FORCE_COLOR": "0"}
ZERO = {"total": 0, "failed": 0, "errored": 0, "skipped": 0, "passed": 0}


def test_attributes() -> None:
    assert TYPESCRIPT.name == "typescript"
    assert TYPESCRIPT.extensions == (".ts", ".tsx", ".mts", ".cts", ".js", ".jsx", ".mjs", ".cjs")
    assert TYPESCRIPT.ignore == ("node_modules", "dist", "build", "coverage")
    assert TYPESCRIPT.skip_marks == (".skip(", "xit(", "xdescribe(", ".todo(", ".only(")
    assert TYPESCRIPT.assert_starts == ("expect(", "assert(", "assert.")
    assert TYPESCRIPT.is_source("a.mts") is True
    assert TYPESCRIPT.is_source("a.py") is False


def test_detect_vitest_devdependency(tmp_path: Path) -> None:
    root = _pkg(tmp_path, {"devDependencies": {"vitest": "^5.1.2"}})
    assert for_repo(root) is TYPESCRIPT
    assert TYPESCRIPT.runner(root) == Runner("vitest")


def test_runner_htmlparser2_script(tmp_path: Path) -> None:
    root = _pkg(tmp_path, {
        "scripts": {"test": "npm run test:vi && npm run lint", "test:vi": "vitest run",
                    "lint": "npm run lint:es && npm run lint:ts", "lint:es": "eslint .",
                    "lint:ts": "tsc --noEmit -p tsconfig.eslint.json"},
        "devDependencies": {"vitest": "^5.1.2", "typescript": "^6.0.3"},
    })
    assert TYPESCRIPT.runner(root) == Runner("vitest")


def test_runner_class_validator_script(tmp_path: Path) -> None:
    root = _pkg(tmp_path, {"scripts": {"test": "jest --coverage --verbose"},
                           "devDependencies": {"jest": "^29.7.0"}})
    assert TYPESCRIPT.runner(root) == Runner("jest")


@pytest.mark.parametrize(
    ("script", "expected"),
    [
        ("vitest run --config vitest.unit.ts", Runner("vitest", "vitest.unit.ts")),
        ("cross-env NODE_ENV=test jest -c=jest.unit.js", Runner("jest", "jest.unit.js")),
        ("node --experimental-vm-modules node_modules/jest/bin/jest.js --config jest.esm.js",
         Runner("jest", "jest.esm.js")),
    ],
)
def test_runner_config_flags(tmp_path: Path, script: str, expected: Runner) -> None:
    assert TYPESCRIPT.runner(_pkg(tmp_path, {"scripts": {"test": script}})) == expected


def test_runner_dependency_only_when_no_script(tmp_path: Path) -> None:
    a = _pkg(tmp_path / "a", {"devDependencies": {"jest": "1"}})
    b = _pkg(tmp_path / "b", {"dependencies": {"vitest": "1"}, "devDependencies": {"mocha": "1"}})
    assert TYPESCRIPT.runner(a) == Runner("jest")
    assert TYPESCRIPT.runner(b) == Runner("vitest")


REFUSED = [
    ({"scripts": {"test": "mocha"}}, "uses mocha, which PCA does not support yet"),
    ({"scripts": {"test": "node --test"}}, "uses node:test, which PCA does not support yet"),
    ({"scripts": {"test": "nyc mocha test/"}}, "uses mocha"),
    ({"scripts": {"test": "vitest run && jest"}}, "is ambiguous: it runs vitest, jest"),
    ({"scripts": {"test": "jest -c a.js && jest -c b.js"}},
     "it runs jest --config a.js, jest --config b.js"),
    ({"devDependencies": {"jest": "1", "vitest": "1"}}, "depends on both vitest and jest"),
    ({"devDependencies": {"mocha": "1"}}, "package.json's dependencies uses mocha"),
    ({}, "no vitest or jest dependency (looked for vitest, jest, mocha, node --test)"),
    ({"scripts": {"test": "npm run a", "a": "npm run test"}}, "runs no test runner PCA recognises"),
    ({"scripts": {"test": "echo 'unclosed"}}, "cannot parse the test command"),
]


@pytest.mark.parametrize(("data", "part"), REFUSED)
def test_runner_refused(tmp_path: Path, data: dict[str, Any], part: str) -> None:
    root = _pkg(tmp_path, data)
    with pytest.raises(RunnerError, match=re.escape(part)) as info:
        TYPESCRIPT.runner(root)
    assert isinstance(info.value, ValueError)


@pytest.mark.parametrize(("text", "part"), [("[1, 2]", "is not a JSON object"), ("{", "cannot read")])
def test_runner_refused_bad_json(tmp_path: Path, text: str, part: str) -> None:
    (tmp_path / "package.json").write_text(text)
    with pytest.raises(RunnerError, match=re.escape(part)):
        TYPESCRIPT.runner(str(tmp_path))


def test_runner_missing_package_json(tmp_path: Path) -> None:
    with pytest.raises(RunnerError, match=r"package\.json not found"):
        TYPESCRIPT.runner(str(tmp_path / "nowhere"))


def test_test_command_unrecognised_runner(tmp_path: Path) -> None:
    root = _pkg(tmp_path, {"scripts": {"test": 'echo "Error: no test specified" && exit 1'}})
    with pytest.raises(RunnerError) as info:
        TYPESCRIPT.test_command(root, "/h", [], "/r")
    assert "looked for vitest, jest, mocha, node --test" in str(info.value)


def test_test_command_vitest(tmp_path: Path) -> None:
    root = _vitest_pkg(tmp_path)
    cmd = TYPESCRIPT.test_command(root, "/h", ["src/a.test.ts::math > adds"], "/r")
    assert cmd.argv == [os.path.join(root, "node_modules", ".bin", "vitest"), "run",
                        "--reporter=junit", "--outputFile=/r/vitest.xml", "--pool=forks",
                        "--maxWorkers=1", "--no-file-parallelism", "src/a.test.ts", "-t",
                        "^math > adds$"]
    assert cmd.env == ENV
    assert cmd.report == "/r/vitest.xml"
    assert cmd.from_stdout is False


def test_test_command_vitest_several(tmp_path: Path) -> None:
    root = _vitest_pkg(tmp_path, "vitest run --config vitest.unit.ts")
    def tail(sel: list[str]) -> list[str]:
        return TYPESCRIPT.test_command(root, "/h", sel, "/r").argv[7:]
    cfg = ["--config", "vitest.unit.ts"]
    assert tail(["src/a.test.ts::m > a", "src/b.test.ts::m > b"]) == [
        *cfg, "src/a.test.ts", "src/b.test.ts", "-t", "^(?:m > a|m > b)$"]
    assert tail(["src/a.test.ts::m > a", "src/b.test.ts"]) == [*cfg, "src/a.test.ts", "src/b.test.ts"]
    assert tail([]) == cfg


def test_test_command_jest(tmp_path: Path) -> None:
    root = _jest_pkg(tmp_path)
    cmd = TYPESCRIPT.test_command(root, "/h", ["src/a.test.ts"], "/r")
    assert cmd.argv == [os.path.join(root, "node_modules", ".bin", "jest"), "--ci", "--runInBand",
                        "--json", "--outputFile=" + jest_report_path("/r", root), "src/a\\.test\\.ts"]
    assert cmd.report == jest_report_path("/r", root)


def test_test_command_jest_name_pattern(tmp_path: Path) -> None:
    root = _jest_pkg(tmp_path)
    cmd = TYPESCRIPT.test_command(root, "/h", ["src/a.test.ts::IsDefined > should (x)"], "/r")
    assert cmd.argv[-3:] == ["src/a\\.test\\.ts", "-t", "^IsDefined should \\(x\\)$"]


def test_js_regex() -> None:
    pipe = "\x7c"
    assert js_regex("a.b*c+d?e^f$g{h}i(j)k" + pipe + "l[m]n\\o/p") == (
        "a\\.b\\*c\\+d\\?e\\^f\\$g\\{h\\}i\\(j\\)k\\" + pipe + "l\\[m\\]n\\\\o/p")


def _f1(tree: str) -> Failure:
    return Failure(
        test="src/a.test.ts::suite works", kind="failure",
        message="Error: expect(received).toBe(expected)",
        text="Error: expect(received).toBe(expected)\n\nExpected: 3\nReceived: -1\n"
             f"    at Object.<anonymous> ({tree}/src/a.test.ts:7:15)\n"
             f"    at Promise.then.completed ({tree}/node_modules/jest-circus/build/utils.js:298:28)")


JEST_COUNTS = {"total": 3, "failed": 1, "errored": 0, "skipped": 1, "passed": 1}


def test_read_report_jest_json(tmp_path: Path) -> None:
    path, tree = _jest_file(tmp_path, JEST_JSON)
    assert TYPESCRIPT.read_report(path) == (JEST_COUNTS, [_f1(tree)])


def test_read_report_jest_processor_shape(tmp_path: Path) -> None:
    path, tree = _jest_file(tmp_path, JEST_PROCESSOR)
    assert TYPESCRIPT.read_report(path) == (JEST_COUNTS, [_f1(tree)])


def test_read_report_jest_exec_error(tmp_path: Path) -> None:
    errored = {"total": 1, "failed": 0, "errored": 1, "skipped": 0, "passed": 0}
    p1, _ = _jest_file(tmp_path / "j", JEST_EXEC_ERROR_JSON)
    f2 = Failure(test="src/a.test.ts", kind="error", message="● Test suite failed to run",
                 text="  ● Test suite failed to run\n\n"
                      "    Cannot find module './missing' from 'src/a.test.ts'")
    assert TYPESCRIPT.read_report(p1) == (errored, [f2])
    assert TYPESCRIPT.read_report(p1, ["src/a.test.ts::x > y"])[0] == errored
    p2, tree2 = _jest_file(tmp_path / "p", JEST_EXEC_ERROR_PROCESSOR)
    f3 = Failure(test="src/a.test.ts", kind="error",
                 message="Error: Cannot find module './missing' from 'src/a.test.ts'",
                 text="Error: Cannot find module './missing' from 'src/a.test.ts'\n"
                      f"    at Resolver._throwModNotFoundError ({tree2}/node_modules/jest-resolve/"
                      "build/resolver.js:427:11)")
    assert TYPESCRIPT.read_report(p2) == (errored, [f3])
    assert TYPESCRIPT.read_report(p2, ["src/a.test.ts::x > y"])[0] == errored


def test_read_report_jest_filtered_by_t(tmp_path: Path) -> None:
    tests = [jest_test(["IsDefined"], "t0")]
    tests += [jest_test(["IsDefined"], f"t{i}", "pending") for i in range(1, 10)]
    path, _ = _write_jest(tmp_path, {"src/a.test.ts": tests})
    whole = ({"total": 10, "failed": 0, "errored": 0, "skipped": 9, "passed": 1}, [])
    assert TYPESCRIPT.read_report(path) == whole
    assert TYPESCRIPT.read_report(path, ["src/a.test.ts"]) == whole
    one = TYPESCRIPT.read_report(path, ["src/a.test.ts::IsDefined > t0"])[0]
    assert one["total"] == 1
    assert one["passed"] == 1
    assert TYPESCRIPT.read_report(path, ["src/a.test.ts::IsDefined > t3"])[0]["total"] == 0


def test_read_report_jest_nested_failure(tmp_path: Path) -> None:
    test = jest_test(["IsNotEmptyObject", "with `nullable` option"], "should fail", "failed",
                     ("Error: boom",))
    path, _ = _write_jest(tmp_path, {"test/a.spec.ts": [test]})
    failure = TYPESCRIPT.read_report(path)[1][0]
    assert failure.test == "test/a.spec.ts::IsNotEmptyObject > with `nullable` option > should fail"
    assert failure.message == "Error: boom"
    assert failure.kind == "failure"


def test_read_report_selection(tmp_path: Path) -> None:
    path, _ = _write_jest(tmp_path, {
        "a.test.ts": [jest_test([], "works")],
        "src/a.test.ts": [jest_test([], "works", "failed", ("boom",))],
        "src/b.test.ts": [jest_test(["math"], "adds"), jest_test(["math"], "subs")],
    })
    c, f = TYPESCRIPT.read_report(path, ["a.test.ts::works"])
    assert (c["total"], c["passed"], f) == (1, 1, [])
    c, _ = TYPESCRIPT.read_report(path, ["a.test.ts::works", "src/b.test.ts::math > subs"])
    assert (c["total"], c["passed"]) == (2, 2)
    assert TYPESCRIPT.read_report(
        path, ["a.test.ts::works", "src/b.test.ts::math > nope"]) == (ZERO, [])
    assert TYPESCRIPT.read_report(path, ["src/b.test.ts"])[0]["total"] == 2
    c, f = TYPESCRIPT.read_report(path, ["src/a.test.ts::works"])
    assert c["failed"] == 1
    assert [x.test for x in f] == ["src/a.test.ts::works"]


def test_read_report_duplicate_names(tmp_path: Path) -> None:
    path, _ = _write_jest(
        tmp_path, {"f.test.ts": [jest_test(["m"], "same"), jest_test(["m"], "same")]})
    c, _ = TYPESCRIPT.read_report(path, ["f.test.ts::m > same"])
    assert (c["total"], c["passed"]) == (2, 2)


def test_read_report_vitest_matches_parse_junit(tmp_path: Path) -> None:
    p = tmp_path / "vitest.xml"
    p.write_text(VITEST_XML)
    got = TYPESCRIPT.read_report(str(p))
    assert got == parse_junit(str(p))
    assert got[0] == {"total": 5, "failed": 1, "errored": 0, "skipped": 1, "passed": 3}


ALL_PASS_XML = """\
<?xml version="1.0" encoding="UTF-8" ?>
<testsuites name="vitest tests" tests="1" failures="0" errors="0" time="0.1">
    <testsuite name="src/__bomb__.spec.ts" timestamp="2026-12-02T07:00:00" hostname="x" tests="1" failures="0" errors="0" skipped="0" time="0.1">
        <testcase classname="src/__bomb__.spec.ts" name="heap &gt; grows" time="0.1">
        </testcase>
    </testsuite>
</testsuites>
"""


def test_read_report_unexplained_exit_is_a_crash(tmp_path: Path) -> None:
    # Measured (t15-measure.md section 9): a heap bomb aborts the Vitest worker, the runner exits 1,
    # and the report still says 1 of 1 passed. That must never score as a pass.
    p = tmp_path / "vitest.xml"
    p.write_text(ALL_PASS_XML)
    assert TYPESCRIPT.read_report(str(p), exit_code=0)[0]["passed"] == 1
    assert TYPESCRIPT.read_report(str(p))[0]["passed"] == 1
    with pytest.raises(ValueError, match="unexplained exit"):
        TYPESCRIPT.read_report(str(p), exit_code=1)


def test_read_report_failures_explain_a_nonzero_exit(tmp_path: Path) -> None:
    p = tmp_path / "vitest.xml"
    p.write_text(VITEST_XML)
    assert TYPESCRIPT.read_report(str(p), exit_code=1)[0]["failed"] == 1


def test_test_name() -> None:
    assert TYPESCRIPT.test_name("  it('adds two numbers', () => {") == "adds two numbers"
    assert TYPESCRIPT.test_name('test.skip("later", async () => {})') == "later"
    assert TYPESCRIPT.test_name("const x = it;") is None


def test_import_error_modules_and_module_files() -> None:
    text = ("Error: Cannot find module './util' imported from src/a.ts\n"
            'Error: Failed to resolve import "./helpers/x" from "src/b.ts". Does the file exist?')
    assert TYPESCRIPT.import_error_modules(text) == ["./util", "./helpers/x"]
    assert TYPESCRIPT.module_files("./util")[:2] == ["util.ts", "util.tsx"]
    assert "util/index.ts" in TYPESCRIPT.module_files("./util")
    assert TYPESCRIPT.module_files("src/a.ts") == ["src/a.ts"]
    assert TYPESCRIPT.module_files("lodash") == []
    assert TYPESCRIPT.suite_args("/repo") == []


def test_span_ref() -> None:
    assert TYPESCRIPT.span_ref("src/a.test.ts::math > adds") == ("src/a.test.ts", "math > adds")
    assert TYPESCRIPT.span_ref("src/a.test.ts") is None
    assert TYPESCRIPT.span_ref("::x") is None


def test_read_report_vitest_selection(tmp_path: Path) -> None:
    p = tmp_path / "vitest.xml"
    p.write_text(VITEST_XML)
    c, _ = TYPESCRIPT.read_report(
        str(p), ["src/Parser.events.spec.ts::Events > </title> in <script> (#745)"])
    assert (c["total"], c["passed"]) == (1, 1)
    assert TYPESCRIPT.read_report(
        str(p), ["src/FeedHandler.spec.ts::parseFeed > (rdfFeed)"]) == (ZERO, [])
    c, _ = TYPESCRIPT.read_report(str(p), ["src/FeedHandler.spec.ts"])
    assert (c["total"], c["failed"], c["skipped"]) == (3, 1, 1)


def test_read_report_bad_files(tmp_path: Path) -> None:
    for i, text in enumerate(["", '{"testResults": [{"assertionRes', '{"x": 1}']):
        path = tmp_path / f"jest-{i}.json"
        path.write_text(text)
        with pytest.raises(ValueError):
            TYPESCRIPT.read_report(str(path))
    with pytest.raises(OSError):
        TYPESCRIPT.read_report(str(tmp_path / "missing.json"))


def test_read_report_unknown_status(tmp_path: Path) -> None:
    path, _ = _write_jest(tmp_path, {"a.test.ts": [jest_test([], "x", "exploded")]})
    with pytest.raises(ValueError, match="unknown status"):
        TYPESCRIPT.read_report(path)


def test_nodeid(tmp_path: Path) -> None:
    _, tree = _jest_file(tmp_path, JEST_JSON)
    assert TYPESCRIPT.nodeid("src/a.test.ts::suite works", tree) == "src/a.test.ts::suite works"
    assert TYPESCRIPT.nodeid("src/a.test.ts", tree) == "src/a.test.ts"
    assert TYPESCRIPT.nodeid(tree + "/src/a.test.ts::suite works", tree) == "src/a.test.ts::suite works"
    assert TYPESCRIPT.nodeid("/elsewhere/x.ts::t", tree) == ""


def test_frames(tmp_path: Path) -> None:
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "a.ts").write_text("x")
    text = ("    at add (/tmp/pca-verify-x/repo/src/a.ts:3:9)\n    at node:internal/x:1:2\n"
            "    at Object.<anonymous> (/tmp/pca-verify-x/repo/node_modules/x/a.js:3:9)")
    assert TYPESCRIPT.frames(text, str(tmp_path)) == [("src/a.ts", 3)]
    path, tree = _jest_file(tmp_path / "j", JEST_JSON)
    (Path(tree) / "src").mkdir()
    (Path(tree) / "src" / "a.test.ts").write_text("x")
    f1 = TYPESCRIPT.read_report(path)[1][0]
    assert TYPESCRIPT.frames(f1.text, tree) == [("src/a.test.ts", 7)]
    vit = tmp_path / "vitest.xml"
    vit.write_text(VITEST_XML)
    (tmp_path / "src" / "FeedHandler.spec.ts").write_text("x")
    vtext = parse_junit(str(vit))[1][0].text
    assert TYPESCRIPT.frames(vtext, str(tmp_path)) == [("src/FeedHandler.spec.ts", 14)]
    assert TYPESCRIPT.frames("", str(tmp_path)) == []


@pytest.mark.parametrize(
    ("rel", "expected"),
    [("src/__tests__/a.ts", True), ("a.spec.tsx", True), ("test/x.js", True), ("tests/y.ts", True),
     ("src/a.test.mjs", True), ("src/a.ts", False), ("src/contest.ts", False)],
)
def test_is_test_path(rel: str, expected: bool) -> None:
    assert TYPESCRIPT.is_test_path(rel) is expected


def test_prepare_tree(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The tree gets a node_modules of its own: a real directory whose entries link into the image's
    read-only dependencies, so a tool can create its cache beside them. A single link into the
    read-only layer crashed every Vitest run that bundles a TS config (Vite's node_modules/.vite-temp)
    or keeps a cache there (cheerio and htmlparser2, measured 2026-12-02)."""
    deps = tmp_path / "deps"
    (deps / ".bin").mkdir(parents=True)
    (deps / "vitest").mkdir()
    (deps / "@scope").mkdir()
    (deps / ".package-lock.json").write_text("{}")
    (deps / ".vite").mkdir()  # a tool cache found in the image is never linked: the tree's own stays writable
    monkeypatch.setattr(ts, "DEPS_NODE_MODULES", str(deps))
    tree = tmp_path / "tree"
    tree.mkdir()
    deps.chmod(0o555)  # read-only, as the image layer is under --read-only
    try:
        TYPESCRIPT.prepare_tree(str(tree))
        nm = tree / "node_modules"
        assert nm.is_dir() and not nm.is_symlink()
        assert sorted(os.listdir(nm)) == [".bin", ".package-lock.json", "@scope", "vitest"]
        for name in os.listdir(nm):
            assert os.readlink(nm / name) == str(deps / name)
        (nm / ".vite-temp").mkdir()  # what Vite does with a TS config
        (nm / ".vite" / "vitest").mkdir(parents=True)  # Vitest's cache
        assert not (deps / ".vite-temp").exists()
        with pytest.warns(RuntimeWarning, match="already exists"):  # left as it is, and it says so
            TYPESCRIPT.prepare_tree(str(tree))
        assert (nm / ".vite-temp").is_dir()
    finally:
        deps.chmod(0o755)
    monkeypatch.setattr(ts, "DEPS_NODE_MODULES", str(tmp_path / "absent"))
    fresh = tmp_path / "fresh"
    fresh.mkdir()
    TYPESCRIPT.prepare_tree(str(fresh))
    assert not os.path.lexists(fresh / "node_modules")


def test_prepare_tree_says_when_it_keeps_an_existing_node_modules(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    deps = tmp_path / "deps"
    deps.mkdir()
    monkeypatch.setattr(ts, "DEPS_NODE_MODULES", str(deps))
    tree = tmp_path / "tree"
    (tree / "node_modules").mkdir(parents=True)
    with pytest.warns(RuntimeWarning, match="node_modules"):
        TYPESCRIPT.prepare_tree(str(tree))
    assert os.listdir(tree / "node_modules") == []


def test_vitest_report_over_the_byte_limit_is_refused_unread(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    report = tmp_path / "junit.xml"
    report.write_text('<testsuite><testcase classname="a" name="b"/></testsuite>')
    monkeypatch.setattr(ts, "VITEST_MAX_BYTES", report.stat().st_size - 1)
    with pytest.raises(ValueError, match="byte limit"):
        TYPESCRIPT.read_report(str(report))


def test_as_limit_mb(tmp_path: Path) -> None:
    v = _vitest_pkg(tmp_path / "v")
    j = _jest_pkg(tmp_path / "j")
    assert TYPESCRIPT.as_limit_mb(v, 2048) == 1 << 20  # 1 TiB: in effect no cap (measured, see typescript.py)
    assert TYPESCRIPT.as_limit_mb(j, 2048) == 2048
    assert TYPESCRIPT.as_limit_mb(str(tmp_path / "none"), 2048) == 2048
    assert TYPESCRIPT.as_limit_mb(v, 32768) == 1 << 20  # never below the default; 1 TiB wins


def test_syntax_module_is_wired() -> None:
    from pca.lang import typescript_syntax

    assert TYPESCRIPT.syntax() is typescript_syntax




def _message(size: int) -> str:
    """One Jest failure message: an ANSI-coloured expect() line and V8 frames, about `size` chars."""
    head = "Error: \u001b[2mexpect(\u001b[22m\u001b[31mreceived\u001b[39m\u001b[2m).toBe(expected)\n\n"
    frame = "    at Object.<anonymous> (/tmp/pca-verify-x/repo/test/a.spec.ts:12:5)\n"
    return head + frame * (size // len(frame))


def _big_report(tmp: Path, n: int, failing: bool, message_size: int) -> str:
    """A --json report of `n` tests over 50 files, written where test_command would name it."""
    tree = os.path.realpath(str(tmp / "repo"))
    message = _message(message_size) if failing else ""
    files: dict[str, list[dict[str, Any]]] = {}
    for i in range(n):
        files.setdefault(f"test/f{i % 50}.spec.ts", []).append(
            jest_test(
                [f"Suite {i % 50}", "inner"], f"test {i}",
                "failed" if failing else "passed", (message,) if failing else (),
            )
        )
    (tmp / "out").mkdir(parents=True, exist_ok=True)
    path = jest_report_path(str(tmp / "out"), tree)
    Path(path).write_text(json.dumps(jest_report(tree, files)))
    return path


def growth(fn: Any, make_input: Any, n: int, k: int = 8, repeats: int = 5) -> float:
    """t(k*n) / t(n), each the median of `repeats` runs."""

    def t(m: int) -> float:
        data = make_input(m)
        runs = []
        for _ in range(repeats):
            start = time.perf_counter()
            fn(data)
            runs.append(time.perf_counter() - start)
        return statistics.median(runs)

    return t(k * n) / t(n)


def test_scaling_read_report_jest(tmp_path: Path) -> None:
    # n is fixed by the design review's proof: 625 and 8 x 625 = 5,000, the largest supported
    # suite. 5,000 failing tests measured 21-26 ms, 625 about 3 ms; the bound is linear.
    ratio = growth(
        TYPESCRIPT.read_report,
        lambda m: _big_report(tmp_path / str(m), m, True, 2000),
        n=625,
        repeats=7,
    )
    print(f"SCALING read_report_jest ratio={ratio:.1f}")  # the phase-end review reads this
    assert ratio < 20  # linear gives about 8 to 10 (measured 8.2 to 9.1); quadratic about 64


def test_read_report_jest_budget(tmp_path: Path) -> None:
    path = _big_report(tmp_path, 5000, True, 2000)  # about 11.6 MB, under JEST_MAX_BYTES
    assert os.path.getsize(path) <= ts.JEST_MAX_BYTES
    runs = []
    for _ in range(5):
        start = time.perf_counter()
        counts, failures = TYPESCRIPT.read_report(path)
        runs.append(time.perf_counter() - start)
    assert statistics.median(runs) < 0.100  # budget 100 ms; measured 26 ms
    tracemalloc.start()
    try:
        TYPESCRIPT.read_report(path)
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert peak < 50 * 1024 * 1024  # budget 50 MB; measured 28.6 MB
    assert counts == {"total": 5000, "failed": 5000, "errored": 0, "skipped": 0, "passed": 0}
    order = sorted(range(5000), key=lambda i: (i % 50, i))  # file by file, in report order
    assert [f.test for f in failures] == [
        f"test/f{i % 50}.spec.ts::Suite {i % 50} > inner > test {i}" for i in order
    ]
    # Long failure messages: 5,000 x 8 KB is about 42 MB, over the limit, refused before reading.
    big = _big_report(tmp_path / "big", 5000, True, 8000)
    assert os.path.getsize(big) > ts.JEST_MAX_BYTES
    tracemalloc.start()
    try:
        with pytest.raises(ValueError, match="byte limit"):
            TYPESCRIPT.read_report(big)
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert peak < 1024 * 1024


# --------------------------------------------- FX2: per-test outcomes; the project's own settings

JEST_OUTCOMES = {
    "src/a.test.ts::IsDefined > should not fail if validator.validate said that its valid": "passed",
    "src/a.test.ts::suite works": "failed",
    "src/a.test.ts::IsDefined > should fail if validator.validate said that its invalid": "skipped",
}


def test_read_outcomes_jest_both_shapes(tmp_path: Path) -> None:
    for name, text in (("j", JEST_JSON), ("p", JEST_PROCESSOR)):
        path, _ = _jest_file(tmp_path / name, text)
        assert TYPESCRIPT.read_outcomes(path) == JEST_OUTCOMES
        assert TYPESCRIPT.read_outcomes(path, ["src/a.test.ts::suite works"], exit_code=1) == {
            "src/a.test.ts::suite works": "failed"}
        assert TYPESCRIPT.read_outcomes(path, ["src/a.test.ts::nope"]) == {}
        _, failures = TYPESCRIPT.read_report(path)
        assert [JEST_OUTCOMES[f.test] for f in failures] == ["failed"]


def test_read_outcomes_a_file_that_failed_to_run(tmp_path: Path) -> None:
    path, _ = _jest_file(tmp_path, JEST_EXEC_ERROR_JSON)
    assert TYPESCRIPT.read_outcomes(path) == {"src/a.test.ts": "errored"}
    assert TYPESCRIPT.read_report(path)[1][0].test == "src/a.test.ts"


def test_read_outcomes_vitest(tmp_path: Path) -> None:
    p = tmp_path / "vitest.xml"
    p.write_text(VITEST_XML)
    assert TYPESCRIPT.read_outcomes(str(p), exit_code=1) == {
        "src/FeedHandler.spec.ts::parseFeed > (rssFeed)": "passed",
        "src/FeedHandler.spec.ts::parseFeed > (atomFeed)": "failed",
        "src/FeedHandler.spec.ts::parseFeed > (rdfFeed)": "skipped",
        "src/Parser.events.spec.ts::Events > </title> in <script> (#745)": "passed",
        "src/Parser.events.spec.ts::Events > Start & end indices from domhandler": "passed",
    }
    assert TYPESCRIPT.read_report(str(p))[1][0].test == "src/FeedHandler.spec.ts::parseFeed > (atomFeed)"


def test_read_outcomes_keeps_the_most_severe_of_a_repeated_identity(tmp_path: Path) -> None:
    case = '<testcase classname="a.test.ts" name="t">{}</testcase>'
    fail = case.format('<failure message="boom">boom</failure>')
    for cases in ((case.format(""), fail), (fail, case.format(""))):
        p = tmp_path / "vitest.xml"
        p.write_text(f'<testsuites><testsuite name="a.test.ts">{"".join(cases)}</testsuite></testsuites>')
        assert TYPESCRIPT.read_outcomes(str(p)) == {"a.test.ts::t": "failed"}


def test_read_outcomes_raises_what_read_report_raises(tmp_path: Path) -> None:
    p = tmp_path / "vitest.xml"
    p.write_text(ALL_PASS_XML)
    with pytest.raises(ValueError, match="unexplained exit"):
        TYPESCRIPT.read_outcomes(str(p), exit_code=1)


DAYJS_SCRIPTS = {
    "test": "TZ=Pacific/Auckland npm run test-tz && TZ=Europe/London npm run test-tz && "
            "TZ=America/Whitehorse npm run test-tz && npm run test-tz && jest",
    "test-tz": "date && jest test/timezone.test --coverage=false",
}


def test_dayjs_runs_its_last_jest_with_that_invocations_zone(tmp_path: Path) -> None:
    """dayjs's real scripts (dayjs-361be5c): the suite's last runner invocation is the bare `jest`,
    which sets no TZ, so the run gets none (the container's default zone), and a warning names
    the zones the earlier invocations used."""
    root = _pkg(tmp_path, {"scripts": DAYJS_SCRIPTS, "devDependencies": {"jest": "^29.0.1"}})
    runner = TYPESCRIPT.runner(root)
    assert (runner.name, runner.config, runner.flags, runner.env) == ("jest", None, (), ())
    assert runner.warnings == (
        f"scripts.test {DAYJS_SCRIPTS['test']!r} runs jest 5 times; PCA runs it once, with the last "
        "invocation's settings (no settings), not with: TZ=Pacific/Auckland, TZ=Europe/London, "
        "TZ=America/Whitehorse",
    )
    assert TYPESCRIPT.test_command(root, "/h", [], "/r").env == ENV


def test_dayjs_shaped_script_whose_last_invocation_sets_a_zone(tmp_path: Path) -> None:
    scripts = {**DAYJS_SCRIPTS, "test": DAYJS_SCRIPTS["test"].replace("&& jest", "&& TZ=Asia/Tokyo jest")}
    root = _pkg(tmp_path, {"scripts": scripts})
    runner = TYPESCRIPT.runner(root)
    assert runner.env == (("TZ", "Asia/Tokyo"),)
    assert "settings (TZ=Asia/Tokyo), not with: TZ=Pacific/Auckland, TZ=Europe/London, " \
           "TZ=America/Whitehorse, no settings" in runner.warnings[0]
    assert TYPESCRIPT.test_command(root, "/h", [], "/r").env == {**ENV, "TZ": "Asia/Tokyo"}


def test_allowlisted_assignments_reach_the_run_and_others_do_not(tmp_path: Path) -> None:
    root = _pkg(tmp_path, {"scripts": {"test": "TZ=UTC TZ=Europe/Paris LANG=en_US.UTF-8 NODE_ENV=test "
                                               "LC_ALL=de_DE.UTF-8 jest --coverage"}})
    runner = TYPESCRIPT.runner(root)
    assert runner == Runner("jest", env=(("TZ", "Europe/Paris"), ("LANG", "en_US.UTF-8"),
                                         ("LC_ALL", "de_DE.UTF-8")))
    cmd = TYPESCRIPT.test_command(root, "/h", [], "/r")
    assert cmd.env == {**ENV, "TZ": "Europe/Paris", "LANG": "en_US.UTF-8", "LC_ALL": "de_DE.UTF-8"}
    assert "NODE_ENV" not in cmd.env
    assert "--coverage" not in cmd.argv


def test_inner_assignments_and_flags_pass_through_a_script_reference(tmp_path: Path) -> None:
    root = _pkg(tmp_path, {"scripts": {
        "test": "TZ=Asia/Tokyo npm run t",
        "t": "TZ=Europe/Paris NODE_OPTIONS=--max-old-space-size=4096 vitest run --project unit "
             "--typecheck --reporter=dot --config vitest.unit.ts",
    }})
    runner = TYPESCRIPT.runner(root)
    assert runner == Runner("vitest", "vitest.unit.ts", ("--project", "unit", "--typecheck"),
                            (("TZ", "Europe/Paris"), ("NODE_OPTIONS", "--max-old-space-size=4096")))
    cmd = TYPESCRIPT.test_command(root, "/h", ["src/a.test.ts"], "/r")
    assert cmd.argv == [os.path.join(root, "node_modules", ".bin", "vitest"), "run",
                        "--project", "unit", "--typecheck",
                        "--reporter=junit", "--outputFile=/r/vitest.xml", "--pool=forks",
                        "--maxWorkers=1", "--no-file-parallelism", "--config", "vitest.unit.ts",
                        "src/a.test.ts"]
    assert cmd.env == {**ENV, "TZ": "Europe/Paris", "NODE_OPTIONS": "--max-old-space-size=4096"}


@pytest.mark.parametrize(
    ("script", "flags"),
    [
        ("vitest --project=a --project b --typecheck.only", ("--project=a", "--project", "b",
                                                              "--typecheck.only")),
        ("vitest run --typecheck=true --typecheck.tsconfig x.json --watch=false", ("--typecheck=true",)),
        ("vitest run --project", ()),
    ],
)
def test_passed_flag_forms(tmp_path: Path, script: str, flags: tuple[str, ...]) -> None:
    assert TYPESCRIPT.runner(_pkg(tmp_path, {"scripts": {"test": script}})).flags == flags


def test_jest_flags_follow_the_executable(tmp_path: Path) -> None:
    root = _pkg(tmp_path, {"scripts": {"test": "jest --project a"}})
    argv = TYPESCRIPT.test_command(root, "/h", [], "/r").argv
    assert argv[1:5] == ["--project", "a", "--ci", "--runInBand"]


def test_two_projects_run_the_last_with_a_warning(tmp_path: Path) -> None:
    root = _pkg(tmp_path, {"scripts": {"test": "vitest run --project a && vitest run --project b"}})
    runner = TYPESCRIPT.runner(root)
    assert runner.flags == ("--project", "b")
    assert runner.warnings == (
        "scripts.test 'vitest run --project a && vitest run --project b' runs vitest 2 times; PCA "
        "runs it once, with the last invocation's settings (--project b), not with: --project a",)


def test_a_value_only_a_shell_expands_is_dropped(tmp_path: Path) -> None:
    root = _pkg(tmp_path, {"scripts": {"test": 'NODE_OPTIONS="$NODE_OPTIONS --x" TZ=UTC jest'}})
    runner = TYPESCRIPT.runner(root)
    assert runner.env == (("TZ", "UTC"),)
    assert runner.warnings == (
        "scripts.test 'NODE_OPTIONS=\"$NODE_OPTIONS --x\" TZ=UTC jest': NODE_OPTIONS=$NODE_OPTIONS --x "
        "needs a shell to expand, so the run does not get it",)


def test_a_script_that_expands_without_bound_is_refused(tmp_path: Path) -> None:
    scripts = {"test": "npm run s0 && npm run s0"}
    for i in range(10):
        scripts[f"s{i}"] = f"npm run s{i + 1} && npm run s{i + 1}"
    scripts["s10"] = "jest"
    with pytest.raises(RunnerError, match="more than 1000 runner invocations"):
        TYPESCRIPT.runner(_pkg(tmp_path, {"scripts": scripts}))


P38_XML = """<?xml version="1.0" encoding="UTF-8" ?>
<testsuites name="vitest tests" tests="3" failures="1" errors="0">
  <testsuite name="src/a.test.ts" tests="1" failures="0" errors="0" skipped="0">
    <testcase classname="src/a.test.ts" name="math &gt; adds"></testcase>
  </testsuite>
  <testsuite name="src/b.test.ts" tests="2" failures="1" errors="0" skipped="0">
    <testcase classname="src/b.test.ts" name="math &gt; adds"><failure message="expected 1 to be 2" type="AssertionError">AssertionError: expected 1 to be 2</failure></testcase>
    <testcase classname="src/b.test.ts" name="str &gt; trims"></testcase>
  </testsuite>
</testsuites>
"""


def test_an_unselected_failure_the_run_executed_explains_its_nonzero_exit(tmp_path):
    """P38: one run of two files with one -t pattern also runs b.test.ts's own "math > adds". Its failure
    explains the exit 1, so the two selected tests, which passed, are a pass and not a crash. A run whose
    every executed case passed and that still exits 1 stays a crash (the V8 heap-limit abort)."""
    ts = for_name("typescript")
    p = tmp_path / "vitest.xml"
    p.write_text(P38_XML)
    selector = ["src/a.test.ts::math > adds", "src/b.test.ts::str > trims"]
    counts, failures = ts.read_report(str(p), selector, exit_code=1)
    assert counts == {"total": 2, "failed": 0, "errored": 0, "skipped": 0, "passed": 2} and failures == []
    assert ts.read_outcomes(str(p), selector, exit_code=1) == {
        "src/a.test.ts::math > adds": "passed", "src/b.test.ts::str > trims": "passed"}
    p.write_text(P38_XML.replace('<failure message="expected 1 to be 2" type="AssertionError">'
                                 "AssertionError: expected 1 to be 2</failure>", ""))
    with pytest.raises(ValueError, match="an unexplained exit"):
        ts.read_report(str(p), selector, exit_code=1)
