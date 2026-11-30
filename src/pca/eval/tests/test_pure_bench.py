from pca.eval.pure_bench import rename_bench

BASE = {"m.py": "def alpha():\n    return 1\n\n\ndef beta():\n    return alpha()\n", "n.py": "def gamma():\n    return 3\n"}


def run_suite(files):
    if any("BROKEN" in t for t in files.values()):
        return {"t1"}, {"t2"}
    return {"t1", "t2"}, set()


def test_preserved_and_counts():
    out = rename_bench(BASE, run_suite, n=10)
    assert out["tried"] == 3 and out["preserved"] == 3 and out["broken"] == 0 and out["refused"] == 0
    assert {r["name"] for r in out["rows"]} == {"alpha", "beta", "gamma"}


def test_broken_recorded():
    files = {"m.py": "def alpha():\n    return 1\n"}

    def suite(f):
        return ({"t1"}, {"t2"}) if "alpha_renamed" in f["m.py"] else ({"t1", "t2"}, set())

    out = rename_bench(files, suite)
    assert out["tried"] == 1 and out["broken"] == 1
    assert out["rows"][0]["outcome"] == "broken" and "t2" in out["rows"][0]["detail"]


def test_refused_by_string_reference():
    files = {"m.py": 'def alpha():\n    return 1\n\n\nNAME = "alpha"\n'}
    out = rename_bench(files, run_suite, n=5)
    assert out["tried"] == 1 and out["refused"] == 1 and out["preserved"] == 0
    assert sum(out["refusals"].values()) == 1 and out["rows"][0]["outcome"] == "refused"


def test_deterministic_and_skips_tests_and_private():
    files = {**BASE, "tests/test_x.py": "def test_a():\n    pass\n", "p.py": "def _hidden():\n    pass\n"}
    a = rename_bench(files, run_suite, n=2, seed=7)
    b = rename_bench(files, run_suite, n=2, seed=7)
    assert a == b and a["tried"] == 2
    assert all(r["name"] in {"alpha", "beta", "gamma"} for r in a["rows"])


def test_docker_suite_failures_become_suite_unavailable(tmp_path, monkeypatch):
    import subprocess
    from types import SimpleNamespace

    import pytest

    from pca.eval.pure_bench import SuiteUnavailable, docker_suite
    monkeypatch.setenv("HOME", str(tmp_path))
    checkout = tmp_path / "co"
    checkout.mkdir()
    (checkout / "a.py").write_text("x = 1\n")

    def timeout(*a, **k):
        raise subprocess.TimeoutExpired("docker", 1)

    def nothing(*a, **k):
        return SimpleNamespace(stdout="", stderr="boom", returncode=125)

    def missing(*a, **k):
        raise FileNotFoundError("docker")

    for run in (timeout, nothing, missing):
        with pytest.raises(SuiteUnavailable):
            docker_suite(str(checkout), "img", run=run)({"a.py": "x = 2\n"})
