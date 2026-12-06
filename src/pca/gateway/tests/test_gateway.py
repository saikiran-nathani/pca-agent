"""Gateway tests: cache, accounting, redaction, error propagation."""

import json

import httpx
import pytest

from pca.gateway import Gateway, redact
from pca.model.client import Completion

REMOTE = "https://api.example.com"
LOCAL = "http://127.0.0.1:11434"


class Fake:
    def __init__(self, base_url=LOCAL, model="m", exc=None):
        self.base_url, self.model, self.exc, self.calls = base_url, model, exc, []

    def _go(self, kind, args, kw):
        self.calls.append((kind, args, kw))
        if self.exc:
            raise self.exc
        return Completion(text="out", stop="stop", prompt_tokens=10, completion_tokens=3,
                          prompt_ms=5, gen_ms=7, model=self.model)

    def chat(self, messages, **kw):
        return self._go("chat", messages, kw)

    def fim(self, prefix, suffix, **kw):
        return self._go("fim", (prefix, suffix), kw)


MSG = [{"role": "user", "content": "hi"}]


def files(d):
    return list(d.rglob("*.json"))


def test_cache_hit(tmp_path):
    f = Fake()
    g = Gateway(f, cache_dir=str(tmp_path))
    g.chat(MSG)
    r = g.chat(MSG)
    assert len(f.calls) == 1
    assert "cached" in r.flags
    assert (g.usage.calls, g.usage.cache_hits, g.usage.prompt_tokens) == (2, 1, 10)


def test_nondeterministic_not_cached(tmp_path):
    f = Fake()
    g = Gateway(f, cache_dir=str(tmp_path))
    g.chat(MSG, temperature=0.7, seed=None)
    g.chat(MSG, temperature=0.7, seed=None)
    assert len(f.calls) == 2
    assert files(tmp_path) == []


def test_distinct_keys(tmp_path):
    g = Gateway(Fake(), cache_dir=str(tmp_path))
    g.chat(MSG, max_tokens=10)
    g.chat(MSG, max_tokens=20)
    g2 = Gateway(Fake(model="other"), cache_dir=str(tmp_path))
    g2.chat(MSG, max_tokens=10)
    assert len(g.client.calls) == 2
    assert len(g2.client.calls) == 1
    assert len(files(tmp_path)) == 3


def test_corrupt_cache_rewritten(tmp_path):
    f = Fake()
    g = Gateway(f, cache_dir=str(tmp_path))
    g.chat(MSG)
    (p,) = files(tmp_path)
    p.write_text("not json")
    g.chat(MSG)
    assert len(f.calls) == 2
    assert json.loads(p.read_text())["text"] == "out"


def test_remote_redacts(tmp_path):
    f = Fake(REMOTE)
    g = Gateway(f, cache_dir=str(tmp_path))
    msg = [{"role": "user", "content": "api_key = abcd1234efgh5678 and AKIAABCDEFGHIJKLMNOP"}]
    g.chat(msg)
    sent = f.calls[0][1][0]["content"]
    assert "[REDACTED]" in sent
    assert "abcd1234efgh5678" not in sent and "AKIAABCDEFGHIJKLMNOP" not in sent
    assert g.usage.redactions == 2
    assert g.usage.tokens_sent_off_machine == 13
    assert "abcd1234efgh5678" in msg[0]["content"]


def test_local_unredacted(tmp_path):
    f = Fake(LOCAL)
    g = Gateway(f, cache_dir=str(tmp_path))
    g.chat([{"role": "user", "content": "api_key = abcd1234efgh5678"}])
    assert "abcd1234efgh5678" in f.calls[0][1][0]["content"]
    assert g.usage.tokens_sent_off_machine == 0


def test_redact_units():
    pem = "-----BEGIN RSA PRIVATE KEY-----\nabc\n-----END RSA PRIVATE KEY-----"
    assert redact(pem) == ("[REDACTED]", 1)
    out, n = redact("token: ghp_" + "a1" * 18)
    assert n == 1 and "ghp_" not in out and out.startswith("token: ")
    assert redact("the password is weak") == ("the password is weak", 0)


def test_fim_cached(tmp_path):
    f = Fake()
    g = Gateway(f, cache_dir=str(tmp_path))
    g.fim("a", "b")
    r = g.fim("a", "b")
    assert len(f.calls) == 1 and "cached" in r.flags


def test_exception_propagates(tmp_path):
    g = Gateway(Fake(exc=RuntimeError("boom")), cache_dir=str(tmp_path))
    with pytest.raises(RuntimeError):
        g.chat(MSG)
    assert files(tmp_path) == []


def test_a_client_that_names_no_url_is_treated_as_remote(tmp_path):
    # Fail closed: not knowing where a prompt goes is not evidence that it stays on the machine.
    fake = Fake(base_url=None)
    gw = Gateway(fake, cache_dir=str(tmp_path))
    assert not gw.local
    gw.chat([{"role": "user", "content": "token = abcdefghijkl"}], temperature=0.7, seed=None)
    assert "[REDACTED]" in fake.calls[0][1][0]["content"] and gw.usage.redactions == 1


def test_redact_prefixed_names():
    for s in ("OPENAI_API_KEY=sk-proj-abcdefghijklmnopqrstuvwx1234", "GITHUB_TOKEN=abcdefghijklmnop12345678",
              "AWS_SECRET_ACCESS_KEY=abcdEFGHijklMNOPqrstUVWX1234", "DB_PASSWORD=hunter2hunter2"):
        out, n = redact(s)
        assert n == 1 and out.endswith("[REDACTED]") and "hunter2" not in out and "abcdefgh" not in out, s
    assert redact("x = sk-proj-abcdefghijklmnopqrstuvwx1234")[1] == 1


def test_chat_list_content_parts_redacted(tmp_path):
    f = Fake(base_url=REMOTE)
    g = Gateway(f, cache_dir=str(tmp_path))
    g.chat([{"role": "user", "content": [{"type": "text", "text": "token: " + "ghp_" + "a1" * 18}]}])
    assert "ghp_" not in json.dumps(f.calls[0][1])


def test_cache_key_has_num_ctx_and_hit_keeps_flags(tmp_path):
    f = Fake()
    f.num_ctx = 2048
    g = Gateway(f, cache_dir=str(tmp_path))
    orig = f._go

    def go(kind, args, kw):
        c = orig(kind, args, kw)
        c.flags = ["ran_on=x"]
        return c

    f._go = go
    g.chat(MSG)
    hit = g.chat(MSG)
    assert len(f.calls) == 1 and hit.flags == ["ran_on=x", "cached"]
    f.num_ctx = 4096
    g.chat(MSG)
    assert len(f.calls) == 2


# -- chat_json / format ------------------------------------------------------------------------

class FmtFake(Fake):
    def __init__(self, texts, **kw):
        super().__init__(**kw)
        self.texts = list(texts)

    def chat(self, messages, *, format=None, **kw):
        c = self._go("chat", messages, {**kw, "format": format})
        c.text = self.texts.pop(0)
        return c


def _gw(client, tmp_path):
    return Gateway(client, cache_dir=str(tmp_path))


def test_chat_json_fenced(tmp_path):
    fake = FmtFake(['```json\n{"type": "fix-bug", "slots": {}}\n```'])
    obj, _ = _gw(fake, tmp_path).chat_json([{"role": "user", "content": "x"}], keys=["type", "slots"])
    assert obj == {"type": "fix-bug", "slots": {}}
    assert fake.calls[0][2]["format"] == "json"


def test_chat_json_counts_and_no_format_kwarg(tmp_path):
    fake = FmtFake(['{"a": 1}'])
    gw = _gw(fake, tmp_path)
    gw.chat_json([{"role": "user", "content": "x"}], keys=["a"])
    assert (gw.usage.format_calls, gw.usage.format_failures) == (1, 0)
    plain = Fake()
    gw2 = _gw(plain, tmp_path / "p")
    gw2.chat_json([{"role": "user", "content": "x"}], keys=["a"], retries=0)
    assert "format" not in plain.calls[0][2]
    assert gw2.usage.format_failures == 1


def test_chat_json_retry_and_exhaustion(tmp_path):
    fake = FmtFake(["not json", '{"a": 1}'])
    gw = _gw(fake, tmp_path)
    obj, _ = gw.chat_json([{"role": "user", "content": "x"}], keys=["a"])
    assert obj == {"a": 1}
    assert (gw.usage.format_failures, gw.usage.format_calls) == (1, 2)
    assert [k[2]["seed"] for k in fake.calls] == [0, 1]
    bad = FmtFake(["no", "nope"])
    gw2 = _gw(bad, tmp_path / "b")
    obj, c = gw2.chat_json([{"role": "user", "content": "x"}], keys=["a"])
    assert obj is None and c.text == "nope" and gw2.usage.format_failures == 2


def test_gateway_over_anthropic_is_remote(tmp_path):
    from pca.model.api import AnthropicClient
    seen = []

    def handler(req):
        seen.append(json.loads(req.content))
        return httpx.Response(200, json={"content": [{"type": "text", "text": "ok"}], "stop_reason": "end_turn",
                                         "usage": {"input_tokens": 9, "output_tokens": 2}})

    client = AnthropicClient("m", api_key="k", transport=httpx.MockTransport(handler))
    gw = _gw(client, tmp_path)
    assert not gw.local
    gw.chat([{"role": "user", "content": "key AKIAABCDEFGHIJKLMNOP"}])
    assert "AKIA" not in json.dumps(seen[0]) and gw.usage.redactions == 1
    assert gw.usage.tokens_sent_off_machine == 11


def test_a_backend_that_cannot_pin_temperature_is_never_cached(tmp_path):
    f = Fake()
    f.pins_temperature = False
    g = Gateway(f, cache_dir=str(tmp_path))
    g.chat(MSG)
    g.chat(MSG, temperature=0.0, seed=0)
    g.fim("a", "b")
    g.fim("a", "b")
    assert len(f.calls) == 4 and files(tmp_path) == [] and g.usage.cache_hits == 0


def test_a_backend_that_says_nothing_is_cached_as_before(tmp_path):
    f = Fake()
    assert not hasattr(f, "pins_temperature")
    g = Gateway(f, cache_dir=str(tmp_path))
    g.chat(MSG)
    g.chat(MSG)
    assert len(f.calls) == 1 and g.usage.cache_hits == 1


def test_a_claude_cli_gateway_asks_the_cli_every_time(tmp_path):
    from types import SimpleNamespace

    from pca.model.claude_cli import ClaudeCliClient
    runs = []
    out = json.dumps({"result": "hi", "is_error": False, "stop_reason": "end_turn",
                      "usage": {"input_tokens": 1, "output_tokens": 1}, "total_cost_usd": 0.0})

    def run(argv, **kw):
        runs.append(argv)
        return SimpleNamespace(returncode=0, stdout=out, stderr="")

    g = Gateway(ClaudeCliClient("m", run=run), cache_dir=str(tmp_path))
    g.chat(MSG)
    g.chat(MSG)
    assert len(runs) == 2 and files(tmp_path) == []
