"""Tests for the Claude CLI backend, with a fake runner (the real binary is never run)."""

from __future__ import annotations

import json
import os
import subprocess
from types import SimpleNamespace

import pytest

from pca.model.claude_cli import ClaudeCliClient
from pca.model.client import ModelError, ModelUnavailable

USAGE = {
    "input_tokens": 2,
    "cache_creation_input_tokens": 5099,
    "cache_read_input_tokens": 649,
    "output_tokens": 4,
}


def payload(result="hi", **over):
    d = {
        "result": result,
        "is_error": False,
        "stop_reason": "end_turn",
        "usage": USAGE,
        "total_cost_usd": 0.02,
    }
    d.update(over)
    return json.dumps(d)


class Fake:
    def __init__(self, stdout=None, returncode=0, stderr="", exc=None):
        self.stdout = payload() if stdout is None else stdout
        self.returncode = returncode
        self.stderr = stderr
        self.exc = exc
        self.calls = []

    def __call__(self, argv, **kw):
        if self.exc:
            raise self.exc
        kw["cwd_listing"] = os.listdir(kw["cwd"]) if os.path.isdir(kw["cwd"]) else None
        self.calls.append((argv, kw))
        return SimpleNamespace(returncode=self.returncode, stdout=self.stdout, stderr=self.stderr)


MSGS = [{"role": "system", "content": "SYS"}, {"role": "user", "content": "hello"}]


def test_argv_stdin_system_cwd():
    f = Fake()
    ClaudeCliClient("sonnet", run=f).chat(MSGS)
    argv, kw = f.calls[0]
    assert argv == [
        "claude", "-p", "--output-format", "json", "--tools", "", "--no-session-persistence",
        "--model", "sonnet", "--system-prompt", "SYS",
    ]  # fmt: skip
    assert kw["input"] == "USER:\nhello"
    assert kw["cwd_listing"] == []
    assert not os.path.exists(kw["cwd"])


def test_no_system_prompt_flag_without_system():
    f = Fake()
    ClaudeCliClient("m", run=f).chat([{"role": "user", "content": "x"}])
    assert "--system-prompt" not in f.calls[0][0]


def test_tokens_and_cost_accumulate():
    c = ClaudeCliClient("m", run=Fake())
    r = c.chat(MSGS)
    assert (r.prompt_tokens, r.completion_tokens) == (5750, 4)
    assert r.model == "m"
    assert c.spent_usd == pytest.approx(0.02)
    c.chat(MSGS)
    assert c.spent_usd == pytest.approx(0.04)


def test_json_format_appends_instruction():
    f = Fake()
    ClaudeCliClient("m", run=f).chat(MSGS, format="json")
    assert f.calls[0][1]["input"].endswith("\n\nAnswer with one JSON object and nothing else.")


def test_stop_cuts_text_not_raw():
    f = Fake(stdout=payload("abc END def"))
    r = ClaudeCliClient("m", run=f).chat(MSGS, stop=["END"])
    assert r.text == "abc "
    assert r.raw_text == "abc END def"


def test_stop_reason_length():
    f = Fake(stdout=payload(stop_reason="max_tokens"))
    assert ClaudeCliClient("m", run=f).chat(MSGS).stop == "length"


def test_errors():
    with pytest.raises(ModelUnavailable):
        ClaudeCliClient("m", run=Fake(exc=FileNotFoundError())).chat(MSGS)
    with pytest.raises(ModelError):
        ClaudeCliClient("m", run=Fake(exc=subprocess.TimeoutExpired("claude", 1))).chat(MSGS)
    with pytest.raises(ModelUnavailable):
        ClaudeCliClient("m", run=Fake(returncode=1, stderr="boom")).chat(MSGS)
    with pytest.raises(ModelError):
        ClaudeCliClient("m", run=Fake(stdout=payload("bad", is_error=True))).chat(MSGS)
    with pytest.raises(ModelUnavailable):
        ClaudeCliClient("m", run=Fake(stdout="not json")).chat(MSGS)


def test_no_base_url():
    assert not hasattr(ClaudeCliClient("m"), "base_url")
