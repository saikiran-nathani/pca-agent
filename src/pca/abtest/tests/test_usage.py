from __future__ import annotations

import json
import time

import pytest

from pca.abtest import usage

M = 1_000_000


def u(fresh=2, read=100, w5=0, w1=50, out=40, thinking=10, drop=()):
    """A usage object in the real shape; keys named in `drop` are removed (5m and 1h by those names)."""
    d = {"input_tokens": fresh, "cache_creation_input_tokens": w5 + w1, "cache_read_input_tokens": read,
         "output_tokens": out, "output_tokens_details": {"thinking_tokens": thinking},
         "server_tool_use": {"web_search_requests": 0, "web_fetch_requests": 0}, "service_tier": "standard",
         "cache_creation": {"ephemeral_1h_input_tokens": w1, "ephemeral_5m_input_tokens": w5},
         "iterations": [{"input_tokens": fresh, "output_tokens": out, "cache_read_input_tokens": read,
                         "cache_creation_input_tokens": w5 + w1, "type": "message"}]}
    for k in drop:
        if k == "5m":
            del d["cache_creation"]["ephemeral_5m_input_tokens"]
        elif k == "1h":
            del d["cache_creation"]["ephemeral_1h_input_tokens"]
        else:
            del d[k]
    return d


def asst(req, block, usage_obj, model="claude-opus-5-5", msg_id=None, sidechain=False):
    """One assistant line: one content block, as Claude Code writes them."""
    return {"type": "assistant", "isSidechain": sidechain, "requestId": req,
            "message": {"model": model, "id": msg_id or "msg_" + req, "type": "message",
                        "role": "assistant", "content": [block], "usage": usage_obj}}


def tool(name="Bash", tid="toolu_1"):
    return {"type": "tool_use", "id": tid, "name": name, "input": {"command": "<...>"}}


THINK = {"type": "thinking", "thinking": "<thinking>", "signature": "<signature>"}
TEXT = {"type": "text", "text": "<text>"}


def write(path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join((r if isinstance(r, str) else json.dumps(r)) + "\n" for r in rows))
    return path


# Real Claude Code 2.1.345 lines (redacted: text, signatures, tool inputs and paths are placeholders).
_REAL_USAGE = {
    "input_tokens": 2, "cache_creation_input_tokens": 35839, "cache_read_input_tokens": 35799,
    "output_tokens": 388, "output_tokens_details": {"thinking_tokens": 51},
    "server_tool_use": {"web_search_requests": 0, "web_fetch_requests": 0}, "service_tier": "standard",
    "cache_creation": {"ephemeral_1h_input_tokens": 35839, "ephemeral_5m_input_tokens": 0},
    "inference_geo": "global",
    "iterations": [{"input_tokens": 2, "output_tokens": 388, "cache_read_input_tokens": 35799,
                    "cache_creation_input_tokens": 35839,
                    "cache_creation": {"ephemeral_5m_input_tokens": 0, "ephemeral_1h_input_tokens": 35839},
                    "type": "message"}],
    "speed": "standard", "fallback_credit": None,
}


def _real_line(uuid, block, index):
    return json.dumps({
        "parentUuid": "6cbf4f42-9005-4066-9e6d-dd29f27927c3", "isSidechain": False,
        "message": {"model": "claude-opus-5-5", "id": "msg_011Ci8vDGqouP7hipxtpDs2d", "type": "message",
                    "role": "assistant", "content": [block], "container": None, "stop_reason": "tool_use",
                    "usage": _REAL_USAGE},
        "apiBlockIndex": index, "requestId": "req_011Ci8vDGVj2vz7336uMEvMk", "type": "assistant",
        "uuid": uuid, "sessionId": "33278f4f-a710-49df-99d5-4e69826eebfe", "version": "2.1.345"})


REAL_MAIN = [
    _real_line("ac750437", {"type": "thinking", "thinking": "<thinking>", "signature": "<signature>"}, 0),
    _real_line("3c10476d", {"type": "tool_use", "id": "toolu_018oDhJG5Aj8RiSkLcLvGXpd",
                            "name": "mcp__ccd_turn__update_plan", "input": {"<input>": "<...>"},
                            "caller": {"type": "direct"}}, 1),
    _real_line("a7dd7484", {"type": "tool_use", "id": "toolu_01Dzd3aU4LAb6phWaHyiwTpb", "name": "Skill",
                            "input": {"<input>": "<...>"}, "caller": {"type": "direct"}}, 2),
    json.dumps({"parentUuid": "3c10476d", "isSidechain": False, "type": "user",
                "message": {"role": "user", "content": [{"tool_use_id": "toolu_018oDhJG5Aj8RiSkLcLvGXpd",
                                                         "type": "tool_result",
                                                         "content": [{"type": "text", "text": "<text>"}]}]},
                "uuid": "e2b929e1", "sessionId": "33278f4f-a710-49df-99d5-4e69826eebfe"}),
]

REAL_SUB = json.dumps({
    "parentUuid": "49db3268", "isSidechain": True, "agentId": "ac21f20e898d7c323",
    "message": {"model": "claude-opus-5-5", "id": "msg_011Ci8wmVoRvm5zQkZrrGuss", "type": "message",
                "role": "assistant",
                "content": [{"type": "tool_use", "id": "toolu_01EG8As4wrBdTGZdf5X7HzaE", "name": "Bash",
                             "input": {"<input>": "<...>"}, "caller": {"type": "direct"}}],
                "usage": {"input_tokens": 2, "cache_creation_input_tokens": 14562,
                          "cache_read_input_tokens": 0, "output_tokens": 489,
                          "output_tokens_details": {"thinking_tokens": 0},
                          "server_tool_use": {"web_search_requests": 0, "web_fetch_requests": 0},
                          "service_tier": "standard",
                          "cache_creation": {"ephemeral_1h_input_tokens": 0,
                                             "ephemeral_5m_input_tokens": 14562},
                          "iterations": [{"input_tokens": 2, "output_tokens": 489,
                                          "cache_read_input_tokens": 0,
                                          "cache_creation_input_tokens": 14562, "type": "message"}]}},
    "requestId": "req_011Ci8wmVZJAcVpYm8egTvYh", "attributionAgent": "card-writer", "type": "assistant",
    "uuid": "1aec0cdc", "sessionId": "33278f4f-a710-49df-99d5-4e69826eebfe", "version": "2.1.345"})

REAL_META = {"agentType": "card-writer", "isBuiltIn": False, "launchedWithDefaults": True,
             "description": "<description>", "toolUseId": "toolu_01QpzGnvfofeci6HWweAYard",
             "spawnDepth": 1, "requestShape": "background", "requestNonInteractive": True,
             "model": "claude-opus-5-5", "modelNotNamed": True, "pickedEffortModel": "claude-opus-5-5"}


def req(model="claude-opus-5-5", **kw):
    base = {"request_id": "x", "model": model, "component": "main", "agent_id": None, "fresh_input": M,
            "cache_read": M, "cache_write_5m": 0, "cache_write_1h": M, "cache_write_total": M, "output": M,
            "thinking": 0, "tool_calls": 0}
    base.update(kw)
    return usage.Request(**base)


def test_real_lines_of_one_request_are_one_request_counted_once(tmp_path):
    p = write(tmp_path / "s.jsonl", REAL_MAIN)
    reqs, cov = usage.read_claude(str(p))
    assert len(reqs) == 1
    r = reqs[0]
    assert (r.request_id, r.model, r.component) == ("req_011Ci8vDGVj2vz7336uMEvMk", "claude-opus-5-5", "main")
    assert (r.fresh_input, r.cache_read, r.cache_write_total, r.cache_write_1h, r.cache_write_5m) == (
        2, 35799, 35839, 35839, 0)
    assert (r.output, r.thinking, r.tool_calls) == (388, 51, 2)
    assert cov.status == "none found" and cov.usage_conflicts == 0 and cov.unreadable_lines == 0


def test_one_request_id_spanning_three_lines_counts_usage_once(tmp_path):
    p = write(tmp_path / "s.jsonl", [asst("r1", THINK, u()), asst("r1", tool(tid="a"), u()),
                                      asst("r1", tool(tid="b"), u())])
    reqs = usage.claude_requests(str(p))
    s = usage.summarise(reqs)
    assert len(reqs) == 1
    assert s["totals"]["fresh_input"] == 2 and s["totals"]["cache_read"] == 100
    assert s["totals"]["output"] == 40 and s["tool_calls"] == 2 and s["turns"] == 1


def test_missing_request_id_falls_back_to_message_id(tmp_path):
    rows = [asst("", THINK, u(), msg_id="msg_x"), asst("", tool(), u(), msg_id="msg_x")]
    for r in rows:
        del r["requestId"]
    reqs = usage.claude_requests(str(write(tmp_path / "s.jsonl", rows)))
    assert len(reqs) == 1 and reqs[0].request_id == "msg_x" and reqs[0].tool_calls == 1


def test_a_missing_cache_read_is_none_and_makes_cost_unknown(tmp_path):
    p = write(tmp_path / "s.jsonl", [asst("r1", TEXT, u(drop=("cache_read_input_tokens",)))])
    reqs = usage.claude_requests(str(p))
    r = reqs[0]
    assert r.cache_read is None
    assert None not in (r.fresh_input, r.cache_write_5m, r.cache_write_1h, r.cache_write_total, r.output,
                        r.thinking)
    s = usage.summarise(reqs)
    unk = s["coverage"]["unknown_fields"]
    assert s["cost_usd"] is None and unk["cache_read"] == 1
    assert all(v == 0 for k, v in unk.items() if k != "cache_read")
    assert s["coverage"]["with_all_fields"] == 0 and s["totals"]["cache_read"] == 0


def test_a_present_zero_is_a_measured_zero(tmp_path):
    reqs = usage.claude_requests(str(write(tmp_path / "s.jsonl", [asst("r1", TEXT, u(read=0))])))
    assert reqs[0].cache_read == 0
    assert isinstance(usage.summarise(reqs)["cost_usd"], float)


def test_tool_calls_and_turns_across_requests(tmp_path):
    rows = [asst("r1", tool(tid="a"), u()), asst("r1", tool(tid="b"), u()), asst("r2", tool(tid="c"), u())]
    s = usage.summarise(usage.claude_requests(str(write(tmp_path / "s.jsonl", rows))))
    assert s["turns"] == 2 and s["tool_calls"] == 3


def test_subagent_transcript_is_read_and_tagged(tmp_path):
    main = write(tmp_path / "s.jsonl", [asst("r1", tool("Agent", "toolu_spawn"), u())])
    sub = write(tmp_path / "s" / "subagents" / "agent-abc.jsonl", [asst("r2", TEXT, u(), sidechain=True)])
    write(tmp_path / "s" / "subagents" / "agent-abc.meta.json",
          [json.dumps({"agentType": "coder", "toolUseId": "toolu_spawn"})])
    write(tmp_path / "s" / "subagents" / "agent-abc.prefix.json", ["{}"])
    reqs, cov = usage.read_claude(str(main))
    assert len(reqs) == 2 and reqs[1].component == "subagent" and reqs[1].agent_id == "abc"
    assert cov.status == "found" and cov.spawn_calls == 1
    assert cov.agents == (usage.SubagentFile("abc", str(sub), "coder", "toolu_spawn", True),)
    assert usage.summarise(reqs, subagents=cov)["coverage"]["subagents"] == {
        "status": "found", "transcripts": 1, "spawn_calls": 1, "unlinked": 0}


def test_real_subagent_line_parses(tmp_path):
    sid = "33278f4f-a710-49df-99d5-4e69826eebfe"
    main = write(tmp_path / f"{sid}.jsonl", REAL_MAIN)
    write(tmp_path / sid / "subagents" / "agent-ac21f20e898d7c323.jsonl", [REAL_SUB])
    write(tmp_path / sid / "subagents" / "agent-ac21f20e898d7c323.meta.json", [json.dumps(REAL_META)])
    reqs, cov = usage.read_claude(str(main))
    assert len(reqs) == 2
    r = reqs[1]
    assert r.request_id == "req_011Ci8wmVZJAcVpYm8egTvYh"
    assert (r.cache_write_5m, r.cache_write_1h, r.cache_read, r.output, r.thinking, r.tool_calls) == (
        14562, 0, 0, 489, 0, 1)
    assert cov.agents[0].agent_type == "card-writer" and cov.agents[0].linked is False


def test_no_subagent_dir_and_no_spawn_is_none_found(tmp_path):
    _, cov = usage.read_claude(str(write(tmp_path / "s.jsonl", [asst("r1", tool(), u())])))
    assert cov.status == "none found" and cov.agents == ()


def test_spawn_without_subagent_transcript_is_missing(tmp_path):
    reqs, cov = usage.read_claude(str(write(tmp_path / "s.jsonl", [asst("r1", tool("Agent", "t1"), u())])))
    assert cov.status == "missing" and cov.spawn_calls == 1
    assert usage.summarise(reqs, subagents=cov)["coverage"]["subagents"]["status"] == "missing"


def test_summary_without_coverage_says_not_checked():
    c = usage.summarise([req()])["coverage"]
    assert c["subagents"]["status"] == "not checked" and c["subagents"]["transcripts"] is None
    assert c["unreadable_lines"] is None


def test_opus_fixture_costs_32_2():
    r = req()
    assert usage.price(r) == pytest.approx(32.2)
    s = usage.summarise([r])
    assert s["cost_usd"] == pytest.approx(32.2) and s["cost_known_part"] == pytest.approx(32.2)
    assert s["price_version"] == "anthropic-2026-12"


def test_same_fixture_with_write5m_absent_has_known_part_only(tmp_path):
    line = asst("r1", TEXT, u(fresh=M, read=M, w5=0, w1=M, out=M, thinking=0, drop=("5m",)))
    reqs = usage.claude_requests(str(write(tmp_path / "s.jsonl", [line])))
    assert reqs[0].cache_write_5m is None and reqs[0].cache_write_1h == 1000000
    assert usage.price(reqs[0]) is None
    s = usage.summarise(reqs)
    assert s["cost_usd"] is None and s["cost_known_part"] == pytest.approx(32.2)
    assert s["coverage"]["unknown_fields"]["cache_write_5m"] == 1


def test_sonnet_is_priced():
    r = req("claude-sonnet-5-5", cache_write_5m=M)
    assert usage.price(r) == pytest.approx(18.6)


def test_unknown_model_has_no_cost_but_keeps_tokens():
    rs = [req("claude-haiku-5-5", cache_write_5m=M), req("claude-opus-5-50", cache_write_5m=M),
          req(None, cache_write_5m=M)]
    assert all(usage.price(r) is None for r in rs)
    s = usage.summarise(rs)
    assert s["cost_usd"] is None and s["cost_known_part"] == 0.0 and s["totals"]["fresh_input"] == 3000000
    assert s["coverage"]["unpriced_models"] == ["claude-haiku-5-5", "claude-opus-5-50", "unknown"]


def test_dated_model_id_matches_its_price():
    assert usage.price(req("claude-opus-5-5-20261201")) == pytest.approx(32.2)


def test_thinking_is_not_added_to_output(tmp_path):
    p = write(tmp_path / "s.jsonl", [asst("r1", TEXT, u(out=100, thinking=40))])
    s = usage.summarise(usage.claude_requests(str(p)))
    assert s["totals"]["output"] == 100 and s["totals"]["thinking"] == 40
    p2 = write(tmp_path / "t.jsonl", [asst("r1", TEXT, u(fresh=0, read=0, w5=0, w1=0, out=M, thinking=M // 2))])
    assert usage.price(usage.claude_requests(str(p2))[0]) == pytest.approx(20.0)


def test_synthetic_and_user_lines_are_skipped(tmp_path):
    syn = asst("", TEXT, u(), model="<synthetic>")
    del syn["requestId"]
    user = {"type": "user", "message": {"role": "user", "content": [{"type": "tool_result"}]}}
    p = write(tmp_path / "s.jsonl", [asst("r1", TEXT, u()), syn, user, "{not json", "[1, 2]"])
    reqs, cov = usage.read_claude(str(p))
    assert len(reqs) == 1 and cov.synthetic_skipped == 1 and cov.unreadable_lines == 2


def test_lines_with_different_usage_keep_the_first_and_count_a_conflict(tmp_path):
    rows = [asst("r1", THINK, u(out=10)), asst("r1", tool(), u(out=99)), asst("r1", tool(tid="b"), u(out=77))]
    reqs, cov = usage.read_claude(str(write(tmp_path / "s.jsonl", rows)))
    assert reqs[0].output == 10 and reqs[0].tool_calls == 2 and cov.usage_conflicts == 1


def test_empty_transcript(tmp_path):
    p = tmp_path / "s.jsonl"
    p.write_text("")
    reqs = usage.claude_requests(str(p))
    s = usage.summarise(reqs)
    assert reqs == [] and s["turns"] == 0 and s["tool_calls"] == 0
    assert s["cost_usd"] == 0.0 and s["cost_known_part"] == 0.0
    assert all(v == 0 for v in s["totals"].values())


def test_missing_transcript_raises(tmp_path):
    with pytest.raises(FileNotFoundError):
        usage.claude_requests(str(tmp_path / "nope.jsonl"))


def test_codex_lines_are_provisional(tmp_path):
    rows = [{"type": "turn.completed", "usage": {"input_tokens": 1000, "cached_input_tokens": 600,
                                                  "output_tokens": 50, "reasoning_output_tokens": 20}},
            {"type": "item.completed"},
            {"type": "turn.completed", "usage": {"input_tokens": 10}}]
    reqs = usage.codex_requests(str(write(tmp_path / "c.jsonl", rows)))
    assert len(reqs) == 2
    a, b = reqs
    assert (a.fresh_input, a.cache_read, a.output, a.thinking) == (400, 600, 50, 20)
    assert a.cache_write_5m is None and a.tool_calls is None and a.provisional and a.request_id == "codex-1"
    assert b.fresh_input is None and b.cache_read is None and b.output is None
    s = usage.summarise(reqs)
    assert s["provisional"] is True and s["tool_calls"] is None and s["cost_usd"] is None
    assert s["coverage"]["unpriced_models"] == ["unknown"]


def test_five_thousand_lines_parse_under_a_second(tmp_path):
    rows = []
    for i in range(1500):
        ui = u(drop=("cache_read_input_tokens",)) if i % 10 == 0 else u()
        rows += [asst(f"r{i}", THINK, ui), asst(f"r{i}", tool(tid=f"t{i}"), ui),
                 {"type": "user", "message": {"role": "user", "content": [
                     {"type": "tool_result", "tool_use_id": f"t{i}",
                      "content": [{"type": "text", "text": "x" * 2000}]}]}}]
    main = write(tmp_path / "s.jsonl", rows)
    subrows = []
    for j in range(250):
        subrows += [asst(f"s{j}", THINK, u()), asst(f"s{j}", tool(tid=f"st{j}"), u())]
    write(tmp_path / "s" / "subagents" / "agent-sub.jsonl", subrows)
    t0 = time.perf_counter()
    reqs, cov = usage.read_claude(str(main))
    s = usage.summarise(reqs, subagents=cov)
    elapsed = time.perf_counter() - t0
    print(f"TIMING read_claude 5000 lines {elapsed:.3f}s")
    assert s["turns"] == 1750 and s["tool_calls"] == 1750
    assert s["coverage"]["unknown_fields"]["cache_read"] == 150
    assert s["coverage"]["with_all_fields"] == 1600
    assert s["coverage"]["subagents"]["status"] == "found"
    assert elapsed < 1.0
