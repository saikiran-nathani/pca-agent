"""The CLI end to end, with a fake model and a fake verifier: JSON shape, exit codes, rendering."""

from __future__ import annotations

import io
import json
from pathlib import Path

import pytest

from pca import cli
from pca.agent.bridge import VerifierUnavailable
from pca.agent.tests.conftest import FIXED_LINE, SELECTOR
from pca.agent.tests.test_loop import FIX_ANSWER, FakeVerifier, span_of_total
from pca.model.client import Completion, ModelUnavailable
from pca.sandbox.verify import Report

PASS = Report(status="pass", applied=True, passed=1, total=1, fraction=1.0)


class FakeClient:
    base_url = "http://localhost:11434"

    def __init__(self, answers):
        self.answers = list(answers)
        self.calls = 0
        self.kwargs: list[dict] = []

    def chat(self, messages, **kw):
        self.calls += 1
        self.kwargs.append(kw)
        a = self.answers[min(self.calls, len(self.answers)) - 1]
        text = a.format(n=span_of_total(messages[0]["content"])) if "{n}" in a else a
        return Completion(text=text, stop="stop", prompt_tokens=100, completion_tokens=20)


@pytest.fixture(autouse=True)
def runs_root(tmp_path, monkeypatch):
    root = tmp_path / "runs"
    monkeypatch.setattr(cli, "RUNS_ROOT", root)
    return root


def run(argv, deps):
    buf = io.StringIO()
    code = cli.main(argv, deps=deps, out=buf)
    return code, buf.getvalue()


def deps_for(baseline, answers, verifier=None):
    v = verifier or FakeVerifier(baseline)
    return cli.Deps(make_client=lambda m, u: FakeClient(answers), make_verifier=lambda repo: v,
                    now=lambda: "20261128-120000")


# -- fix ------------------------------------------------------------------------------------

def test_fix_json_is_one_object_with_the_whole_result(repo, baseline):
    code, out = run(["fix", *SELECTOR, "--repo", repo, "--json"], deps_for(baseline, [FIX_ANSWER]))
    d = json.loads(out)  # exactly one JSON document, nothing else on stdout
    assert code == 0 and d["command"] == "fix" and d["status"] == "fixed" and d["ok"]
    assert d["files"] == ["pkg/calc.py"] and "+" + FIXED_LINE in d["final_patch"]
    assert {k: d["tokens"][k] for k in ("prompt", "completion", "calls")} == {"prompt": 100, "completion": 20, "calls": 1}
    assert {"prompt_ms", "gen_ms"} <= set(d["tokens"])  # the server's own timings, 0 for a fake
    assert d["tokens_sent_off_machine"] == 0  # localhost model
    assert d["next"] == f"pca promote {d['run_dir']}"
    assert d["run_dir"].endswith("calc_repo-20261128-120000")


def test_fix_writes_nothing_to_the_repository(repo, baseline):
    before = Path(repo, "pkg/calc.py").read_bytes()
    run(["fix", *SELECTOR, "--repo", repo, "--json"], deps_for(baseline, [FIX_ANSWER]))
    assert Path(repo, "pkg/calc.py").read_bytes() == before


def test_fix_human_output_renders_the_same_facts(repo, baseline):
    code, out = run(["fix", *SELECTOR, "--repo", repo], deps_for(baseline, [FIX_ANSWER]))
    assert code == 0
    for line in ("baseline  fail", "verify    pass", "fixed", "1 attempt ·", "0 tokens sent off this machine", "apply     pca promote"):
        assert line in out, line


def test_fix_that_does_not_get_there_exits_1(repo, baseline):
    code, out = run(["fix", *SELECTOR, "--repo", repo, "--max-attempts", "2", "--json"],
                    deps_for(baseline, ["no idea"]))
    d = json.loads(out)
    assert code == 1 and d["status"] == "exhausted" and "next" not in d


def test_a_remote_client_counts_tokens_sent_whatever_the_url_says(repo, baseline):
    class Remote(FakeClient):
        base_url = "https://api.example.com"

    d = cli.Deps(make_client=lambda m, u: Remote([FIX_ANSWER]), make_verifier=lambda r: FakeVerifier(baseline),
                 now=lambda: "20261128-120000")
    _, out = run(["fix", *SELECTOR, "--repo", repo, "--json"], d)  # default (localhost) --url
    assert json.loads(out)["tokens_sent_off_machine"] == 120


def test_docker_down_is_exit_2_not_a_failed_fix(repo, baseline):
    def no_docker(repo):
        raise VerifierUnavailable("docker is not on PATH")
    code, out = run(["fix", *SELECTOR, "--repo", repo, "--json"],
                    cli.Deps(make_client=lambda m, u: FakeClient([FIX_ANSWER]), make_verifier=no_docker))
    d = json.loads(out)
    assert code == 2 and "docker" in d["error"] and "status" not in d


def test_model_down_mid_run_is_exit_2_with_a_resume_command(repo, baseline):
    class Dead:
        def chat(self, *a, **k):
            raise ModelUnavailable("connection refused")
    code, out = run(["fix", *SELECTOR, "--repo", repo, "--json"],
                    cli.Deps(make_client=lambda m, u: Dead(), make_verifier=lambda r: FakeVerifier(baseline),
                             now=lambda: "x"))
    d = json.loads(out)
    assert code == 2 and "--resume" in d["resume"]
    # and the resume really continues from the saved baseline
    code, out = run([*d["resume"].split()[1:], "--json"], deps_for(baseline, [FIX_ANSWER]))
    assert code == 0 and json.loads(out)["status"] == "fixed"


def test_bad_arguments_exit_2():
    assert cli.main(["fix"], out=io.StringIO()) == 2
    assert cli.main(["fly"], out=io.StringIO()) == 2


def test_missing_repository_exits_2(tmp_path, baseline):
    code, out = run(["fix", "t.py", "--repo", str(tmp_path / "nope"), "--json"], deps_for(baseline, []))
    assert code == 2 and "no such repository" in json.loads(out)["error"]


# -- promote, revert, status ------------------------------------------------------------------

def fixed_run_dir(repo, baseline) -> str:
    _, out = run(["fix", *SELECTOR, "--repo", repo, "--json"], deps_for(baseline, [FIX_ANSWER]))
    return json.loads(out)["run_dir"]


def test_promote_then_revert_round_trip(repo, baseline):
    run_dir = fixed_run_dir(repo, baseline)
    original = Path(repo, "pkg/calc.py").read_bytes()
    d = cli.Deps(make_verifier=lambda r: (lambda patch, sel: PASS))
    code, out = run(["promote", run_dir, "--json"], d)
    assert code == 0 and json.loads(out)["status"] == "verified"
    assert FIXED_LINE in Path(repo, "pkg/calc.py").read_text()
    code, out = run(["revert", run_dir, "--json"], d)
    assert code == 0 and json.loads(out)["status"] == "reverted"
    assert Path(repo, "pkg/calc.py").read_bytes() == original


def test_promote_refusal_exits_1(repo, baseline):
    run_dir = fixed_run_dir(repo, baseline)
    p = Path(repo, "pkg/calc.py")
    p.write_text(p.read_text() + "# edited\n")
    code, out = run(["promote", run_dir, "--no-verify", "--json"], cli.Deps())
    assert code == 1 and "changed since" in json.loads(out)["detail"]


def test_promote_without_docker_says_how_to_proceed(repo, baseline):
    run_dir = fixed_run_dir(repo, baseline)
    def no_docker(repo):
        raise VerifierUnavailable("docker is not on PATH")
    code, out = run(["promote", run_dir, "--json"], cli.Deps(make_verifier=no_docker))
    assert code == 2 and "--no-verify" in json.loads(out)["error"]


def test_not_a_run_folder_exits_2(tmp_path):
    for cmd in ("promote", "revert", "recover", "status"):
        code, out = run([cmd, str(tmp_path), "--json"], cli.Deps())
        assert code == 2 and "not a run folder" in json.loads(out)["error"], cmd


def test_status_lists_runs_newest_first(repo, baseline, runs_root):
    code, out = run(["status", "--json"], cli.Deps())
    assert json.loads(out)["runs"] == []  # an empty listing is a listing, exit 0
    run_dir = fixed_run_dir(repo, baseline)
    code, out = run(["status", "--json"], cli.Deps())
    d = json.loads(out)
    assert code == 0 and d["total"] == 1 and d["runs"][0]["status"] == "fixed"
    code, out = run(["status", run_dir], cli.Deps())
    assert "fixed" in out and "promotion: -" in out


def test_retries_raise_the_temperature_so_they_diverge(repo, baseline):
    client = FakeClient(["no idea"])
    d = cli.Deps(make_client=lambda m, u: client, make_verifier=lambda r: FakeVerifier(baseline), now=lambda: "t")
    run(["fix", *SELECTOR, "--repo", repo, "--max-attempts", "4", "--json"], d)
    assert [k["temperature"] for k in client.kwargs] == [0.0, 0.4, 0.7, 0.9]
    assert [k["seed"] for k in client.kwargs] == [1, 2, 3, 4]


def test_two_runs_in_the_same_second_get_separate_folders(repo, baseline):
    _, a = run(["fix", *SELECTOR, "--repo", repo, "--json"], deps_for(baseline, [FIX_ANSWER]))
    _, b = run(["fix", *SELECTOR, "--repo", repo, "--json"], deps_for(baseline, [FIX_ANSWER]))
    ra, rb = json.loads(a)["run_dir"], json.loads(b)["run_dir"]
    assert ra != rb and rb == ra + "-2"


def test_an_unfixed_run_shows_its_best_partial_patch(repo, baseline):
    from pca.agent.tests.test_loop import PARTIAL, ScoringVerifier
    v = ScoringVerifier(baseline)
    d = cli.Deps(make_client=lambda m, u: FakeClient([PARTIAL, "no idea"]), make_verifier=lambda r: v, now=lambda: "t")
    code, out = run(["fix", *SELECTOR, "--repo", repo, "--max-attempts", "2"], d)
    assert code == 1 and "best      attempt 1: 1 of 2 passing" in out and "best.diff" in out


def test_the_suite_check_is_on_by_default_and_can_be_turned_off(repo, baseline):
    seen: list = []

    def recording(patch, sel):
        seen.append(sel)
        return FakeVerifier(baseline)(patch, sel)

    d = cli.Deps(make_client=lambda m, u: FakeClient([FIX_ANSWER]), make_verifier=lambda r: recording, now=lambda: "a")
    _, out = run(["fix", *SELECTOR, "--repo", repo, "--json"], d)
    assert json.loads(out)["suite_check"] is True and [] in seen  # the whole suite ran too
    seen.clear()
    d.now = lambda: "b"
    _, out = run(["fix", *SELECTOR, "--repo", repo, "--no-suite-check", "--json"], d)
    assert json.loads(out)["suite_check"] is False and all(s == SELECTOR for s in seen)
