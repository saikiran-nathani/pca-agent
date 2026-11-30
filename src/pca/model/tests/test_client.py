"""Unit tests for the model client, against in-process fake servers (httpx.MockTransport).

No network and no model: these prove the client's rules, not a model's quality. The live check
is scripts/probe-fim.py, which refuses to report a pass when no model was run.
"""

from __future__ import annotations

import json

import httpx
import pytest

from pca.model.client import (
    FimUnsupported,
    LlamaCppClient,
    ModelUnavailable,
    OllamaClient,
    _cut_run_on,
    family_for,
    probe_fim,
)

QWEN_TEMPLATE = (
    "{{- if .Suffix }}<|fim_prefix|>{{ .Prompt }}<|fim_suffix|>{{ .Suffix }}<|fim_middle|>"
    "{{- else }}{{ .Prompt }}{{- end }}"
)
CHAT_ONLY_TEMPLATE = "<|im_start|>user\n{{ .Prompt }}<|im_end|>\n<|im_start|>assistant\n"


def ollama(template: str, response: str = "a + b", done_reason: str = "stop", seen: list | None = None):
    def handler(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content)
        if seen is not None:
            seen.append((req.url.path, body))
        if req.url.path == "/api/show":
            return httpx.Response(200, json={"template": template})
        if req.url.path == "/api/generate":
            return httpx.Response(200, json={"response": response, "done_reason": done_reason,
                                             "prompt_eval_count": 20, "eval_count": 4})
        if req.url.path == "/api/chat":
            return httpx.Response(200, json={"message": {"content": "hi"}, "done_reason": "stop"})
        return httpx.Response(404, text="nope")
    return httpx.MockTransport(handler)


# -- family selection ------------------------------------------------------------------------

def test_family_is_chosen_by_name():
    assert family_for("qwen2.5-coder:1.5b-base").name == "qwen-coder"
    assert family_for("starcoder2:3b").name == "starcoder"


def test_unknown_family_is_refused_not_guessed():
    with pytest.raises(FimUnsupported):
        family_for("llama3.1:8b")


# -- the per-model assertion -------------------------------------------------------------------

def test_instruct_template_without_suffix_slot_is_refused():
    # The real trap: Ollama would happily answer this as plain generation.
    c = OllamaClient("qwen2.5-coder:1.5b-instruct", transport=ollama(CHAT_ONLY_TEMPLATE))
    with pytest.raises(FimUnsupported, match=r"\.Suffix"):
        c.fim("def f():\n    return ", "\n")


def test_suffix_slot_with_wrong_family_sentinels_is_refused():
    star = "{{ if .Suffix }}<fim_prefix>{{ .Prompt }}<fim_suffix>{{ .Suffix }}<fim_middle>{{ end }}"
    c = OllamaClient("qwen2.5-coder:1.5b-base", transport=ollama(star))
    with pytest.raises(FimUnsupported, match="sentinels"):
        c.fim("x = ", "\n")


def test_fim_sends_suffix_field_and_never_hand_assembled_tokens():
    seen: list = []
    c = OllamaClient("qwen2.5-coder:1.5b-base", transport=ollama(QWEN_TEMPLATE, seen=seen))
    out = c.fim("def add(a, b):\n    return ", "\n\nprint(add(1, 2))\n")
    assert out.text == "a + b" and out.stop == "stop"
    gen = [b for p, b in seen if p == "/api/generate"]
    assert len(gen) == 1
    body = gen[0]
    assert body["suffix"] == "\n\nprint(add(1, 2))\n"
    assert "<|fim" not in body["prompt"] and body.get("raw") is not True
    assert body["options"]["temperature"] == 0.0
    assert body["options"]["num_ctx"] == 8192  # never left to Ollama's silent default


def test_template_is_checked_once_per_client():
    seen: list = []
    c = OllamaClient("qwen2.5-coder:1.5b-base", transport=ollama(QWEN_TEMPLATE, seen=seen))
    c.fim("a = ", "\n")
    c.fim("b = ", "\n")
    assert [p for p, _ in seen].count("/api/show") == 1


# -- the stop rule -----------------------------------------------------------------------------

def test_run_on_is_cut_at_the_suffix_echo_and_reported():
    suffix = "\n\nresult = compute_total(items)\nprint(result)\n"
    ran_on = "sum(x.price for x in items)\n\nresult = compute_total(items)\nprint(result)\n"
    c = OllamaClient("qwen2.5-coder:1.5b-base", transport=ollama(QWEN_TEMPLATE, response=ran_on))
    out = c.fim("def compute_total(items):\n    return ", suffix)
    assert out.stop == "ran_on" and "ran_on" in out.flags
    assert out.text.strip() == "sum(x.price for x in items)"
    assert out.raw_text == ran_on  # the transcript keeps what was cut


def test_short_suffix_lines_do_not_trigger_a_false_cut():
    text, cut = _cut_run_on("x = 1\nreturn x\n", "\nreturn x\n")
    assert not cut and text == "x = 1\nreturn x\n"


def test_length_stop_is_reported_not_hidden():
    c = OllamaClient("qwen2.5-coder:1.5b-base", transport=ollama(QWEN_TEMPLATE, response="a +", done_reason="length"))
    assert c.fim("return ", "\n").stop == "length"


# -- absence is never success ------------------------------------------------------------------

def test_unreachable_server_raises_rather_than_returning_empty():
    def refuse(req):
        raise httpx.ConnectError("connection refused", request=req)
    c = OllamaClient("qwen2.5-coder:1.5b-base", transport=httpx.MockTransport(refuse))
    with pytest.raises(ModelUnavailable):
        c.fim("a = ", "\n")


def test_missing_model_is_unavailable():
    c = OllamaClient("qwen2.5-coder:1.5b-base", transport=httpx.MockTransport(lambda r: httpx.Response(404, text="model not found")))
    with pytest.raises(ModelUnavailable):
        c.check_fim()


def test_empty_completion_is_a_result_not_an_error():
    c = OllamaClient("qwen2.5-coder:1.5b-base", transport=ollama(QWEN_TEMPLATE, response=""))
    out = c.fim("x = ", "\n")
    assert out.empty and out.stop == "stop"


# -- llama.cpp -----------------------------------------------------------------------------------

def llamacpp(single_token: bool, seen: list | None = None):
    def handler(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content)
        if seen is not None:
            seen.append((req.url.path, body))
        if req.url.path == "/tokenize":
            return httpx.Response(200, json={"tokens": [151659] if single_token else [27, 91, 69, 318]})
        if req.url.path == "/infill":
            return httpx.Response(200, json={"content": "a + b", "stop_type": "eos", "tokens_predicted": 4})
        return httpx.Response(404)
    return httpx.MockTransport(handler)


def test_llamacpp_refuses_a_model_whose_sentinels_split_into_pieces():
    c = LlamaCppClient("qwen2.5-coder", transport=llamacpp(single_token=False))
    with pytest.raises(FimUnsupported, match="single token"):
        c.fim("return ", "\n")


def test_llamacpp_uses_infill_with_prefix_and_suffix_fields():
    seen: list = []
    c = LlamaCppClient("qwen2.5-coder", transport=llamacpp(single_token=True, seen=seen))
    assert c.fim("def add(a, b):\n    return ", "\n").text == "a + b"
    infill = next(b for p, b in seen if p == "/infill")
    assert infill["input_prefix"].endswith("return ") and infill["input_suffix"] == "\n"
    assert sum(p == "/tokenize" for p, _ in seen) == 3


# -- the probe -----------------------------------------------------------------------------------

def test_probe_fails_when_a_wrong_template_answers_fluently():
    # What a broken template looks like: plausible code, not the middle.
    fluent_wrong = "```python\ndef add(a, b):\n    return a + b\n```"
    c = OllamaClient("qwen2.5-coder:1.5b-base", transport=ollama(QWEN_TEMPLATE, response=fluent_wrong))
    r = probe_fim(c)
    assert not r.ok and r.passed == 0 and r.total == 3


def test_a_prompt_that_cannot_fit_the_window_is_refused_not_truncated():
    from pca.model.client import ModelError
    seen: list = []
    c = OllamaClient("qwen2.5-coder:1.5b-base", transport=ollama(QWEN_TEMPLATE, seen=seen), num_ctx=1024)
    with pytest.raises(ModelError, match="window is 1024"):
        c.chat([{"role": "user", "content": "x" * 3000}], max_tokens=512)
    assert not any(p == "/api/chat" for p, _ in seen)  # refused before anything was sent
    c.chat([{"role": "user", "content": "short"}], max_tokens=512)  # fits: sent
