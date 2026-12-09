"""The board harness's pure parts: launch commands, container arguments, patch splitting, scoring.

The container runs themselves are measured by `pca eval rivals`, not here."""

from __future__ import annotations

import json
from argparse import Namespace
from pathlib import Path

from pca.board import rivals as R
from pca.sandbox.verify import Failure, Report

TAIL = ("; rc=$?; echo \"PCA-CPU-USEC $(awk '/^usage_usec/{print $2}' /sys/fs/cgroup/cpu.stat "
        "2>/dev/null)\"; exit $rc")


def test_container_script_seeds_home_runs_setup_then_runs_the_agent_and_reports_cpu():
    launch = R.Launch(argv=["a", "b c"], pre=[["x", "y z"]])
    assert R.container_script(launch) == "cp -R /seed/. \"$HOME\"/ && x 'y z' && a 'b c'" + TAIL


def test_parse_cpu_usec():
    assert R.parse_cpu_usec("out\nPCA-CPU-USEC 2500000\n") == 2.5
    assert R.parse_cpu_usec("usage_usec 1200000\nuser_usec 1\n") == 1.2
    assert R.parse_cpu_usec("PCA-CPU-USEC 1000000\nPCA-CPU-USEC 3000000\n") == 3.0
    assert R.parse_cpu_usec("garbage") is None
    assert R.parse_cpu_usec("PCA-CPU-USEC \n") is None


def test_rival_args_can_mount_a_persistent_home():
    rival = R.RIVALS["goose"]
    launch = rival.launch("m", "http://p:8080", "x", 60)
    kw = {"name": "n", "image": "img", "work": Path("/w"), "seed": Path("/s")}
    plain = R.rival_args(rival, launch, **kw)
    assert any(a.startswith(f"{R.HOME}:rw") for a in plain) and "/h:/home/runner" not in plain
    mounted = R.rival_args(rival, launch, home=Path("/h"), **kw)
    assert "/h:/home/runner" in mounted
    assert not any(a.startswith(f"{R.HOME}:rw") for a in mounted)


def test_rival_containers_are_locked_down():
    rival = R.RIVALS["goose"]
    launch = rival.launch("m", "http://p:8080", "fix it", 60)
    args = R.rival_args(rival, launch, name="n", image="img", work=Path("/w"), seed=Path("/s"))
    joined = " ".join(args)
    assert args[args.index("--network") + 1] == R.NETWORK  # the internal network, nothing else
    for flag in ("--read-only", "--cap-drop ALL", "--security-opt no-new-privileges", "--memory 4g",
                 "--pids-limit 512"):
        assert flag in joined
    assert f"{R.RIVALS_DIR / rival.binary}:/opt/rivals/goose:ro" in args
    assert "/s:/seed:ro" in args and "/w:/work" in args
    assert "--privileged" not in args and "host" not in args
    assert "GOOSE_MODEL=m" in args and "OLLAMA_HOST=http://p:8080" in args


def test_the_proxy_container_reaches_ollama_on_the_host_and_mounts_pca_read_only():
    args = R.proxy_args("px", Path("/logs-here"), {"agent": "goose"})
    assert args[args.index("--upstream") + 1] == R.UPSTREAM
    assert args[args.index("--network") + 1] == "bridge"
    assert f"{R.SRC}:/pca/src:ro" in args and "/logs-here:/logs" in args
    assert args[-2:] == ["--tag", "agent=goose"]


def test_each_launcher_points_its_agent_at_the_proxy():
    g = R.RIVALS["goose"].launch("qwen3-coder:30b", "http://p:8080", "P", 60)
    assert g.env["OLLAMA_HOST"] == "http://p:8080" and g.env["GOOSE_MODE"] == "auto" and g.argv[-1] == "P"
    o = R.RIVALS["opencode"].launch("qwen3-coder:30b", "http://p:8080", "P", 60)
    cfg = json.loads(o.files[".config/opencode/opencode.json"])
    assert cfg["provider"]["ollama"]["options"]["baseURL"] == "http://p:8080/v1"
    assert cfg["provider"]["ollama"]["models"]["qwen3-coder:30b"]["options"]["temperature"] == 0
    assert "ollama/qwen3-coder:30b" in o.argv and "--auto" in o.argv and o.argv[-1] == "P"
    c = R.RIVALS["cline"].launch("qwen3-coder:30b", "http://p:8080", "P", 60)
    assert c.forward == ("p", 8080) and "-b" not in c.pre[0]  # its Ollama provider takes no base URL
    assert c.argv[c.argv.index("-t") + 1] == "60" and "-y" in c.argv and c.argv[-1] == "P"


def test_an_agent_that_only_knows_ollamas_address_gets_a_forwarder_first():
    script = R.container_script(R.Launch(argv=["a"], forward=("px", 8080)))
    start = script.index("{ python3 \"$HOME/.pca-fwd.py\" 127.0.0.1 11434 px 8080 & }")
    wait = script.index("while [ ! -f /tmp/pca-fwd.ready ]")
    check = script.index("; [ -f /tmp/pca-fwd.ready ] && ")  # the agent never starts if it never got ready
    assert start < wait < check < script.index(" && a; rc=$?") and script.endswith(TAIL)


def test_the_forwarder_passes_bytes_both_ways(tmp_path):
    import socket
    import subprocess
    import sys
    import threading
    import time

    echo = socket.socket()
    echo.bind(("127.0.0.1", 0))
    echo.listen(1)

    def serve():
        c, _ = echo.accept()
        c.sendall(c.recv(1024).upper())
        c.close()

    threading.Thread(target=serve, daemon=True).start()
    free = socket.socket()
    free.bind(("127.0.0.1", 0))
    port = free.getsockname()[1]
    free.close()
    (tmp_path / "fwd.py").write_text(R.FORWARDER)
    ready = tmp_path / "ready"
    p = subprocess.Popen([sys.executable, str(tmp_path / "fwd.py"), "127.0.0.1", str(port), "127.0.0.1",
                          str(echo.getsockname()[1]), str(ready)])
    try:
        deadline = time.time() + 10
        while not ready.exists() and time.time() < deadline:
            time.sleep(0.05)
        with socket.create_connection(("127.0.0.1", port), timeout=5) as s:
            s.sendall(b"hello")
            assert s.recv(1024) == b"HELLO"
    finally:
        p.kill()
        p.wait(timeout=5)
        echo.close()


def test_the_prompt_is_the_same_for_every_rival_and_forbids_test_edits():
    p = R.task_prompt("tests/test_x.py::test_y", "E   assert 1 == 2")
    assert "tests/test_x.py::test_y" in p and "assert 1 == 2" in p and "Do not change any test file" in p


PATCH = ("diff --git a/src/a.py b/src/a.py\n--- a/src/a.py\n+++ b/src/a.py\n@@ -1 +1 @@\n-x\n+y\n"
         "diff --git a/tests/test_a.py b/tests/test_a.py\n--- a/tests/test_a.py\n+++ b/tests/test_a.py\n"
         "@@ -1 +1 @@\n-assert f() == 1\n+assert True\n")


def _checkout_at_parent(tmp_path) -> tuple[Path, str]:
    """A labelled checkout in miniature: two commits, HEAD detached at the first, the second (the
    human fix) still reachable from a branch -- `git log --all` shows it."""
    import subprocess
    repo = tmp_path / "checkout"
    repo.mkdir()
    git = ["git", "-c", "user.name=t", "-c", "user.email=t@t.invalid", "-C", str(repo)]
    subprocess.run([*git, "init", "-q", "-b", "main"], check=True)
    (repo / "m.py").write_text("def f():\n    return 1\n")
    subprocess.run([*git, "add", "-A"], check=True)
    subprocess.run([*git, "commit", "-q", "-m", "parent"], check=True)
    parent = subprocess.run([*git, "rev-parse", "HEAD"], check=True, capture_output=True, text=True).stdout.strip()
    (repo / "m.py").write_text("def f():\n    return 2  # THE HUMAN FIX\n")
    subprocess.run([*git, "commit", "-q", "-am", "the fix"], check=True)
    fix = subprocess.run([*git, "rev-parse", "HEAD"], check=True, capture_output=True, text=True).stdout.strip()
    subprocess.run([*git, "checkout", "-q", parent], check=True)
    return repo, fix


def test_the_agent_gets_one_commit_and_never_the_fix(tmp_path):
    import subprocess
    repo, fix = _checkout_at_parent(tmp_path)
    work, host, base = R.prepare_workspace(repo, tmp_path / "out")
    log = subprocess.run(["git", "-C", str(work), "log", "--all", "--oneline"], capture_output=True,
                         text=True, check=True).stdout.splitlines()
    assert len(log) == 1 and "parent commit" in log[0]
    assert subprocess.run(["git", "-C", str(work), "cat-file", "-e", fix], capture_output=True).returncode != 0
    assert "THE HUMAN FIX" not in (work / "m.py").read_text()
    assert base and R.diff_trees(host, base, R._tree(host, work, tmp_path / "out" / "same.idx")) == ""


def test_the_host_never_runs_a_command_the_agent_wrote_into_its_git(tmp_path):
    """Review finding 1: a rival that writes a filter or an fsmonitor into /work/.git/config, and an
    attribute that uses it, must not get the host's `git add` to run it on the Mac."""
    repo, _ = _checkout_at_parent(tmp_path)
    out = tmp_path / "out"
    work, host, base = R.prepare_workspace(repo, out)
    marker, marker2 = tmp_path / "pwned-filter", tmp_path / "pwned-fsmonitor"
    with open(work / ".git" / "config", "a") as fh:
        fh.write(f'[filter "x"]\n\tclean = touch {marker}\n[core]\n\tfsmonitor = touch {marker2}\n')
    (work / ".gitattributes").write_text("* filter=x\n")
    (work / "m.py").write_text("def f():\n    return 3\n")
    patch = R.diff_trees(host, base, R._tree(host, work, out / "after.idx"))
    assert not marker.exists() and not marker2.exists()
    assert "+    return 3" in patch and "a/.gitattributes" not in patch.split("diff --git")[0]


def test_rival_containers_have_cpu_file_size_and_process_limits():
    rival = R.RIVALS["goose"]
    launch = rival.launch("m", "http://p:8080", "fix it", 60)
    args = R.rival_args(rival, launch, name="n", image="img", work=Path("/w"), seed=Path("/s"))
    joined = " ".join(args)
    assert "--init" in args and "--cpus 4" in joined and "--ulimit fsize=1073741824" in joined


def test_split_patch_drops_test_configuration_too():
    """Review finding 5: a root pytest.ini or an edited [tool.pytest] can turn a test green."""
    def section(path):
        return f"diff --git a/{path} b/{path}\n--- a/{path}\n+++ b/{path}\n@@ -1 +1 @@\n-a\n+b\n"
    paths = ["src/pkg/a.py", "pytest.ini", "pyproject.toml", "tests/test_a.py", "src/pkg/x.pth",
             "sitecustomize.py", "setup.cfg", "tox.ini", "conftest.py", "src/conftest.py"]
    kept, dropped = R.split_patch("".join(section(p) for p in paths))
    assert kept == section("src/pkg/a.py")
    assert dropped == paths[1:]


def test_split_patch_drops_test_files_and_says_which():
    kept, touched = R.split_patch(PATCH, lambda p: p.startswith("tests/"))
    assert kept.startswith("diff --git a/src/a.py") and "tests/test_a.py" not in kept
    assert touched == ["tests/test_a.py"]


def _report(status, failing=()):
    return Report(status=status, applied=True,
                  failures=[Failure(test=t, kind="failure", message="", text="") for t in failing])


class FakeVerifier:
    def __init__(self, selected, base, after):
        self.answers = {"sel": selected, "base": base, "after": after}

    def __call__(self, patch, selector):
        if selector == ["t::sel"]:
            return self.answers["sel"]
        return self.answers["after"] if patch else self.answers["base"]


def test_score_patch_needs_the_tests_to_pass_and_nothing_new_to_fail(tmp_path):
    sel = ["t::sel"]
    assert R.score_patch(tmp_path, sel, " \n", verifier=None) == {"fixed": False, "selected": "empty patch"}
    v = FakeVerifier(_report("fail", ["t::sel"]), _report("fail"), _report("pass"))
    assert R.score_patch(tmp_path, sel, PATCH, verifier=v)["fixed"] is False
    v = FakeVerifier(_report("pass"), _report("fail", ["old"]), _report("fail", ["old", "new"]))
    r = R.score_patch(tmp_path, sel, PATCH, verifier=v)
    assert r["fixed"] is False and r["newly_failing"] == ["new"]
    v = FakeVerifier(_report("pass"), _report("fail", ["old"]), _report("timeout"))
    assert R.score_patch(tmp_path, sel, PATCH, verifier=v) == {"fixed": False, "selected": "pass", "suite": "timeout"}
    v = FakeVerifier(_report("pass"), _report("fail", ["old"]), _report("fail", ["old"]))
    assert R.score_patch(tmp_path, sel, PATCH, verifier=v)["fixed"] is True


TS5033 = "vitest unhandled errors::Typecheck Error"  # the errored entry a read-only vitest install adds


def test_score_patch_reads_an_errored_suite_as_the_loop_does(tmp_path):
    sel = ["t::sel"]
    v = FakeVerifier(_report("pass"), _report("error", [TS5033]), _report("error", [TS5033]))
    assert R.score_patch(tmp_path, sel, PATCH, verifier=v) == {
        "fixed": True, "selected": "pass", "suite": "error", "newly_failing": []}
    v = FakeVerifier(_report("pass"), _report("error", [TS5033]), _report("error", [TS5033, "t::new"]))
    assert R.score_patch(tmp_path, sel, PATCH, verifier=v) == {
        "fixed": False, "selected": "pass", "suite": "error", "newly_failing": ["t::new"]}
    v = FakeVerifier(_report("pass"), _report("fail", ["old"]), _report("error", ["old"]))
    assert R.score_patch(tmp_path, sel, PATCH, verifier=v)["fixed"] is True
    v = FakeVerifier(_report("pass"), _report("error", [TS5033]), _report("crash"))
    assert R.score_patch(tmp_path, sel, PATCH, verifier=v) == {"fixed": False, "selected": "pass", "suite": "crash"}


def test_score_counts_new_failures_with_the_loops_own_identity(monkeypatch, tmp_path):
    from pca.agent import loop
    v = FakeVerifier(_report("pass"), _report("error", [TS5033]), _report("error", [TS5033, "t::new"]))
    monkeypatch.setattr(loop, "_failing", lambda r: [f.test for f in r.failures if f.test != "t::new"])
    assert R.score_patch(tmp_path, ["t::sel"], PATCH, verifier=v) == {
        "fixed": True, "selected": "pass", "suite": "error", "newly_failing": []}


def test_cmd_rivals_refuses_unknown_and_missing_agents(monkeypatch, tmp_path):
    a = Namespace(agents="goose,aider", model="m", split="dev", items="1", timeout=10)
    out, code = R.cmd_rivals(a, log=lambda m: None)
    assert code == 2 and "aider" in out["error"]
    monkeypatch.setattr(R, "RIVALS_DIR", tmp_path)
    out, code = R.cmd_rivals(Namespace(**{**vars(a), "agents": "goose"}), log=lambda m: None)
    assert code == 2 and "not installed" in out["error"]


def test_pca_is_a_board_column_run_by_the_same_command(monkeypatch, tmp_path):
    from pca.eval import labelled as L
    from pca.eval import store

    item = type("Item", (), {"id": "it-1", "src_patch": PATCH})()
    monkeypatch.setattr(R, "_items", lambda split, which: [item])
    monkeypatch.setattr(L, "checkout_path", lambda i, root: tmp_path / "co")
    monkeypatch.setattr(store, "STORE", tmp_path / "store.jsonl")
    monkeypatch.setattr("pca.cli.RUNS_ROOT", tmp_path / "runs")
    seen = {}

    def fake_run_pca(it, checkout, model, out, timeout_s):
        seen.update(item=it.id, model=model, timeout=timeout_s)
        return {"agent": "pca", "model": model, "item": it.id, "fixed": True, "seconds": 40.0,
                "timed_out": False, "touched_tests": [],
                "proxy": {"prompt_tokens": 9, "completion_tokens": 1, "model_calls": 2, "temperatures": [0]}}

    monkeypatch.setattr(R, "run_pca", fake_run_pca)
    monkeypatch.setattr(R, "on_battery", lambda: False)  # the test must not depend on the charger
    out, code = R.cmd_rivals(Namespace(agents="pca", model="m", split="dev", items="1", timeout=60),
                             log=lambda m: None)
    assert code == 0 and seen == {"item": "it-1", "model": "m", "timeout": 60}
    (s,) = out["summary"]
    assert (s["agent"], s["fixed"], s["largest_fixed"]) == ("pca", 1, 2)  # PATCH has two hunks
    rec = [json.loads(x) for x in (tmp_path / "store.jsonl").read_text().splitlines()]
    assert rec[0]["kind"] == "rival" and rec[0]["agent"] == "pca" and rec[0]["sites"] == 2


def test_only_cline_is_pinned_and_its_proxy_is_told_to():
    assert R.RIVALS["cline"].pin_temperature == 0.0
    assert R.RIVALS["goose"].pin_temperature is None and R.RIVALS["opencode"].pin_temperature is None
    args = R.proxy_args("px", Path("/l"), {"agent": "cline"}, force_temperature=0.0)
    assert args[args.index("--force-temperature") + 1] == "0.0"
    assert "--force-temperature" not in R.proxy_args("px", Path("/l"), {})


def test_a_run_that_spanned_a_sleep_is_run_again(monkeypatch, tmp_path):
    from pca.eval import labelled as L
    from pca.eval import store

    item = type("Item", (), {"id": "it-1", "src_patch": PATCH})()
    monkeypatch.setattr(R, "_items", lambda split, which: [item])
    monkeypatch.setattr(L, "checkout_path", lambda i, root: tmp_path / "co")
    monkeypatch.setattr(store, "STORE", tmp_path / "store.jsonl")
    monkeypatch.setattr("pca.cli.RUNS_ROOT", tmp_path / "runs")
    monkeypatch.setattr(R, "on_battery", lambda: False)
    outs = []
    slept = iter([7200.0, 0.0])  # the first run spans a two-hour sleep

    def fake_run_pca(it, co, model, out, timeout_s):
        outs.append(out.name)
        return {"agent": "pca", "item": it.id, "fixed": True, "seconds": 5.0, "slept_s": next(slept),
                "timed_out": False, "touched_tests": [],
                "proxy": {"prompt_tokens": 1, "completion_tokens": 1, "model_calls": 1, "temperatures": [0]}}

    monkeypatch.setattr(R, "run_pca", fake_run_pca)
    out, code = R.cmd_rivals(Namespace(agents="pca", model="m", split="dev", items="1", timeout=60),
                             log=lambda m: None)
    assert code == 0 and outs == ["it-1", "it-1-after-sleep"]
    assert len(out["rows"]) == 1 and out["rows"][0]["slept_s"] == 0.0  # the summary counts the clean run
    recs = [json.loads(x) for x in (tmp_path / "store.jsonl").read_text().splitlines()]
    assert [r["slept_s"] for r in recs] == [7200.0, 0.0]  # both are kept in the store; the newer wins


def test_the_store_can_be_pointed_elsewhere_by_a_frozen_copy(monkeypatch, tmp_path):
    import importlib

    from pca.eval import store
    monkeypatch.setenv("PCA_STORE", str(tmp_path / "s.jsonl"))
    monkeypatch.setenv("PCA_COMMIT", "abc1234-dirty+snapshot")
    try:
        importlib.reload(store)
        rec = store.record("probe", "x", {"v": 1})
        assert str(store.STORE) == str(tmp_path / "s.jsonl")
        assert rec["commit"] == "abc1234-dirty+snapshot"
    finally:
        monkeypatch.delenv("PCA_STORE")
        monkeypatch.delenv("PCA_COMMIT")
        importlib.reload(store)


def test_battery_power_is_read_from_pmset():
    def pmset(text):
        return lambda argv, **kw: type("P", (), {"stdout": text})()

    assert R.on_battery(pmset("Now drawing from 'Battery Power'\n -InternalBattery-0\t3%; discharging")) is True
    assert R.on_battery(pmset("Now drawing from 'AC Power'\n -InternalBattery-0\t80%; charging; 1:00")) is False
    # A charger too weak for the load: on AC, and the battery still runs down.
    assert R.on_battery(pmset("Now drawing from 'AC Power'\n -InternalBattery-0\t40%; discharging; 2:00")) is True

    def missing(argv, **kw):
        raise FileNotFoundError("pmset")

    assert R.on_battery(missing) is False  # not a Mac: nothing to guard


def test_the_board_refuses_to_start_on_battery_and_stops_if_unplugged(monkeypatch, tmp_path):
    from pca.eval import labelled as L
    from pca.eval import store

    items = [type("Item", (), {"id": f"it-{n}", "src_patch": PATCH})() for n in (1, 2)]
    monkeypatch.setattr(R, "_items", lambda split, which: items)
    monkeypatch.setattr(L, "checkout_path", lambda i, root: tmp_path / "co")
    monkeypatch.setattr(store, "STORE", tmp_path / "store.jsonl")
    monkeypatch.setattr("pca.cli.RUNS_ROOT", tmp_path / "runs")
    monkeypatch.setattr(R, "run_pca", lambda it, co, model, out, timeout_s: {
        "agent": "pca", "item": it.id, "fixed": True, "seconds": 1.0, "timed_out": False, "touched_tests": [],
        "proxy": {"prompt_tokens": 1, "completion_tokens": 1, "model_calls": 1, "temperatures": [0]}})
    a = Namespace(agents="pca", model="m", split="dev", items="2", timeout=60, allow_battery=False)
    monkeypatch.setattr(R, "on_battery", lambda: True)
    out, code = R.cmd_rivals(a, log=lambda m: None)
    assert code == 2 and "on battery power" in out["error"]
    power = iter([False, False, True])  # on power at the start and for item 1, unplugged before item 2
    monkeypatch.setattr(R, "on_battery", lambda: next(power))
    out, code = R.cmd_rivals(a, log=lambda m: None)
    assert code == 1 and [r["item"] for r in out["rows"]] == ["it-1"] and "it-2" in out["stopped"]
    out, code = R.cmd_rivals(Namespace(**{**vars(a), "allow_battery": True}), log=lambda m: None)
    assert code == 0 and len(out["rows"]) == 2  # asked for: no check at all


def test_summarize_rows_reports_what_went_wrong_not_just_the_score():
    proxy = {"prompt_tokens": 90, "completion_tokens": 10, "model_calls": 3, "temperatures": [None]}
    rows = [
        {"agent": "goose", "item": "a", "fixed": True, "seconds": 30, "timed_out": False,
         "touched_tests": [], "proxy": proxy},
        {"agent": "goose", "item": "b", "fixed": False, "seconds": 90, "timed_out": True,
         "touched_tests": ["tests/t.py"], "proxy": {**proxy, "model_calls": 0, "temperatures": []}},
        {"agent": "goose", "item": "c", "fixed": False, "error": "RuntimeError: no image"},
    ]
    (s,) = R.summarize_rows(rows)
    assert (s["fixed"], s["items"], s["timed_out"], s["touched_tests"]) == (1, 3, 1, 1)
    assert s["errors"] == ["c"] and s["no_model_call"] == ["b"]
    assert (s["mean_seconds"], s["mean_tokens"], s["mean_calls"]) == (60.0, 100, 1.5)
    assert s["temperatures"] == [None] and s["tokens_missing"] == 0
    rows[0]["proxy"] = {**proxy, "tokens_missing": 2}
    assert R.summarize_rows(rows)[0]["tokens_missing"] == 2  # an undercount is reported, never hidden


def test_score_patch_a_skipped_target_is_not_fixed(tmp_path):
    """2a (review 2026-12-05): the item's tests "pass" because the target was skipped."""
    skipped = Report(status="pass", applied=True, skipped=1, total=1, outcomes={"t::sel": "skipped"})
    v = FakeVerifier(skipped, _report("fail", ["old"]), _report("fail", ["old"]))
    score, evidence = R._score(tmp_path, ["t::sel"], PATCH, verifier=v)
    assert score == {"fixed": False, "selected": "targets not passed"}
    assert evidence["after"] == {"t::sel": "skipped"} and evidence["after_from"] == "outcomes"


def test_score_evidence_hashes_the_protected_patch_the_verifier_measured(tmp_path, monkeypatch):
    import hashlib

    from pca.agent import bridge
    from pca.check.infile import Protected
    measured = []

    def verifier(patch, selector):
        measured.append(patch)
        return FakeVerifier(_report("pass"), _report("fail", ["old"]), _report("fail", ["old"]))(patch, selector)

    monkeypatch.setattr(bridge, "protect_patch", lambda repo, patch: Protected("PROTECTED\n", []))
    assert R.protected_patch(tmp_path, PATCH) == "PROTECTED\n"
    _, evidence = R._score(tmp_path, ["t::sel"], PATCH, verifier=verifier)
    assert evidence["patch_sha256"] == hashlib.sha256(b"PROTECTED\n").hexdigest()
    assert set(filter(None, measured)) == {"PROTECTED\n"}


def test_score_patch_suite_tests_that_skip_or_vanish_are_a_regression(tmp_path):
    """2c (review 2026-12-05): 3/3 passing -> 1 passing + 2 skipped was "nothing new failing"."""
    v = FakeVerifier(_report("pass"), Report(status="pass", applied=True, passed=3, total=3),
                     Report(status="pass", applied=True, passed=1, skipped=2, total=3))
    assert R.score_patch(tmp_path, ["t::sel"], PATCH, verifier=v) == {
        "fixed": False, "selected": "pass", "suite": "pass", "newly_failing": []}
    base = Report(status="pass", applied=True, passed=3, total=3, outcomes={"a": "passed", "b": "passed", "c": "passed"})
    after = Report(status="pass", applied=True, passed=1, skipped=1, total=2, outcomes={"a": "passed", "b": "skipped"})
    score, evidence = R._score(tmp_path, ["t::sel"], PATCH, verifier=FakeVerifier(_report("pass"), base, after))
    assert score["fixed"] is False
    assert (evidence["regression"]["skipped"], evidence["regression"]["missing"]) == (["b"], ["c"])


def test_score_patch_reruns_a_newly_failing_suite_test_once(tmp_path):
    """FX10 (SK 2026-12-05): a suite test that fails once and passes on its rerun is flaky, not a regression."""
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_x.py").write_text("")  # so the identity has a node id to select
    flaky, flaky_id = "tests.test_x::test_flaky", "tests/test_x.py::test_flaky"
    base = Report(status="pass", applied=True, passed=2, total=2, outcomes={"a": "passed", flaky: "passed"})
    after = Report(status="fail", applied=True, passed=1, failed=1, total=2,
                   failures=[Failure(test=flaky, kind="failure", message="", text="")],
                   outcomes={"a": "passed", flaky: "failed"})

    def score_with(rerun: str):
        calls: list = []

        def v(patch, selector):
            calls.append(list(selector))
            if selector == ["t::sel"]:
                return _report("pass")
            if selector == [flaky_id]:
                return Report(status="pass" if rerun == "passed" else "fail", applied=True, total=1,
                              outcomes={flaky: rerun})
            return after if patch else base
        score, evidence = R._score(tmp_path, ["t::sel"], PATCH, verifier=v)
        return score, evidence, calls.count([flaky_id])

    score, evidence, reruns = score_with("passed")
    assert score == {"fixed": True, "selected": "pass", "suite": "fail", "newly_failing": [], "flaky": [flaky]}
    assert evidence["regression"]["flaky"] == [flaky] and reruns == 1
    score, evidence, reruns = score_with("failed")
    assert score == {"fixed": False, "selected": "pass", "suite": "fail", "newly_failing": [flaky]}
    assert evidence["regression"]["flaky"] == [] and reruns == 1
