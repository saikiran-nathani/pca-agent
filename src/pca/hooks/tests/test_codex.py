from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from pca.hooks import claude, codex

SRC = Path(__file__).resolve().parents[3]
PLUGIN = SRC.parent / "plugins" / "pca-codex"
SID = "sess-a"


@pytest.fixture(autouse=True)
def root(tmp_path, monkeypatch):
    r = tmp_path / "state"
    monkeypatch.setenv("PCA_HOOK_STATE", str(r))
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    for k in ("PCA_HOOKS", "PCA_HOOK_BUDGET", "PCA_HOOK_FAILURE"):
        monkeypatch.delenv(k, raising=False)
    return r


def _env():
    return {
        **os.environ,
        "PYTHONPATH": os.pathsep.join([str(SRC), os.environ.get("PYTHONPATH", "")]),
    }


def run_hook(event, payload, agent="claude", raw=None, env=None):
    data = raw if raw is not None else json.dumps(payload)
    return subprocess.run(
        [sys.executable, "-m", "pca.hooks", agent, event],
        input=data,
        capture_output=True,
        text=True,
        env=env or _env(),
        timeout=60,
    )


def events(root, sid=SID):
    return [json.loads(x) for x in (root / sid / "events.jsonl").read_text().splitlines()]


def _base(cwd, name):
    return {
        "session_id": SID,
        "transcript_path": "/dev/null",
        "cwd": str(cwd),
        "hook_event_name": name,
    }


def _pre(cwd, f, rid):
    return {
        **_base(cwd, "PreToolUse"),
        "tool_name": "read_file",
        "tool_input": {"path": str(f)},
        "tool_use_id": rid,
    }


def _post(cwd, f, rid, resp="abc\n"):
    return {
        **_base(cwd, "PostToolUse"),
        "tool_name": "read_file",
        "tool_input": {"path": str(f)},
        "tool_use_id": rid,
        "tool_response": resp,
    }


def _commit_read(tmp_path, monkeypatch, content=b"abc\n"):
    monkeypatch.setenv("PCA_HOOKS", "dedup")
    f = tmp_path / "f.txt"
    f.write_bytes(content)
    assert codex.handle("PreToolUse", _pre(tmp_path, f, "r1")) is None
    codex.handle("PostToolUse", _post(tmp_path, f, "r1"))
    return f


def test_prompt_inject_additional_context(tmp_path, monkeypatch, root):
    monkeypatch.setenv("PCA_HOOKS", "inject")
    monkeypatch.setattr(claude, "repo_root", lambda cwd: str(tmp_path))
    monkeypatch.setattr(claude, "find_nodeids", lambda p, c, r: ["tests/test_m.py::test_x"])
    monkeypatch.setattr(claude, "inject", lambda *a, **k: ("CTX", ""))
    payload = {
        **_base(tmp_path, "UserPromptSubmit"),
        "prompt": "fix tests/test_m.py::test_x",
    }
    out = codex.handle("UserPromptSubmit", payload)
    assert out == {
        "hookSpecificOutput": {"hookEventName": "UserPromptSubmit", "additionalContext": "CTX"}
    }
    assert events(root)[-1]["decision"] == "inject"


def test_read_file_repeat_denied(tmp_path, monkeypatch):
    f = _commit_read(tmp_path, monkeypatch)
    out = codex.handle("PreToolUse", _pre(tmp_path, f, "r2"))
    assert out["hookSpecificOutput"]["permissionDecision"] == "deny"


def test_read_file_changed_allowed(tmp_path, monkeypatch):
    f = _commit_read(tmp_path, monkeypatch)
    f.write_bytes(b"xyz\n")
    assert codex.handle("PreToolUse", _pre(tmp_path, f, "r2")) is None


def test_apply_patch_invalidates_all(tmp_path, monkeypatch, root):
    f = _commit_read(tmp_path, monkeypatch)
    patch = {
        **_base(tmp_path, "PostToolUse"),
        "tool_name": "apply_patch",
        "tool_input": {"input": "*** Begin Patch"},
        "tool_use_id": "p1",
        "tool_response": "ok",
    }
    assert codex.handle("PostToolUse", patch) is None
    assert codex.handle("PreToolUse", _pre(tmp_path, f, "r2")) is None
    ev = [e for e in events(root) if e.get("decision") == "invalidate"][-1]
    assert ev["path"] == "*"
    assert ev["dropped"] == 1


def test_mask_unsupported(tmp_path, monkeypatch, root):
    monkeypatch.setenv("PCA_HOOKS", "mask")
    payload = {
        **_base(tmp_path, "PostToolUse"),
        "tool_name": "shell",
        "tool_input": {"command": "pytest"},
        "tool_use_id": "s1",
        "tool_response": {"stdout": "x" * 5000},
    }
    assert codex.handle("PostToolUse", payload) is None
    ev = events(root)[-1]
    assert ev["decision"] == "unsupported"
    assert ev["reason"] == "mask unsupported on codex"


def test_switches_off_noop(tmp_path, monkeypatch, root):
    monkeypatch.setenv("PCA_HOOKS", "none")  # unset means all switches ON in claude.switches
    f = tmp_path / "f.txt"
    f.write_text("abc\n")
    for ev, p in (
        ("UserPromptSubmit", {**_base(tmp_path, "UserPromptSubmit"), "prompt": "hi"}),
        ("PreToolUse", _pre(tmp_path, f, "r1")),
        ("PostToolUse", _post(tmp_path, f, "r1")),
        ("Stop", _base(tmp_path, "Stop")),
    ):
        assert codex.handle(ev, p) is None
    assert not (root / SID / "events.jsonl").exists()


def test_read_file_bad_input_raises(tmp_path, monkeypatch):
    monkeypatch.setenv("PCA_HOOKS", "dedup")
    payload = {**_pre(tmp_path, "x", "r1"), "tool_input": "x"}
    with pytest.raises(TypeError):
        codex.handle("PreToolUse", payload)


def test_cli_codex_fail_open():
    r = run_hook("PreToolUse", None, agent="codex", raw="not json")
    assert r.returncode == 0
    assert r.stdout == ""


def test_cli_codex_prompt_roundtrip(tmp_path):
    payload = {**_base(tmp_path, "UserPromptSubmit"), "prompt": "hello there"}
    r = run_hook("UserPromptSubmit", payload, agent="codex", env={**_env(), "PCA_HOOKS": "inject"})
    assert r.returncode == 0
    assert r.stdout == ""


def test_plugin_files_valid():
    json.loads((PLUGIN / ".codex-plugin" / "plugin.json").read_text())
    hooks = json.loads((PLUGIN / "hooks" / "hooks.json").read_text())["hooks"]
    assert set(hooks) == {"UserPromptSubmit", "PreToolUse", "PostToolUse", "Stop"}
    assert os.access(PLUGIN / "bin" / "pca-hook", os.X_OK)
