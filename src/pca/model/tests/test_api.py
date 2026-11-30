import json

import httpx
import pytest

from pca.model.api import AnthropicClient, OpenAICompatClient
from pca.model.client import FimUnsupported, ModelError, ModelUnavailable, OllamaClient


def _mock(payload, status=200):
    seen = []

    def handler(req: httpx.Request) -> httpx.Response:
        seen.append(req)
        return httpx.Response(status, json=payload)

    return httpx.MockTransport(handler), seen


ANTH = {"content": [{"type": "text", "text": "ab"}, {"type": "text", "text": "cd"}],
        "stop_reason": "max_tokens", "usage": {"input_tokens": 11, "output_tokens": 4}}


def test_anthropic_request_and_response():
    tr, seen = _mock(ANTH)
    c = AnthropicClient("claude-x", api_key="k1", transport=tr)
    out = c.chat([{"role": "system", "content": "be brief"}, {"role": "user", "content": "hi"}],
                 stop=["END"], seed=3)
    r = seen[0]
    assert str(r.url) == "https://api.anthropic.com/v1/messages"
    assert r.headers["x-api-key"] == "k1" and r.headers["anthropic-version"] == "2023-06-01"
    body = json.loads(r.content)
    assert body["system"] == "be brief" and body["stop_sequences"] == ["END"]
    assert body["messages"] == [{"role": "user", "content": "hi"}] and "seed" not in body
    assert out.text == "abcd" and out.stop == "length"
    assert (out.prompt_tokens, out.completion_tokens) == (11, 4)


def test_anthropic_json_format_and_omitted_fields():
    tr, seen = _mock(ANTH)
    AnthropicClient("m", api_key="k", transport=tr).chat([{"role": "user", "content": "q"}], format="json")
    body = json.loads(seen[0].content)
    assert body["messages"][-1]["content"] == "q\n\nAnswer with one JSON object and nothing else."
    assert "system" not in body and "stop_sequences" not in body


def test_anthropic_errors(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    tr, _ = _mock(ANTH)
    with pytest.raises(ModelUnavailable, match="ANTHROPIC_API_KEY"):
        AnthropicClient("m", transport=tr).chat([{"role": "user", "content": "q"}])
    tr, _ = _mock({"error": "x"}, status=500)
    c = AnthropicClient("m", api_key="k", transport=tr)
    with pytest.raises(ModelError):
        c.chat([{"role": "user", "content": "q"}])
    with pytest.raises(FimUnsupported):
        c.fim("a", "b")


OAI = {"choices": [{"message": {"content": "hey"}, "finish_reason": "length"}],
       "usage": {"prompt_tokens": 7, "completion_tokens": 2}}


def test_openai_body_and_parse():
    tr, seen = _mock(OAI)
    c = OpenAICompatClient("m", "http://x:1", api_key="sk-1", transport=tr)
    out = c.chat([{"role": "user", "content": "q"}], seed=5, stop=["Z"], format="json")
    body = json.loads(seen[0].content)
    assert body["seed"] == 5 and body["stop"] == ["Z"] and body["response_format"] == {"type": "json_object"}
    assert str(seen[0].url) == "http://x:1/v1/chat/completions"
    assert seen[0].headers["authorization"] == "Bearer sk-1"
    assert out.text == "hey" and out.stop == "length" and out.prompt_tokens == 7


def test_openai_no_key_no_auth(monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    tr, seen = _mock(OAI)
    OpenAICompatClient("m", "http://x:1", transport=tr).chat([{"role": "user", "content": "q"}])
    assert "authorization" not in seen[0].headers
    body = json.loads(seen[0].content)
    assert "seed" not in body and "response_format" not in body
    with pytest.raises(FimUnsupported):
        OpenAICompatClient("m", "http://x:1", transport=tr).fim("a", "b")


def test_ollama_chat_format():
    tr, seen = _mock({"message": {"content": "{}"}})
    c = OllamaClient("m", transport=tr)
    c.chat([{"role": "user", "content": "q"}], format={"type": "object"})
    c.chat([{"role": "user", "content": "q"}])
    assert json.loads(seen[0].content)["format"] == {"type": "object"}
    assert "format" not in json.loads(seen[1].content)
