"""Per-request token accounting from a Claude Code transcript and its subagent transcripts. Each billed
request becomes one `Request`, merged by `requestId` (one transcript line per content block, identical usage);
a field the transcript lacks is `None`, never 0; the cost is `None` unless every request is fully known and
priced from `PRICES` (`PRICE_VERSION`, `PRICE_SOURCE`). Codex parsing is provisional: its fields are not
confirmed locally."""

from __future__ import annotations

import glob
import json
import os
from dataclasses import dataclass

PRICE_VERSION = "anthropic-2026-12"
PRICE_SOURCE = "https://platform.claude.com/docs/en/about-claude/pricing (checked 2026-12-18)"
FIELDS = ("fresh_input", "cache_read", "cache_write_5m", "cache_write_1h", "cache_write_total", "output",
          "thinking")
BILLED = ("fresh_input", "cache_read", "cache_write_5m", "cache_write_1h", "output")
SPAWN_TOOLS = ("Agent", "Task")
SYNTHETIC = "<synthetic>"

# USD per million tokens, keyed by exact model id; a key also matches `<key>-<suffix>` (a dated id).
PRICES: dict[str, dict[str, float]] = {
    "claude-opus-5-5": {"fresh_input": 4.0, "cache_read": 0.20, "cache_write_5m": 5.0,
                        "cache_write_1h": 8.0, "output": 20.0},
    "claude-sonnet-5-5": {"fresh_input": 2.0, "cache_read": 0.10, "cache_write_5m": 2.50,
                          "cache_write_1h": 4.0, "output": 10.0},
}


@dataclass(frozen=True)
class Request:
    request_id: str
    model: str | None
    component: str                 # "main" | "subagent" | "codex"
    agent_id: str | None           # the <id> of agent-<id>.jsonl for a subagent request, else None
    fresh_input: int | None
    cache_read: int | None
    cache_write_5m: int | None
    cache_write_1h: int | None
    cache_write_total: int | None
    output: int | None
    thinking: int | None           # part of output, never added to it
    tool_calls: int | None         # tool_use blocks across the request's lines; None = not measured (codex)
    provisional: bool = False      # True for every codex request


@dataclass(frozen=True)
class SubagentFile:
    agent_id: str
    path: str
    agent_type: str | None         # meta "agentType"; None when the meta file is missing or unreadable
    tool_use_id: str | None        # meta "toolUseId"; None likewise
    linked: bool                   # tool_use_id is the id of an Agent/Task tool_use in the main transcript


@dataclass(frozen=True)
class SubagentCoverage:
    """What one read of a session covered. `status`: "found" (>= 1 agent-*.jsonl read), "none found" (no
    subagent transcript and no Agent/Task call in the main transcript), "missing" (no subagent transcript
    although the main transcript spawned >= 1: the child usage is unavailable, not zero)."""
    status: str
    directory: str
    agents: tuple[SubagentFile, ...]
    spawn_calls: int               # Agent/Task tool_use blocks in the main transcript
    unreadable_lines: int          # lines in any file read that are not a JSON object
    synthetic_skipped: int         # assistant lines with model "<synthetic>", skipped
    usage_conflicts: int           # requests whose lines carried different usage (the first line's is kept)


def _known(n: object) -> bool:
    return isinstance(n, int) and not isinstance(n, bool)


def _n(d: object, key: str) -> int | None:
    if isinstance(d, dict) and _known(d.get(key)):
        return d[key]
    return None


def _fields(usage: object) -> dict[str, int | None]:
    u = usage if isinstance(usage, dict) else {}
    cc = u.get("cache_creation")
    otd = u.get("output_tokens_details")
    return {
        "fresh_input": _n(u, "input_tokens"),
        "cache_read": _n(u, "cache_read_input_tokens"),
        "cache_write_5m": _n(cc, "ephemeral_5m_input_tokens"),
        "cache_write_1h": _n(cc, "ephemeral_1h_input_tokens"),
        "cache_write_total": _n(u, "cache_creation_input_tokens"),
        "output": _n(u, "output_tokens"),
        "thinking": _n(otd, "thinking_tokens"),
    }


def _lines(path: str):
    with open(path, encoding="utf-8", errors="replace") as fh:
        for lineno, line in enumerate(fh, 1):
            if not line.strip():
                continue
            try:
                obj = json.loads(line)
            except ValueError:
                obj = None
            yield lineno, obj if isinstance(obj, dict) else None


def _scan(path: str, component: str, agent_id: str | None, acc: dict, counts: dict,
          spawn_ids: list | None) -> None:
    for lineno, obj in _lines(path):
        if obj is None:
            counts["unreadable_lines"] += 1
            continue
        if obj.get("type") != "assistant":
            continue
        msg = obj.get("message")
        if not isinstance(msg, dict):
            continue
        if msg.get("model") == SYNTHETIC:
            counts["synthetic_skipped"] += 1
            continue
        rid, mid = obj.get("requestId"), msg.get("id")
        if isinstance(rid, str) and rid:
            key = rid
        elif isinstance(mid, str) and mid:
            key = mid
        else:
            key = f"{os.path.basename(path)}:{lineno}"
        blocks = msg.get("content")
        n_tools = 0
        if isinstance(blocks, list):
            for b in blocks:
                if isinstance(b, dict) and b.get("type") == "tool_use":
                    n_tools += 1
                    if spawn_ids is not None and b.get("name") in SPAWN_TOOLS:
                        spawn_ids.append(b.get("id"))
        if key not in acc:
            model = msg.get("model")
            acc[key] = {"model": model if isinstance(model, str) else None, "component": component,
                        "agent_id": agent_id, "usage": msg.get("usage"), "tools": n_tools,
                        "conflict": False}
        else:
            entry = acc[key]
            entry["tools"] += n_tools
            if msg.get("usage") != entry["usage"] and not entry["conflict"]:
                entry["conflict"] = True
                counts["usage_conflicts"] += 1


def _meta(path: str) -> dict:
    try:
        with open(path, encoding="utf-8") as fh:
            d = json.load(fh)
    except (OSError, ValueError):
        return {}
    return d if isinstance(d, dict) else {}


def read_claude(path: str) -> tuple[list[Request], SubagentCoverage]:
    """Read a Claude Code transcript and its `<session>/subagents/agent-*.jsonl` files into one `Request`
    per billed request, in file order (main first), plus what the read covered."""
    directory = os.path.join(os.path.dirname(path), os.path.splitext(os.path.basename(path))[0],
                             "subagents")
    acc: dict[str, dict] = {}
    counts = {"unreadable_lines": 0, "synthetic_skipped": 0, "usage_conflicts": 0}
    spawn_ids: list = []
    _scan(path, "main", None, acc, counts, spawn_ids)
    spawn_set = {s for s in spawn_ids if isinstance(s, str)}
    files = sorted(glob.glob(os.path.join(glob.escape(directory), "agent-*.jsonl")))
    agents = []
    for f in files:
        agent_id = os.path.basename(f)[len("agent-"):-len(".jsonl")]
        _scan(f, "subagent", agent_id, acc, counts, None)
        meta = _meta(f[:-len(".jsonl")] + ".meta.json")
        atype = meta.get("agentType")
        tuid = meta.get("toolUseId")
        tuid = tuid if isinstance(tuid, str) else None
        agents.append(SubagentFile(agent_id, f, atype if isinstance(atype, str) else None, tuid,
                                   tuid is not None and tuid in spawn_set))
    status = "found" if files else ("none found" if not spawn_ids else "missing")
    reqs = [Request(request_id=key, model=e["model"], component=e["component"], agent_id=e["agent_id"],
                    **_fields(e["usage"]), tool_calls=e["tools"], provisional=False)
            for key, e in acc.items()]
    cov = SubagentCoverage(status, directory, tuple(agents), len(spawn_ids), counts["unreadable_lines"],
                           counts["synthetic_skipped"], counts["usage_conflicts"])
    return reqs, cov


def claude_requests(path: str) -> list[Request]:
    return read_claude(path)[0]


def codex_requests(path: str) -> list[Request]:
    """Provisional, excluded from live claims: `codex exec --json` is not installed here, so the field names
    come from the plan, not from a run. Assumes, as in OpenAI's API, that `input_tokens` includes the cached
    tokens, so fresh input is `input_tokens - cached_input_tokens`. Lines without a usage dict are ignored."""
    out: list[Request] = []
    for _lineno, obj in _lines(path):
        if obj is None:
            continue
        u = obj.get("usage")
        if not isinstance(u, dict):
            continue
        inp, cached = _n(u, "input_tokens"), _n(u, "cached_input_tokens")
        model = obj.get("model")
        out.append(Request(
            request_id=f"codex-{len(out) + 1}", model=model if isinstance(model, str) else None,
            component="codex", agent_id=None,
            fresh_input=inp - cached if inp is not None and cached is not None and inp >= cached else None,
            cache_read=cached, cache_write_5m=None, cache_write_1h=None, cache_write_total=None,
            output=_n(u, "output_tokens"), thinking=_n(u, "reasoning_output_tokens"),
            tool_calls=None, provisional=True))
    return out


def _rate(model: str | None, prices: dict[str, dict[str, float]]) -> dict[str, float] | None:
    if not isinstance(model, str):
        return None
    matches = [k for k in prices if model == k or model.startswith(k + "-")]
    return prices[max(matches, key=len)] if matches else None


def price(request: Request, prices: dict[str, dict[str, float]] = PRICES) -> float | None:
    rate = _rate(request.model, prices)
    if rate is None or any(getattr(request, f) is None for f in BILLED):
        return None
    return sum(getattr(request, f) * rate[f] for f in BILLED) / 1_000_000


def summarise(requests: list[Request], prices: dict[str, dict[str, float]] = PRICES, *,
              subagents: SubagentCoverage | None = None) -> dict:
    """Totals and coverage for a list of requests. Keys: `price_version`; `provisional` (any codex request);
    `turns`; `tool_calls` (None if any request did not measure it); `totals` (per FIELDS, the sum of the known
    values, always ints); `coverage` (`requests`, `with_all_fields`, `unknown_fields` per field,
    `unpriced_models`, `subagents`, `unreadable_lines`, `synthetic_skipped`, `usage_conflicts`; the subagent
    and line counts are None when `subagents` is None, as nothing was checked); `cost_usd` (0.0 for no
    requests, a number only when every request is fully known and priced, else None); `cost_known_part`
    (the priced known fields only). Thinking is inside output: it is totalled but never added to it."""
    tools = [r.tool_calls for r in requests]
    totals = {f: sum(v for r in requests if (v := getattr(r, f)) is not None) for f in FIELDS}
    unknown = {f: sum(1 for r in requests if getattr(r, f) is None) for f in FIELDS}
    prices_each = [price(r, prices) for r in requests]
    if subagents is None:
        sub = {"status": "not checked", "transcripts": None, "spawn_calls": None, "unlinked": None}
        lines = {"unreadable_lines": None, "synthetic_skipped": None, "usage_conflicts": None}
    else:
        sub = {"status": subagents.status, "transcripts": len(subagents.agents),
               "spawn_calls": subagents.spawn_calls,
               "unlinked": sum(1 for a in subagents.agents if not a.linked)}
        lines = {"unreadable_lines": subagents.unreadable_lines,
                 "synthetic_skipped": subagents.synthetic_skipped,
                 "usage_conflicts": subagents.usage_conflicts}
    known_part = 0.0
    for r in requests:
        rate = _rate(r.model, prices)
        if rate is None:
            continue
        known_part += sum(getattr(r, f) * rate[f] for f in BILLED if getattr(r, f) is not None) / 1_000_000
    cost = None if any(p is None for p in prices_each) else round(sum(prices_each, 0.0), 6)
    return {
        "price_version": PRICE_VERSION,
        "provisional": any(r.provisional for r in requests),
        "turns": len(requests),
        "tool_calls": None if any(t is None for t in tools) else sum(tools),
        "totals": totals,
        "coverage": {
            "requests": len(requests),
            "with_all_fields": sum(1 for r in requests if all(getattr(r, f) is not None for f in FIELDS)),
            "unknown_fields": unknown,
            "unpriced_models": sorted({r.model if r.model is not None else "unknown"
                                       for r in requests if _rate(r.model, prices) is None}),
            "subagents": sub,
            **lines,
        },
        "cost_usd": cost,
        "cost_known_part": round(known_part, 6),
    }
