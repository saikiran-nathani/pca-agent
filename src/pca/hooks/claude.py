"""Claude Code hook handlers: inject, read dedup, mask, verify. Pure functions plus a thin JSON layer."""

from __future__ import annotations

import hashlib
import json
import os
import re
import stat
import subprocess
import time
from pathlib import Path

from pca.hooks import failrec
from pca.hooks.state import MAX_PENDING, SessionState, atomic_write_json

SWITCHES = ("inject", "dedup", "mask", "verify")
INJECT_CAP = 9000
MASK_CAP = 1600
MIN_RECORD_BUDGET = 200
DEFAULT_BUDGET = 2000
MAX_NODEIDS = 20
FAILURE_CHARS = 20000
EDIT_TOOLS = frozenset({"Edit", "Write", "MultiEdit"})
_NODEID = re.compile(
    r"(?<![\w./-])(/?(?:[\w.-]+/)*[\w.-]+\.py(?:::[A-Za-z_]\w*)+(?:\[[^\]\s]*\])?)"
)
_TEST_RUN = re.compile(
    r"(?:^|[\s;&|(/])(?:pytest|py\.test|tox)(?=$|[\s;&|)])|\bpython[\d.]*\s+-m\s+pytest\b"
)


def switches(value: str | None) -> frozenset[str]:
    if value is None or not value.strip():
        return frozenset(SWITCHES)
    tokens = [t.strip().lower() for t in value.split(",")]
    tokens = [t for t in tokens if t]
    if "none" in tokens:
        return frozenset()
    if "all" in tokens:
        return frozenset(SWITCHES)
    return frozenset(t for t in tokens if t in SWITCHES)


def repo_root(cwd: str) -> str:
    chosen = cwd
    try:
        r = subprocess.run(
            ["git", "rev-parse", "--show-toplevel"],
            cwd=cwd,
            capture_output=True,
            text=True,
            timeout=10,
        )
        if r.returncode == 0 and r.stdout.strip():
            chosen = r.stdout.strip()
    except (OSError, subprocess.TimeoutExpired):
        pass
    return os.path.realpath(chosen)


def find_nodeids(prompt: str, cwd: str, root: str) -> list[str]:
    out: list[str] = []
    for m in _NODEID.finditer(prompt):
        path, _, rest = m.group(1).partition("::")
        if os.path.isabs(path):
            full = os.path.realpath(path)
        else:
            full = os.path.realpath(os.path.join(cwd, path))
        rel = os.path.relpath(full, root).replace(os.sep, "/")
        if rel == ".." or rel.startswith("../"):
            continue
        nid = rel + "::" + rest
        if nid not in out:
            out.append(nid)
        if len(out) >= MAX_NODEIDS:
            break
    return out


def render_packet(packet: dict, nodeid: str, cap: int = INJECT_CAP) -> str:
    spans = packet.get("spans", [])
    text = (
        f"PCA context for {nodeid}: {len(spans)} ranked span(s), {packet.get('tokens', 0)} tokens. "
        f"Each handle names a whole span; `pca expand HANDLE --repo {packet.get('repo', '')} "
        f"--json` prints it."
    )
    left: list[str] = []
    fits = True
    for s in spans:
        block = (
            f"\n\n--- [{s['id']}] {s['path']}:{s['start']}-{s['end']} {s['name']} "
            f"({s['why']}) handle {s['handle']}\n{s['text']}"
        )
        if fits and len(text) + len(block) <= cap - 200:
            text += block
        else:
            fits = False
            left.append(str(s["id"]))
    if left:
        text += (
            f"\n\n{len(left)} more span(s) left out to stay under {cap} characters: "
            + ", ".join(left)
        )
    if len(text) > cap:
        text = text[: cap - 3] + "..."
    return text


def inject(
    nodeids: list[str], root: str, *, budget: int, traceback: str
) -> tuple[str | None, str]:
    from pca.context import packet as ctxpacket

    pk = ctxpacket.build_packet(root, nodeid=nodeids[0], traceback=traceback, budget=budget)
    if pk.get("error"):
        return None, str(pk["error"])
    if not pk.get("spans"):
        return None, "no spans"
    return render_packet(pk, nodeids[0]), ""


def read_key(path: str, offset: object, limit: object) -> str:
    return json.dumps([path, offset, limit])


def file_sha(path: str) -> tuple[str | None, int]:
    try:
        st = os.stat(path)
        if not stat.S_ISREG(st.st_mode):
            return None, 0
        with open(path, "rb") as fh:
            return hashlib.file_digest(fh, "sha256").hexdigest(), st.st_size
    except OSError:
        return None, 0


def decide_read(state: dict, key: str, sha: str | None) -> str | None:
    if sha is None:
        return None
    entry = state.get("reads", {}).get(key)
    if not isinstance(entry, dict) or entry.get("sha") != sha:
        return None
    return (
        f"unchanged since your read at turn {entry.get('turn', 0)} (sha {sha[:12]}); "
        f"its content is already above"
    )


def read_ok(resp: object) -> bool:
    if isinstance(resp, dict):
        return bool(resp) and resp.get("is_error") is not True and not resp.get("error")
    if isinstance(resp, str):
        s = resp.strip()
        return bool(s) and not s.startswith(("<tool_use_error>", "Error"))
    if isinstance(resp, list):
        return len(resp) > 0
    return False


def is_test_command(command: str) -> bool:
    return _TEST_RUN.search(command) is not None


def mask_bash(command: str, stdout: str, stderr: str, *, cwd: str, log_path: Path) -> str | None:
    if not is_test_command(command):
        return None
    if stderr == "":
        raw = stdout
    else:
        raw = stdout + ("" if not stdout or stdout.endswith("\n") else "\n") + stderr
    tail = f"\nfull log: {log_path}"
    budget = MASK_CAP - len(tail)
    if budget < MIN_RECORD_BUDGET:
        return None
    record = failrec.compact(raw, repo=cwd, budget=budget)
    if record is None:
        return None
    log_path.parent.mkdir(parents=True, exist_ok=True)
    log_path.write_bytes(raw.encode("utf-8", "surrogatepass"))
    return record.render(budget) + tail


def abs_path(path: object, cwd: str) -> str:
    if not isinstance(path, str) or not path:
        raise ValueError("tool_input.file_path missing")
    return os.path.normpath(os.path.join(cwd, os.path.expanduser(path)))


# --- handlers: each returns (answer, event record or None) ---


def _on_prompt(payload: dict, sw: frozenset[str], st: SessionState) -> tuple[dict | None, dict | None]:
    prompt = payload.get("prompt") or ""
    cwd = payload.get("cwd") or os.getcwd()
    with st.update() as data:
        data["prompts"] = int(data.get("prompts", 0)) + 1
        first = data["prompts"] == 1
    switch = "inject" if "inject" in sw else "verify" if "verify" in sw else None
    if switch is None:
        return None, None
    rec = {"switch": switch, "chars_in": len(prompt), "chars_out": 0}
    if not first:
        return None, {**rec, "decision": "skip", "reason": "not the first prompt"}
    root = repo_root(cwd)
    if "verify" in sw and not st.start_path.exists():
        from pca.agent import snapshot

        atomic_write_json(st.start_path, snapshot.source_hashes(root))
    nodeids = find_nodeids(prompt, cwd, root)
    if not nodeids:
        return None, {**rec, "decision": "skip", "reason": "no test ids"}
    atomic_write_json(st.selector_path, {"selector": nodeids})
    rec["selectors"] = len(nodeids)
    if "inject" not in sw:
        return None, {**rec, "decision": "selector"}
    budget = DEFAULT_BUDGET
    raw_budget = os.environ.get("PCA_HOOK_BUDGET")
    if raw_budget:
        try:
            if int(raw_budget) > 0:
                budget = int(raw_budget)
        except ValueError:
            pass
    traceback = ""
    failure = os.environ.get("PCA_HOOK_FAILURE")
    if failure:
        try:
            traceback = Path(failure).read_text(encoding="utf-8", errors="replace")[-FAILURE_CHARS:]
        except OSError:
            traceback = ""
    text, note = inject(nodeids, root, budget=budget, traceback=traceback)
    if text is None:
        return None, {**rec, "decision": "empty", "reason": note}
    answer = {
        "hookSpecificOutput": {"hookEventName": "UserPromptSubmit", "additionalContext": text}
    }
    return answer, {**rec, "decision": "inject", "chars_out": len(text)}


def _on_pre(payload: dict, sw: frozenset[str], st: SessionState) -> tuple[dict | None, dict | None]:
    if "dedup" not in sw or payload.get("tool_name") != "Read":
        return None, None
    ti = payload["tool_input"]
    if not isinstance(ti, dict):
        raise TypeError("tool_input is not an object")
    cwd = payload.get("cwd") or os.getcwd()
    path = abs_path(ti.get("file_path"), cwd)
    key = read_key(path, ti.get("offset"), ti.get("limit"))
    sha, size = file_sha(path)
    rec = {"switch": "dedup", "chars_in": size, "path": path}
    if sha is None:
        return None, {**rec, "decision": "allow", "reason": "not a readable file", "chars_out": 0}
    reason = decide_read(st.load(), key, sha)
    if reason:
        answer = {
            "hookSpecificOutput": {
                "hookEventName": "PreToolUse",
                "permissionDecision": "deny",
                "permissionDecisionReason": reason,
            }
        }
        return answer, {**rec, "decision": "deny", "chars_out": len(reason)}
    tid = payload.get("tool_use_id")
    if isinstance(tid, str) and tid:
        with st.update() as d:
            d["pending"][tid] = {"key": key, "path": path, "sha": sha, "turn": d["prompts"]}
            while len(d["pending"]) > MAX_PENDING:
                del d["pending"][next(iter(d["pending"]))]
        return None, {**rec, "decision": "allow", "chars_out": size}
    return None, {**rec, "decision": "allow", "chars_out": size, "reason": "no tool_use_id"}


def _on_post_read(
    payload: dict, sw: frozenset[str], st: SessionState
) -> tuple[dict | None, dict | None]:
    if "dedup" not in sw:
        return None, None
    tid = payload.get("tool_use_id")
    with st.update() as d:
        entry = d["pending"].pop(tid, None) if isinstance(tid, str) else None
        ok = entry is not None and read_ok(payload.get("tool_response"))
        if ok:
            d["reads"][entry["key"]] = {
                "path": entry["path"],
                "sha": entry["sha"],
                "turn": entry["turn"],
            }
    decision = "commit" if ok else "drop" if entry is not None else "skip"
    return None, {"switch": "dedup", "decision": decision, "chars_in": 0, "chars_out": 0}


def _on_post_edit(
    payload: dict, sw: frozenset[str], st: SessionState
) -> tuple[dict | None, dict | None]:
    if "dedup" not in sw:
        return None, None
    ti = payload.get("tool_input")
    if not isinstance(ti, dict):
        raise TypeError("tool_input is not an object")
    cwd = payload.get("cwd") or os.getcwd()
    path = abs_path(ti.get("file_path"), cwd)
    dropped = 0
    with st.update() as d:
        for field in ("reads", "pending"):
            kept = {k: v for k, v in d[field].items() if not (isinstance(v, dict) and v.get("path") == path)}
            dropped += len(d[field]) - len(kept)
            d[field] = kept
    return None, {
        "switch": "dedup",
        "decision": "invalidate",
        "path": path,
        "dropped": dropped,
        "chars_in": 0,
        "chars_out": 0,
    }


def _on_post_bash(
    payload: dict, sw: frozenset[str], st: SessionState
) -> tuple[dict | None, dict | None]:
    if "mask" not in sw:
        return None, None
    ti = payload.get("tool_input")
    resp = payload.get("tool_response")
    if not isinstance(ti, dict) or not isinstance(resp, dict):
        raise TypeError("tool_input or tool_response is not an object")
    command = ti.get("command") or ""
    stdout = resp.get("stdout") or ""
    stderr = resp.get("stderr") or ""
    cwd = payload.get("cwd") or os.getcwd()
    rec = {"switch": "mask", "chars_in": len(stdout) + len(stderr)}
    skip = {**rec, "decision": "skip", "chars_out": rec["chars_in"]}
    if resp.get("isImage"):
        return None, {**skip, "reason": "image"}
    if not is_test_command(command):
        return None, {**skip, "reason": "not a test command"}
    new = mask_bash(
        command, stdout, stderr, cwd=cwd, log_path=st.log_path(payload.get("tool_use_id"))
    )
    if new is None:
        return None, {**skip, "reason": "no record"}
    answer = {
        "hookSpecificOutput": {
            "hookEventName": "PostToolUse",
            "updatedToolOutput": {
                "stdout": new,
                "stderr": "",
                "interrupted": bool(resp.get("interrupted", False)),
                "isImage": False,
            },
        }
    }
    return answer, {**rec, "decision": "mask", "chars_out": len(new)}


def _on_stop(payload: dict, sw: frozenset[str], st: SessionState) -> tuple[dict | None, dict | None]:
    if "verify" not in sw:
        return None, None
    if payload.get("stop_hook_active") is True:
        return None, {
            "switch": "verify",
            "decision": "skip",
            "reason": "stop_hook_active",
            "chars_in": 0,
            "chars_out": 0,
        }
    from pca.hooks import verify

    out = verify.on_stop(payload, st.dir)
    return out, {
        "switch": "verify",
        "decision": "dispatched",
        "chars_in": 0,
        "chars_out": len(json.dumps(out)) if out else 0,
    }


def _on_precompact(
    payload: dict, sw: frozenset[str], st: SessionState
) -> tuple[dict | None, dict | None]:
    """After compaction the earlier reads are gone from context, so dedup must not deny them again."""
    if "dedup" not in sw:
        return None, None
    with st.update() as d:
        dropped = len(d["reads"]) + len(d["pending"])
        d["reads"] = {}
        d["pending"] = {}
    return None, {
        "switch": "dedup",
        "decision": "invalidate",
        "path": "*",
        "reason": "compaction",
        "dropped": dropped,
        "chars_in": 0,
        "chars_out": 0,
    }


def handle(event: str, payload: dict) -> dict | None:
    sw = switches(os.environ.get("PCA_HOOKS"))
    if not sw:
        return None
    if not isinstance(payload, dict):
        raise TypeError("hook payload is not an object")
    fn = None
    if event == "UserPromptSubmit":
        fn = _on_prompt
    elif event == "PreToolUse":
        fn = _on_pre
    elif event == "PostToolUse":
        tool = payload.get("tool_name")
        if tool == "Read":
            fn = _on_post_read
        elif tool in EDIT_TOOLS:
            fn = _on_post_edit
        elif tool == "Bash":
            fn = _on_post_bash
    elif event == "PreCompact":
        fn = _on_precompact
    elif event == "Stop":
        fn = _on_stop
    if fn is None:
        return None
    st = SessionState.for_session(payload.get("session_id"))
    start = time.perf_counter()
    out, rec = fn(payload, sw, st)
    if rec is not None:
        st.event({"event": event, **rec, "ms": round((time.perf_counter() - start) * 1000, 2)})
    return out
