"""Per-test coverage contexts without pytest-cov: the one thing the coverage map needs from it.

`pca.sandbox.coverage_cli` loads this (copied beside the run as `pca_cov_plugin`, `-p pca_cov_plugin`)
only when a project's image has coverage.py but not pytest-cov -- the case of PCA's coverage layer,
which adds the one pinned coverage.py wheel and nothing else. Contexts read `<nodeid>|setup`,
`<nodeid>|run` and `<nodeid>|teardown`, the form pytest-cov's `--cov-context=test` writes, so every
step after it is unchanged. It measures the working directory, as `--cov=.` does.
"""

from __future__ import annotations

import os

import coverage
import pytest

_cov: coverage.Coverage | None = None


def pytest_configure(config) -> None:
    global _cov
    here = os.getcwd()
    # data_suffix=False overrides a project's `[run] parallel = true`, which would scatter the data into
    # .coverage.<host>.<pid> files that `coverage_cli.collect` never reads (pytest-cov combines them).
    _cov = coverage.Coverage(data_file=os.path.join(here, ".coverage"), source=[here], data_suffix=False)
    _cov.start()


def pytest_unconfigure(config) -> None:
    if _cov is not None:
        _cov.stop()
        _cov.save()


def _phase(item, phase: str) -> None:
    if _cov is not None:
        _cov.switch_context(f"{item.nodeid}|{phase}")


@pytest.hookimpl(tryfirst=True)
def pytest_runtest_setup(item) -> None:
    _phase(item, "setup")


@pytest.hookimpl(tryfirst=True)
def pytest_runtest_call(item) -> None:
    _phase(item, "run")


@pytest.hookimpl(tryfirst=True)
def pytest_runtest_teardown(item) -> None:
    _phase(item, "teardown")
