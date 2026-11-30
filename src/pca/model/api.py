"""API backends: the Anthropic Messages API and any OpenAI-compatible chat endpoint.

Same `chat()` contract as `OllamaClient`; neither has a fill-in-the-middle endpoint.
"""

from __future__ import annotations

import os
import time

import httpx

from pca.model.client import Completion, FimUnsupported, ModelUnavailable, _post

_JSON_INSTRUCTION = "\n\nAnswer with one JSON object and nothing else."


class AnthropicClient:
    def __init__(self, model: str, *, api_key: str | None = None, base_url: str = "https://api.anthropic.com",
                 timeout_s: float = 600.0, transport: httpx.BaseTransport | None = None) -> None:
        self.model = model
        self.base_url = base_url.rstrip("/")
        self._key = api_key or os.environ.get("ANTHROPIC_API_KEY")
        self._http = httpx.Client(timeout=timeout_s, transport=transport)

    def close(self) -> None:
        self._http.close()

    def chat(self, messages: list[dict], *, max_tokens: int = 512, temperature: float = 0.0,
             seed: int | None = None, stop: list[str] | None = None,
             format: dict | str | None = None) -> Completion:
        key = self._key or os.environ.get("ANTHROPIC_API_KEY")
        if not key:
            raise ModelUnavailable("ANTHROPIC_API_KEY is not set")
        system = "\n\n".join(str(m.get("content", "")) for m in messages if m.get("role") == "system")
        msgs = [dict(m) for m in messages if m.get("role") != "system"]
        if format == "json" and msgs:
            for m in reversed(msgs):
                if m.get("role") == "user":
                    m["content"] = str(m.get("content", "")) + _JSON_INSTRUCTION
                    break
        body: dict = {"model": self.model, "max_tokens": max_tokens, "temperature": temperature, "messages": msgs}
        if system:
            body["system"] = system
        if stop is not None:
            body["stop_sequences"] = stop
        headers = {"x-api-key": key, "anthropic-version": "2023-06-01", "content-type": "application/json"}
        t0 = time.monotonic()
        d = _post(_Headered(self._http, headers), f"{self.base_url}/v1/messages", body)
        text = "".join(b.get("text", "") for b in d.get("content", []) if b.get("type") == "text")
        usage = d.get("usage", {})
        return Completion(
            text=text, raw_text=text, model=self.model,
            stop="length" if d.get("stop_reason") == "max_tokens" else "stop",
            prompt_tokens=usage.get("input_tokens", 0), completion_tokens=usage.get("output_tokens", 0),
            wall_ms=int((time.monotonic() - t0) * 1000),
        )

    def fim(self, *a, **k):
        raise FimUnsupported("the Anthropic API has no fill-in-the-middle endpoint")


class OpenAICompatClient:
    def __init__(self, model: str, base_url: str, *, api_key: str | None = None, timeout_s: float = 600.0,
                 transport: httpx.BaseTransport | None = None) -> None:
        self.model = model
        self.base_url = base_url.rstrip("/")
        self._key = api_key or os.environ.get("OPENAI_API_KEY")
        self._http = httpx.Client(timeout=timeout_s, transport=transport)

    def close(self) -> None:
        self._http.close()

    def chat(self, messages: list[dict], *, max_tokens: int = 512, temperature: float = 0.0,
             seed: int | None = None, stop: list[str] | None = None,
             format: dict | str | None = None) -> Completion:
        body: dict = {"model": self.model, "messages": messages, "max_tokens": max_tokens,
                      "temperature": temperature}
        if seed is not None:
            body["seed"] = seed
        if stop:
            body["stop"] = stop
        if format == "json":
            body["response_format"] = {"type": "json_object"}
        headers = {"Authorization": f"Bearer {self._key}"} if self._key else {}
        t0 = time.monotonic()
        d = _post(_Headered(self._http, headers), f"{self.base_url}/v1/chat/completions", body)
        choice = (d.get("choices") or [{}])[0]
        text = choice.get("message", {}).get("content") or ""
        usage = d.get("usage", {})
        return Completion(
            text=text, raw_text=text, model=self.model,
            stop="length" if choice.get("finish_reason") == "length" else "stop",
            prompt_tokens=usage.get("prompt_tokens", 0), completion_tokens=usage.get("completion_tokens", 0),
            wall_ms=int((time.monotonic() - t0) * 1000),
        )

    def fim(self, *a, **k):
        raise FimUnsupported("no fill-in-the-middle endpoint on this backend")


class _Headered:
    """Adapts an httpx.Client to `_post`, which calls `client.post(url, json=body)`, adding headers."""

    def __init__(self, http: httpx.Client, headers: dict) -> None:
        self._http, self._headers = http, headers

    def post(self, url: str, json: dict) -> httpx.Response:
        return self._http.post(url, json=json, headers=self._headers)
