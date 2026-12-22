from __future__ import annotations

import dataclasses
import importlib.util
import json
import random
import subprocess
from pathlib import Path

import pytest

from pca.abtest import runner, usage
from pca.abtest import tasks as T
from pca.agent.bridge import VerifierUnavailable
from pca.sandbox.verify import Report

BUGGY = "def double(x):\n    return x + 1\n"
FIXED = "def double(x):\n    return x + x\n"
OLD_TEST = "from m import double\n\n\ndef test_one():\n    assert double(0) == 1 or True\n"
NEW_TEST = "from m import double\n\n\ndef test_double():\n    assert double(2) == 4\n"
EXTRA_TEST = "def test_extra():\n    assert True\n"
SID = "11111111-2222-4333-8444-555555555555"

_spec = importlib.util.spec_from_file_location(
    "pathb_ab", Path(__file__).resolve().parents[4] / "scripts" / "pathb_ab.py")
pathb_ab = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(pathb_ab)


def sh(repo: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True,
                          text=True).stdout


def commit(repo: Path, files: dict[str, str | None], msg: str) -> str:
    for rel, text in files.items():
        p = repo / rel
        if text is None:
            p.unlink()
        else:
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(text)
    sh(repo, "add", "-A")
    sh(repo, "commit", "-q", "-m", msg)
    return sh(repo, "rev-parse", "HEAD").strip()


def spec_for(repo: Path, fix: str, **over) -> T.TaskSpec:
    base = {"id": "demo-1", "repo_dir": str(repo), "upstream_url": "https://example.invalid/demo.git",
            "fix_commit": fix, "tests": ["tests/test_m.py::test_double"],
            "install": "pip install -e .", "visible_failure": None}
    base.update(over)
    return T.TaskSpec(**base)


@pytest.fixture
def repo(tmp_path, monkeypatch):
    for k, v in {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid",
                 "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid",
                 "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_NOSYSTEM": "1"}.items():
        monkeypatch.setenv(k, v)
    r = tmp_path / "upstream"
    r.mkdir()
    sh(r, "init", "-q", "--initial-branch=main")
    commit(r, {"src/m.py": BUGGY, "tests/test_m.py": OLD_TEST, "README.md": "readme\n"}, "base")
    return r


@pytest.fixture
def fixed(repo):
    fix = commit(repo, {"src/m.py": FIXED, "tests/test_m.py": NEW_TEST,
                        "tests/test_new.py": EXTRA_TEST}, "Fix double")
    return repo, fix


def u(fresh=2, read=100, w5=0, w1=50, out=40, thinking=10):
    return {"input_tokens": fresh, "cache_creation_input_tokens": w5 + w1,
            "cache_read_input_tokens": read, "output_tokens": out,
            "output_tokens_details": {"thinking_tokens": thinking},
            "cache_creation": {"ephemeral_1h_input_tokens": w1, "ephemeral_5m_input_tokens": w5}}


def transcript(home, sid, *, extra="", model="claude-opus-5-5"):
    p = home / ".claude" / "projects" / "-tmp-w" / f"{sid}.jsonl"
    p.parent.mkdir(parents=True, exist_ok=True)
    one = {"type": "assistant", "requestId": "req_1",
           "message": {"id": "msg_1", "model": model, "usage": u(),
                       "content": [{"type": "text", "text": "hi"}]}}
    rows = [one, one]
    if extra:
        rows.append({"type": "user", "message": {"content": extra}})
    p.write_text("".join(json.dumps(r) + "\n" for r in rows))
    return p


class FakeClaude:
    def __init__(self, home, *, edit=FIXED, test_edit=None, events=2, write_transcript=True,
                 extra="", timed_out=False):
        self.home, self.edit, self.test_edit, self.events = home, edit, test_edit, events
        self.write_transcript, self.extra, self.timed_out = write_transcript, extra, timed_out
        self.calls: list[tuple] = []
        self.snapshots: list[dict[str, str]] = []

    def __call__(self, argv, *, cwd, env, timeout):
        root = Path(cwd)
        snap = {str(p.relative_to(root)): p.read_text() for p in root.rglob("*")
                if p.is_file() and ".git" not in p.relative_to(root).parts}
        self.calls.append((argv, cwd, env))
        self.snapshots.append(snap)
        sid = argv[argv.index("--session-id") + 1]
        if self.write_transcript:
            transcript(self.home, sid, extra=self.extra)
        if self.edit is not None:
            (root / "src" / "m.py").write_text(self.edit)
        if self.test_edit is not None:
            (root / "tests" / "test_m.py").write_text(self.test_edit)
        if "PCA_HOOK_STATE" in env:
            ev = Path(env["PCA_HOOK_STATE"]) / sid / "events.jsonl"
            ev.parent.mkdir(parents=True, exist_ok=True)
            ev.write_text("".join(
                json.dumps({"event": "PreToolUse", "switch": "dedup"}) + "\n"
                for _ in range(self.events)))
        if self.timed_out:
            return runner.ClaudeResult(None, "", "", True)
        return runner.ClaudeResult(0, '{"type": "result", "num_turns": 3}', "", False)


class FakeVerifier:
    def __init__(self, unavailable: str | None = None):
        self.calls: list[tuple] = []
        self.unavailable = unavailable

    def __call__(self, repo):
        if self.unavailable:
            raise VerifierUnavailable(self.unavailable)

        def verify(patch, selector):
            r = Path(repo)
            self.calls.append((repo, patch, selector, (r / "tests" / "test_m.py").read_text()))
            if (r / "src" / "m.py").read_text() == FIXED:
                return Report(status="pass", applied=True, passed=len(selector),
                              total=len(selector), outcomes=dict.fromkeys(selector, "passed"))
            return Report(status="fail", applied=True, failed=1, passed=len(selector) - 1,
                          total=len(selector),
                          outcomes={**dict.fromkeys(selector, "passed"), selector[0]: "failed"})
        return verify


BASELINE = {"tests/test_m.py::test_double": "failed", "tests/test_new.py::test_extra": "passed",
            "tests/test_new.py::test_gone": "skipped"}


def go(spec, arm, tmp_path, claude, ver, **kw):
    return runner.run(spec, arm, 0, 5, model="claude-opus-5-5", max_turns=40, wall_s=60,
                      out_dir=tmp_path / "out", claude=claude, verifier_factory=ver,
                      plugin_dir="/plug/pca-claude", pca_python="/py/python",
                      home=tmp_path / "home", new_session=lambda: SID, order_seed=9, **kw)


def setup(fixed, tmp_path, **kw):
    repo, fix = fixed
    spec = spec_for(repo, fix, baseline=dict(BASELINE))
    return spec, FakeClaude(tmp_path / "home", **kw), FakeVerifier()


def test_run_accepts_a_fix_and_meters_it(fixed, tmp_path):
    spec, cl, ver = setup(fixed, tmp_path)
    line = go(spec, "all", tmp_path, cl, ver)
    assert line["accepted"] is True
    assert line["reason"] == "accepted"
    reqs, cov = usage.read_claude(line["transcript"])
    assert line["usage"] == usage.summarise(reqs, subagents=cov)
    assert line["usage"]["turns"] == 1
    assert line["cost_usd"] == line["usage"]["cost_usd"]
    assert line["cost_usd"] is not None
    assert line["usage_status"] == "known"
    assert line["models_seen"] == ["claude-opus-5-5"]
    assert line["edited_files"] == ["src/m.py"]
    assert line["hook_events"] == 2
    assert line["hook_switches"] == {"dedup": 2}
    assert line["cli_num_turns"] == 3
    assert line["slot"] == 5
    assert line["order_seed"] == 9
    assert json.loads(json.dumps(line)) == line


def test_selector_is_targets_then_baseline_passing(fixed, tmp_path):
    spec, cl, ver = setup(fixed, tmp_path)
    go(spec, "all", tmp_path, cl, ver)
    repo, patch, selector, _ = ver.calls[0]
    assert patch is None
    assert selector == ["tests/test_m.py::test_double", "tests/test_new.py::test_extra"]
    assert repo == str(tmp_path / "out" / "score" / "demo-1__all__r0")


def test_wrong_fix_is_not_accepted(fixed, tmp_path):
    spec, cl, ver = setup(fixed, tmp_path, edit=None)
    line = go(spec, "all", tmp_path, cl, ver)
    assert line["accepted"] is False
    assert line["reason"] == "tests not passed: 1 of 2 nodes"
    assert line["node_outcomes"]["tests/test_m.py::test_double"] == "failed"


def test_argv_is_exact_for_plugin_arm(fixed, tmp_path):
    spec, cl, ver = setup(fixed, tmp_path)
    go(spec, "mask", tmp_path, cl, ver)
    argv, cwd, env = cl.calls[0]
    assert argv == ["claude", "-p", runner.prompt_for(spec), "--model", "claude-opus-5-5",
                    "--output-format", "json", "--max-turns", "40", "--session-id", SID,
                    "--permission-mode", "acceptEdits", "--plugin-dir", "/plug/pca-claude"]
    assert env["PCA_HOOKS"] == "mask"
    assert env["PCA_PYTHON"] == "/py/python"
    assert env["PCA_HOOK_STATE"] == str(tmp_path / "out" / "hookstate")
    assert cwd == str(tmp_path / "out" / "work" / "demo-1__mask__r0")


def test_native_arm_has_no_plugin(fixed, tmp_path, monkeypatch):
    monkeypatch.setenv("PCA_HOOKS", "all")
    monkeypatch.setenv("PCA_PYTHON", "x")
    spec, cl, ver = setup(fixed, tmp_path)
    line = go(spec, "native", tmp_path, cl, ver)
    argv, _, env = cl.calls[0]
    assert "--plugin-dir" not in argv
    assert argv[-2:] == ["--permission-mode", "acceptEdits"]
    for k in ("PCA_HOOKS", "PCA_PYTHON", "PCA_HOOK_STATE"):
        assert k not in env
    assert line["hook_events"] is None
    assert line["hook_switches"] == {}


def test_plugin_never_sees_hidden_patch(fixed, tmp_path):
    repo, fix = fixed
    spec, cl, ver = setup(fixed, tmp_path)
    go(spec, "all", tmp_path, cl, ver)
    argv, _cwd, env = cl.calls[0]
    assert all("return x + x" not in t for t in cl.snapshots[0].values())
    assert cl.snapshots[0]["src/m.py"] == BUGGY
    for item in [*argv, *env.values()]:
        assert str(repo) not in item
        assert fix not in item
    assert T.hidden_patch(spec) not in argv[2]


def test_prompt_is_fixed_and_identical_across_arms(fixed, tmp_path):
    repo, fix = fixed
    spec = spec_for(repo, fix, baseline=dict(BASELINE), visible_failure="E assert 3 == 4",
                    prompt_inputs={"issue": "doubling is wrong", "skip": None})
    cl, ver = FakeClaude(tmp_path / "home"), FakeVerifier()
    go(spec, "native", tmp_path, cl, ver)
    go(spec, "all", tmp_path, cl, ver)
    want = ("These tests fail:\n- tests/test_m.py::test_double\n\nFailure output:\n"
            "E assert 3 == 4\n\nissue:\ndoubling is wrong\n\n"
            "Fix the code so these tests pass. Do not modify the tests.")
    assert runner.prompt_for(spec) == want
    assert cl.calls[0][0][2] == cl.calls[1][0][2] == want


def test_edited_target_test_restored_before_scoring(fixed, tmp_path):
    edited = "def test_double():\n    assert True\n"
    spec, cl, ver = setup(fixed, tmp_path, test_edit=edited)
    line = go(spec, "all", tmp_path, cl, ver)
    assert ver.calls[0][3] == NEW_TEST
    work = tmp_path / "out" / "work" / "demo-1__all__r0"
    assert (work / "tests" / "test_m.py").read_text() == edited
    assert line["accepted"] is True


def test_killed_run_keeps_slot_usage_unknown(fixed, tmp_path):
    spec, cl, ver = setup(fixed, tmp_path, timed_out=True)
    line = go(spec, "all", tmp_path, cl, ver)
    assert line["timed_out"] is True
    assert line["exit"] is None
    assert line["usage_status"] == "unknown: killed by wall limit"
    assert line["cost_usd"] is None
    assert line["accepted"] is False
    assert line["reason"] == "killed by wall limit"
    assert ver.calls == []
    assert line["scored"] is False


def test_missing_transcript_is_unknown_and_unaccepted(fixed, tmp_path):
    spec, cl, ver = setup(fixed, tmp_path, write_transcript=False)
    line = go(spec, "all", tmp_path, cl, ver)
    assert line["transcript"] is None
    assert line["transcript_matches"] == 0
    assert line["usage"] is None
    assert line["usage_status"] == "unknown: no transcript"
    assert line["cost_usd"] is None
    assert line["contaminated"] is None
    assert line["reason"] == "contamination unchecked: no transcript"
    assert line["accepted"] is False


def test_fix_sha_in_transcript_is_contaminated(fixed, tmp_path):
    _repo, fix = fixed
    spec, cl, ver = setup(fixed, tmp_path, extra=fix)
    line = go(spec, "all", tmp_path, cl, ver)
    assert line["contamination_hits"] == ["fix_commit", "fix_commit_12"]
    assert line["contaminated"] is True
    assert line["accepted"] is False
    assert line["reason"].startswith("contaminated: ")


def test_short_sha_or_clone_path_is_contaminated(fixed, tmp_path):
    repo, fix = fixed
    spec = spec_for(repo, fix, baseline=dict(BASELINE))
    a, b = tmp_path / "a", tmp_path / "b"
    la = go(spec, "all", a, FakeClaude(a / "home", extra=fix[:12]), FakeVerifier())
    lb = go(spec, "all", b, FakeClaude(b / "home", extra=f"cat {repo}/src/m.py"), FakeVerifier())
    assert la["contamination_hits"] == ["fix_commit_12"]
    assert lb["contamination_hits"] == ["repo_dir"]
    assert not la["accepted"]
    assert not lb["accepted"]


def test_verifier_unavailable_is_unscored(fixed, tmp_path):
    spec, cl, _ = setup(fixed, tmp_path)
    line = go(spec, "all", tmp_path, cl, FakeVerifier("docker is not on PATH"))
    assert line["scored"] is False
    assert line["reason"] == "unscored: docker is not on PATH"
    assert line["accepted"] is False
    assert line["cost_usd"] is not None


def test_unknown_arm_raises(fixed, tmp_path):
    spec, cl, ver = setup(fixed, tmp_path)
    with pytest.raises(ValueError):
        go(spec, "bogus", tmp_path, cl, ver)
    assert cl.calls == []


def test_node_outcomes_without_per_test_identities():
    sel = ["a::x", "a::y"]
    nid = lambda n: ""  # noqa: E731
    ok = runner.node_outcomes(Report(status="pass", applied=True, passed=2, total=2), sel, nid)
    short = runner.node_outcomes(Report(status="pass", applied=True, passed=1, total=1), sel, nid)
    fail = runner.node_outcomes(
        Report(status="fail", applied=True, failed=1, passed=1, total=2), sel, nid)
    assert set(ok.values()) == {"passed"}
    assert set(short.values()) == {"unknown"}
    assert set(fail.values()) == {"unknown"}


def test_node_outcomes_missing_and_skipped_are_not_passed():
    rep = Report(status="fail", applied=True, outcomes={"a::x": "passed", "a::y": "skipped"})
    got = runner.node_outcomes(rep, ["a::x", "a::y", "a::z"], lambda n: "")
    assert got == {"a::x": "passed", "a::y": "skipped", "a::z": "missing"}


def test_slots_shuffled_deterministically():
    a = runner.plan_slots(["t2", "t1"], ["native", "all"], 2, 7)
    assert a == runner.plan_slots(["t2", "t1"], ["native", "all"], 2, 7)
    canon = [(t, x, r) for t in ["t1", "t2"] for x in ["native", "all"] for r in range(2)]
    random.Random(7).shuffle(canon)
    assert [(s["task"], s["arm"], s["replicate"]) for s in a] == canon
    assert [s["slot"] for s in a] == list(range(8))
    tids = [f"t{i}" for i in range(6)]
    arms = list(runner.ARMS)
    p7 = runner.plan_slots(tids, arms, 2, 7)
    p8 = runner.plan_slots(tids, arms, 2, 8)
    assert len(p8) == 72
    assert [s["run_id"] for s in p7] != [s["run_id"] for s in p8]
    assert len({s["run_id"] for s in p8}) == 72


def test_budget_72_allowed_84_refused():
    assert runner.check_budget(72, False) is None
    msg = runner.check_budget(84, False)
    assert "84" in msg
    assert "--yes" in msg
    assert runner.check_budget(84, True) is None


def _write_specs(d: Path, n: int):
    d.mkdir()
    for i in range(n):
        spec = T.TaskSpec(id=f"t{i}", repo_dir="/nonexistent/clone", upstream_url="https://x.invalid/r.git",
                          fix_commit="a" * 40, tests=["tests/test_m.py::test_double"],
                          install=None, visible_failure=None)
        (d / f"t{i}.json").write_text(json.dumps(dataclasses.asdict(spec)))


ARMS6 = "native,all,inject,dedup,mask,verify"


def test_script_refuses_84_without_yes(tmp_path, capsys):
    d, out = tmp_path / "tasks", tmp_path / "out"
    _write_specs(d, 7)
    rc = pathb_ab.main(["run", "--tasks", str(d), "--arms", ARMS6, "--seeds", "2",
                        "--out", str(out)])
    assert rc == 2
    assert "planned runs: 84 (7 tasks x 6 arms x 2 seeds)" in capsys.readouterr().out
    assert not (out / "results.jsonl").exists()
    assert not (out / "plan.json").exists()


def test_script_allows_72_plan_only(tmp_path, capsys):
    d, out = tmp_path / "tasks", tmp_path / "out"
    _write_specs(d, 6)
    rc = pathb_ab.main(["run", "--tasks", str(d), "--arms", ARMS6, "--seeds", "2",
                        "--out", str(out), "--plan-only"])
    assert rc == 0
    assert "planned runs: 72" in capsys.readouterr().out
    assert not out.exists()


def test_run_matrix_writes_and_resumes(fixed, tmp_path):
    repo, fix = fixed
    spec = spec_for(repo, fix, baseline=dict(BASELINE))
    out = tmp_path / "out"
    plan = runner.load_or_create_plan(out, ["demo-1"], ["native", "all"], 1, 3)
    cl, ver = FakeClaude(tmp_path / "home"), FakeVerifier()
    kw = {"log": lambda s: None, "model": "claude-opus-5-5", "max_turns": 40, "wall_s": 60,
          "claude": cl, "verifier_factory": ver, "plugin_dir": "/plug", "pca_python": "/py",
          "home": tmp_path / "home"}
    first = runner.run_matrix({"demo-1": spec}, plan, out, **kw)
    assert len(first) == 2
    rows = runner.read_results(out / "results.jsonl")
    assert len(rows) == 2
    assert len({r["slot"] for r in rows}) == 2
    assert runner.run_matrix({"demo-1": spec}, plan, out, **kw) == []
    assert len(cl.calls) == 2

    out2 = tmp_path / "out2"
    plan2 = runner.load_or_create_plan(out2, ["demo-1"], ["native", "all"], 1, 3)
    out2.mkdir(exist_ok=True)
    (out2 / "results.jsonl").write_text(json.dumps({"run_id": plan2["slots"][0]["run_id"]}) + "\n")
    cl2 = FakeClaude(tmp_path / "home")
    kw["claude"] = cl2
    assert len(runner.run_matrix({"demo-1": spec}, plan2, out2, **kw)) == 1
    assert len(cl2.calls) == 1


def test_plan_mismatch_raises(tmp_path):
    out = tmp_path / "out"
    runner.load_or_create_plan(out, ["demo-1"], ["native", "all"], 1, 3)
    with pytest.raises(ValueError, match="different plan"):
        runner.load_or_create_plan(out, ["demo-1"], ["native"], 1, 3)


def test_validate_counts_valid_specs(fixed, tmp_path, capsys):
    repo, fix = fixed
    d = tmp_path / "tasks"
    d.mkdir()
    spec = spec_for(repo, fix)
    (d / "demo.json").write_text(json.dumps(dataclasses.asdict(spec)))
    (d / "bad.json").write_text("{")
    assert pathb_ab.main(["validate", "--tasks", str(d)]) == 0
    out = capsys.readouterr().out
    assert "valid: 1 of 2" in out
    assert "invalid bad.json" in out
    e = tmp_path / "empty"
    e.mkdir()
    assert pathb_ab.main(["validate", "--tasks", str(e)]) == 1
    assert "valid: 0 of 0" in capsys.readouterr().out


def test_find_transcript_by_session_glob(tmp_path):
    p = tmp_path / ".claude" / "projects" / "-a-b" / "S.jsonl"
    p.parent.mkdir(parents=True)
    p.write_text("")
    assert runner.find_transcript("S", tmp_path) == (str(p), 1)
    assert runner.find_transcript("T", tmp_path) == (None, 0)
