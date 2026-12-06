"""The model gateway: answer cache, usage accounting, and secret redaction.

Every model call goes through one place so that three things hold everywhere:
a deterministic request is answered from disk the second time (a cache hit costs
0 tokens and 0 ms), usage is counted in one ledger, and nothing that looks like a
secret leaves the machine for a non-local backend.

Known limit: the cache key holds the model tag, not its weights digest (the client does not expose
one), so re-pulling the same tag serves the old cached answers until the cache is cleared.
"""

from __future__ import annotations

import hashlib
import inspect
import ipaddress
import json
import os
import re
import tempfile
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlparse

from pca.model.client import Completion

_REDACTED = "[REDACTED]"

_WHOLE = [
    re.compile(r"AKIA[0-9A-Z]{16}"),
    re.compile(r"gh[pousr]_[A-Za-z0-9]{36,}"),
    re.compile(r"sk-ant-[A-Za-z0-9_\-]{20,}"),
    re.compile(r"sk-[A-Za-z0-9_\-]{20,}"),
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z ]*PRIVATE KEY-----"),
]
_ASSIGN = re.compile(
    r"(?i)(\b[A-Z0-9_]*(?:api[_-]?key|secret|token|passw(?:or)?d)[A-Z0-9_]*\b)(\s*[:=]\s*['\"]?)([^\s'\"]{8,})"
)


def redact(text: str) -> tuple[str, int]:
    """Replace secrets with [REDACTED]; return (text, number of replacements)."""
    total = 0
    for pat in _WHOLE:
        text, n = pat.subn(_REDACTED, text)
        total += n
    # Assignments run last so a value already redacted is not counted twice
    # (the 10-char marker would otherwise match the 8+ value rule).
    def _sub(m: re.Match) -> str:
        if m.group(3).startswith(_REDACTED):
            return m.group(0)
        return m.group(1) + m.group(2) + _REDACTED

    count = 0

    def _counting(m: re.Match) -> str:
        nonlocal count
        out = _sub(m)
        if out != m.group(0):
            count += 1
        return out

    text = _ASSIGN.sub(_counting, text)
    return text, total + count


def _is_local(url: str) -> bool:
    host = urlparse(url).hostname or ""
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _first_json_object(text: str):
    text = re.sub(r"```(?:json)?", "", text)
    dec = json.JSONDecoder()
    i = text.find("{")
    while i != -1:
        try:
            obj, _ = dec.raw_decode(text, i)
            return obj
        except ValueError:
            i = text.find("{", i + 1)
    return None


@dataclass
class Usage:
    calls: int = 0
    cache_hits: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    prompt_ms: int = 0
    gen_ms: int = 0
    redactions: int = 0
    tokens_sent_off_machine: int = 0
    format_calls: int = 0
    format_failures: int = 0


class Gateway:
    def __init__(self, client, *, cache_dir: str | None = None, cache: bool = True,
                 redact_local: bool = False):
        self.client = client
        self.cache = cache
        self.redact_local = redact_local
        self.cache_dir = Path(cache_dir) if cache_dir else Path.home() / ".cache" / "pca" / "answers"
        self.usage = Usage()

    @property
    def local(self) -> bool:
        # Fail closed: a client that does not say where it sends prompts is treated as remote,
        # so its prompts are redacted and its tokens counted as leaving the machine.
        url = getattr(self.client, "base_url", None)
        return bool(url) and _is_local(url)

    # -- internals -------------------------------------------------------
    def _redact(self, text: str) -> str:
        if not (not self.local or self.redact_local):
            return text
        out, n = redact(text)
        self.usage.redactions += n
        return out

    def _path(self, key: str) -> Path:
        return self.cache_dir / key[:2] / f"{key}.json"

    def _key(self, kind, payload, max_tokens, temperature, seed, stop, format=None) -> str:
        blob = json.dumps(
            {
                "model": getattr(self.client, "model", ""),
                "num_ctx": getattr(self.client, "num_ctx", None),
                "base_url": getattr(self.client, "base_url", ""),
                "kind": kind,
                "payload": payload,
                "max_tokens": max_tokens,
                "temperature": temperature,
                "seed": seed,
                "stop": stop,
                "format": format,
            },
            sort_keys=True,
        )
        return hashlib.sha256(blob.encode()).hexdigest()

    def _read(self, key: str) -> Completion | None:
        try:
            d = json.loads(self._path(key).read_text())
            return Completion(
                text=d["text"], stop=d["stop"], prompt_tokens=d["prompt_tokens"],
                completion_tokens=d["completion_tokens"], wall_ms=0, model=d["model"],
                raw_text=d["text"], flags=[*d.get("flags", []), "cached"],
            )
        except (OSError, ValueError, KeyError, TypeError):
            return None

    def _write(self, key: str, c: Completion) -> None:
        path = self._path(key)
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
        try:
            with os.fdopen(fd, "w") as f:
                json.dump(
                    {"text": c.text, "stop": c.stop, "prompt_tokens": c.prompt_tokens,
                     "completion_tokens": c.completion_tokens, "model": c.model,
                     "flags": [x for x in c.flags if x != "cached"]},
                    f,
                )
            os.replace(tmp, path)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise

    def _run(self, kind, payload, call, max_tokens, temperature, seed, stop, format=None) -> Completion:
        # A backend that cannot pin its sampling (the Claude CLI ignores temperature and seed) is
        # never cached: a cached answer would replay one sample as if it were the only one.
        pinned = getattr(self.client, "pins_temperature", True)
        deterministic = pinned and (temperature == 0.0 or seed is not None)
        key = self._key(kind, payload, max_tokens, temperature, seed, stop, format)
        if self.cache and deterministic:
            hit = self._read(key)
            if hit is not None:
                self.usage.calls += 1
                self.usage.cache_hits += 1
                return hit
        c = call()
        u = self.usage
        u.calls += 1
        u.prompt_tokens += c.prompt_tokens
        u.completion_tokens += c.completion_tokens
        u.prompt_ms += c.prompt_ms
        u.gen_ms += c.gen_ms
        if not self.local:
            u.tokens_sent_off_machine += c.prompt_tokens + c.completion_tokens
        if self.cache and deterministic:
            self._write(key, c)
        return c

    # -- API -------------------------------------------------------------
    def chat(self, messages: list[dict], *, max_tokens: int = 512, temperature: float = 0.0,
             seed: int | None = 0, stop: list[str] | None = None,
             format: dict | str | None = None) -> Completion:
        msgs = []
        for m in messages:
            m = dict(m)
            if isinstance(m.get("content"), str):
                m["content"] = self._redact(m["content"])
            elif isinstance(m.get("content"), list):
                m["content"] = [
                    {**part, "text": self._redact(part["text"])}
                    if isinstance(part, dict) and isinstance(part.get("text"), str) else part
                    for part in m["content"]
                ]
            msgs.append(m)
        extra: dict = {}
        if format is not None and self._accepts_format():
            extra["format"] = format
        return self._run(
            "chat", msgs,
            lambda: self.client.chat(msgs, max_tokens=max_tokens, temperature=temperature,
                                     seed=seed, stop=stop, **extra),
            max_tokens, temperature, seed, stop, format,
        )

    def _accepts_format(self) -> bool:
        try:
            return "format" in inspect.signature(self.client.chat).parameters
        except (TypeError, ValueError):
            return False

    def chat_json(self, messages: list[dict], *, keys: list[str], max_tokens: int = 300,
                  temperature: float = 0.0, seed: int = 0,
                  retries: int = 1) -> tuple[dict | None, Completion]:
        """A short structured answer, forced to JSON where the backend can. It counts only if the first
        JSON object is a dict holding every key in `keys`; on failure retry with seed + 1."""
        c: Completion | None = None
        for attempt in range(retries + 1):
            c = self.chat(messages, max_tokens=max_tokens, temperature=temperature,
                          seed=seed + attempt, format="json")
            self.usage.format_calls += 1
            obj = _first_json_object(c.text)
            if isinstance(obj, dict) and all(k in obj for k in keys):
                return obj, c
            self.usage.format_failures += 1
        assert c is not None
        return None, c

    def fim(self, prefix: str, suffix: str, *, max_tokens: int = 64, temperature: float = 0.0,
            seed: int | None = 0, stop: list[str] | None = None) -> Completion:
        p, s = self._redact(prefix), self._redact(suffix)
        return self._run(
            "fim", [p, s],
            lambda: self.client.fim(p, s, max_tokens=max_tokens, temperature=temperature,
                                    seed=seed, stop=stop),
            max_tokens, temperature, seed, stop,
        )
