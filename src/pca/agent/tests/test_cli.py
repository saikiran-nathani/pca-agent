"""The CLI end to end, with a fake model and a fake verifier: JSON shape, exit codes, rendering."""

from __future__ import annotations

import io
import json
import re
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


@pytest.fixture(autouse=True)
def no_features(monkeypatch):
    # `--feature` sets PCA_FEATURES for the process, as the real CLI does; setenv here restores it after each
    # test, so a test that turned one on cannot leak it into the next (test_features.py has the same guard).
    monkeypatch.setenv("PCA_FEATURES", "")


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
    assert re.search(r"/calc_repo-20261128-120000-[0-9a-f]{6}$", d["run_dir"])  # H2: a random suffix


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
    run(["fix", *SELECTOR, "--repo", repo, "--max-attempts", "4", "--plan-nodes", "0", "--json"], d)  # the loop alone
    assert [k["temperature"] for k in client.kwargs] == [0.0, 0.4, 0.7, 0.9]
    assert [k["seed"] for k in client.kwargs] == [1, 2, 3, 4]


def test_two_runs_in_the_same_second_get_separate_folders(repo, baseline):
    _, a = run(["fix", *SELECTOR, "--repo", repo, "--json"], deps_for(baseline, [FIX_ANSWER]))
    _, b = run(["fix", *SELECTOR, "--repo", repo, "--json"], deps_for(baseline, [FIX_ANSWER]))
    ra, rb = json.loads(a)["run_dir"], json.loads(b)["run_dir"]
    assert ra != rb and Path(ra).name[:-6] == Path(rb).name[:-6]  # the same stem, each its own suffix (H2)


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


# -- the fallback (results/15), the default since results/16 ----------------------------------------

class FocusClient(FakeClient):
    """Wrong in the plain loop, right once a plan node focuses it: a model only the fallback can use."""

    def chat(self, messages, **kw):
        from pca.agent.tests.test_loop import WRONG_ANSWER
        self.calls += 1
        p = messages[0]["content"]
        return Completion(text=(FIX_ANSWER if "FOCUS:" in p else WRONG_ANSWER).format(n=span_of_total(p)),
                          stop="stop", prompt_tokens=100, completion_tokens=20)


def test_the_fallback_fixes_what_the_loop_cannot_and_its_plan_folder_promotes(repo, baseline):
    d = cli.Deps(make_client=lambda m, u: FocusClient([]), make_verifier=lambda r: FakeVerifier(baseline),
                 now=lambda: "fb")
    code, out = run(["fix", *SELECTOR, "--repo", repo, "--max-attempts", "2", "--json"], d)
    res = json.loads(out)
    plan = f"{res['run_dir']}/plan"
    assert code == 0 and res["status"] == "fixed" and res["features"] == []  # no switch: it is the default
    assert re.search(r"/calc_repo-fb-[0-9a-f]{6}$", res["run_dir"])  # the run's own folder, the one --resume takes
    assert res["next"] == f"pca promote {plan}" and res["final_diff"] == f"{plan}/final.diff"
    assert res["files"] == ["pkg/calc.py"] and "+" + FIXED_LINE in res["final_patch"]
    f = res["fallback"]
    # 3 nodes by default: 2 + 3 x 2 = 8 calls for the run, 6 of them left for the plan.
    assert (f["loop_status"], f["loop_attempts"], f["plan_status"], f["plan_max_calls"]) == ("exhausted", 2, "fixed", 6)
    assert res["tokens"]["calls"] == f["loop_calls"] + f["plan_calls"] == 3
    # The run's folder itself is not promotable -- the loop did not fix it -- and says where to go instead.
    code, out = run(["promote", res["run_dir"], "--no-verify", "--json"], cli.Deps())
    assert code == 1 and json.loads(out)["next"] == f"pca promote {plan}"
    pd = cli.Deps(make_verifier=lambda r: (lambda patch, sel: PASS))
    code, out = run(["promote", plan, "--json"], pd)
    assert code == 0 and json.loads(out)["status"] == "verified" and FIXED_LINE in Path(repo, "pkg/calc.py").read_text()
    code, out = run(["status", res["run_dir"], "--json"], pd)
    s = json.loads(out)["run"]
    assert s["status"] == "exhausted" and s["fallback"] == {"run_dir": plan, "status": "fixed", "promotion": "verified"}
    code, out = run(["status"], pd)
    assert "exhausted, plan fixed verified" in " ".join(out.split())


def test_the_fallback_is_rendered_for_a_person(repo, baseline):
    d = cli.Deps(make_client=lambda m, u: FocusClient([]), make_verifier=lambda r: FakeVerifier(baseline),
                 now=lambda: "fb")
    code, out = run(["fix", *SELECTOR, "--repo", repo, "--max-attempts", "2"], d)
    assert code == 0
    for line in ("fallback  the loop is exhausted after 2 attempt(s)",
                 "fallback  the loop exhausted after 2 attempt(s) · the plan fixed, 1 of 6 model calls",
                 "review    ", "/plan/final.diff", "apply     pca promote "):
        assert line in out, line


def test_a_loop_that_fixes_it_never_starts_the_plan(repo, baseline):
    code, out = run(["fix", *SELECTOR, "--repo", repo, "--json"], deps_for(baseline, [FIX_ANSWER]))
    d = json.loads(out)
    assert code == 0 and d["status"] == "fixed" and "fallback" not in d and d["next"] == f"pca promote {d['run_dir']}"
    assert not Path(d["run_dir"], "plan").exists()


def test_plan_nodes_zero_is_the_plain_loop_alone(repo, baseline):
    # The baseline every change to the default is measured against: no plan after an exhausted loop.
    d = cli.Deps(make_client=lambda m, u: FocusClient([]), make_verifier=lambda r: FakeVerifier(baseline),
                 now=lambda: "p0")
    code, out = run(["fix", *SELECTOR, "--repo", repo, "--max-attempts", "2", "--plan-nodes", "0", "--json"], d)
    res = json.loads(out)
    assert code == 1 and res["status"] == "exhausted" and "fallback" not in res
    assert not Path(res["run_dir"], "plan").exists()
    # An interrupted plain-loop run must resume as one: the hint carries --plan-nodes 0.
    import argparse
    a = argparse.Namespace(selector=SELECTOR, model="m", url="u", max_attempts=2, budget=2048, answer_tokens=2048,
                           plan_nodes=0, no_suite_check=False)
    assert "--plan-nodes 0" in cli.resume_command(a, repo, res["run_dir"])


def test_plan_nodes_zero_is_the_plain_loop_even_with_multi_node(repo, baseline):
    """Review finding 13: --feature multi-node --plan-nodes 0 gave a plan cut to zero nodes."""
    d = cli.Deps(make_client=lambda m, u: FocusClient([]), make_verifier=lambda r: FakeVerifier(baseline),
                 now=lambda: "mn0")
    code, out = run(["fix", *SELECTOR, "--repo", repo, "--max-attempts", "2", "--plan-nodes", "0",
                     "--feature", "multi-node", "--json"], d)
    res = json.loads(out)
    assert code == 1 and res["status"] == "exhausted" and len(res["attempts"]) == 2  # the loop's two
    assert not Path(res["run_dir"], "plan-journal.jsonl").exists()


def test_the_ladder_climbs_only_when_a_rung_spends_every_attempt(repo, baseline):
    """PLAN 5.3: --model first; --ladder's models only after it is exhausted."""
    from pca.agent.tests.test_loop import WRONG_ANSWER
    made = []

    def make_client(m, u):
        made.append(m)
        return FakeClient([WRONG_ANSWER] if m == "small" else [FIX_ANSWER])

    d = cli.Deps(make_client=make_client, make_verifier=lambda r: FakeVerifier(baseline), now=lambda: "lad")
    code, out = run(["fix", *SELECTOR, "--repo", repo, "--model", "small", "--ladder", "big",
                     "--max-attempts", "2", "--json"], d)
    res = json.loads(out)
    lad = res["ladder"]
    assert code == 0 and res["status"] == "fixed" and lad["fixed_by"] == "big" and made == ["small", "big"]
    assert [t["model"] for t in lad["tried"]] == ["small", "big"] and lad["tried"][0]["status"] == "exhausted"
    assert res["next"].startswith(f"pca promote {res['run_dir']}/rung-2-big")
    # A model that already fixes it never brings in the next rung.
    made.clear()
    code, out = run(["fix", *SELECTOR, "--repo", repo, "--model", "big", "--ladder", "bigger", "--json"], d)
    assert code == 0 and json.loads(out)["ladder"]["fixed_by"] == "big" and made == ["big"]


def test_a_mixed_ladder_reports_only_the_remote_tokens_as_sent(repo, baseline):
    """5d: a local rung's tokens never left the machine, so they are not counted as sent."""
    from pca.agent.tests.test_loop import WRONG_ANSWER

    class Remote(FakeClient):
        base_url = "https://api.example.com"

    made = {}

    def make_client(m, u):
        made[m] = FakeClient([WRONG_ANSWER]) if m == "small" else Remote([FIX_ANSWER])
        return made[m]

    d = cli.Deps(make_client=make_client, make_verifier=lambda r: FakeVerifier(baseline), now=lambda: "mix")
    code, out = run(["fix", *SELECTOR, "--repo", repo, "--model", "small", "--ladder", "big",
                     "--max-attempts", "2", "--json"], d)
    res = json.loads(out)
    small, big = made["small"].calls, made["big"].calls
    assert code == 0 and res["ladder"]["fixed_by"] == "big" and small >= 2 and big >= 1
    assert res["tokens"]["calls"] == small + big and res["tokens"]["prompt"] == 100 * (small + big)
    assert res["tokens_sent_off_machine"] == 120 * big


def test_the_ladder_refuses_the_plain_loop_and_a_repeated_model(repo, baseline):
    d = deps_for(baseline, [FIX_ANSWER])
    code, out = run(["fix", *SELECTOR, "--repo", repo, "--model", "a", "--ladder", "b", "--plan-nodes", "0",
                     "--json"], d)
    assert code == 2 and "--ladder runs the default procedure" in json.loads(out)["error"]
    code, out = run(["fix", *SELECTOR, "--repo", repo, "--model", "a", "--ladder", "b,a", "--json"], d)
    assert code == 2 and "appears twice" in json.loads(out)["error"]


def test_asking_for_the_fallback_says_it_is_the_default(repo, baseline):
    code, out = run(["fix", *SELECTOR, "--repo", repo, "--feature", "multi-node-fallback", "--json"],
                    deps_for(baseline, [FIX_ANSWER]))
    assert code == 2 and "is the default since" in json.loads(out)["error"]


def test_a_resume_hint_carries_the_model_and_the_features(repo, baseline):
    from pca.agent.tests.test_loop import WRONG_ANSWER

    class DiesInThePlan(FakeClient):
        def chat(self, messages, **kw):
            p = messages[0]["content"]
            if "FOCUS:" in p:
                raise ModelUnavailable("connection refused")
            return Completion(text=WRONG_ANSWER.format(n=span_of_total(p)), stop="stop", prompt_tokens=1,
                              completion_tokens=1)

    d = cli.Deps(make_client=lambda m, u: DiesInThePlan([]), make_verifier=lambda r: FakeVerifier(baseline),
                 now=lambda: "x")
    code, out = run(["fix", *SELECTOR, "--repo", repo, "--model", "m1", "--max-attempts", "2", "--json"], d)
    hint = json.loads(out)["resume"]
    assert code == 2 and "--model m1" in hint and "--max-attempts 2" in hint
    assert "--feature" not in hint and "--plan-nodes" not in hint  # the defaults resume as the defaults
    # Resumed with the hint, the plan goes on where the model server failed.
    d2 = cli.Deps(make_client=lambda m, u: FocusClient([]), make_verifier=lambda r: FakeVerifier(baseline))
    code, out = run([*hint.split()[1:], "--json"], d2)
    assert code == 0 and json.loads(out)["status"] == "fixed"


def test_conflicting_features_in_the_environment_are_an_error_not_a_traceback(repo, baseline, monkeypatch):
    monkeypatch.setenv("PCA_FEATURES", "multi-node,multi-node-fallback")
    code, out = run(["fix", *SELECTOR, "--repo", repo, "--json"], deps_for(baseline, [FIX_ANSWER]))
    assert code == 2 and "is the default since" in json.loads(out)["error"]
    assert cli.main(["status", "--json"], out=io.StringIO()) == 0  # a command with no --feature is not refused
