"""Gateway tests: cache, accounting, redaction, error propagation."""

import json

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
