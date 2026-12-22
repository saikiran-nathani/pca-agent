from __future__ import annotations

import contextlib
import hashlib
import json
import os
import subprocess
import sys
import time
import types
from pathlib import Path

import pytest

import pca.hooks
from pca.agent import snapshot
from pca.context import packet
from pca.hooks import claude, state

SRC = Path(__file__).resolve().parents[3]  # .../src
SID = "sess-a"
ALL = {"inject", "dedup", "mask", "verify"}
OK_READ = {
    "type": "text",
    "file": {"filePath": "x", "content": "x", "numLines": 1, "startLine": 1, "totalLines": 1},
}


@pytest.fixture(autouse=True)
def root(tmp_path, monkeypatch):
    r = tmp_path / "state"
    monkeypatch.setenv("PCA_HOOK_STATE", str(r))
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    for k in ("PCA_HOOKS", "PCA_HOOK_BUDGET", "PCA_HOOK_FAILURE"):
        monkeypatch.delenv(k, raising=False)
    return r


def _env():
    return {**os.environ, "PYTHONPATH": os.pathsep.join([str(SRC), os.environ.get("PYTHONPATH", "")])}


def run_hook(event, payload, agent="claude", raw=None):
    data = raw if raw is not None else json.dumps(payload)
    return subprocess.run(
        [sys.executable, "-m", "pca.hooks", agent, event],
        input=data,
        capture_output=True,
        text=True,
        env=_env(),
        timeout=60,
    )


def events(root, sid=SID):
    return [json.loads(x) for x in (root / sid / "events.jsonl").read_text().splitlines()]


def _base(sid, cwd, name):
    return {"session_id": sid, "transcript_path": "/dev/null", "cwd": str(cwd), "hook_event_name": name}


def pre_read(path, tid, *, cwd, sid=SID, offset=None, limit=None):
    ti = {"file_path": str(path)}
    if offset is not None:
        ti["offset"] = offset
    if limit is not None:
        ti["limit"] = limit
    return {
        **_base(sid, cwd, "PreToolUse"),
        "tool_name": "Read",
        "tool_input": ti,
        "tool_use_id": tid,
    }


def post(tool, tool_input, tool_response, tid, *, cwd, sid=SID):
    return {
        **_base(sid, cwd, "PostToolUse"),
        "tool_name": tool,
        "tool_input": tool_input,
        "tool_response": tool_response,
        "tool_use_id": tid,
    }


def prompt(text, *, cwd, sid=SID):
    return {**_base(sid, cwd, "UserPromptSubmit"), "prompt": text}


def stop(*, cwd, sid=SID, active=False):
    return {**_base(sid, cwd, "Stop"), "stop_hook_active": active}


def make_repo(root: Path, *, git: bool = False) -> Path:
    files = {
        "pkg/__init__.py": "",
        "pkg/m.py": "def add(a, b):\n    return a - b\n",
        "tests/test_m.py": "from pkg.m import add\n\n\ndef test_x():\n    assert add(1, 2) == 3\n",
    }
    for rel, src in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(src)
    if git:
        for cmd in (
            ["git", "init", "-q"],
            ["git", "add", "-A"],
            [
                "git",
                "-c",
                "user.name=t",
                "-c",
                "user.email=t@example.invalid",
                "-c",
                "commit.gpgsign=false",
                "commit",
                "-qm",
                "init",
            ],
        ):
            subprocess.run(cmd, cwd=root, check=True, capture_output=True, timeout=30)
    return root


def pytest_output(n_fail, pad=0, long=False):
    lines = ["=" * 29 + " test session starts " + "=" * 30, f"collected {n_fail + 3} items", ""]
    lines.append("=" * 35 + " FAILURES " + "=" * 35)
    for i in range(n_fail):
        a, b = (f"'{'a' * 300}{i}'", f"'{'b' * 300}{i}'") if long else (i - 2, i + 2)
        lines += [
            "_" * 33 + f" test_x{i} " + "_" * 33,
            "",
            f"    def test_x{i}():",
            f">       assert add({i}, 2) == {i + 2}",
            f"E       assert {a} == {b}",
            "",
            "tests/test_m.py:7: AssertionError",
        ]
        lines += [f"# noise line {j} " + "x" * 60 for j in range(pad)]
    lines.append("=" * 20 + " short test summary info " + "=" * 20)
    lines += [f"FAILED tests/test_m.py::test_x{i} - boom" for i in range(n_fail)]
    lines.append(f"{'=' * 25} {n_fail} failed, 3 passed in 0.12s {'=' * 25}")
    return "\n".join(lines) + "\n"


def fake_verify(monkeypatch, result):
    calls = []
    mod = types.ModuleType("pca.hooks.verify")

    def on_stop(payload, state_dir, *, verifier_factory=None):
        calls.append((payload, Path(state_dir)))
        return result

    mod.on_stop = on_stop
    monkeypatch.setitem(sys.modules, "pca.hooks.verify", mod)
    monkeypatch.setattr(pca.hooks, "verify", mod, raising=False)
    return calls


def commit_read(f, tmp_path, tid="r1", sid=SID):
    a = claude.handle("PreToolUse", pre_read(f, tid, cwd=tmp_path, sid=sid))
    b = claude.handle(
        "PostToolUse", post("Read", {"file_path": str(f)}, OK_READ, tid, cwd=tmp_path, sid=sid)
    )
    return a, b


@pytest.fixture
def f(tmp_path):
    p = tmp_path / "f.txt"
    p.write_bytes(b"abc\n")
    return p


def test_dedup_denies_second_read_of_unchanged_file(tmp_path, f):
    assert claude.handle("UserPromptSubmit", prompt("hello", cwd=tmp_path)) is None
    a, b = commit_read(f, tmp_path)
    assert a is None
    assert b is None
    sha = hashlib.sha256(b"abc\n").hexdigest()
    out = claude.handle("PreToolUse", pre_read(f, "r2", cwd=tmp_path))
    assert out == {
        "hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "deny",
            "permissionDecisionReason": (
                f"unchanged since your read at turn 1 (sha {sha[:12]}); its content is already above"
            ),
        }
    }


def test_dedup_allows_after_edit_hook(tmp_path, root, f):
    claude.handle("UserPromptSubmit", prompt("hello", cwd=tmp_path))
    commit_read(f, tmp_path)
    assert claude.handle("PostToolUse", post("Edit", {"file_path": str(f)}, {}, "e1", cwd=tmp_path)) is None
    assert claude.handle("PreToolUse", pre_read(f, "r3", cwd=tmp_path)) is None
    ev = events(root)
    assert ev[-1]["decision"] == "allow"
    inv = [e for e in ev if e["decision"] == "invalidate"]
    assert len(inv) == 1
    assert inv[0]["dropped"] == 1


def test_dedup_allows_after_content_change(tmp_path, f):
    commit_read(f, tmp_path)
    f.write_bytes(b"abd\n")
    assert claude.handle("PreToolUse", pre_read(f, "r2", cwd=tmp_path)) is None


def test_dedup_different_offset_allows(tmp_path, f):
    commit_read(f, tmp_path)
    assert claude.handle("PreToolUse", pre_read(f, "r2", cwd=tmp_path, offset=10, limit=5)) is None


def test_failed_first_read_allows_retry(tmp_path, root, f):
    assert claude.handle("PreToolUse", pre_read(f, "r1", cwd=tmp_path)) is None
    bad = {"is_error": True, "error": "File does not exist."}
    claude.handle("PostToolUse", post("Read", {"file_path": str(f)}, bad, "r1", cwd=tmp_path))
    assert claude.handle("PreToolUse", pre_read(f, "r2", cwd=tmp_path)) is None
    assert claude.handle("PreToolUse", pre_read(f, "r3", cwd=tmp_path)) is None
    assert claude.handle("PreToolUse", pre_read(f, "r4", cwd=tmp_path)) is None
    ev = events(root)
    posts = [e for e in ev if e["event"] == "PostToolUse"]
    assert posts[0]["decision"] == "drop"
    assert json.loads((root / SID / "state.json").read_text())["reads"] == {}


@pytest.mark.parametrize(
    ("resp", "expected"),
    [
        (OK_READ, True),
        ("text", True),
        ({}, False),
        ({"error": "x"}, False),
        ("<tool_use_error>no</tool_use_error>", False),
        (None, False),
        ([{"type": "text"}], True),
    ],
)
def test_read_ok_shapes(resp, expected):
    assert claude.read_ok(resp) is expected


def test_missing_file_allows_and_records_nothing(tmp_path, root):
    assert claude.handle("PreToolUse", pre_read(tmp_path / "nope.py", "r1", cwd=tmp_path)) is None
    assert events(root)[-1]["reason"] == "not a readable file"
    assert state.SessionState.for_session(SID).load()["pending"] == {}


def test_two_sessions_sharing_root_have_separate_state(tmp_path, root, f):
    commit_read(f, tmp_path, sid="sess-a")
    assert claude.handle("PreToolUse", pre_read(f, "r9", cwd=tmp_path, sid="sess-b")) is None
    assert (root / "sess-a" / "state.json").exists()
    assert (root / "sess-b" / "state.json").exists()
    assert json.loads((root / "sess-b" / "state.json").read_text())["reads"] == {}


def test_overlapping_post_reads_all_commit(tmp_path, root):
    files = []
    for i in range(12):
        p = tmp_path / f"g{i}.txt"
        p.write_bytes(f"content {i}\n".encode())
        files.append(p)
    for i, p in enumerate(files):
        assert claude.handle("PreToolUse", pre_read(p, f"t{i}", cwd=tmp_path)) is None
        pf = tmp_path / f"p{i}.json"
        pf.write_text(
            json.dumps(post("Read", {"file_path": str(p)}, OK_READ, f"t{i}", cwd=tmp_path))
        )
    cmd = [sys.executable, "-m", "pca.hooks", "claude", "PostToolUse"]
    with contextlib.ExitStack() as stack:
        procs = []
        for i in range(12):
            fh = stack.enter_context(open(tmp_path / f"p{i}.json"))
            procs.append(subprocess.Popen(cmd, stdin=fh, env=_env(), stdout=subprocess.DEVNULL))
        for pr in procs:
            assert pr.wait(timeout=60) == 0
    data = json.loads((root / SID / "state.json").read_text())
    assert len(data["reads"]) == 12
    assert data["pending"] == {}


def test_bad_session_id_never_escapes_root(tmp_path, root, f):
    r = run_hook("PreToolUse", pre_read(f, "r1", cwd=tmp_path, sid="../x"))
    assert r.returncode == 0
    assert r.stdout == ""
    last = json.loads((root / "_errors.jsonl").read_text().splitlines()[-1])
    assert last["decision"] == "error"
    assert last["error"].startswith("ValueError")
    assert not (root.parent / "x").exists()


def test_mask_replaces_pytest_output_and_logs_raw(tmp_path, root):
    out_text = pytest_output(1, pad=30)
    resp = {"stdout": out_text, "stderr": "", "interrupted": False, "isImage": False}
    out = claude.handle(
        "PostToolUse", post("Bash", {"command": "uv run pytest -q"}, resp, "toolu_01", cwd=tmp_path)
    )
    upd = out["hookSpecificOutput"]["updatedToolOutput"]
    log = root / SID / "logs" / "toolu_01.log"
    assert upd["stdout"].startswith("pytest: 1 failed, 3 passed")
    assert upd["stdout"].endswith("\nfull log: " + str(log))
    assert upd["stderr"] == ""
    assert upd["interrupted"] is False
    assert upd["isImage"] is False
    assert log.read_bytes() == out_text.encode("utf-8")


def test_mask_cap_with_long_state_path(tmp_path, monkeypatch):
    k = max(1, 200 - len(str(tmp_path)))
    big = tmp_path / ("s" * k)
    assert len(str(big)) >= 200
    monkeypatch.setenv("PCA_HOOK_STATE", str(big))
    raw = pytest_output(30, pad=20, long=True)
    assert len(raw) > 40000
    resp = {"stdout": raw, "stderr": "", "interrupted": False, "isImage": False}
    out = claude.handle(
        "PostToolUse", post("Bash", {"command": "pytest"}, resp, "toolu_02", cwd=tmp_path)
    )
    new = out["hookSpecificOutput"]["updatedToolOutput"]["stdout"]
    assert len(new) <= 1600
    head, _, logp = new.rpartition("\nfull log: ")
    assert head.strip()
    assert Path(logp).read_bytes() == raw.encode()


def test_mask_joins_stderr_into_the_log(tmp_path, root):
    out_text = pytest_output(1, pad=30)[:-1]
    resp = {"stdout": out_text, "stderr": "warn\n", "interrupted": False, "isImage": False}
    out = claude.handle(
        "PostToolUse", post("Bash", {"command": "pytest"}, resp, "toolu_03", cwd=tmp_path)
    )
    assert out is not None
    log = root / SID / "logs" / "toolu_03.log"
    assert log.read_bytes() == (out_text + "\n" + "warn\n").encode()


def test_mask_skips_non_test_command(tmp_path, root):
    resp = {"stdout": pytest_output(30, pad=20), "stderr": "", "interrupted": False, "isImage": False}
    out = claude.handle("PostToolUse", post("Bash", {"command": "ls -la"}, resp, "b1", cwd=tmp_path))
    assert out is None
    e = events(root)[-1]
    assert e["decision"] == "skip"
    assert e["reason"] == "not a test command"
    assert not (root / SID / "logs").exists()


def test_mask_skips_passing_and_short_output(tmp_path, root):
    resp = {"stdout": "3 passed in 0.1s\n", "stderr": "", "interrupted": False, "isImage": False}
    out = claude.handle("PostToolUse", post("Bash", {"command": "pytest"}, resp, "b1", cwd=tmp_path))
    assert out is None
    assert events(root)[-1]["reason"] == "no record"


@pytest.mark.parametrize(
    "cmd",
    [
        "pytest -q",
        "python -m pytest tests",
        "python3.12 -m pytest",
        "uv run pytest",
        "uv run python -m pytest -x",
        "tox -e py312",
        "cd a && pytest",
        ".venv/bin/pytest",
    ],
)
def test_is_test_command_yes(cmd):
    assert claude.is_test_command(cmd) is True


@pytest.mark.parametrize("cmd", ["ls", "pip install pytest-cov", "cat pytest.ini", "echo hi"])
def test_is_test_command_no(cmd):
    assert claude.is_test_command(cmd) is False


def test_inject_first_prompt_only(tmp_path, root):
    repo = make_repo(tmp_path / "repo", git=True)
    p = prompt("fix tests/test_m.py::test_x please", cwd=repo)
    first = claude.handle("UserPromptSubmit", p)
    ctx = first["hookSpecificOutput"]["additionalContext"]
    assert first["hookSpecificOutput"]["hookEventName"] == "UserPromptSubmit"
    assert "[s1]" in ctx
    assert "pca-ctx:1:" in ctx
    assert "tests/test_m.py::test_x" in ctx
    assert len(ctx) <= 9000
    assert claude.handle("UserPromptSubmit", p) is None
    assert [e["decision"] for e in events(root)] == ["inject", "skip"]


def test_inject_off_gives_nothing(tmp_path, root, monkeypatch):
    monkeypatch.setenv("PCA_HOOKS", "dedup,mask")
    repo = make_repo(tmp_path / "repo", git=True)
    assert claude.handle("UserPromptSubmit", prompt("fix tests/test_m.py::test_x", cwd=repo)) is None
    assert not (root / SID / "selector.json").exists()
    assert not (root / SID / "start.json").exists()


def test_verify_only_records_selector_and_start(tmp_path, root, monkeypatch):
    monkeypatch.setenv("PCA_HOOKS", "verify")

    def boom(*a, **k):
        raise AssertionError("build_packet must not run")

    monkeypatch.setattr(packet, "build_packet", boom)
    repo = make_repo(tmp_path / "repo", git=True)
    p = prompt("see tests/test_m.py::test_x and tests/test_m.py::test_x", cwd=repo)
    assert claude.handle("UserPromptSubmit", p) is None
    assert json.loads((root / SID / "selector.json").read_text()) == {
        "selector": ["tests/test_m.py::test_x"]
    }
    start = json.loads((root / SID / "start.json").read_text())
    assert start == snapshot.source_hashes(str(repo.resolve()))
    assert "pkg/m.py" in start
    assert events(root)[-1]["decision"] == "selector"


def test_start_json_written_once_even_without_ids(tmp_path, root, monkeypatch):
    monkeypatch.setenv("PCA_HOOKS", "verify")
    repo = make_repo(tmp_path / "repo", git=True)
    claude.handle("UserPromptSubmit", prompt("hello", cwd=repo))
    sp = root / SID / "start.json"
    assert sp.exists()
    assert not (root / SID / "selector.json").exists()
    before = sp.read_bytes()
    (repo / "pkg" / "m.py").write_text("def add(a, b):\n    return a + b\n")
    claude.handle("UserPromptSubmit", prompt("tests/test_m.py::test_x", cwd=repo))
    assert sp.read_bytes() == before
    assert not (root / SID / "selector.json").exists()


def test_start_json_null_when_no_language(tmp_path, root, monkeypatch):
    monkeypatch.setenv("PCA_HOOKS", "verify")
    monkeypatch.setattr(snapshot, "source_hashes", lambda repo: None)
    claude.handle("UserPromptSubmit", prompt("hello", cwd=tmp_path))
    assert (root / SID / "start.json").read_text() == "null"


def test_selector_is_repo_root_relative_from_a_subdir(tmp_path, root, monkeypatch):
    monkeypatch.setenv("PCA_HOOKS", "verify")
    repo = make_repo(tmp_path / "repo", git=True)
    claude.handle("UserPromptSubmit", prompt("test_m.py::test_x", cwd=repo / "tests"))
    assert json.loads((root / SID / "selector.json").read_text()) == {
        "selector": ["tests/test_m.py::test_x"]
    }


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("fix tests/test_m.py::test_x.", ["tests/test_m.py::test_x"]),
        ("`tests/t.py::TestK::test_s[1-2]`", ["tests/t.py::TestK::test_s[1-2]"]),
        ("a.py::t a.py::t b.py::u", ["a.py::t", "b.py::u"]),
        ("/r/tests/t.py::test_a", ["tests/t.py::test_a"]),
        ("/elsewhere/t.py::test_a", []),
        ("tests/test_m.py", []),
        ("", []),
    ],
)
def test_find_nodeids(text, expected):
    assert claude.find_nodeids(text, "/r", "/r") == expected


def _fake_packet(n=40):
    spans = [
        {
            "id": f"s{i}",
            "path": "pkg/m.py",
            "start": 1,
            "end": 20,
            "name": f"fn{i}",
            "kind": "function",
            "sha256": "0" * 64,
            "why": "ranked",
            "score": 1.0,
            "tokens": 250,
            "truncated": False,
            "text": "x" * 1000,
            "handle": f"pca-ctx:1:ace1e13d7e181b9e:pkg/m.py:{i}",
        }
        for i in range(1, n + 1)
    ]
    return {"schema_version": 1, "repo": "/r", "spans": spans, "tokens": 9999, "omitted": []}


def test_inject_caps_at_9000(tmp_path, monkeypatch):
    fake = _fake_packet()
    monkeypatch.setattr(packet, "build_packet", lambda repo, **kw: fake)
    repo = make_repo(tmp_path / "repo", git=True)
    out = claude.handle("UserPromptSubmit", prompt("tests/test_m.py::test_x", cwd=repo))
    ctx = out["hookSpecificOutput"]["additionalContext"]
    assert len(ctx) <= 9000
    assert "[s1]" in ctx
    assert "more span(s) left out" in ctx
    assert "s40" in ctx


def test_inject_packet_error_is_silent(tmp_path, root, monkeypatch):
    err = {"schema_version": 1, "error": "repo changing", "detail": "x"}
    monkeypatch.setattr(packet, "build_packet", lambda repo, **kw: err)
    repo = make_repo(tmp_path / "repo", git=True)
    assert claude.handle("UserPromptSubmit", prompt("tests/test_m.py::test_x", cwd=repo)) is None
    e = events(root)[-1]
    assert e["decision"] == "empty"
    assert e["reason"] == "repo changing"


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (None, ALL),
        ("", ALL),
        ("all", ALL),
        ("none", set()),
        ("none,inject", set()),
        ("dedup, MASK", {"dedup", "mask"}),
        ("bogus", set()),
    ],
)
def test_switches(value, expected):
    assert claude.switches(value) == frozenset(expected)


def test_every_decision_appends_one_line(tmp_path, root, f):
    claude.handle("UserPromptSubmit", prompt("hello", cwd=tmp_path))
    commit_read(f, tmp_path)
    ls = {"stdout": "a\n", "stderr": "", "interrupted": False, "isImage": False}
    claude.handle("PostToolUse", post("Bash", {"command": "ls"}, ls, "b1", cwd=tmp_path))
    claude.handle("PostToolUse", post("Edit", {"file_path": str(f)}, {}, "e1", cwd=tmp_path))
    ev = events(root)
    assert len(ev) == 5
    assert [e["event"] for e in ev] == [
        "UserPromptSubmit",
        "PreToolUse",
        "PostToolUse",
        "PostToolUse",
        "PostToolUse",
    ]
    for e in ev:
        for key in ("ts", "event", "switch", "decision", "chars_in", "chars_out", "ms"):
            assert key in e


def test_stop_dispatches_to_verify(tmp_path, root, monkeypatch):
    calls = fake_verify(monkeypatch, {"systemMessage": "PCA verify: 1/1 passed"})
    out = claude.handle("Stop", stop(cwd=tmp_path))
    assert out == {"systemMessage": "PCA verify: 1/1 passed"}
    assert len(calls) == 1
    assert calls[0][1] == root / SID


def test_stop_skips_when_active_or_off(tmp_path, monkeypatch):
    calls = fake_verify(monkeypatch, {"systemMessage": "x"})
    assert claude.handle("Stop", stop(cwd=tmp_path, active=True)) is None
    monkeypatch.setenv("PCA_HOOKS", "inject")
    assert claude.handle("Stop", stop(cwd=tmp_path)) is None
    assert calls == []


def test_malformed_stdin_fails_open(root):
    r = run_hook("PreToolUse", None, raw="{not json")
    assert r.returncode == 0
    assert r.stdout == ""
    lines = (root / "_errors.jsonl").read_text().splitlines()
    assert len(lines) == 1
    assert json.loads(lines[0])["decision"] == "error"


def test_handler_error_logged_in_session(tmp_path, root):
    p = pre_read("x", "r1", cwd=tmp_path)
    p["tool_input"] = 5
    r = run_hook("PreToolUse", p)
    assert r.returncode == 0
    assert r.stdout == ""
    last = events(root)[-1]
    assert last["decision"] == "error"
    assert last["error"].startswith("TypeError")


def test_unknown_agent_and_bad_argv(tmp_path, root):
    r = run_hook("PreToolUse", pre_read("x", "r1", cwd=tmp_path), agent="codex")
    assert r.returncode == 0
    assert r.stdout == ""
    r2 = subprocess.run(
        [sys.executable, "-m", "pca.hooks", "claude"],
        input="{}",
        capture_output=True,
        text=True,
        env=_env(),
        timeout=60,
    )
    assert r2.returncode == 0
    assert r2.stdout == ""
    assert not root.exists()


def test_end_to_end_dedup(tmp_path, f):
    r1 = run_hook("PreToolUse", pre_read(f, "r1", cwd=tmp_path))
    r2 = run_hook("PostToolUse", post("Read", {"file_path": str(f)}, OK_READ, "r1", cwd=tmp_path))
    r3 = run_hook("PreToolUse", pre_read(f, "r2", cwd=tmp_path))
    assert r1.stdout == ""
    assert r2.stdout == ""
    out = json.loads(r3.stdout)
    assert out["hookSpecificOutput"]["permissionDecision"] == "deny"


def test_read_hook_latency(tmp_path):
    big = tmp_path / "big.bin"
    big.write_bytes(b"x" * 1_000_000)
    empty = tmp_path / "empty.bin"
    empty.write_bytes(b"")
    st = state.SessionState.for_session(SID)
    with st.update() as d:
        for i in range(500):
            d["reads"][f"k{i}"] = {"path": f"/nowhere/{i}", "sha": f"{i:064x}", "turn": 1}
    for i in range(5):
        claude.handle("PreToolUse", pre_read(big, f"warm{i}", cwd=tmp_path))
    times = []
    for i in range(50):
        t0 = time.perf_counter()
        claude.handle("PreToolUse", pre_read(big, f"tid{i}", cwd=tmp_path))
        times.append((time.perf_counter() - t0) * 1000)
    times.sort()
    inproc_median = times[len(times) // 2]
    inproc_p95 = times[47]

    def sub(path):
        out = []
        for i in range(10):
            t0 = time.perf_counter()
            run_hook("PreToolUse", pre_read(path, f"s{i}", cwd=tmp_path))
            out.append((time.perf_counter() - t0) * 1000)
        return out[0], sorted(out[1:])[-1]

    ce, we = sub(empty)
    cb, wb = sub(big)
    print(
        f"LATENCY pre_read inproc_median_ms={inproc_median:.1f} inproc_p95_ms={inproc_p95:.1f} sub_cold_empty={ce:.0f} "
        f"sub_warm_p95_empty={we:.0f} sub_cold_1mb={cb:.0f} sub_warm_p95_1mb={wb:.0f}"
    )
    assert inproc_median < 50


def test_precompact_clears_read_ledger(tmp_path, root, f):
    claude.handle("UserPromptSubmit", prompt("hello", cwd=tmp_path))
    commit_read(f, tmp_path)
    assert claude.handle("PreToolUse", pre_read(f, "r2", cwd=tmp_path)) is not None
    assert claude.handle("PreCompact", {**_base(SID, tmp_path, "PreCompact"), "trigger": "auto"}) is None
    assert claude.handle("PreToolUse", pre_read(f, "r3", cwd=tmp_path)) is None
    rec = [e for e in events(root) if e["event"] == "PreCompact"][-1]
    assert rec["decision"] == "invalidate"
    assert rec["dropped"] == 1


def test_precompact_dedup_off_is_silent(tmp_path, root, monkeypatch):
    monkeypatch.setenv("PCA_HOOKS", "inject")
    assert claude.handle("PreCompact", {**_base(SID, tmp_path, "PreCompact")}) is None
    assert not (root / SID / "events.jsonl").exists()


def test_hook_producer_is_known():
    from pca.agent import receipt

    assert "pca-hooks-claude" in receipt.PRODUCERS


def test_plugin_hook_commands_quote_the_plugin_root():
    # The plugin root can hold a space ("MacBook Pro"); unquoted, /bin/sh splits it and every hook exits 127.
    hooks = json.loads((SRC.parent / "plugins/pca-claude/hooks/hooks.json").read_text())["hooks"]
    commands = [h["command"] for ents in hooks.values() for e in ents for h in e["hooks"]]
    assert len(commands) == 5
    assert all(c.startswith('"${CLAUDE_PLUGIN_ROOT}/bin/pca-hook" claude ') for c in commands)
