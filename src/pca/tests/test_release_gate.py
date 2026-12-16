"""Phase 10 T4: the release gate's pure parts, its scripted model and its report. No uv, no Docker, no pca CLI."""

from __future__ import annotations

import importlib.util
import io
import json
import os
import stat
import subprocess
import sys
import types
import urllib.error
import urllib.request
import zipfile
from pathlib import Path

import pytest

from pca.agent.edits import parse_edits

SCRIPT = Path(__file__).resolve().parents[3] / "scripts" / "release_gate.py"
_spec = importlib.util.spec_from_file_location("release_gate", SCRIPT)
rg = importlib.util.module_from_spec(_spec)
sys.modules["release_gate"] = rg
_spec.loader.exec_module(rg)

DEPS = ["httpx>=0.27", "tree-sitter==0.26.1", "tree-sitter-python==0.25.0", "tree-sitter-javascript==0.25.0",
        "tree-sitter-typescript==0.23.2", "tree-sitter-rust==0.24.2"]
FENCE = "`" * 3
PROMPT = ("Fix the failing test.\n\n"
          f"[01] tests/test_calc.py:1-5 test_add  (the failing test)\n{FENCE}python\nfrom calc import add\n\n\n"
          f"def test_add():\n    assert add(2, 3) == 5\n{FENCE}\n\n"
          f"[02] calc.py:1-2 add  (called by the failing test)\n{FENCE}python\ndef add(a, b):\n    return a - b\n"
          f"{FENCE}\n\nAnswer with EDIT n and a fenced block.\n")
EXPECTED = f"EDIT 2\n{FENCE}python\ndef add(a, b):\n    return a + b\n{FENCE}\n"
NO_ADD = f"[01] tests/test_calc.py:1-5 test_add  (x)\n{FENCE}python\nassert 1\n{FENCE}\n"
SHOWN_AFTER = NO_ADD + "\nnote: def add( is not shown\n"
U, M, W = "http://127.0.0.1:40123", "pca-scripted", Path("/w/pca-0.0.0-py3-none-any.whl")  # W is never opened


def make_root(tmp_path: Path) -> Path:
    root = tmp_path / "root"
    for rel in rg.ASSETS:
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_bytes(f"# {rel}\n".encode())
    return root


def make_wheel(path: Path, root: Path, *, drop=(), links=(), modes=None, extra=(), requires=DEPS,
               version=None) -> Path:
    modes = {rg.RUNNER: 0o755} | (modes or {})
    with zipfile.ZipFile(path, "w") as zf:
        for rel in rg.ASSETS:
            if rel in drop:
                continue
            info = zipfile.ZipInfo(rg.ASSETS_IN_WHEEL + rel)
            kind = stat.S_IFLNK if rel in links else stat.S_IFREG
            info.external_attr = (kind | modes.get(rel, 0o644)) << 16
            zf.writestr(info, b"../../x" if rel in links else (root / rel).read_bytes())
        for rel in extra:
            info = zipfile.ZipInfo(rg.ASSETS_IN_WHEEL + rel)
            info.external_attr = (stat.S_IFREG | 0o644) << 16
            zf.writestr(info, b"TOKEN=x\n")
        zf.writestr("pca-0.0.0.dist-info/METADATA",
                    "Metadata-Version: 2.4\nName: pca\n" + (f"Version: {version}\n" if version else "")
                    + "".join(f"Requires-Dist: {d}\n" for d in requires))
        if version:
            zf.writestr("pca/_version.py", f'__version__ = "{version}"\n')
    return path


def git(repo: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True)


def the_plan(tmp_path: Path, **kw):
    args = {"online": False, "url": U, "model": M} | kw
    ver = args.pop("ver", "3.12")
    return rg.plan("uv", ver, tmp_path, W, **args)


def step(steps, name):
    return next(s for s in steps if s.name == name)


def has_pair(argv, flag, value):
    return any(argv[i] == flag and argv[i + 1] == value for i in range(len(argv) - 1))


def post(url, body):
    req = urllib.request.Request(url, data=json.dumps(body).encode(), method="POST")
    return urllib.request.urlopen(req, timeout=5)


def get(url):
    return urllib.request.urlopen(urllib.request.Request(url, method="GET"), timeout=5)


# ---- scripted answer


def test_scripted_answer_edits_the_span_holding_def_add():
    answer = rg.scripted_answer(PROMPT)
    assert answer == EXPECTED
    assert parse_edits(answer) == [(2, "def add(a, b):\n    return a + b")]


def test_scripted_answer_picks_the_label_not_the_position():
    answer = rg.scripted_answer(PROMPT.replace("[01]", "[07]").replace("[02]", "[03]"))
    assert answer.startswith("EDIT 3\n")


def test_scripted_answer_ignores_def_add_outside_a_span_block():
    assert rg.scripted_answer(SHOWN_AFTER) is None


def test_scripted_answer_without_def_add_is_none():
    assert rg.scripted_answer(NO_ADD) is None
    assert rg.scripted_answer("") is None


# ---- scripted server


def test_server_answers_chat_with_the_edit():
    server = rg.start_server()
    try:
        url = f"http://127.0.0.1:{server.server_address[1]}"
        body = {"model": "pca-scripted", "messages": [{"role": "user", "content": PROMPT}], "stream": False}
        with post(f"{url}/api/chat", body) as r:
            assert r.status == 200
            d = json.loads(r.read())
        assert d["message"]["content"] == EXPECTED
        assert d["done_reason"] == "stop"
        last = server.requests[-1]
        assert (last["method"], last["path"], last["status"]) == ("POST", "/api/chat", 200)
        assert rg.prompt_of(last["body"]) == PROMPT
    finally:
        server.shutdown()
        server.server_close()


def test_server_fails_visibly_without_def_add():
    server = rg.start_server()
    try:
        url = f"http://127.0.0.1:{server.server_address[1]}"
        body = {"model": "pca-scripted", "messages": [{"role": "user", "content": "no code here"}]}
        with pytest.raises(urllib.error.HTTPError) as ei:
            post(f"{url}/api/chat", body)
        assert ei.value.code == 500
        assert "def add(" in json.loads(ei.value.read())["error"]
        assert server.requests[-1]["status"] == 500
    finally:
        server.shutdown()
        server.server_close()


def test_server_serves_doctor_and_404s_the_rest():
    server = rg.start_server()
    try:
        url = f"http://127.0.0.1:{server.server_address[1]}"
        with get(f"{url}/api/version") as r:
            assert r.status == 200
            assert "version" in json.loads(r.read())
        with get(f"{url}/api/tags") as r:
            assert r.status == 200
            names = [m["name"] for m in json.loads(r.read())["models"]]
        assert "pca-scripted:latest" in names
        with pytest.raises(urllib.error.HTTPError) as e1:
            get(f"{url}/api/show")
        with pytest.raises(urllib.error.HTTPError) as e2:
            post(f"{url}/api/generate", {})
        with pytest.raises(urllib.error.HTTPError) as e3:
            post(f"{url}/api/chat", {"model": "other", "messages": []})
        assert [e.value.code for e in (e1, e2, e3)] == [404, 404, 404]
        assert [r["status"] for r in server.requests] == [200, 200, 404, 404, 404]
        assert [r["path"] for r in server.requests] == [
            "/api/version", "/api/tags", "/api/show", "/api/generate", "/api/chat"]
    finally:
        server.shutdown()
        server.server_close()


# ---- snapshot


def test_snapshot_ignores_git_and_tracks_changes(tmp_path):
    d = tmp_path / "d"
    (d / "sub").mkdir(parents=True)
    (d / ".git").mkdir()
    (d / ".git" / "HEAD").write_text("ref\n")
    (d / "a.py").write_text("a\n")
    (d / "sub" / "b.py").write_text("b\n")
    s1 = rg.snapshot(d)
    assert set(s1) == {"a.py", "sub/b.py"}
    (d / "a.py").write_text("changed\n")
    (d / "a.py").write_text("a\n")
    s2 = rg.snapshot(d)
    assert s2 == s1
    (d / "c.py").write_text("c\n")
    s3 = rg.snapshot(d)
    assert s3 != s1
    assert rg.changed(s1, s3) == ["c.py"]


def test_snapshot_of_an_empty_dir_is_empty(tmp_path):
    (tmp_path / "e").mkdir()
    assert rg.snapshot(tmp_path / "e") == {}


# ---- wheel problems


def test_wheel_problems_good_wheel(tmp_path):
    root = make_root(tmp_path)
    w = make_wheel(tmp_path / "w.whl", root)
    assert rg.wheel_problems(w, root, DEPS) == []


def test_wheel_problems_names_a_missing_recipe(tmp_path):
    root = make_root(tmp_path)
    w = make_wheel(tmp_path / "w.whl", root, drop=("docker/rust.Dockerfile",))
    problems = rg.wheel_problems(w, root, DEPS)
    assert len(problems) == 1
    assert "docker/rust.Dockerfile" in problems[0] and "missing" in problems[0]


def test_wheel_problems_names_a_link_entry(tmp_path):
    root = make_root(tmp_path)
    w = make_wheel(tmp_path / "w.whl", root, links=("docker/Dockerfile",))
    problems = rg.wheel_problems(w, root, DEPS)
    assert any("pca/_assets/docker/Dockerfile is a link entry" in p for p in problems)
    assert not any("differs" in p for p in problems)


def test_wheel_problems_names_the_runner_mode(tmp_path):
    root = make_root(tmp_path)
    w = make_wheel(tmp_path / "w.whl", root, modes={rg.RUNNER: 0o644})
    problems = rg.wheel_problems(w, root, DEPS)
    assert len(problems) == 1
    assert "0o644" in problems[0] and "0o755" in problems[0]


def test_wheel_problems_names_an_extra_asset(tmp_path):
    root = make_root(tmp_path)
    w = make_wheel(tmp_path / "w.whl", root, extra=("docker/local.env",))
    problems = rg.wheel_problems(w, root, DEPS)
    assert len(problems) == 1
    assert "docker/local.env" in problems[0]


def test_wheel_problems_names_changed_bytes_and_requires(tmp_path):
    root = make_root(tmp_path)
    w = make_wheel(tmp_path / "w.whl", root)
    (root / "docker/entrypoint.sh").write_bytes(b"changed\n")
    problems = rg.wheel_problems(w, root, DEPS)
    assert any("pca/_assets/docker/entrypoint.sh differs" in p for p in problems)
    root2 = make_root(tmp_path / "two")
    w2 = make_wheel(tmp_path / "w2.whl", root2, requires=DEPS[:-1])
    problems2 = rg.wheel_problems(w2, root2, DEPS)
    assert len(problems2) == 1 and problems2[0].startswith("Requires-Dist")


# ---- copying


def test_files_to_copy_tracked_and_untracked_never_ignored(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "-q")
    (repo / ".gitignore").write_text("*.log\n")
    (repo / "a.py").write_text("a\n")
    git(repo, "add", "-A")
    git(repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "x")
    (repo / "b.py").write_text("b\n")
    (repo / "c.log").write_text("c\n")
    assert rg.files_to_copy(repo) == [".gitignore", "a.py", "b.py"]


def test_copy_tree_keeps_links_as_links(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "a.py").write_text("a\n")
    os.symlink("a.py", repo / "l.py")
    dst = tmp_path / "dst"
    assert rg.copy_tree(repo, dst, ["a.py", "l.py"]) == 2
    assert (dst / "l.py").is_symlink()
    assert os.readlink(dst / "l.py") == "a.py"


# ---- plan


def test_plan_offline_by_default_online_never(tmp_path):
    for online in (False, True):
        argvs = [rg.build_argv("uv", tmp_path / "c", tmp_path / "d", online=online)]
        argvs += [s.argv for s in the_plan(tmp_path, online=online)]
        uv_argvs = [a for a in argvs if a[0] == "uv"]
        assert len(uv_argvs) == 4
        assert all(("--offline" in a) is (not online) for a in uv_argvs)


def test_plan_installs_into_the_venv_and_runs_its_pca(tmp_path):
    steps = the_plan(tmp_path, ver="3.14")
    venv = tmp_path / "venv-3.14"
    assert has_pair(step(steps, "install").argv, "--python", str(venv / "bin" / "python"))
    for name in rg.PCA_STEPS:
        assert step(steps, name).argv[0] == str(venv / "bin" / "pca")
    env = step(steps, "tool-install").env
    assert env["UV_TOOL_DIR"].startswith(str(tmp_path))
    assert env["UV_TOOL_BIN_DIR"].startswith(str(tmp_path))
    assert [s.name for s in steps] == ["venv", "install", "tool-install", "tool-help", "help", "import",
                                       "dist-version", "version", "doctor-build", "doctor", "fix",
                                       "promote", "revert"]


def test_decoy_pca_on_path_is_never_run(tmp_path):
    vbin = tmp_path / "venv-3.12" / "bin"
    vbin.mkdir(parents=True)
    (vbin / "pca").write_text("#!/bin/sh\necho venv-pca\n")
    (vbin / "pca").chmod(0o755)
    decoy = tmp_path / "decoy"
    decoy.mkdir()
    (decoy / "pca").write_text('#!/bin/sh\ntouch "$0.ran"\necho decoy\n')
    (decoy / "pca").chmod(0o755)
    env = rg.clean_env({**os.environ, "PATH": f"{decoy}:{os.environ['PATH']}", "PYTHONPATH": "x",
                        "VIRTUAL_ENV": "y", "PCA_MODEL": "z"}, tmp_path)
    cp = rg.run_cmd(step(the_plan(tmp_path), "help").argv, env, tmp_path, 30)
    assert cp.stdout == "venv-pca\n"
    assert not (decoy / "pca.ran").exists()
    for k in ("PYTHONPATH", "VIRTUAL_ENV", "PCA_MODEL"):
        assert k not in env
    assert env["PCA_RUNS"] == str(tmp_path / "runs")


def test_doctor_and_fix_carry_the_scripted_endpoint(tmp_path):
    url, model = rg.endpoint(None, 40123)
    assert url == "http://127.0.0.1:40123"
    assert model == "pca-scripted"
    steps = the_plan(tmp_path, url=url, model=model)
    for name in ("doctor-build", "doctor", "fix"):
        argv = step(steps, name).argv
        assert has_pair(argv, "--url", url)
        assert has_pair(argv, "--model", "pca-scripted")
    names = [s.name for s in steps]
    assert names.index("doctor-build") < names.index("doctor")
    assert "--build" in step(steps, "doctor-build").argv
    assert "--build" not in step(steps, "doctor").argv


def test_live_model_carries_its_name(tmp_path):
    url, model = rg.endpoint("qwen3-coder:30b", None)
    assert (url, model) == ("http://127.0.0.1:11434", "qwen3-coder:30b")
    steps = the_plan(tmp_path, url=url, model=model)
    for name in ("doctor-build", "doctor", "fix"):
        assert has_pair(step(steps, name).argv, "--model", "qwen3-coder:30b")


def test_promote_and_revert_carry_the_run_from_fix_json(tmp_path):
    sample = {"command": "fix", "status": "fixed", "run_dir": "/r/runs/fx-1",
              "final_diff": "/r/runs/fx-1/final.diff"}
    run = rg.run_id(sample)
    assert run == "/r/runs/fx-1"
    steps = the_plan(tmp_path, run=run)
    pca = str(tmp_path / "venv-3.12" / "bin" / "pca")
    assert step(steps, "promote").argv == [pca, "promote", run, "--json"]
    assert step(steps, "revert").argv == [pca, "revert", run, "--json"]


def test_run_id_prefers_the_folder_that_holds_the_diff():
    assert rg.run_id({"run_dir": "/r/a", "final_diff": "/r/a/plan/final.diff"}) == "/r/a/plan"
    assert rg.run_id({"run_dir": "/r/b"}) == "/r/b"
    with pytest.raises(ValueError):
        rg.run_id({"status": "fixed"})


def test_make_fixture_fails_add_and_commits(tmp_path):
    fx = tmp_path / "fx"
    rg.make_fixture(fx, "git")
    assert (fx / "calc.py").read_text() == rg.CALC
    assert (fx / "tests" / "test_calc.py").read_text() == rg.TEST_CALC
    out = subprocess.run(["git", "-C", str(fx), "status", "--porcelain"], check=True,
                         capture_output=True, text=True).stdout
    assert out == ""
    assert set(rg.snapshot(fx)) == {"calc.py", "tests/test_calc.py"}


def test_checkout_stamp_matches_base_stamp():
    from pca.agent import env

    stamp = rg.checkout_stamp(rg.ROOT)
    assert stamp == env.base_stamp(rg.ROOT)
    assert len(stamp) == 16 and all(c in "0123456789abcdef" for c in stamp)


# ---- report


@pytest.fixture
def fake_gate(monkeypatch):
    seen = {}

    def gate(args, tools, tmp, report, emit):
        seen["tmp"] = tmp
        rg.record(report, "build", "copy", lambda: (True, "3 files"), emit)
        rg.record(report, "3.12", "venv", lambda: (True, "exit 0"), emit)
        rg.record(report, "3.12", "install", lambda: (False, "exit 1: boom"), emit)

    monkeypatch.setattr(rg, "find_tools", lambda: {"uv": "uv", "git": "git", "docker": "docker"})
    monkeypatch.setattr(rg, "run_gate", gate)
    return seen


def test_record_and_json_report_on_a_failing_step(fake_gate):
    buf = io.StringIO()
    assert rg.main(["--json"], out=buf) == 1
    assert buf.getvalue().count("\n") == 1
    d = json.loads(buf.getvalue())
    assert d["ok"] is False
    assert d["failed"] == {"python": "3.12", "step": "install"}
    assert d["build"]["steps"][0]["name"] == "copy"
    assert d["pythons"][0]["python"] == "3.12"
    steps = d["pythons"][0]["steps"]
    assert [s["name"] for s in steps] == ["venv", "install"]
    assert all(isinstance(s["seconds"], float) for s in steps)
    assert steps[-1]["ok"] is False and steps[-1]["evidence"] == "exit 1: boom"
    assert not fake_gate["tmp"].exists()


def test_text_mode_prints_one_line_per_step(fake_gate):
    buf = io.StringIO()
    assert rg.main([], out=buf) == 1
    lines = buf.getvalue().splitlines()
    assert lines[0].startswith("PASS  build  copy  ")
    assert lines[1].startswith("PASS  3.12  venv  ")
    assert lines[2].startswith("FAIL  3.12  install  ")
    assert lines[-1] == "release gate: FAILED at 3.12 install"


def test_record_turns_an_exception_into_a_failure():
    report = rg.new_report()

    def fn():
        raise subprocess.TimeoutExpired(["pca"], 900)

    with pytest.raises(rg.StepFailed):
        rg.record(report, "3.14", "fix", fn, print)
    s = report["pythons"][0]["steps"][0]
    assert s["ok"] is False
    assert s["evidence"].startswith("TimeoutExpired")


def test_missing_tool_exits_2(monkeypatch):
    monkeypatch.setattr(rg.shutil, "which", lambda name: None if name == "docker" else f"/bin/{name}")
    buf = io.StringIO()
    assert rg.main(["--json"], out=buf) == 2
    d = json.loads(buf.getvalue())
    assert d["ok"] is False and "docker" in d["error"]


def test_bad_python_version_exits_2():
    with pytest.raises(SystemExit) as ei:
        rg.main(["--python", "three"], out=io.StringIO())
    assert ei.value.code == 2


# ---- the version (H4, review C1)


def test_wheel_problems_checks_the_version_when_given(tmp_path):
    root = make_root(tmp_path)
    good = make_wheel(tmp_path / "pca-0.10.0-py3-none-any.whl", root, version="0.10.0")
    assert rg.wheel_problems(good, root, DEPS, "0.10.0") == []
    assert rg.wheel_problems(good, root, DEPS) == []  # without a version: as before
    stale = make_wheel(tmp_path / "pca-0.0.0-py3-none-any.whl", root, version="0.0.0")
    problems = rg.wheel_problems(stale, root, DEPS, "0.10.0")
    assert "wheel pca-0.0.0-py3-none-any.whl is not version 0.10.0" in problems
    assert "METADATA does not say Version: 0.10.0" in problems
    assert "pca/_version.py does not say 0.10.0" in problems


def test_the_placeholder_version_is_refused(tmp_path):
    root = make_root(tmp_path)
    w = make_wheel(tmp_path / "pca-0.0.0-py3-none-any.whl", root, version="0.0.0")
    assert rg.wheel_problems(w, root, DEPS, "0.0.0") == ["version 0.0.0 is the placeholder, not a release"]


def test_project_version_reads_the_one_source():
    assert rg.project_version(SCRIPT.parents[1]) == "0.10.0"

# ---- the installed version (H4, design review D23)

V = rg.project_version(rg.ROOT)


def _installed_gate(tmp_path, monkeypatch, *, dist=V, cli=V, doctor=V):
    """_run_python for 3.12 through a fake run_cmd: every step answers as an installed pca of version V
    would, except the three versions given; `fix` exits 1, so the run stops there. Returns the report."""
    venv, stamp = tmp_path / "venv-3.12", "0" * 16
    names = {tuple(s.argv): s.name for s in rg.plan("uv", "3.12", tmp_path, W, online=False, url=U, model=M)}
    checks = [{"name": "pca", "ok": True, "data": {"mode": "installed", "version": doctor}},
              {"name": "assets", "ok": True, "data": {"stamp": stamp}}]
    out = {"help": "usage: pca [-h]\n",
           "import": f"3.12.7\n{venv}/lib/python3.12/site-packages/pca/__init__.py\n",
           "dist-version": f"{dist}\n", "version": f"pca {cli} (commit unknown)\n",
           "doctor-build": json.dumps({"ok": True, "checks": checks}),
           "doctor": json.dumps({"ok": True, "checks": checks})}

    def fake_run_cmd(argv, env, cwd, timeout):
        name = names[tuple(argv)]
        if name == "venv":
            (venv / "bin").mkdir(parents=True)
            (venv / "bin" / "python").write_text("")
        elif name == "install":
            (venv / "bin" / "pca").write_text("")
        elif name == "fix":
            return subprocess.CompletedProcess(argv, 1, "", "the fake stops here")
        return subprocess.CompletedProcess(argv, 0, out.get(name, ""), "")

    monkeypatch.setattr(rg, "run_cmd", fake_run_cmd)
    monkeypatch.setattr(rg, "make_fixture", lambda path, git: None)
    report = rg.new_report()
    report["stamp"]["checkout"] = stamp
    with pytest.raises(rg.StepFailed):
        rg._run_python(types.SimpleNamespace(online=False), "uv", "git", "3.12", tmp_path, W, U, M, {}, None,
                       report, lambda line: None)
    return report


@pytest.mark.parametrize(("step_name", "kw"), [("dist-version", {"dist": "0.0.0"}),
                                               ("version", {"cli": "9.9.9"}),
                                               ("doctor", {"doctor": "9.9.9"})])
def test_the_gate_fails_when_the_installed_package_names_another_version(tmp_path, monkeypatch, step_name, kw):
    report = _installed_gate(tmp_path, monkeypatch, **kw)
    assert report["failed"] == {"python": "3.12", "step": step_name}
    last = report["pythons"][0]["steps"][-1]
    assert last["name"] == step_name and next(iter(kw.values())) in last["evidence"]


def test_the_gate_passes_the_version_checks_when_all_three_agree(tmp_path, monkeypatch):
    report = _installed_gate(tmp_path, monkeypatch)
    assert report["failed"] == {"python": "3.12", "step": "fix"}  # where the fake stops the run
    ok = {s["name"]: s["ok"] for s in report["pythons"][0]["steps"]}
    assert ok["dist-version"] is ok["version"] is ok["doctor"] is True
