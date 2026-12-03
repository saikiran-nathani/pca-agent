"""API backends: the Anthropic Messages API and any OpenAI-compatible chat endpoint.

Same `chat()` contract as `OllamaClient`; neither has a fill-in-the-middle endpoint.

Every API key is bound to one origin (scheme, host and port) and joins only a request for that origin. A key
passed as `api_key` belongs to the `base_url` it came with. A key from the environment belongs to its provider:
ANTHROPIC_API_KEY to api.anthropic.com, and OPENAI_API_KEY to OPENAI_BASE_URL if that is set (where the OpenAI
SDK sends it), else api.openai.com. So `--model openai:<id> --url <server>` no longer hands <server>, the
default local Ollama included, the OpenAI key (docs/codex review.md, section 5). Redirects are refused.
"""

from __future__ import annotations

import os
import time

import httpx

from pca.model.client import Completion, FimUnsupported, ModelError, ModelUnavailable, _post

_JSON_INSTRUCTION = "\n\nAnswer with one JSON object and nothing else."
ANTHROPIC_URL = "https://api.anthropic.com"
OPENAI_URL = "https://api.openai.com"
_DEFAULT_PORTS = {"http": 80, "https": 443}


class AnthropicClient:
    def __init__(self, model: str, *, api_key: str | None = None, base_url: str = ANTHROPIC_URL,
                 timeout_s: float = 600.0, transport: httpx.BaseTransport | None = None) -> None:
        self.model = model
        self.base_url = base_url.rstrip("/")
        self._key = (_Key("x-api-key", api_key, self.base_url, "the api_key") if api_key
                     else _anthropic_env_key())
        # Never follow a redirect: httpx strips only `Authorization` when it leaves the origin, so
        # `x-api-key` would go with it, and on a 307 or 308 so would the prompt.
        self._http = httpx.Client(timeout=timeout_s, transport=transport, follow_redirects=False)

    def close(self) -> None:
        self._http.close()

    def chat(self, messages: list[dict], *, max_tokens: int = 512, temperature: float = 0.0,
             seed: int | None = None, stop: list[str] | None = None,
             format: dict | str | None = None) -> Completion:
        key = self._key or _anthropic_env_key()  # a key exported after construction still counts
        if key is None:
            raise ModelUnavailable("ANTHROPIC_API_KEY is not set")
        url = f"{self.base_url}/v1/messages"
        if not key.fits(url):  # the API always needs a key, so a call without one is not worth making
            raise ModelUnavailable(key.refusal(url))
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
        headers = {"anthropic-version": "2023-06-01", "content-type": "application/json"}
        t0 = time.monotonic()
        d = _post(_Headered(self._http, headers, key), url, body)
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
        env_key = os.environ.get("OPENAI_API_KEY")
        if api_key:
            self._key: _Key | None = _Key("Authorization", f"Bearer {api_key}", self.base_url, "the api_key")
        elif env_key:
            self._key = _Key("Authorization", f"Bearer {env_key}", os.environ.get("OPENAI_BASE_URL") or OPENAI_URL,
                             "OPENAI_API_KEY",
                             fix="if OPENAI_API_KEY is that server's own key, set OPENAI_BASE_URL to the server's URL")
        else:
            self._key = None
        self._http = httpx.Client(timeout=timeout_s, transport=transport, follow_redirects=False)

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
        t0 = time.monotonic()
        # A server off the key's origin gets the call without the key, as when none is set: local
        # servers need none, and one that does answers 401, which names the binding.
        d = _post(_Headered(self._http, {}, self._key), f"{self.base_url}/v1/chat/completions", body)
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


def _origin(url: str) -> str | None:
    """`scheme://host:port`, the unit a key is bound to; the path never counts. httpx parses it, as it parses
    the request itself. The port is always written out, because httpx keeps `:443` after an upper-case
    scheme. Anything without an http(s) scheme and a host, or that httpx cannot parse, has no origin, and so
    matches nothing. `.host` is read inside the `try`: httpx decodes IDNA only when it is read, and an
    invalid label then raises a ValueError, not InvalidURL."""
    try:
        u = httpx.URL(url)
        scheme, host, port = u.scheme, u.host, u.port
    except (httpx.InvalidURL, ValueError):
        return None
    if scheme not in _DEFAULT_PORTS or not host:
        return None
    host = f"[{host}]" if ":" in host else host
    return f"{scheme}://{host}:{port or _DEFAULT_PORTS[scheme]}"


def _bare(url: str) -> str:
    """The URL for a message, without the userinfo that can hold a password."""
    try:
        return str(httpx.URL(url).copy_with(userinfo=b""))
    except (httpx.InvalidURL, ValueError):
        return "an unusable URL"


class _Key:
    """An API key: the header that carries it, and the one origin it may be sent to."""

    def __init__(self, header: str, value: str, home: str, name: str, fix: str = "") -> None:
        self.header, self.value, self.name, self.fix = header, value, name, fix
        self.origin = _origin(home)

    def fits(self, url: str) -> bool:
        return self.origin is not None and _origin(url) == self.origin

    def refusal(self, url: str) -> str:
        """Why the key stayed home. Origins only: no path, and no userinfo that could hold a password."""
        why = (f"{self.name} is bound to {self.origin or 'no usable URL'}, "
               f"so it is not sent to {_origin(url) or 'an unusable URL'}")
        return f"{why}; {self.fix}" if self.fix else why

    def __repr__(self) -> str:  # a dump of a client never shows the key
        return f"<{self.name} for {self.origin}>"


def _anthropic_env_key() -> _Key | None:
    """ANTHROPIC_API_KEY, bound to api.anthropic.com. ANTHROPIC_BASE_URL is not read, as it never was here: a
    Claude Code session may set it for its own proxy, and reading it would move the key there."""
    value = os.environ.get("ANTHROPIC_API_KEY")
    return _Key("x-api-key", value, ANTHROPIC_URL, "ANTHROPIC_API_KEY",
                fix="pass api_key to use another endpoint") if value else None


class _Headered:
    """Adapts an httpx.Client to `_post`, which calls `client.post(url, json=body)`, adding headers.

    The one place a key joins a request, and only a request whose own URL is on the key's origin."""

    def __init__(self, http: httpx.Client, headers: dict, key: _Key | None = None) -> None:
        self._http, self._headers, self._key = http, headers, key

    def post(self, url: str, json: dict) -> httpx.Response:
        headers = dict(self._headers)
        withheld = self._key is not None and not self._key.fits(url)
        if self._key is not None and not withheld:
            headers[self._key.header] = self._key.value
        r = self._http.post(url, json=json, headers=headers)
        if 300 <= r.status_code < 400:
            raise ModelError(f"{_bare(url)}: {r.status_code} redirect to {r.headers.get('location', '')[:200]!r} "
                             "refused; redirects are never followed")
        if withheld and r.status_code in (401, 403):
            raise ModelError(f"{_bare(url)}: {r.status_code} {r.text[:300]}; {self._key.refusal(url)}")
        return r
