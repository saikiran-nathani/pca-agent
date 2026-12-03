"""Phase 8 T3: verify() driven through a language adapter rather than pytest alone.

Same containment handling as test_verify.py: the tests that call verify() are `needs_container`
and skip on the host; inside the container they must all run. A fake adapter is registered with
pca.lang.register for one test and removed from the registry afterwards.
"""

from __future__ import annotations

import difflib
import os
import signal
import sys

import pytest

import pca.sandbox.verify as verify_mod
from pca.lang import REGISTRY, register
from pca.lang.base import Adapter, TestCommand
from pca.lang.junit import Failure, parse_junit
from pca.lang.python import PYTHON
from pca.sandbox import verify_cli
from pca.sandbox.verify import Report, containment, verify

CONTAINED = containment().ok
needs_container = pytest.mark.skipif(
    not CONTAINED, reason="verify() refuses to run a model's patch outside the container"
)

PATH = "/usr/local/bin:/usr/bin:/bin"
JUNIT_2_PASS_1_FAIL = (
    '<testsuite><testcase classname="spec" name="a"/><testcase classname="spec" name="b"/>'
    '<testcase classname="spec" name="c"><failure message="boom">trace</failure></testcase>'
    "</testsuite>"
)
ONE_PASS = {"total": 1, "passed": 1, "failed": 0, "errored": 0, "skipped": 0}


def patch_for(path: str, before: str, after: str) -> str:
    """Generated, not hand-written: a malformed fixture must not pass for a caught bug."""
    return "".join(
        difflib.unified_diff(
            before.splitlines(keepends=True),
            after.splitlines(keepends=True),
            fromfile=f"a/{path}",
            tofile=f"b/{path}",
            n=3,
        )
    )


def junit_writer(check: str) -> str:
    """A `python -c` script: evaluate `check` in the scratch tree, write a one-case JUnit report."""
    return (
        "import os, sys\n"
        f"ok = {check}\n"
        "case = '<testcase classname=\"spec\" name=\"check\"' + "
        "('/>' if ok else '><failure message=\"check failed\">no</failure></testcase>')\n"
        "with open(sys.argv[1], 'w') as fh:\n"
        "    fh.write('<testsuite>' + case + '</testsuite>')\n"
    )


class FakeAdapter(Adapter):
    """A language whose runner is a `python -c` script (or a given argv) and whose tests live in spec/."""

    name = "fake"
    extensions = (".ts",)
    ignore = ("ignored_dir",)

    def __init__(
        self,
        script: str = "",
        *,
        argv: list[str] | None = None,
        from_stdout: bool = False,
        as_mb: int | None = None,
        prepare: bool = False,
        report_error: Exception | None = None,
    ) -> None:
        self.script = script
        self.argv = argv
        self.from_stdout = from_stdout
        self.as_mb = as_mb
        self.prepare = prepare
        self.report_error = report_error
        self.seen: str | None = None  # the report text read_report was handed; None = never called

    def is_test_path(self, rel: str) -> bool:
        return rel.startswith("spec/") and rel.endswith(".spec.ts")

    def test_command(self, tree: str, home: str, selector: list[str], report_dir: str) -> TestCommand:
        report = os.path.join(report_dir, "fake-report.out")
        argv = self.argv or [sys.executable, "-c", self.script, report, *selector]
        env = {"PATH": PATH, "HOME": home, "LC_ALL": "C.UTF-8", "PYTHONDONTWRITEBYTECODE": "1"}
        return TestCommand(argv=argv, env=env, report=report, from_stdout=self.from_stdout)

    def prepare_tree(self, tree: str) -> None:
        if self.prepare:
            with open(os.path.join(tree, "PREPARED"), "w") as fh:
                fh.write("ready")

    def as_limit_mb(self, tree: str, default_mb: int) -> int:
        return default_mb if self.as_mb is None else self.as_mb

    def read_report(
        self, path: str, selector: list[str] | None = None, exit_code: int | None = None
    ) -> tuple[dict[str, int], list[Failure]]:
        if self.report_error is not None:
            raise self.report_error
        with open(path, encoding="utf-8") as fh:
            self.seen = fh.read()
        if self.from_stdout:
            return dict(ONE_PASS), []
        return parse_junit(path)


@pytest.fixture
def fake():
    """make(**kwargs) registers a FakeAdapter as 'fake'; the registry entry is removed afterwards."""
    made: list[str] = []

    def make(script: str = "", **kwargs) -> FakeAdapter:
        adapter = register(FakeAdapter(script, **kwargs))
        made.append(adapter.name)
        return adapter

    yield make
    for name in made:
        REGISTRY.pop(name, None)


@pytest.fixture
def ts_repo(tmp_path):
    """A repository the fake adapter owns: a spec file, a source file and two ignored directories."""
    for rel, text in {
        "spec/a.spec.ts": "original\n",
        "src/a.ts": "export const a = 1;\n",
        "ignored_dir/junk.txt": "junk\n",
        "node_modules/x/index.js": "x\n",
    }.items():
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    return str(tmp_path)


@pytest.fixture
def cli_calls(monkeypatch, tmp_path):
    calls: list[tuple] = []

    def rec(patch, repo, selector, **kw):
        calls.append((patch, repo, selector, kw))
        return Report(status="pass", applied=True)

    monkeypatch.setattr(verify_cli, "verify", rec)
    monkeypatch.setattr(verify_cli, "PATCH_FILE", str(tmp_path / "absent.diff"))
    return calls


def test_failure_and_parse_junit_are_re_exported_from_lang_junit():
    from pca.lang import junit

    assert verify_mod.Failure is junit.Failure
    assert verify_mod._parse_junit is junit.parse_junit
    assert verify_mod._clip_tail is junit.clip_tail


def test_the_copy_ignores_ignore_and_the_adapters_patterns():
    names = [".git", "node_modules", "ignored_dir", "keep.ts", "src"]
    assert verify_mod._copy_ignore(FakeAdapter())("/x", names) == {
        ".git", "node_modules", "ignored_dir",
    }
    py = [".venv", "__pycache__", "src", ".git"]
    assert verify_mod._copy_ignore(PYTHON)("/x", py) == {".venv", "__pycache__", ".git"}


def test_cli_passes_lang_before_the_repository(cli_calls, capsys):
    assert verify_cli.main(["--lang", "python", "/target", "sel"]) == 0
    assert cli_calls == [(None, "/target", ["sel"], {"lang": "python"})]
    assert capsys.readouterr().out.startswith(verify_cli.MARKER)


def test_cli_without_lang_detects(cli_calls):
    assert verify_cli.main(["/target"]) == 0
    assert cli_calls == [(None, "/target", None, {"lang": None})]


def test_cli_lang_without_a_repository_is_a_usage_error(cli_calls, capsys):
    assert verify_cli.main(["--lang"]) == 2
    assert verify_cli.main(["--lang", "rust"]) == 2
    assert cli_calls == []
    assert "usage" in capsys.readouterr().err


@needs_container
def test_counts_come_from_the_adapters_report(fake, ts_repo):
    fake(
        "import sys\nwith open(sys.argv[1], 'w') as fh:\n    fh.write("
        + repr(JUNIT_2_PASS_1_FAIL)
        + ")\n"
    )
    report = verify(None, ts_repo, lang="fake")
    assert report.status == "fail", (report.status, report.detail)
    assert (report.passed, report.failed, report.total) == (2, 1, 3)
    assert [f.test for f in report.failures] == ["spec::c"]
    assert isinstance(report.failures[0], Failure)


@needs_container
def test_a_report_the_adapter_cannot_read_is_a_crash(fake, ts_repo):
    fake(junit_writer("True"), report_error=ValueError("unreadable"))
    report = verify(None, ts_repo, lang="fake")
    assert report.status == "crash", (report.status, report.detail)
    assert "ValueError" in report.detail
    assert "never from the exit code" in report.detail
    assert (report.passed, report.failed) == (0, 0)


@needs_container
def test_the_adapters_test_paths_are_restored(fake, ts_repo):
    fake(junit_writer("'gutted' not in open('spec/a.spec.ts').read()"))
    patch = patch_for("spec/a.spec.ts", "original\n", "gutted\n")
    report = verify(patch, ts_repo, lang="fake")
    assert report.status == "pass", (report.status, report.detail)
    assert report.applied is True
    assert report.touched_tests == ["spec/a.spec.ts"]
    assert report.tests_restored is True


@needs_container
def test_prepare_tree_and_the_adapters_ignore_shape_the_scratch_copy(fake, ts_repo):
    fake(
        junit_writer(
            "os.path.exists('PREPARED') and not os.path.exists('ignored_dir') "
            "and not os.path.exists('node_modules')"
        ),
        prepare=True,
    )
    report = verify(None, ts_repo, lang="fake")
    assert report.status == "pass", (report.status, report.detail)
    assert report.passed == 1
    assert not os.path.exists(os.path.join(ts_repo, "PREPARED"))


@needs_container
def test_a_stdout_report_reaches_read_report_unclipped(fake, ts_repo):
    adapter = fake(
        "import sys\nsys.stdout.write('r' * 9000)\nsys.stderr.write('warn')\n", from_stdout=True
    )
    report = verify(None, ts_repo, lang="fake")
    assert report.status == "pass", (report.status, report.detail)
    assert adapter.seen == "r" * 9000
    assert report.stdout == "r" * 8000 + "\n... [clipped 1000 chars]"
    assert report.stderr == "warn"


@needs_container
def test_a_stdout_run_that_hangs_times_out(fake, ts_repo):
    adapter = fake("import time\ntime.sleep(999)\n", from_stdout=True)
    report = verify(None, ts_repo, lang="fake", wall_s=6, cpu_s=30)
    assert report.status == "timeout", (report.status, report.detail)
    assert report.duration_ms < 30_000
    assert adapter.seen is None


@needs_container
def test_output_past_the_file_size_limit_is_a_crash_when_sigxfsz_kills_the_runner(fake, ts_repo):
    adapter = fake(argv=["head", "-c", str(2 << 20), "/dev/zero"], from_stdout=True)
    report = verify(None, ts_repo, lang="fake", fsize_mb=1)
    assert report.status == "crash", (report.status, report.detail)
    assert report.exit_code == -signal.SIGXFSZ
    assert "file-size limit" in report.detail
    assert "RLIMIT_FSIZE" in report.detail
    assert adapter.seen is None
    assert len(report.stdout) < 8100


@needs_container
def test_output_past_the_file_size_limit_is_a_crash_when_the_runner_ignores_sigxfsz(fake, ts_repo):
    adapter = fake("import sys\nsys.stdout.write('x' * (2 << 20))\n", from_stdout=True)
    report = verify(None, ts_repo, lang="fake", fsize_mb=1)
    assert report.status == "crash", (report.status, report.detail)
    assert "file-size limit" in report.detail
    assert adapter.seen is None
    assert len(report.stdout) < 8100


@needs_container
@pytest.mark.linux_only
def test_the_adapters_address_space_cap_reaches_the_command(fake, ts_repo):
    fake(
        junit_writer(
            "str(8192 << 20) in [ln for ln in open('/proc/self/limits') "
            "if ln.startswith('Max address space')][0]"
        ),
        as_mb=8192,
    )
    report = verify(None, ts_repo, lang="fake")
    assert report.status == "pass", (report.status, report.detail)
    assert report.passed == 1


@needs_container
@pytest.mark.linux_only
def test_python_keeps_mem_mb_as_its_address_space_cap(tmp_path):
    (tmp_path / "test_limits.py").write_text(
        "def test_cap():\n"
        "    line = [ln for ln in open('/proc/self/limits') if ln.startswith('Max address space')][0]\n"
        "    assert str(3000 << 20) in line, line\n"
    )
    report = verify(None, str(tmp_path), "test_limits.py", mem_mb=3000)
    assert report.status == "pass", (report.status, report.detail)
    assert report.passed == 1


@needs_container
def test_an_unregistered_language_is_an_error_report(ts_repo):
    report = verify(None, ts_repo, lang="cobol")
    assert report.status == "error"
    assert report.applied is False
    assert "cobol" in report.detail
