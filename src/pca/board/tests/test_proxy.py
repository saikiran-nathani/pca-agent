"""Tests for the logging proxy, against a fake upstream on 127.0.0.1."""

from __future__ import annotations

import http.client
import json
import os
import re
import socket
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from pca.board.proxy import LoggingProxy, canonical_prompt, classify, summarize

RELEASE = object()
CHAT = {"model": "m", "messages": [{"role": "user", "content": "hi"}]}


class Fake:
    def __init__(self) -> None:
        self.requests: list[tuple[str, str, dict, bytes]] = []
        self.release = threading.Event()
        self.script: dict = {}
        self.url = ""


def send_whole(h, payload: bytes, status: int = 200) -> None:
    h.send_response(status)
    h.send_header("Content-Type", "application/json")
    h.send_header("Content-Length", str(len(payload)))
    h.end_headers()
    h.wfile.write(payload)
    h.wfile.flush()


def send_stream(h, fake: Fake, pieces: list, ctype: str = "application/x-ndjson") -> None:
    h.send_response(200)
    h.send_header("Content-Type", ctype)
    h.send_header("Transfer-Encoding", "chunked")
    h.end_headers()
    for piece in pieces:
        if piece is RELEASE:
            fake.release.wait(timeout=10)
            continue
        h.wfile.write(f"{len(piece):X}\r\n".encode() + piece + b"\r\n")
        h.wfile.flush()
    h.wfile.write(b"0\r\n\r\n")
    h.wfile.flush()


@pytest.fixture
def fake():
    state = Fake()

    class H(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format, *args):
            return

        def handle_any(self):
            n = int(self.headers.get("Content-Length") or 0)
            body = self.rfile.read(n) if n else b""
            state.requests.append((self.command, self.path, dict(self.headers), body))
            fn = state.script.get(self.path.split("?")[0])
            if fn is None:
                send_whole(self, b'{"error": "nope"}', 404)
            else:
                fn(self, body)

        do_GET = do_POST = do_HEAD = handle_any

    server = ThreadingHTTPServer(("127.0.0.1", 0), H)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    state.url = f"http://127.0.0.1:{server.server_address[1]}"
    yield state
    state.release.set()
    server.shutdown()
    server.server_close()


def call(url: str, method: str, path: str, body: bytes | dict | None = None, **kw):
    host, port = url.removeprefix("http://").split(":")
    conn = http.client.HTTPConnection(host, int(port), timeout=15)
    if isinstance(body, dict):
        body = json.dumps(body).encode()
    conn.request(method, path, body=body, **kw)
    return conn, conn.getresponse()


def records(log: Path, n: int) -> list[dict]:
    deadline = time.time() + 5
    while time.time() < deadline:
        if log.exists():
            lines = log.read_text().splitlines()
            if len(lines) >= n:
                return [json.loads(x) for x in lines]
        time.sleep(0.02)
    raise AssertionError(f"expected {n} records")


def whole_chat(obj: dict):
    return lambda h, body: send_whole(h, json.dumps(obj).encode())


OLLAMA_ANSWER = {
    "message": {"role": "assistant", "content": "hello"},
    "done": True,
    "prompt_eval_count": 11,
    "eval_count": 7,
}


def test_stop_waits_for_requests_in_flight(fake, tmp_path):
    """The board stops the proxy when the agent exits and then reads the log: every request that
    completes must already be in it by the time stop() returns."""
    fake.script["/api/chat"] = lambda h, b: send_stream(h, fake, [
        b'{"message": {"content": "a"}, "done": false}\n',
        RELEASE,
        b'{"done": true, "prompt_eval_count": 1, "eval_count": 1}\n',
    ])
    log = tmp_path / "log.jsonl"
    proxy = LoggingProxy(fake.url, log)
    url = proxy.start()

    def client() -> None:
        conn, resp = call(url, "POST", "/api/chat", CHAT)
        resp.read()
        conn.close()

    t = threading.Thread(target=client)
    t.start()
    deadline = time.time() + 5
    while not fake.requests and time.time() < deadline:
        time.sleep(0.01)
    stopper = threading.Thread(target=proxy.stop)
    stopper.start()
    time.sleep(0.3)
    assert stopper.is_alive()  # still waiting: the request is mid-stream
    fake.release.set()
    stopper.join(10)
    t.join(10)
    assert not stopper.is_alive()
    assert len(log.read_text().splitlines()) == 1  # written before stop() returned


def test_a_whole_answer_sent_in_chunks_without_a_newline_is_still_read(fake, tmp_path):
    """Ollama sends a large non-streaming answer chunked, with no Content-Length and no trailing
    newline: a stream to the proxy whose one record is all leftover. Its tokens were being lost."""
    answer = json.dumps({**OLLAMA_ANSWER, "message": {"role": "assistant", "content": "x" * 5000}}).encode()
    pieces = [answer[:2000], answer[2000:]]  # two chunks, no newline anywhere
    fake.script["/api/chat"] = lambda h, b: send_stream(h, fake, pieces, ctype="application/json")
    log = tmp_path / "log.jsonl"
    with LoggingProxy(fake.url, log) as url:
        conn, resp = call(url, "POST", "/api/chat", {**CHAT, "stream": False})
        assert resp.read() == answer  # forwarded byte for byte
        conn.close()
    rec = records(log, 1)[0]
    assert (rec["prompt_tokens"], rec["completion_tokens"], rec["content_chars"]) == (11, 7, 5000)


def test_a_forced_temperature_is_sent_and_both_temperatures_are_recorded(fake, tmp_path):
    """DECISIONS B2: Cline has no temperature setting, so the proxy pins its calls to 0."""
    fake.script["/api/chat"] = whole_chat(OLLAMA_ANSWER)
    fake.script["/v1/chat/completions"] = whole_chat(
        {"choices": [{"message": {"content": "x"}}], "usage": {"prompt_tokens": 1, "completion_tokens": 1}})
    log = tmp_path / "log.jsonl"
    with LoggingProxy(fake.url, log, force_temperature=0.0) as url:
        for path, body in [("/api/chat", {**CHAT, "stream": False}),
                           ("/api/chat", {**CHAT, "stream": False, "options": {"temperature": 0.7, "num_ctx": 4096}}),
                           ("/v1/chat/completions", {**CHAT, "temperature": 0.9}),
                           ("/api/tags", None)]:
            conn, resp = call(url, "GET" if body is None else "POST", path, body)
            resp.read()
            conn.close()
    sent = [json.loads(b) for _, p, _, b in fake.requests if p != "/api/tags"]
    assert sent[0]["options"] == {"temperature": 0.0}
    assert sent[1]["options"] == {"temperature": 0.0, "num_ctx": 4096}  # nothing else changed
    assert sent[2]["temperature"] == 0.0
    recs = records(log, 4)
    assert [(r["temperature"], r["temperature_requested"], r["temperature_forced"]) for r in recs] == [
        (0.0, None, True), (0.0, 0.7, True), (0.0, 0.9, True), (None, None, False)]


def test_summarize_counts_text_answers_where_a_tool_call_was_expected(tmp_path):
    log = tmp_path / "log.jsonl"
    base = {"api": "openai-chat", "prompt_chars": 1, "repeated_prefix_chars": 0, "prompt_tokens": 1,
            "completion_tokens": 1, "tool_calls": 0, "bad_tool_calls": 0, "error": None, "seconds": 0.1,
            "temperature": 0}
    rows = [{**base, "tools_offered": 3, "content_chars": 40},             # text instead of a tool call
            {**base, "tools_offered": 3, "content_chars": 0, "tool_calls": 1},  # a real tool call
            {**base, "tools_offered": 0, "content_chars": 40}]             # no tools offered: just text
    log.write_text("".join(json.dumps(r) + "\n" for r in rows))
    assert summarize(log)["text_instead_of_tool"] == 1


def test_temperature_is_recorded_per_api(fake, tmp_path):
    """Which agents sample decides which board cells need more than one seed."""
    fake.script["/api/chat"] = whole_chat(OLLAMA_ANSWER)
    fake.script["/v1/chat/completions"] = whole_chat(
        {"choices": [{"message": {"content": "x"}}], "usage": {"prompt_tokens": 1, "completion_tokens": 1}})
    log = tmp_path / "log.jsonl"
    with LoggingProxy(fake.url, log) as url:
        for path, body in [("/api/chat", {**CHAT, "stream": False, "options": {"temperature": 0}}),
                           ("/api/chat", {**CHAT, "stream": False}),
                           ("/v1/chat/completions", {**CHAT, "temperature": 0.2})]:
            conn, resp = call(url, "POST", path, body)
            resp.read()
            conn.close()
    assert [r["temperature"] for r in records(log, 3)] == [0, None, 0.2]


def test_whole_ollama_chat_passes_through(fake, tmp_path):
    answer = json.dumps(OLLAMA_ANSWER).encode()
    fake.script["/api/chat"] = lambda h, b: send_whole(h, answer)
    log = tmp_path / "log.jsonl"
    sent = json.dumps({**CHAT, "stream": False}).encode()
    with LoggingProxy(fake.url, log) as url:
        conn, resp = call(url, "POST", "/api/chat", sent)
        assert resp.status == 200
        assert resp.read() == answer
        conn.close()
    assert fake.requests[0][3] == sent
    rec = records(log, 1)[0]
    assert rec["api"] == "ollama-chat"
    assert rec["stream"] is False
    assert (rec["prompt_tokens"], rec["completion_tokens"], rec["content_chars"]) == (11, 7, 5)
    assert rec["status"] == 200
    assert rec["error"] is None
    assert rec["usage_injected"] is False


def test_ndjson_stream_is_forwarded_before_upstream_finishes(fake, tmp_path):
    l1 = b'{"message": {"content": "ab"}, "done": false}\n'
    l2 = b'{"message": {"content": "c"}, "done": false}\n'
    l3 = b'{"done": true, "prompt_eval_count": 3, "eval_count": 2}\n'
    fake.script["/api/chat"] = lambda h, b: send_stream(h, fake, [l1, RELEASE, l2 + l3])
    log = tmp_path / "log.jsonl"
    with LoggingProxy(fake.url, log) as url:
        conn, resp = call(url, "POST", "/api/chat", CHAT)
        first = resp.readline()
        assert first == l1
        assert not fake.release.is_set()
        fake.release.set()
        rest = resp.read()
        conn.close()
    assert first + rest == l1 + l2 + l3
    rec = records(log, 1)[0]
    assert rec["stream"] is True
    assert (rec["content_chars"], rec["prompt_tokens"], rec["completion_tokens"]) == (3, 3, 2)


def event(obj) -> bytes:
    return b"data: " + json.dumps(obj).encode() + b"\n\n"


def openai_events(include_usage: bool) -> bytes:
    out = b""
    for piece in ("Hel", "lo"):
        chunk = {"choices": [{"index": 0, "delta": {"content": piece}, "finish_reason": None}]}
        if include_usage:
            chunk["usage"] = None
        out += event(chunk)
    if include_usage:
        usage = {"prompt_tokens": 20, "completion_tokens": 4, "total_tokens": 24}
        out += event({"choices": [], "usage": usage})
    return out + b"data: [DONE]\n\n"


def openai_handler(fake):
    def handler(h, body):
        opts = json.loads(body).get("stream_options") or {}
        data = openai_events(opts.get("include_usage") is True)
        send_stream(h, fake, [data], "text/event-stream")

    return handler


def test_openai_stream_usage_is_injected_and_hidden(fake, tmp_path):
    fake.script["/v1/chat/completions"] = openai_handler(fake)
    log = tmp_path / "log.jsonl"
    with LoggingProxy(fake.url, log) as url:
        conn, resp = call(url, "POST", "/v1/chat/completions", {**CHAT, "stream": True})
        data = resp.read()
        conn.close()
    assert json.loads(fake.requests[0][3])["stream_options"] == {"include_usage": True}
    assert b"usage" not in data
    assert b'"choices": []' not in data
    assert data.endswith(b"data: [DONE]\n\n")
    rec = records(log, 1)[0]
    assert (rec["prompt_tokens"], rec["completion_tokens"], rec["content_chars"]) == (20, 4, 5)
    assert rec["usage_injected"] is True


def test_openai_stream_with_usage_requested_is_untouched(fake, tmp_path):
    fake.script["/v1/chat/completions"] = openai_handler(fake)
    log = tmp_path / "log.jsonl"
    req = {**CHAT, "stream": True, "stream_options": {"include_usage": True}}
    with LoggingProxy(fake.url, log) as url:
        conn, resp = call(url, "POST", "/v1/chat/completions", req)
        data = resp.read()
        conn.close()
    assert data == openai_events(True)
    rec = records(log, 1)[0]
    assert rec["usage_injected"] is False
    assert (rec["prompt_tokens"], rec["completion_tokens"]) == (20, 4)


TOOLS = [
    {"type": "function", "function": {"name": "read_file"}},
    {"type": "function", "function": {"name": "write_file"}},
]


@pytest.mark.parametrize(
    ("name", "args", "bad", "reason"),
    [
        ("read_file", '{"path": "a.py"}', 0, None),
        ("write_file", "{not json", 1, "arguments not JSON: write_file"),
        ("delete_all", "{}", 1, "unknown tool: delete_all"),
        ("read_file", "[1, 2]", 1, "arguments not JSON: read_file"),
    ],
)
def test_tool_calls_checked(fake, tmp_path, name, args, bad, reason):
    answer = {
        "choices": [
            {
                "message": {
                    "content": None,
                    "tool_calls": [
                        {"id": "c", "type": "function", "function": {"name": name, "arguments": args}}
                    ],
                },
                "finish_reason": "tool_calls",
            }
        ],
        "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
    }
    fake.script["/v1/chat/completions"] = whole_chat(answer)
    log = tmp_path / "log.jsonl"
    with LoggingProxy(fake.url, log) as url:
        conn, resp = call(url, "POST", "/v1/chat/completions", {**CHAT, "tools": TOOLS})
        resp.read()
        conn.close()
    rec = records(log, 1)[0]
    assert rec["tool_calls"] == 1
    assert rec["bad_tool_calls"] == bad
    if reason:
        assert reason in rec["bad_tool_reasons"][0]


def test_streamed_tool_call_fragments_are_joined(fake, tmp_path):
    frags = [
        {"index": 0, "id": "c1", "function": {"name": "read_file", "arguments": '{"pa'}},
        {"index": 0, "function": {"arguments": 'th": "a'}},
        {"index": 0, "function": {"arguments": '.py"}'}},
    ]
    data = b"".join(
        event({"choices": [{"index": 0, "delta": {"tool_calls": [f]}, "finish_reason": None}]})
        for f in frags
    )
    data += b"data: [DONE]\n\n"
    fake.script["/v1/chat/completions"] = lambda h, b: send_stream(
        h, fake, [data], "text/event-stream"
    )
    log = tmp_path / "log.jsonl"
    req = {**CHAT, "stream": True, "tools": TOOLS[:1]}
    with LoggingProxy(fake.url, log) as url:
        conn, resp = call(url, "POST", "/v1/chat/completions", req)
        resp.read()
        conn.close()
    rec = records(log, 1)[0]
    assert rec["tool_calls"] == 1
    assert rec["bad_tool_calls"] == 0


def test_ollama_native_tool_calls(fake, tmp_path):
    answer = {
        "message": {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {"function": {"name": "read_file", "arguments": {"path": "x"}}},
                {"function": {"name": "nope", "arguments": {}}},
            ],
        },
        "done": True,
        "prompt_eval_count": 1,
        "eval_count": 1,
    }
    fake.script["/api/chat"] = whole_chat(answer)
    log = tmp_path / "log.jsonl"
    with LoggingProxy(fake.url, log) as url:
        conn, resp = call(url, "POST", "/api/chat", {**CHAT, "stream": False, "tools": TOOLS[:1]})
        resp.read()
        conn.close()
    rec = records(log, 1)[0]
    assert rec["tool_calls"] == 2
    assert rec["bad_tool_calls"] == 1
    assert rec["bad_tool_reasons"] == ["unknown tool: nope"]


def test_repeated_prefix_between_calls(fake, tmp_path):
    fake.script["/api/chat"] = whole_chat(OLLAMA_ANSWER)
    tools = TOOLS[:1]
    a = {
        "model": "m",
        "stream": False,
        "tools": tools,
        "messages": [{"role": "system", "content": "S"}, {"role": "user", "content": "U1"}],
    }
    b = {
        **a,
        "messages": [
            {"role": "system", "content": "S"},
            {"role": "user", "content": "U1"},
            {"role": "assistant", "content": "R1"},
            {"role": "user", "content": "U2"},
        ],
    }
    log = tmp_path / "log.jsonl"
    with LoggingProxy(fake.url, log) as url:
        for req in (a, b):
            conn, resp = call(url, "POST", "/api/chat", req)
            resp.read()
            conn.close()
    r1, r2 = records(log, 2)
    assert r1["repeated_prefix_chars"] == 0
    expected = len(
        os.path.commonprefix([canonical_prompt("ollama-chat", a), canonical_prompt("ollama-chat", b)])  # noqa: RUF071
    )
    assert r2["repeated_prefix_chars"] == expected
    assert expected > len(json.dumps(tools))


def test_canonical_prompt_shapes():
    body = {"tools": [{"b": 1}], "messages": [{"role": "user", "content": "x"}]}
    text = canonical_prompt("ollama-chat", body)
    tools_json = json.dumps(body["tools"], sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    msgs_json = json.dumps(body["messages"], sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    assert text == tools_json + "\n" + msgs_json
    assert canonical_prompt("ollama-generate", {"system": "S", "prompt": "P"}) == "S\nP"
    assert canonical_prompt("other", body) == ""
    assert classify("POST", "/api/chat?x=1") == "ollama-chat"
    assert classify("GET", "/api/tags") == "other"
    assert classify("POST", "/v1/completions") == "openai-completions"


def test_upstream_unreachable_gives_502(tmp_path):
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    log = tmp_path / "log.jsonl"
    with LoggingProxy(f"http://127.0.0.1:{port}", log) as url:
        conn, resp = call(url, "POST", "/api/chat", CHAT)
        assert resp.status == 502
        assert json.loads(resp.read())["error"].startswith("upstream unreachable")
        conn.close()
    rec = records(log, 1)[0]
    assert rec["status"] == 502
    assert rec["error"].startswith("upstream unreachable")


def test_other_paths_are_forwarded(fake, tmp_path):
    fake.script["/api/tags"] = lambda h, b: send_whole(h, b'{"models": []}')
    log = tmp_path / "log.jsonl"
    with LoggingProxy(fake.url, log) as url:
        conn, resp = call(url, "GET", "/api/tags")
        assert resp.read() == b'{"models": []}'
        conn.close()
    rec = records(log, 1)[0]
    assert rec["api"] == "other"
    assert rec["prompt_chars"] == 0
    assert rec["stream"] is False


def test_chunked_request_body_is_decoded(fake, tmp_path):
    fake.script["/api/chat"] = whole_chat(OLLAMA_ANSWER)
    full = json.dumps({**CHAT, "stream": False}).encode()
    pieces = [full[:10], full[10:]]
    log = tmp_path / "log.jsonl"
    with LoggingProxy(fake.url, log) as url:
        conn, resp = call(
            url,
            "POST",
            "/api/chat",
            iter(pieces),
            headers={"Transfer-Encoding": "chunked"},
            encode_chunked=True,
        )
        resp.read()
        conn.close()
    _, _, headers, body = fake.requests[0]
    assert body == full
    assert int(headers["Content-Length"]) == len(full)


def test_summarize_totals(fake, tmp_path):
    second = {**OLLAMA_ANSWER, "prompt_eval_count": 5, "eval_count": 1}
    answers = iter([OLLAMA_ANSWER, second])
    fake.script["/api/chat"] = lambda h, b: send_whole(h, json.dumps(next(answers)).encode())
    fake.script["/api/tags"] = lambda h, b: send_whole(h, b"{}")
    log = tmp_path / "log.jsonl"
    with LoggingProxy(fake.url, log) as url:
        for _ in range(2):
            conn, resp = call(url, "POST", "/api/chat", {**CHAT, "stream": False})
            resp.read()
            conn.close()
        conn, resp = call(url, "GET", "/api/tags")
        resp.read()
        conn.close()
    records(log, 3)
    s = summarize(log)
    assert s["calls"] == 3
    assert s["model_calls"] == 2
    assert (s["prompt_tokens"], s["completion_tokens"]) == (16, 8)
    assert s["tokens_missing"] == 0
    assert s["errors"] == 0
    assert summarize(tmp_path / "missing.jsonl")["calls"] == 0


def test_tag_is_recorded(fake, tmp_path):
    fake.script["/api/tags"] = lambda h, b: send_whole(h, b"{}")
    log = tmp_path / "log.jsonl"
    tag = {"agent": "goose", "item": "x"}
    with LoggingProxy(fake.url, log, tag=tag) as url:
        conn, resp = call(url, "GET", "/api/tags")
        resp.read()
        conn.close()
    assert records(log, 1)[0]["tag"] == tag


def test_main_serves_and_logs(fake, tmp_path):
    fake.script["/api/tags"] = lambda h, b: send_whole(h, b"{}")
    log = tmp_path / "log.jsonl"
    env = {**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parents[3])}
    cmd = [
        sys.executable, "-m", "pca.board.proxy", "--upstream", fake.url,
        "--log", str(log), "--tag", "agent=t",
    ]  # fmt: skip
    proc = subprocess.Popen(cmd, env=env, stdout=subprocess.PIPE, text=True)
    try:
        line = proc.stdout.readline().strip()
        assert re.match(r"^listening on http://127\.0\.0\.1:\d+$", line)
        conn, resp = call(line.removeprefix("listening on "), "GET", "/api/tags")
        resp.read()
        conn.close()
        records(log, 1)
        proc.terminate()
        proc.wait(timeout=10)
    finally:
        if proc.poll() is None:
            proc.kill()
    recs = records(log, 1)
    assert len(recs) == 1
    assert recs[0]["tag"] == {"agent": "t"}


@pytest.mark.parametrize(
    ("method", "path"),
    [("DELETE", "/api/delete"), ("POST", "/api/pull"), ("POST", "/api/create")],
)
def test_paths_that_are_not_model_calls_are_refused(fake, tmp_path, method, path):
    log = tmp_path / "log.jsonl"
    with LoggingProxy(fake.url, log) as url:
        conn, resp = call(url, method, path, b"{}" if method == "POST" else None)
        data = resp.read()
        assert resp.status == 403
        assert resp.getheader("Content-Type") == "application/json"
        conn.close()
    message = (
        "the board's proxy passes only model calls and read-only queries: " + f"{method} {path}"
    )
    assert json.loads(data) == {"error": message}
    assert fake.requests == []
    rec = records(log, 1)[0]
    assert (rec["status"], rec["error"]) == (403, message)


def test_read_only_queries_are_still_forwarded(fake, tmp_path):
    for path in ("/api/tags", "/v1/models/qwen3-coder:30b", "/"):
        fake.script[path] = lambda h, b: send_whole(h, b"{}")
    log = tmp_path / "log.jsonl"
    with LoggingProxy(fake.url, log) as url:
        for path in ("/api/tags", "/v1/models/qwen3-coder:30b", "/"):
            conn, resp = call(url, "GET", path)
            assert resp.status == 200
            resp.read()
            conn.close()
    assert [p for _, p, _, _ in fake.requests] == ["/api/tags", "/v1/models/qwen3-coder:30b", "/"]


def test_a_large_chunked_openai_json_reply_is_read(fake, tmp_path):
    answer = json.dumps({
        "choices": [{"message": {
            "content": "y" * 3000,
            "tool_calls": [{"id": "c", "type": "function",
                            "function": {"name": "read_file", "arguments": "{not json"}}],
        }}],
        "usage": {"prompt_tokens": 11, "completion_tokens": 22},
    }).encode()
    assert len(answer) > 3000
    pieces = [answer[:1500], answer[1500:]]
    fake.script["/v1/chat/completions"] = lambda h, b: send_stream(
        h, fake, pieces, ctype="application/json")
    log = tmp_path / "log.jsonl"
    with LoggingProxy(fake.url, log) as url:
        conn, resp = call(url, "POST", "/v1/chat/completions", {**CHAT, "tools": TOOLS[:1]})
        assert resp.read() == answer
        conn.close()
    rec = records(log, 1)[0]
    assert (rec["prompt_tokens"], rec["completion_tokens"]) == (11, 22)
    assert (rec["tool_calls"], rec["bad_tool_calls"]) == (1, 1)


def test_head_keeps_upstreams_content_length_and_has_no_body(fake, tmp_path):
    def head(h, body):
        h.send_response(200)
        h.send_header("Content-Length", "17")
        h.end_headers()

    fake.script["/"] = head
    log = tmp_path / "log.jsonl"
    with LoggingProxy(fake.url, log) as url:
        conn, resp = call(url, "HEAD", "/")
        assert resp.status == 200
        assert resp.getheader("Content-Length") == "17"
        assert resp.getheader("Transfer-Encoding") is None
        assert resp.read() == b""
        conn.close()


def test_a_204_without_length_is_not_chunked_and_the_connection_stays_usable(fake, tmp_path):
    def no_content(h, body):
        h.send_response(204)
        h.end_headers()

    fake.script["/api/version"] = no_content
    fake.script["/api/tags"] = lambda h, b: send_whole(h, b'{"models": []}')
    log = tmp_path / "log.jsonl"
    with LoggingProxy(fake.url, log) as url:
        host, port = url.removeprefix("http://").split(":")
        conn = http.client.HTTPConnection(host, int(port), timeout=15)
        conn.request("GET", "/api/version")
        first = conn.getresponse()
        assert first.status == 204
        assert first.getheader("Transfer-Encoding") is None
        assert first.read() == b""
        conn.request("GET", "/api/tags")
        second = conn.getresponse()
        assert second.status == 200
        assert second.read() == b'{"models": []}'
        conn.close()
