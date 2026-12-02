"""A logging reverse proxy between a coding agent and a local Ollama server.

Every request is forwarded unchanged (one exception: an OpenAI stream gets
``stream_options.include_usage`` switched on, and the extra usage event is hidden again), every
response is streamed back unchanged, and one JSON line per request is appended to a log:
tokens, how much of the prompt repeats the previous one, and how many tool calls are malformed.
Standard library only.
"""

from __future__ import annotations

import argparse
import contextlib
import http.client
import json
import os
import signal
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HOP_BY_HOP = frozenset(
    {
        "connection",
        "keep-alive",
        "proxy-authenticate",
        "proxy-authorization",
        "te",
        "trailer",
        "trailers",
        "transfer-encoding",
        "upgrade",
    }
)

# What a rival agent may ask of Ollama: model calls and read-only queries. Everything else (pull,
# create, delete, copy, push, blobs) would let an untrusted program change the model store or make
# Ollama reach out to any host. There is no switch: PCA's own proxy uses only these.
ALLOWED = frozenset(
    {
        ("POST", "/api/chat"),
        ("POST", "/api/generate"),
        ("POST", "/v1/chat/completions"),
        ("POST", "/v1/completions"),
        ("POST", "/api/show"),
        ("POST", "/api/embed"),
        ("POST", "/api/embeddings"),
        ("POST", "/v1/embeddings"),
        ("GET", "/api/tags"),
        ("GET", "/api/version"),
        ("GET", "/api/ps"),
        ("GET", "/v1/models"),
        ("GET", "/"),
        ("HEAD", "/"),
    }
)


def is_allowed(method: str, path: str) -> bool:
    route = path.split("?", 1)[0]
    method = method.upper()
    if (method, route) in ALLOWED:
        return True
    prefix = "/v1/models/"
    rest = route[len(prefix) :]
    return method == "GET" and route.startswith(prefix) and bool(rest) and "/" not in rest


_CHAT = ("ollama-chat", "openai-chat")
_OPENAI = ("openai-chat", "openai-completions")
_OLLAMA = ("ollama-chat", "ollama-generate")
_JSON_KW = {"sort_keys": True, "ensure_ascii": False, "separators": (",", ":")}


def classify(method: str, path: str) -> str:
    """'ollama-chat' | 'ollama-generate' | 'openai-chat' | 'openai-completions' | 'other'."""
    route = path.split("?", 1)[0]
    if method.upper() == "POST":
        return {
            "/api/chat": "ollama-chat",
            "/api/generate": "ollama-generate",
            "/v1/chat/completions": "openai-chat",
            "/v1/completions": "openai-completions",
        }.get(route, "other")
    return "other"


def canonical_prompt(api: str, body: dict) -> str:
    """The prompt as one string, for size and repetition (tools block first for chat APIs)."""
    if api in _CHAT:
        tools = json.dumps(body.get("tools") or [], **_JSON_KW)
        messages = json.dumps(body.get("messages") or [], **_JSON_KW)
        return tools + "\n" + messages
    if api == "ollama-generate":
        return (body.get("system") or "") + "\n" + (body.get("prompt") or "")
    if api == "openai-completions":
        prompt = body.get("prompt")
        return prompt if isinstance(prompt, str) else json.dumps(prompt)
    return ""


def check_tool_calls(calls: list[dict], offered: set[str]) -> list[str]:
    """One reason string per malformed call; [] when all are fine."""
    reasons: list[str] = []
    for call in calls:
        name = call.get("name")
        if not name:
            reasons.append("missing tool name")
            continue
        if offered and name not in offered:
            reasons.append(f"unknown tool: {name}")
            continue
        args = call.get("arguments")
        if isinstance(args, str):
            try:
                loaded = json.loads(args)
            except ValueError:
                loaded = None
            if not isinstance(loaded, dict):
                reasons.append(f"arguments not JSON: {name}")
    return reasons


class _Extract:
    """Accumulates tokens, text length and tool calls from the response objects of one request."""

    def __init__(self, api: str) -> None:
        self.api = api
        self.prompt_tokens: int | None = None
        self.completion_tokens: int | None = None
        self.content_chars = 0
        self.calls: list[dict] = []
        self.frags: dict[int, dict] = {}

    def feed(self, obj: object) -> None:
        if not isinstance(obj, dict):
            return
        if self.api == "ollama-chat":
            msg = obj.get("message") or {}
            self.content_chars += len(msg.get("content") or "")
            for tc in msg.get("tool_calls") or []:
                fn = tc.get("function") or {}
                self.calls.append({"name": fn.get("name"), "arguments": fn.get("arguments")})
        elif self.api == "ollama-generate":
            self.content_chars += len(obj.get("response") or "")
        else:
            self._feed_openai(obj)
        if self.api in _OLLAMA and obj.get("done") is True:
            self.prompt_tokens = obj.get("prompt_eval_count")
            self.completion_tokens = obj.get("eval_count")

    def _feed_openai(self, obj: dict) -> None:
        usage = obj.get("usage")
        if isinstance(usage, dict):
            self.prompt_tokens = usage.get("prompt_tokens")
            self.completion_tokens = usage.get("completion_tokens")
        choices = obj.get("choices") or []
        if not choices:
            return
        choice = choices[0]
        if self.api == "openai-completions":
            self.content_chars += len(choice.get("text") or "")
            return
        if "message" in choice:
            msg = choice.get("message") or {}
            self.content_chars += len(msg.get("content") or "")
            for tc in msg.get("tool_calls") or []:
                fn = tc.get("function") or {}
                self.calls.append({"name": fn.get("name"), "arguments": fn.get("arguments")})
            return
        delta = choice.get("delta") or {}
        self.content_chars += len(delta.get("content") or "")
        for tc in delta.get("tool_calls") or []:
            entry = self.frags.setdefault(
                tc.get("index", 0), {"name": None, "arguments": None}
            )
            fn = tc.get("function") or {}
            if fn.get("name") and entry["name"] is None:
                entry["name"] = fn["name"]
            if fn.get("arguments") is not None:
                entry["arguments"] = (entry["arguments"] or "") + fn["arguments"]

    def tool_calls(self) -> list[dict]:
        return self.calls + [self.frags[i] for i in sorted(self.frags)]


def _temperature(api: str, body: dict):
    """The sampling temperature the request asks for, or None when it leaves it to the server
    (Ollama's default for most models is 0.7 or 0.8, so None means the agent samples). Ollama's
    native APIs put it in `options`; the OpenAI-style ones at the top level."""
    if api in _OLLAMA:
        opts = body.get("options")
        return opts.get("temperature") if isinstance(opts, dict) else None
    if api in _OPENAI:
        return body.get("temperature")
    return None


def _read_chunked(rfile) -> bytes:
    out = b""
    while True:
        line = rfile.readline(65537)
        if not line:
            break
        size = int(line.split(b";", 1)[0].strip() or b"0", 16)
        if size == 0:
            break
        out += rfile.read(size)
        rfile.readline()
    while True:
        trailer = rfile.readline(65537)
        if trailer in (b"\r\n", b"\n", b""):
            break
    return out


class LoggingProxy:
    def __init__(
        self,
        upstream: str,
        log_path: str | os.PathLike,
        *,
        host: str = "127.0.0.1",
        port: int = 0,
        tag: dict | None = None,
        upstream_timeout: float = 3600.0,
        force_temperature: float | None = None,
    ) -> None:
        self.upstream = upstream
        self.force_temperature = force_temperature
        self.log_path = os.fspath(log_path)
        self.host = host
        self.port = port
        self.tag = dict(tag) if tag else {}
        self.upstream_timeout = upstream_timeout
        self._server: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()
        self._log_lock = threading.Lock()
        self._previous: dict[str, str] = {}
        self._inflight = 0
        self._idle = threading.Condition()

    @property
    def url(self) -> str:
        if self._server is None:
            raise RuntimeError("proxy not started")
        return f"http://{self.host}:{self._server.server_address[1]}"

    def start(self) -> str:
        proxy = self

        class Handler(_Handler):
            owner = proxy

        server = ThreadingHTTPServer((self.host, self.port), Handler)
        server.daemon_threads = True
        self._server = server
        self._thread = threading.Thread(target=server.serve_forever, daemon=True)
        self._thread.start()
        return self.url

    def stop(self, drain: float = 30.0) -> None:
        """Stop accepting requests, wait up to `drain` seconds for those in flight to finish (each
        writes its record after its last byte), then close. Reading the log after stop() returns
        therefore sees every request that completed."""
        server, self._server = self._server, None
        if server is None:
            return
        server.shutdown()
        with self._idle:
            self._idle.wait_for(lambda: self._inflight == 0, timeout=drain)
        server.server_close()

    def __enter__(self) -> str:
        return self.start()

    def __exit__(self, *exc) -> None:
        self.stop()

    def _repeated(self, api: str, prompt: str) -> int:
        if api == "other":
            return 0
        family = "chat" if api in _CHAT else "text"
        with self._lock:
            previous = self._previous.get(family)
            self._previous[family] = prompt
        return len(os.path.commonprefix([previous, prompt])) if previous is not None else 0  # noqa: RUF071

    def _write_record(self, record: dict) -> None:
        line = json.dumps(record, ensure_ascii=False) + "\n"
        with self._log_lock:
            parent = os.path.dirname(self.log_path)
            if parent:
                os.makedirs(parent, exist_ok=True)
            with open(self.log_path, "a", encoding="utf-8") as fh:
                fh.write(line)


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    owner: LoggingProxy

    def log_message(self, format: str, *args) -> None:
        return

    def do_GET(self) -> None:
        self._proxy()

    do_POST = do_PUT = do_DELETE = do_HEAD = do_OPTIONS = do_GET

    def _write_chunk(self, data: bytes) -> None:
        if not data:
            return
        self.wfile.write(f"{len(data):X}\r\n".encode() + data + b"\r\n")
        self.wfile.flush()

    def _send_json_error(self, status: int, message: str) -> None:
        payload = json.dumps({"error": message}).encode()
        self.send_response_only(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)
        self.wfile.flush()

    def _proxy(self) -> None:
        owner = self.owner
        with owner._idle:
            owner._inflight += 1
        try:
            self._proxy_once()
        finally:
            with owner._idle:
                owner._inflight -= 1
                owner._idle.notify_all()

    def _proxy_once(self) -> None:
        owner = self.owner
        started = time.monotonic()
        method = self.command
        path = self.path
        api = classify(method, path)
        raw = b""
        te = (self.headers.get("Transfer-Encoding") or "").lower()
        if "chunked" in te:
            raw = _read_chunked(self.rfile)
        elif self.headers.get("Content-Length"):
            raw = self.rfile.read(int(self.headers["Content-Length"]))
        body: dict = {}
        if api != "other" and raw:
            try:
                parsed = json.loads(raw)
                if isinstance(parsed, dict):
                    body = parsed
            except ValueError:
                body = {}
        if api in _OLLAMA:
            stream_req = bool(body.get("stream", True))
        elif api in _OPENAI:
            stream_req = bool(body.get("stream", False))
        else:
            stream_req = False
        tools = body.get("tools") if isinstance(body.get("tools"), list) else []
        offered = {
            name
            for t in tools
            if isinstance(t, dict) and (name := (t.get("function") or {}).get("name"))
        }
        prompt = canonical_prompt(api, body)
        repeated = owner._repeated(api, prompt)
        requested = _temperature(api, body)
        forced = owner.force_temperature is not None and api in (*_OLLAMA, *_OPENAI) and bool(body)
        if forced:  # the board's one change to a rival's request (DECISIONS B2): its temperature
            if api in _OLLAMA:
                opts = body.get("options") if isinstance(body.get("options"), dict) else {}
                body["options"] = {**opts, "temperature": owner.force_temperature}
            else:
                body["temperature"] = owner.force_temperature
            raw = json.dumps(body).encode()
        usage_injected = False
        if api in _OPENAI and body.get("stream") is True:
            opts = body.get("stream_options") or {}
            if opts.get("include_usage") is not True:
                body["stream_options"] = {**opts, "include_usage": True}
                raw = json.dumps(body).encode()
                usage_injected = True

        ext = _Extract(api)
        status = 502
        error: str | None = None
        try:
            if is_allowed(method, path):
                status, error = self._forward(api, raw, ext, usage_injected)
            else:
                status = 403
                error = (
                    "the board's proxy passes only model calls and read-only queries: "
                    f"{method} {path.split('?', 1)[0]}"
                )
                self._send_json_error(status, error)
        except (BrokenPipeError, ConnectionResetError):
            error = "client disconnected"
            self.close_connection = True
        reasons = check_tool_calls(ext.tool_calls(), offered) if api != "other" else []
        record = {
            "ts": time.strftime("%Y-%m-%dT%H:%M:%S"),
            "tag": owner.tag,
            "method": method,
            "path": path,
            "api": api,
            "model": body.get("model"),
            "temperature": _temperature(api, body),  # what was sent
            "temperature_requested": requested,  # what the agent asked for
            "temperature_forced": forced,
            "stream": stream_req,
            "status": status,
            "seconds": round(time.monotonic() - started, 3),
            "prompt_chars": len(prompt),
            "repeated_prefix_chars": repeated,
            "prompt_tokens": ext.prompt_tokens,
            "completion_tokens": ext.completion_tokens,
            "content_chars": ext.content_chars,
            "tools_offered": len(tools),
            "tool_calls": len(ext.tool_calls()),
            "bad_tool_calls": len(reasons),
            "bad_tool_reasons": reasons,
            "usage_injected": usage_injected,
            "error": error,
        }
        owner._write_record(record)

    def _forward(self, api: str, raw: bytes, ext: _Extract, injected: bool):
        """Returns (status, error). Client write failures propagate to the caller."""
        owner = self.owner
        parts = urllib.parse.urlsplit(owner.upstream)
        conn_cls = http.client.HTTPSConnection if parts.scheme == "https" else http.client.HTTPConnection
        conn = conn_cls(parts.hostname, parts.port, timeout=owner.upstream_timeout)
        try:
            headers = {
                k: v
                for k, v in self.headers.items()
                if k.lower() not in HOP_BY_HOP
                and k.lower() not in ("host", "content-length", "accept-encoding")
            }
            headers["Content-Length"] = str(len(raw))
            try:
                conn.request(self.command, parts.path.rstrip("/") + self.path, body=raw, headers=headers)
                resp = conn.getresponse()
            except (OSError, http.client.HTTPException) as exc:
                message = f"upstream unreachable: {exc}"
                self._send_json_error(502, message)
                return 502, message
            if self.command == "HEAD" or resp.status in (204, 304) or resp.status < 200:
                return resp.status, self._no_body(resp)
            ctype = (resp.getheader("Content-Type") or "").lower()
            streaming = (
                resp.getheader("Content-Length") is None
                or ctype.startswith(("text/event-stream", "application/x-ndjson"))
            )
            if not streaming:
                return resp.status, self._whole(resp, api, ext)
            return resp.status, self._stream(resp, api, ext, injected)
        finally:
            conn.close()

    def _no_body(self, resp) -> None:
        """HEAD, 1xx, 204, 304: upstream's status and headers (Content-Length as sent), no body."""
        self.send_response_only(resp.status, resp.reason)
        for k, v in resp.getheaders():
            if k.lower() not in HOP_BY_HOP:
                self.send_header(k, v)
        self.end_headers()
        self.wfile.flush()

    def _whole(self, resp, api: str, ext: _Extract) -> str | None:
        error = None
        try:
            data = resp.read() if self.command != "HEAD" else b""
        except (OSError, http.client.HTTPException) as exc:
            data = b""
            error = f"upstream read failed: {exc}"
        self.send_response_only(resp.status, resp.reason)
        skip = HOP_BY_HOP | {"content-length", "content-encoding"}
        for k, v in resp.getheaders():
            if k.lower() not in skip:
                self.send_header(k, v)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)
        self.wfile.flush()
        if api != "other" and data:
            with contextlib.suppress(ValueError):
                ext.feed(json.loads(data))
        return error

    def _stream(self, resp, api: str, ext: _Extract, injected: bool) -> str | None:
        self.send_response_only(resp.status, resp.reason)
        skip = HOP_BY_HOP | {"content-length"}
        for k, v in resp.getheaders():
            if k.lower() not in skip:
                self.send_header(k, v)
        self.send_header("Transfer-Encoding", "chunked")
        self.end_headers()
        self.wfile.flush()
        ctype = (resp.getheader("Content-Type") or "").lower()
        if ctype.startswith("text/event-stream"):
            mode, sep = "sse", b"\n\n"
        elif ctype.startswith("application/x-ndjson"):
            mode, sep = "ndjson", b"\n"
        elif ctype.startswith("application/json"):
            mode, sep = "json", b"\n"
        else:
            mode, sep = "raw", b"\n"
        if api == "other":
            mode = "raw"
        buf = b""
        copy = b""
        error = None
        try:
            while True:
                try:
                    piece = resp.read1(65536)
                except (OSError, http.client.HTTPException) as exc:
                    error = f"upstream read failed: {exc}"
                    self.close_connection = True
                    return error
                if not piece:
                    break
                if mode in ("raw", "json"):
                    self._write_chunk(piece)
                    if mode == "json":
                        copy += piece
                    continue
                buf += piece
                while (idx := buf.find(sep)) >= 0:
                    record, buf = buf[: idx + len(sep)], buf[idx + len(sep) :]
                    self._write_chunk(self._handle_record(mode, record, sep, ext, injected))
            if mode == "json" and copy:
                with contextlib.suppress(ValueError):
                    ext.feed(json.loads(copy))
            if buf and mode in ("sse", "ndjson"):
                # The last record without its separator. Ollama sends a large non-streaming answer in
                # chunks, with no Content-Length and no trailing newline: one JSON object that is all
                # leftover. Read it for the record; forward its bytes exactly as they came.
                self._handle_record(mode, buf + sep, sep, ext, False)
            self._write_chunk(buf)
            self.wfile.write(b"0\r\n\r\n")
            self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError):
            self.close_connection = True
            return "client disconnected"
        return error

    @staticmethod
    def _handle_record(mode: str, record: bytes, sep: bytes, ext: _Extract, injected: bool) -> bytes:
        text = record[: -len(sep)].strip()
        if mode == "ndjson":
            if text:
                with contextlib.suppress(ValueError):
                    ext.feed(json.loads(text))
            return record
        payload = None
        for line in text.split(b"\n"):
            if line.startswith(b"data:"):
                payload = line[5:].strip()
        if payload is None or payload == b"[DONE]":
            return record
        try:
            chunk = json.loads(payload)
        except ValueError:
            return record
        ext.feed(chunk)
        if not injected or not isinstance(chunk, dict):
            return record
        if chunk.get("choices") == [] and isinstance(chunk.get("usage"), dict):
            return b""
        if "usage" in chunk:
            del chunk["usage"]
            return b"data: " + json.dumps(chunk).encode() + b"\n\n"
        return record


def summarize(log_path: str | os.PathLike) -> dict:
    records: list[dict] = []
    try:
        with open(log_path, encoding="utf-8") as fh:
            records = [json.loads(line) for line in fh if line.strip()]
    except FileNotFoundError:
        pass
    model_calls = [r for r in records if r["api"] != "other"]
    prompt_chars = sum(r["prompt_chars"] for r in records)
    repeated = sum(r["repeated_prefix_chars"] for r in records)
    return {
        "calls": len(records),
        "model_calls": len(model_calls),
        "prompt_tokens": sum(r["prompt_tokens"] for r in records if r["prompt_tokens"] is not None),
        "completion_tokens": sum(
            r["completion_tokens"] for r in records if r["completion_tokens"] is not None
        ),
        "tokens_missing": sum(
            1 for r in model_calls if r["prompt_tokens"] is None or r["completion_tokens"] is None
        ),
        "prompt_chars": prompt_chars,
        "repeated_prefix_chars": repeated,
        "repeated_share": round(repeated / prompt_chars, 4) if prompt_chars else 0.0,
        "tool_calls": sum(r["tool_calls"] for r in records),
        # Calls that offered tools and got text back: the model wrote its tool call into the answer
        # (results/17: qwen2.5-coder:7b does it on every call), which an agent that acts only on tool
        # calls cannot use. PLAN 5.1's "answers that fail the format", for tool-calling agents.
        "text_instead_of_tool": sum(1 for r in model_calls
                                    if r.get("tools_offered") and not r.get("tool_calls")
                                    and r.get("content_chars")),
        "bad_tool_calls": sum(r["bad_tool_calls"] for r in records),
        "errors": sum(1 for r in records if r["error"] is not None),
        "seconds": round(sum(r["seconds"] for r in records), 3),
        # The distinct temperatures asked for; None means the server's default, i.e. sampling.
        "temperatures": sorted({r.get("temperature") for r in model_calls}, key=str),
    }


def _tag(value: str) -> tuple[str, str]:
    if "=" not in value:
        raise argparse.ArgumentTypeError("expected KEY=VALUE")
    key, val = value.split("=", 1)
    return key, val


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m pca.board.proxy")
    parser.add_argument("--upstream", default="http://127.0.0.1:11434")
    parser.add_argument("--log", required=True)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=0)
    parser.add_argument("--tag", action="append", type=_tag, default=[], metavar="KEY=VALUE")
    parser.add_argument("--force-temperature", type=float, default=None,
                        help="send every model call at this temperature (recorded beside the one asked for)")
    args = parser.parse_args(argv)
    proxy = LoggingProxy(
        args.upstream, args.log, host=args.host, port=args.port, tag=dict(args.tag),
        force_temperature=args.force_temperature,
    )
    proxy.start()
    print(f"listening on {proxy.url}", flush=True)

    def _term(signum, frame) -> None:
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, _term)
    with contextlib.suppress(KeyboardInterrupt):
        threading.Event().wait()
    proxy.stop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
