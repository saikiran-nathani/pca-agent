"""Design-review findings EXTRACT-FAILURE-1..8 for `pca extract-failure`: one test per failure scenario.

Host-only, like test_failure.py, whose fixtures and helpers these reuse.
"""

from __future__ import annotations

import json
import os

import pytest

from pca import failure
from pca.tests.test_failure import PY_FILES, PYTEST_JUNIT_SHARED, PYTEST_STDOUT, _file, _repo

TOKEN = "sk-" + "A1b2C3d4" * 3  # the gateway's sk-[A-Za-z0-9_-]{20,} rule


def _key(lines: int) -> tuple[str, list[str]]:
    """A PEM private key of `lines` 64-char body lines, each unique and greppable."""
    body = [f"KEYLINE{i:05d}" + "q" * 51 for i in range(lines)]
    return "-----BEGIN RSA PRIVATE KEY-----\n" + "\n".join(body) + "\n-----END RSA PRIVATE KEY-----", body


def _stdout(blocks: str, rows: str, final: str, head: str = "=== test session starts ===\ncollected 2 items\n") -> str:
    return f"{head}\n=== FAILURES ===\n{blocks}\n=== short test summary info ===\n{rows}\n{final}\n"


# --- EXTRACT-FAILURE-1: redact before any clip ---------------------------------------------------

def test_1_a_key_crossing_the_junit_traceback_clip_is_redacted(tmp_path):
    key, body = _key(40)  # 2.6k chars: its BEGIN line falls outside the 2,000-char tail
    junit = PYTEST_JUNIT_SHARED.replace('raise ValueError("bad sum")', "KEY\n" + key, 1)
    out, code = failure.extract(lang="python", repo=_repo(tmp_path, PY_FILES), stdout=None,
                                junit=_file(tmp_path, "r.xml", junit))
    blob = json.dumps(out)
    assert code == 0 and out["redactions"] >= 1
    assert not any(line in blob for line in body)


def test_1_a_key_crossing_the_pytest_stdout_clip_is_redacted(tmp_path):
    key, body = _key(40)
    text = _stdout(f"___ test_add ___\ntests/test_calc.py:5: in test_add\n{key}\nE   ValueError: bad sum",
                   "FAILED tests/test_calc.py::test_add - ValueError: bad sum", "=== 1 failed in 0.05s ===")
    out, code = failure.extract(lang="python", repo=_repo(tmp_path, PY_FILES), stdout=_file(tmp_path, "o.txt", text),
                                junit=None)
    assert code == 0 and out["status"] == "failed"
    assert not any(line in json.dumps(out) for line in body)


def test_1_a_key_crossing_the_cargo_block_clip_is_redacted(tmp_path):
    from pca.tests.test_failure import CARGO_STDOUT
    key, body = _key(40)
    text = CARGO_STDOUT.replace("  left: 1", key, 1)
    out, code = failure.extract(lang="rust", repo=None, stdout=_file(tmp_path, "o.txt", text), junit=None)
    assert code == 0 and out["status"] == "failed"
    assert not any(line in json.dumps(out) for line in body)


def test_1_a_key_cut_by_the_raw_excerpt_window_is_redacted(tmp_path):
    key, body = _key(1500)  # ~97k chars: more than the 64 KiB window the old excerpt read from the end
    text = "Segmentation fault (core dumped)\n" + key + "\ncrashed after the key\n"
    for kwargs in ({"stdout": _file(tmp_path, "o.txt", text), "junit": None},
                   {"stdout": None, "junit": _file(tmp_path, "r.xml", text)}):
        out, code = failure.extract(lang="python", repo=None, **kwargs)
        assert code == 1 and out["status"] == "parse_error"
        assert not any(line in json.dumps(out) for line in body)
        assert "crashed after the key" in out["raw_excerpt"]


# --- EXTRACT-FAILURE-2: identities and frame metadata ---------------------------------------------

def test_2_a_secret_in_a_test_id_or_frame_function_never_leaves(tmp_path):
    junit = PYTEST_JUNIT_SHARED.replace('name="test_add"', f'name="test_add[{TOKEN}]"', 1)
    junit = junit.replace("calc.py:3: in add\n", f"calc.py:3: in {TOKEN}\n", 1)
    out, code = failure.extract(lang="python", repo=_repo(tmp_path, PY_FILES), stdout=None,
                                junit=_file(tmp_path, "r.xml", junit))
    assert code == 0 and out["status"] == "failed"
    assert TOKEN not in json.dumps(out)
    assert out["redactions"] >= 1


def test_2_a_secret_in_a_stdout_test_id_never_leaves(tmp_path):
    text = PYTEST_STDOUT.replace("::test_add -", f"::test_add[{TOKEN}] -", 1)
    out, code = failure.extract(lang="python", repo=_repo(tmp_path, PY_FILES), stdout=_file(tmp_path, "o.txt", text),
                                junit=None)
    assert code == 0 and out["status"] == "failed"
    assert TOKEN not in json.dumps(out)


# --- EXTRACT-FAILURE-3: skipped-only is not a pass ------------------------------------------------

def test_3_a_junit_with_only_skipped_cases_is_not_a_pass(tmp_path):
    cases = "".join(f'<testcase classname="tests.t" name="test_{i}"><skipped message="s"/></testcase>' for i in range(12))
    junit = f'<?xml version="1.0"?><testsuites><testsuite name="pytest" tests="12" skipped="12">{cases}</testsuite></testsuites>'
    out, code = failure.extract(lang="python", repo=None, stdout=None, junit=_file(tmp_path, "r.xml", junit))
    assert code == 1 and out["status"] == "no_tests" and out["fallback_to_raw"] is True
    assert out["counts"]["total"] == 12 and out["counts"]["passed"] == 0
    assert "skipped" in out["reason"]


def test_3_pytest_stdout_with_only_skipped_cases_is_not_a_pass(tmp_path):
    out, code = failure.extract(lang="python", repo=None, junit=None,
                                stdout=_file(tmp_path, "o.txt", "=== test session starts ===\n=== 12 skipped in 0.10s ===\n"))
    assert code == 1 and out["status"] == "no_tests" and out["fallback_to_raw"] is True
    assert out["counts"]["skipped"] == 12 and "skipped" in out["reason"]


# --- EXTRACT-FAILURE-4: the summary must belong to the completed outer run ------------------------

INNER = "=== test session starts ===\ncollected 1 item\n.\n=== 1 passed in 0.10s ===\n"


def test_4_an_inner_summary_then_an_outer_crash_is_not_a_pass(tmp_path):
    cases = {
        "crash trace after inner": "=== test session starts ===\ncollected 3 items\n" + INNER
        + "Fatal Python error: Segmentation fault\nCurrent thread 0x1 (most recent call first):\n",
        "outer killed after inner": "=== test session starts ===\ncollected 3 items\n" + INNER,
        "quiet mode, crash after": "1 passed in 0.10s\nTraceback (most recent call last):\nRuntimeError: boom\n",
    }
    for name, text in cases.items():
        out, code = failure.extract(lang="python", repo=None, junit=None, stdout=_file(tmp_path, "o.txt", text))
        assert code == 1 and out["status"] == "parse_error" and out["fallback_to_raw"] is True, name
        assert out["counts"]["total"] == 0, name


def test_4_a_completed_outer_run_that_contains_an_inner_one_still_parses(tmp_path):
    text = "=== test session starts ===\ncollected 3 items\n" + INNER + "=== 2 passed, 1 skipped in 0.20s ===\n"
    out, code = failure.extract(lang="python", repo=None, junit=None, stdout=_file(tmp_path, "o.txt", text))
    assert code == 0 and out["status"] == "passed" and out["counts"]["passed"] == 2


# --- EXTRACT-FAILURE-5: reconcile failure rows with the counts ----------------------------------

def test_5_a_node_id_with_a_space_is_still_a_row(tmp_path):
    rows = ("FAILED tests/test_calc.py::test_p[a b] - ValueError: x\n"
            "FAILED tests/test_calc.py::test_q - ValueError: y")
    text = _stdout("", rows, "=== 2 failed in 0.05s ===")
    out, code = failure.extract(lang="python", repo=None, junit=None, stdout=_file(tmp_path, "o.txt", text))
    assert code == 0 and out["status"] == "failed"
    tests = [t for g in out["failure_groups"] for t in g["tests"]]
    assert sorted(tests) == ["tests/test_calc.py::test_p[a b]", "tests/test_calc.py::test_q"]


def test_5_a_missing_row_is_a_parse_error_not_a_partial_success(tmp_path):
    text = _stdout("", "FAILED tests/test_calc.py::test_q - ValueError: y", "=== 2 failed in 0.05s ===")
    out, code = failure.extract(lang="python", repo=None, junit=None, stdout=_file(tmp_path, "o.txt", text))
    assert code == 1 and out["status"] == "parse_error" and out["fallback_to_raw"] is True
    assert "2" in out["reason"] and "1" in out["reason"]


def test_5_an_extra_row_is_a_parse_error(tmp_path):
    rows = "FAILED tests/test_calc.py::test_q - ValueError: y\nFAILED tests/test_calc.py::test_r - KeyError: z"
    text = _stdout("", rows, "=== 1 failed, 1 passed in 0.05s ===")
    out, code = failure.extract(lang="python", repo=None, junit=None, stdout=_file(tmp_path, "o.txt", text))
    assert code == 1 and out["status"] == "parse_error" and out["fallback_to_raw"] is True


def test_5_a_row_of_the_wrong_kind_is_a_parse_error(tmp_path):
    text = _stdout("", "ERROR tests/test_calc.py::test_q - ValueError: y", "=== 1 failed in 0.05s ===")
    out, code = failure.extract(lang="python", repo=None, junit=None, stdout=_file(tmp_path, "o.txt", text))
    assert code == 1 and out["status"] == "parse_error"


# --- EXTRACT-FAILURE-6: same display name in two modules -----------------------------------------

_DUP_ROWS = ("FAILED tests/test_a.py::test_load - ValueError: broke\n"
             "FAILED tests/test_b.py::test_load - ValueError: broke")


def _dup_blocks(mention_test_file: bool) -> str:
    def block(test_file: str, src: str) -> str:
        first = f"{test_file}:5: in test_load\n    load()\n" if mention_test_file else ""
        return f"___ test_load ___\n{first}{src}:3: in load\n    raise ValueError('broke')\nE   ValueError: broke\n"
    return block("tests/test_a.py", "src_a.py") + block("tests/test_b.py", "src_b.py")


def test_6_two_modules_with_one_display_name_keep_their_own_traceback(tmp_path):
    repo = _repo(tmp_path, [*PY_FILES, "src_a.py", "src_b.py", "tests/test_a.py", "tests/test_b.py"])
    text = _stdout(_dup_blocks(True), _DUP_ROWS, "=== 2 failed in 0.05s ===")
    out, code = failure.extract(lang="python", repo=repo, junit=None, stdout=_file(tmp_path, "o.txt", text))
    assert code == 0 and out["status"] == "failed"
    by_test = {t: g["frames"] for g in out["failure_groups"] for t in g["tests"]}
    assert by_test["tests/test_a.py::test_load"][0]["path"] == "src_a.py"
    assert by_test["tests/test_b.py::test_load"][0]["path"] == "src_b.py"
    assert out["counts"]["groups"] == 2  # two causes in two files are not one cause


def test_6_an_association_that_cannot_be_made_names_no_frame(tmp_path):
    repo = _repo(tmp_path, [*PY_FILES, "src_a.py", "src_b.py", "tests/test_a.py", "tests/test_b.py"])
    text = _stdout(_dup_blocks(False), _DUP_ROWS, "=== 2 failed in 0.05s ===")
    out, code = failure.extract(lang="python", repo=repo, junit=None, stdout=_file(tmp_path, "o.txt", text))
    assert code == 0 and out["status"] == "failed"
    tests = sorted(t for g in out["failure_groups"] for t in g["tests"])
    assert tests == ["tests/test_a.py::test_load", "tests/test_b.py::test_load"]  # both preserved
    assert all(g["frames"] == [] for g in out["failure_groups"])  # no guessed attribution


# --- EXTRACT-FAILURE-7: the fallback read is best-effort ------------------------------------------

@pytest.mark.skipif(os.geteuid() == 0, reason="root reads a mode-0 file")
def test_7_an_unreadable_junit_still_gives_a_parse_error_record(tmp_path):
    path = _file(tmp_path, "r.xml", "<testsuites/>")
    os.chmod(path, 0)
    try:
        out, code = failure.extract(lang="python", repo=None, stdout=None, junit=path)
    finally:
        os.chmod(path, 0o600)
    assert code == 1 and out["status"] == "parse_error" and out["fallback_to_raw"] is True
    assert out["reason"].startswith("PermissionError")
    assert out["raw_excerpt"] == ""


def test_7_a_file_removed_between_parse_and_fallback_keeps_the_parse_error(tmp_path):
    path = _file(tmp_path, "r.xml", "<testsuites/>")

    def gone(*args, **kwargs):
        os.remove(path)
        raise ValueError("the report is unreadable")

    original, failure._read = failure._read, gone
    try:
        out, code = failure.extract(lang="python", repo=None, stdout=None, junit=path)
    finally:
        failure._read = original
    assert code == 1 and out["status"] == "parse_error" and out["fallback_to_raw"] is True
    assert out["reason"].startswith("ValueError: the report is unreadable")
    assert out["raw_excerpt"] == ""


# --- EXTRACT-FAILURE-8: every input and every identity is bounded ----------------------------------

def test_8_an_oversized_stdout_beside_a_small_junit_is_refused(tmp_path, monkeypatch):
    monkeypatch.setattr(failure, "MAX_INPUT_BYTES", 5000)
    junit = _file(tmp_path, "r.xml", PYTEST_JUNIT_SHARED)
    stdout = _file(tmp_path, "o.txt", "x" * 9000)
    out, code = failure.extract(lang="python", repo=None, stdout=stdout, junit=junit)
    assert code == 1 and out["status"] == "parse_error" and out["fallback_to_raw"] is True
    assert "over the 5000-byte limit" in out["reason"] and "o.txt" in out["reason"]
    assert out["raw_excerpt"] == ""  # an input over the limit is never read for an excerpt


def test_8_a_megabyte_case_name_does_not_make_a_megabyte_record(tmp_path):
    junit = PYTEST_JUNIT_SHARED.replace('name="test_add"', 'name="test_add_' + "n" * 1_200_000 + '"', 1)
    out, code = failure.extract(lang="python", repo=_repo(tmp_path, PY_FILES), stdout=None,
                                junit=_file(tmp_path, "r.xml", junit))
    assert code == 0 and out["status"] == "failed"
    assert len(json.dumps(out)) < 30_000
    [g] = out["failure_groups"]
    assert g["tests_total"] == 2 and len(g["tests"]) == 2  # the count survives; the id carries a clip marker
    assert "clipped" in g["tests"][0] or "clipped" in g["tests"][1]
