import json

from pca.eval import selection


class _Cov:
    def select(self, lines):
        return []


def _attempt(run, n, status):
    d = run / f"attempt-{n}"
    d.mkdir(parents=True)
    (d / "patch.diff").write_text("")
    (d / "suite.json").write_text(json.dumps({"status": status, "total": 5, "failures": []}))


def test_incomplete_suite_is_not_a_clean_check(tmp_path):
    run = tmp_path / "run1"
    _attempt(run, 1, "pass")
    _attempt(run, 2, "timeout")
    _attempt(run, 3, "crash")
    rows = selection.score_run(_Cov(), run)
    assert len(rows) == 1
    assert selection.incomplete_checks(run) == 2
