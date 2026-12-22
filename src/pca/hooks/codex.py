"""Codex hook adapter: maps Codex payloads onto the Claude handlers in `pca.hooks.claude`.

All Codex payloads handled here are synthetic fixtures. The tool names `read_file` and
`apply_patch` are unverified against a live Codex. Mask is reported as unsupported, never faked.
"""

from __future__ import annotations

import os
import time

from pca.hooks import claude
from pca.hooks.state import SessionState

CODEX_READ_TOOLS = frozenset({"read_file"})
CODEX_EDIT_TOOLS = frozenset({"apply_patch"})
CODEX_SHELL_TOOLS = frozenset({"shell", "Bash", "exec_command"})


def _as_claude_read(payload: dict) -> dict:
    ti = payload.get("tool_input")
    if not isinstance(ti, dict):
        raise TypeError("codex read_file tool_input is not an object")
    out = dict(payload)
    out["tool_name"] = "Read"
    out["tool_input"] = {
        "file_path": ti.get("path"),
        "offset": ti.get("offset"),
        "limit": ti.get("limit"),
    }
    return out


def _on_post_patch(payload: dict, sw: frozenset[str], st: SessionState):
    if "dedup" not in sw:
        return None, None
    with st.update() as d:
        reads = d.get("reads", {})
        pending = d.get("pending", {})
        dropped = len(reads) + len(pending)
        reads.clear()
        pending.clear()
        d["reads"] = reads
        d["pending"] = pending
    return None, {
        "switch": "dedup",
        "decision": "invalidate",
        "path": "*",
        "dropped": dropped,
        "chars_in": 0,
        "chars_out": 0,
    }


def _on_post_shell(payload: dict, sw: frozenset[str], st: SessionState):
    if "mask" not in sw:
        return None, None
    return None, {
        "switch": "mask",
        "decision": "unsupported",
        "reason": "mask unsupported on codex",
        "chars_in": 0,
        "chars_out": 0,
    }


def handle(event: str, payload: dict) -> dict | None:
    sw = claude.switches(os.environ.get("PCA_HOOKS"))
    if not sw:
        return None
    if not isinstance(payload, dict):
        raise TypeError("hook payload is not an object")
    tool = payload.get("tool_name")
    fn = None
    if event == "UserPromptSubmit":
        fn = claude._on_prompt
    elif event == "PreToolUse":
        if tool in CODEX_READ_TOOLS:
            payload = _as_claude_read(payload)
            fn = claude._on_pre
    elif event == "PostToolUse":
        if tool in CODEX_READ_TOOLS:
            payload = _as_claude_read(payload)
            fn = claude._on_post_read
        elif tool in CODEX_EDIT_TOOLS:
            fn = _on_post_patch
        elif tool in CODEX_SHELL_TOOLS:
            fn = _on_post_shell
    elif event == "Stop":
        fn = claude._on_stop
    if fn is None:
        return None
    st = SessionState.for_session(payload.get("session_id"))
    start = time.perf_counter()
    out, rec = fn(payload, sw, st)
    if rec is not None:
        st.event({"event": event, **rec, "ms": round((time.perf_counter() - start) * 1000, 2)})
    return out
