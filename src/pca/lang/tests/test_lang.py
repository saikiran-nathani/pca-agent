"""Phase 8 T1: the language adapter interface, the registry and the Python runner side.

Every expected value is a literal copied from today's behaviour (verify._env, verify._run_pytest,
verify.TEST_PATH, verify._parse_junit, loop.nodeid_from_junit, spans.frames, spans' import-error
regexes, chain's markers), never a call to the old code: wave 2 deletes it.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import textwrap
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

import pca.lang
from pca.lang import (
    REGISTRY,
    Adapter,
    TestCommand,
    UnsupportedLanguage,
    detect,
    for_name,
    for_path,
    for_repo,
    register,
    to_repo,
)
from pca.lang.junit import Failure, clip, clip_tail, parse_junit
from pca.lang.python import PYTHON, TEST_PATH

SRC = str(Path(pca.lang.__file__).resolve().parents[2])

JUNIT_XML = textwrap.dedent(
    """\
    <?xml version="1.0" encoding="utf-8"?>
    <testsuites>
      <testsuite name="pytest" tests="4">
        <testcase classname="tests.test_a" name="test_fail"><failure message="assert 1 == 2">fail text</failure></testcase>
        <testcase classname="tests.test_a" name="test_err"><error message="boom">err text</error></testcase>
        <testcase classname="tests.test_a" name="test_skip"><skipped message="nope"/></testcase>
        <testcase classname="tests.test_a" name="test_ok"/>
      </testsuite>
    </testsuites>
    """
)


def _touch(root: Path, *rels: str) -> None:
    for rel in rels:
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("")


# ------------------------------------------------------------------------- detect and registry


@pytest.mark.parametrize(
    ("files", "expected"),
    [
        ((), "python"),
        (("pyproject.toml",), "python"),
        (("setup.py",), "python"),
        (("setup.cfg",), "python"),
        (("pyproject.toml", "package.json"), "python"),
        (("pyproject.toml", "Cargo.toml"), "python"),
        (("Cargo.toml",), "rust"),
        (("Cargo.toml", "package.json"), "rust"),
        (("package.json",), "typescript"),
    ],
)
def test_detect(tmp_path: Path, files: tuple[str, ...], expected: str) -> None:
    _touch(tmp_path, *files)
    if "pyproject.toml" in files:  # a pyproject.toml marks Python only when it declares a project
        (tmp_path / "pyproject.toml").write_text('[project]\nname = "p"\n')
    assert detect(str(tmp_path)) == expected


@pytest.mark.parametrize(
    ("pyproject", "beside", "expected"),
    [
        ('[tool.ruff]\nline-length = 100\n', ("package.json",), "typescript"),
        ('[tool.black]\nline-length = 88\n', ("Cargo.toml",), "rust"),
        ("", ("package.json",), "typescript"),
        ('[tool.flit.sdist]\ninclude = ["x"]\n', ("package.json",), "typescript"),
        ('[tool.ruff]\n', ("package.json", "setup.py"), "python"),
        ('[tool.ruff]\n', (), "python"),
        ('[project]\nname = "p"\n', ("package.json",), "python"),
        ('[tool.poetry]\nname = "p"\n', ("package.json",), "python"),
        ('[tool.flit.metadata]\nmodule = "p"\n', ("package.json",), "python"),
        ("[unclosed\n", ("package.json",), "python"),
    ],
)
def test_detect_reads_the_pyproject(
    tmp_path: Path, pyproject: str, beside: tuple[str, ...], expected: str
) -> None:
    """FX2 (review 4c): a JavaScript or Rust repository that keeps a tool-only pyproject.toml is not
    Python; one that declares a project, or sits beside setup.py or setup.cfg, still is."""
    _touch(tmp_path, *beside)
    (tmp_path / "pyproject.toml").write_text(pyproject)
    assert detect(str(tmp_path)) == expected


def _python_only(monkeypatch: pytest.MonkeyPatch) -> None:
    """A test-local registry holding only Python, so later languages cannot change the result."""
    monkeypatch.setattr(pca.lang, "REGISTRY", {"python": PYTHON})
    monkeypatch.setattr(pca.lang, "_MODULES", {"python": "pca.lang.python"})


def test_for_repo_rust_is_unsupported(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _python_only(monkeypatch)
    _touch(tmp_path, "Cargo.toml")
    with pytest.raises(UnsupportedLanguage, match="rust") as caught:
        for_repo(str(tmp_path))
    assert caught.value.name == "rust"


def test_for_repo_override_and_default(tmp_path: Path) -> None:
    _touch(tmp_path, "Cargo.toml")
    assert for_repo(str(tmp_path), override="python") is PYTHON
    assert for_repo(str(tmp_path / "nowhere")) is PYTHON


def test_for_name_unknown_raises() -> None:
    with pytest.raises(UnsupportedLanguage, match="cobol"):
        for_name("cobol")


def test_registry_holds_python() -> None:
    assert for_name("python") is PYTHON
    assert REGISTRY["python"] is PYTHON


def test_for_path(monkeypatch: pytest.MonkeyPatch) -> None:
    assert for_path("src/a.py") is PYTHON  # the live registry
    assert for_path("README.md") is None

    class Stub(Adapter):
        name = "stub"
        extensions = (".py", ".pyi")

    stub = Stub()
    _python_only(monkeypatch)
    pca.lang.REGISTRY["stub"] = stub
    assert for_path("pkg/a.py") is PYTHON
    assert for_path("pkg/a.py", prefer=stub) is stub
    assert for_path("pkg/a.pyi") is stub
    assert for_path("pkg/a.pyi", prefer=PYTHON) is stub
    assert for_path("README.md", prefer=stub) is None
    assert for_path("") is None


def test_register_and_lazy_syntax() -> None:
    class Stub(Adapter):
        name = "stub"
        syntax_module = "json"

    stub = Stub()
    try:
        assert register(stub) is stub
        assert for_name("stub") is stub
        assert stub.syntax() is json
    finally:
        REGISTRY.pop("stub", None)


def test_base_defaults() -> None:
    a = Adapter()
    assert a.ignore == ()
    assert a.prepare_tree("/x") is None
    assert a.as_limit_mb("/x", 2048) == 2048
    assert a.is_source("a.py") is False
    calls = [
        lambda: a.is_test_path("tests/test_a.py"),
        lambda: a.test_command("/t", "/h", [], "/r"),
        lambda: a.read_report("/r/report.xml"),
        lambda: a.nodeid("a::b", "/repo"),
        lambda: a.frames("", "/repo"),
        lambda: a.span_ref("a.py::t"),
        lambda: a.test_name("def test_a():"),
        lambda: a.import_error_modules(""),
        lambda: a.module_files("pkg"),
        lambda: a.suite_args("/repo"),
        a.syntax,
    ]
    for call in calls:
        with pytest.raises(NotImplementedError):
            call()


# ------------------------------------------------------------------------------ Python runner


def test_python_attributes() -> None:
    assert PYTHON.name == "python"
    assert PYTHON.extensions == (".py",)
    assert PYTHON.markers == ("pyproject.toml", "setup.py", "setup.cfg")
    assert PYTHON.syntax_module == "pca.lang.python_syntax"
    assert PYTHON.skip_marks == (
        "pytest.skip(", "@pytest.mark.skip", "@pytest.mark.xfail", "pytest.xfail(",
        "unittest.skip", "@unittest.skip", "self.skipTest(",
    )
    assert PYTHON.assert_starts == ("assert ", "self.assert", "with pytest.raises(")
    assert "__pycache__" in PYTHON.ignore


def test_test_command_argv(tmp_path: Path) -> None:
    tree, home, d = str(tmp_path / "tree"), str(tmp_path / "home"), str(tmp_path / "out")
    cmd = PYTHON.test_command(tree, home, ["tests/test_x.py::test_y"], d)
    assert isinstance(cmd, TestCommand)
    assert cmd.argv == [
        sys.executable, "-m", "pytest", "-p", "no:cacheprovider", "--junitxml", d + "/report.xml",
        "--tb=short", "-o", "addopts=", "tests/test_x.py::test_y",
    ]
    assert cmd.report == d + "/report.xml"
    assert cmd.from_stdout is False


def test_test_command_env_without_src(tmp_path: Path) -> None:
    tree = tmp_path / "tree"
    tree.mkdir()
    cmd = PYTHON.test_command(str(tree), "/h", [], str(tmp_path))
    assert cmd.env == {
        "PYTHONPATH": str(tree),
        "PATH": "/usr/local/bin:/usr/bin:/bin",
        "HOME": "/h",
        "TMPDIR": "/h",
        "LC_ALL": "C.UTF-8",
        "LANG": "C.UTF-8",
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONIOENCODING": "utf-8",
        "PYTHONHASHSEED": "0",
    }


def test_test_command_env_with_src(tmp_path: Path) -> None:
    tree = tmp_path / "tree"
    (tree / "src").mkdir(parents=True)
    cmd = PYTHON.test_command(str(tree), "/h", [], str(tmp_path))
    assert cmd.env["PYTHONPATH"] == str(tree) + os.pathsep + str(tree / "src")


@pytest.mark.parametrize(
    ("rel", "expected"),
    [
        ("tests/test_a.py", True),
        ("conftest.py", True),
        ("pkg/a_test.py", True),
        ("testing/x.py", True),
        ("test/data.json", True),
        ("src/a.py", False),
        ("pkg/attest.py", False),
    ],
)
def test_is_test_path(rel: str, expected: bool) -> None:
    assert PYTHON.is_test_path(rel) is expected


def test_test_path_pattern_unchanged() -> None:
    assert TEST_PATH.pattern == r"(^|/)(tests?|testing)/|(^|/)test_[^/]*\.py$|(^|/)[^/]*_test\.py$|(^|/)conftest\.py$"


def test_is_source() -> None:
    assert PYTHON.is_source("pkg/a.py") is True
    assert PYTHON.is_source("pkg/a.pyc") is False
    assert PYTHON.is_source("README.md") is False


def test_prepare_tree_is_a_no_op(tmp_path: Path) -> None:
    assert PYTHON.prepare_tree(str(tmp_path)) is None
    assert list(tmp_path.iterdir()) == []


def test_as_limit_mb_is_verify_default(tmp_path: Path) -> None:
    assert PYTHON.as_limit_mb(str(tmp_path), 2048) == 2048
    assert PYTHON.as_limit_mb(str(tmp_path), 512) == 512


# ------------------------------------------------------------------------------------- JUnit


def test_parse_junit_counts_and_failures(tmp_path: Path) -> None:
    report = tmp_path / "report.xml"
    report.write_text(JUNIT_XML)
    counts, failures = parse_junit(str(report))
    assert counts == {"total": 4, "failed": 1, "errored": 1, "skipped": 1, "passed": 1}
    assert failures == [
        Failure(test="tests.test_a::test_fail", kind="failure", message="assert 1 == 2", text="fail text"),
        Failure(test="tests.test_a::test_err", kind="error", message="boom", text="err text"),
    ]
    assert PYTHON.read_report(str(report)) == (counts, failures)
    assert PYTHON.read_report(str(report), selector=["x"], exit_code=1) == PYTHON.read_report(str(report))


def test_parse_junit_bare_testsuite_and_empty_classname(tmp_path: Path) -> None:
    report = tmp_path / "report.xml"
    report.write_text(
        '<testsuite><testcase classname="" name="test_x"><failure message="m">t</failure></testcase>'
        '<testcase classname="" name="test_y"/></testsuite>'
    )
    counts, failures = parse_junit(str(report))
    assert counts == {"total": 2, "failed": 1, "errored": 0, "skipped": 0, "passed": 1}
    assert failures == [Failure(test="test_x", kind="failure", message="m", text="t")]


def test_parse_junit_clips(tmp_path: Path) -> None:
    report = tmp_path / "report.xml"
    long_text = "a" * 500 + "b" * 2000
    report.write_text(
        f'<testsuite><testcase classname="c" name="t"><error message="{"m" * 600}">{long_text}</error>'
        "</testcase></testsuite>"
    )
    _, failures = parse_junit(str(report))
    assert failures[0].message == "m" * 500 + "\n... [clipped 100 chars]"
    assert failures[0].text == "[... 500 chars clipped from the start ...]\n" + "b" * 2000


def test_parse_junit_missing_or_unreadable(tmp_path: Path) -> None:
    with pytest.raises(OSError):
        parse_junit(str(tmp_path / "absent.xml"))
    with pytest.raises(OSError):
        PYTHON.read_report(str(tmp_path / "absent.xml"))
    bad = tmp_path / "bad.xml"
    bad.write_text("not xml")
    with pytest.raises(ET.ParseError):
        parse_junit(str(bad))


def test_clip_and_clip_tail() -> None:
    assert clip(None) == ""
    assert clip("") == ""
    assert clip("abc") == "abc"
    assert clip("x" * 10, 4) == "xxxx\n... [clipped 6 chars]"
    assert clip_tail("ab", 4) == "ab"
    assert clip_tail("abcdef", 4) == "[... 2 chars clipped from the start ...]\ncdef"


# ------------------------------------------------------------------ node ids, frames, imports


def test_nodeid(tmp_path: Path) -> None:
    _touch(tmp_path, "tests/test_parser.py")
    repo = str(tmp_path)
    assert PYTHON.nodeid("tests.test_parser.TestX::test_y", repo) == "tests/test_parser.py::TestX::test_y"
    assert PYTHON.nodeid("tests.test_parser::test_z", repo) == "tests/test_parser.py::test_z"
    assert PYTHON.nodeid("nowhere::test", repo) == ""
    assert PYTHON.nodeid("test_bare", repo) == ""  # today's nodeid_from_junit: no "::", no node id


def test_span_ref() -> None:
    assert PYTHON.span_ref("tests/test_a.py::TestX::test_y[1-2]") == ("tests/test_a.py", "TestX.test_y")
    assert PYTHON.span_ref("tests/test_a.py::test_z") == ("tests/test_a.py", "test_z")
    assert PYTHON.span_ref("tests/test_a.py::test_p[x]") == ("tests/test_a.py", "test_p")
    assert PYTHON.span_ref("tests/test_a.py") is None
    assert PYTHON.span_ref("") is None


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        ("    def test_a(self):", "test_a"),
        ("async def test_b():", "test_b"),
        ("def test_c", "test_c"),
        ("def helper():", None),
        ("x = test_d()", None),
        ("", None),
    ],
)
def test_test_name(line: str, expected: str | None) -> None:
    assert PYTHON.test_name(line) == expected


def test_frames_cpython(tmp_path: Path) -> None:
    root = str(tmp_path)
    _touch(tmp_path, "pkg/mod.py")
    text = textwrap.dedent(
        f"""\
        Traceback (most recent call last):
          File "{root}/pkg/mod.py", line 10, in f
          File "/usr/lib/python3.12/site-packages/x.py", line 3, in g
          File "pkg/util.py", line 7, in h
          File "../outside.py", line 1, in k
          File "{root}/pkg/mod.py", line 10, in f
        ValueError: boom
        """
    )
    assert PYTHON.frames(text, root) == [("pkg/mod.py", 10), ("pkg/util.py", 7)]


def test_frames_pytest_short(tmp_path: Path) -> None:
    text = textwrap.dedent(
        """\
        tests/test_a.py:12: in test_x
            f()
        pkg/mod.py:10: in f
            raise ValueError("boom")
        E   ValueError: boom
        """
    )
    assert PYTHON.frames(text, str(tmp_path)) == [("tests/test_a.py", 12), ("pkg/mod.py", 10)]


def test_frames_scratch_copy_and_empty(tmp_path: Path) -> None:
    _touch(tmp_path, "pkg/mod.py")
    text = (
        '  File "/tmp/scratch-abc/tree/pkg/mod.py", line 4, in f\n'
        '  File "/opt/elsewhere/zzz.py", line 9, in g\n'
    )
    assert PYTHON.frames(text, str(tmp_path)) == [("pkg/mod.py", 4)]
    assert PYTHON.frames("", str(tmp_path)) == []


def test_to_repo() -> None:
    assert to_repo("a/../b.py", "/r") == "b.py"
    assert to_repo("../b.py", "/r") is None
    assert to_repo("/r/x/site-packages/y.py", "/r") is None
    assert to_repo("/r/pkg/a.py", "/r") == "pkg/a.py"


def test_import_error_modules() -> None:
    text = textwrap.dedent(
        """\
        AttributeError: module 'humanize' has no attribute 'natural_list'
        ModuleNotFoundError: No module named 'toplevel'
        ModuleNotFoundError: No module named 'pkg.sub.missing'
        ImportError: cannot import name 'foo' from 'pkg.mod' (/abs/repo/pkg/mod.py)
        """
    )
    assert PYTHON.import_error_modules(text) == ["/abs/repo/pkg/mod.py", "pkg.sub", "humanize"]
    assert PYTHON.import_error_modules("") == []


def test_module_files() -> None:
    assert PYTHON.module_files("pkg.mod") == [
        "pkg/mod/__init__.py", "pkg/mod.py", "src/pkg/mod/__init__.py", "src/pkg/mod.py",
    ]
    assert PYTHON.module_files("humanize") == [
        "humanize/__init__.py", "humanize.py", "src/humanize/__init__.py", "src/humanize.py",
    ]


def test_suite_args(tmp_path: Path) -> None:
    assert PYTHON.suite_args(str(tmp_path)) == []
    (tmp_path / "pyproject.toml").write_text('[tool.pytest.ini_options]\naddopts = "-q --doctest-modules"\n')
    assert PYTHON.suite_args(str(tmp_path)) == ["--doctest-modules"]


# ------------------------------------------------------------------- stdlib-only at import


def test_imports_without_tree_sitter() -> None:
    code = textwrap.dedent(
        """\
        import sys
        sys.modules["tree_sitter"] = None
        sys.modules["tree_sitter_python"] = None
        import pca.lang
        import pca.lang.python
        print(pca.lang.for_name("python").name, sorted(m for m in sys.modules if m.startswith("pca.")))
        """
    )
    proc = subprocess.run(
        [sys.executable, "-S", "-c", code],
        capture_output=True,
        text=True,
        env={**os.environ, "PYTHONPATH": SRC},
        timeout=60,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.strip() == "python ['pca.lang', 'pca.lang.base', 'pca.lang.junit', 'pca.lang.python']"


@pytest.mark.parametrize(
    ("setup_cfg", "expected"),
    [
        ("[flake8]\nmax-line-length = 100\n", "typescript"),
        ("[isort]\nprofile = black\n", "typescript"),
        ("", "typescript"),
        ("[metadata]\nname = p\n", "python"),
        ("[options]\npackages = find:\n", "python"),
        ("[metadata\n", "python"),  # unparseable: counted as before it was inspected
    ],
)
def test_detect_reads_the_setup_cfg(tmp_path: Path, setup_cfg: str, expected: str) -> None:
    """A setup.cfg that holds only tool config (flake8, isort) beside a package.json is not Python;
    one that declares a package ([metadata] or [options]) is."""
    _touch(tmp_path, "package.json")
    (tmp_path / "setup.cfg").write_text(setup_cfg)
    assert detect(str(tmp_path)) == expected
