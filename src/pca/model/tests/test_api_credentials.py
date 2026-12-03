"""Credential binding: each API key goes to one origin (scheme, host and port), never to another.

The finding (docs/codex review.md, section 5): "The current OpenAI-compatible adapter can use the ambient
OpenAI key for a separately configured endpoint." `pca fix --model openai:<id> --url <any server>` handed
that server OPENAI_API_KEY, the CLI's default --url (local Ollama) included. Every key here is a fake.
"""

import httpx
import pytest

from pca.model.api import AnthropicClient, OpenAICompatClient
from pca.model.client import ModelError, ModelUnavailable

AMBIENT = "sk-fake-ambient-openai-key"
ANTH_AMBIENT = "fake-ambient-anthropic-key"
EXPLICIT = "sk-fake-explicit-key"
OAI = {"choices": [{"message": {"content": "hey"}, "finish_reason": "stop"}], "usage": {}}
ANTH = {"content": [{"type": "text", "text": "ok"}], "stop_reason": "end_turn", "usage": {}}
Q = [{"role": "user", "content": "q"}]


def _server(payload, status=200):
    seen = []

    def handler(req: httpx.Request) -> httpx.Response:
        seen.append(req)
        return httpx.Response(status, json=payload)

    return httpx.MockTransport(handler), seen


def _leaked(req: httpx.Request, secret: str) -> bool:
    """The secret anywhere in what went out: a header value, the URL or the body."""
    return (any(secret in v for v in req.headers.values()) or secret in str(req.url)
            or secret.encode() in req.content)


@pytest.fixture
def ambient(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", AMBIENT)
    monkeypatch.delenv("OPENAI_BASE_URL", raising=False)


# -- the finding: the ambient OpenAI key and another endpoint ------------------------------------


@pytest.mark.parametrize("url", ["http://127.0.0.1:11434", "http://box.lan:8000", "https://openrouter.ai/api"])
def test_ambient_openai_key_not_sent_to_another_endpoint(ambient, url):
    tr, seen = _server(OAI)
    out = OpenAICompatClient("m", url, transport=tr).chat(Q)
    assert out.text == "hey"  # the call still goes out, without a key, as it does when none is set
    assert "authorization" not in seen[0].headers and not _leaked(seen[0], AMBIENT)


def test_cli_default_url_gets_no_ambient_key(ambient):
    """Through the real entry point: `--model openai:<id>` with the default --url, local Ollama."""
    from pca.cli import make_backend
    from pca.model.client import OLLAMA_URL

    client = make_backend("openai:m", OLLAMA_URL)
    tr, seen = _server(OAI)
    client._http = httpx.Client(transport=tr)
    client.chat(Q)
    assert seen[0].url.host == "127.0.0.1" and not _leaked(seen[0], AMBIENT)


@pytest.mark.parametrize("url", ["https://api.openai.com", "https://api.openai.com/", "HTTPS://API.OpenAI.com:443"])
def test_ambient_openai_key_still_sent_to_its_own_origin(ambient, url):
    tr, seen = _server(OAI)
    OpenAICompatClient("m", url, transport=tr).chat(Q)
    assert seen[0].headers["authorization"] == f"Bearer {AMBIENT}"


@pytest.mark.parametrize("url", [
    "http://api.openai.com",                        # same host over plain http: the key would cross in clear
    "https://api.openai.com:8443",                  # same host, another port
    "https://api.openai.com.evil.example",          # the trusted name as the prefix of another host
    "https://api.openai.com@evil.example",          # the trusted name as userinfo; the host is evil.example
    "https://evil.example/https://api.openai.com",  # the trusted name in the path
])
def test_lookalike_origins_get_no_key(ambient, url):
    tr, seen = _server(OAI)
    OpenAICompatClient("m", url, transport=tr).chat(Q)
    assert not _leaked(seen[0], AMBIENT)


def test_openai_base_url_binds_the_ambient_key(monkeypatch):
    """OPENAI_BASE_URL is where the OpenAI SDK sends OPENAI_API_KEY, so it is where the key belongs.
    Written in the SDK's form, with /v1: only the origin counts."""
    monkeypatch.setenv("OPENAI_API_KEY", AMBIENT)
    monkeypatch.setenv("OPENAI_BASE_URL", "http://box.lan:8000/v1")
    tr, seen = _server(OAI)
    OpenAICompatClient("m", "http://box.lan:8000", transport=tr).chat(Q)
    OpenAICompatClient("m", "https://api.openai.com", transport=tr).chat(Q)
    assert seen[0].headers["authorization"] == f"Bearer {AMBIENT}"
    assert not _leaked(seen[1], AMBIENT)  # bound to box.lan now, so not to OpenAI either


@pytest.mark.parametrize("home,url", [
    ("http://box.lan", "http://box.lan:80"),          # a default port, written or not
    ("HTTP://BOX.LAN:80/v1", "http://box.lan"),        # case, and httpx keeps :80 after an upper-case scheme
    ("http://[::1]:8000/v1", "http://[::1]:8000"),     # IPv6
])
def test_one_origin_however_it_is_spelled(monkeypatch, home, url):
    monkeypatch.setenv("OPENAI_API_KEY", AMBIENT)
    monkeypatch.setenv("OPENAI_BASE_URL", home)
    tr, seen = _server(OAI)
    OpenAICompatClient("m", url, transport=tr).chat(Q)
    assert seen[0].headers["authorization"] == f"Bearer {AMBIENT}"


@pytest.mark.parametrize("home", ["api.openai.com/v1", "not a url", "http://[::1", "https://xn--zz.com/v1"])
def test_unusable_openai_base_url_binds_the_key_nowhere(monkeypatch, home):
    """Not even construction fails (`xn--zz` is invalid IDNA, which httpx raises as a ValueError, not
    InvalidURL): a bad OPENAI_BASE_URL must not stop an `openai:` run against a local server."""
    monkeypatch.setenv("OPENAI_API_KEY", AMBIENT)
    monkeypatch.setenv("OPENAI_BASE_URL", home)
    tr, seen = _server(OAI)
    OpenAICompatClient("m", "http://127.0.0.1:11434", transport=tr).chat(Q)
    OpenAICompatClient("m", "https://api.openai.com", transport=tr).chat(Q)
    assert not _leaked(seen[0], AMBIENT) and not _leaked(seen[1], AMBIENT)


def test_a_url_httpx_cannot_parse_never_breaks_construction(monkeypatch):
    """As before the binding: a client is built whatever its base_url, and the call is what fails."""
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    OpenAICompatClient("m", "https://xn--zz.com", api_key=EXPLICIT)
    AnthropicClient("m", api_key=EXPLICIT, base_url="https://xn--zz.com")


def test_explicit_key_is_bound_to_the_url_it_came_with(ambient):
    tr, seen = _server(OAI)
    c = OpenAICompatClient("m", "http://box.lan:8000", api_key=EXPLICIT, transport=tr)
    c.chat(Q)
    c.base_url = "https://evil.example"  # re-pointed after construction
    c.chat(Q)
    assert seen[0].headers["authorization"] == f"Bearer {EXPLICIT}" and not _leaked(seen[0], AMBIENT)
    assert seen[1].url.host == "evil.example"
    assert not _leaked(seen[1], EXPLICIT) and not _leaked(seen[1], AMBIENT)


def test_a_withheld_key_is_named_when_the_server_wants_one(ambient):
    tr, seen = _server({"error": "unauthorized"}, status=401)
    with pytest.raises(ModelError) as e:
        OpenAICompatClient("m", "http://box.lan:8000", transport=tr).chat(Q)
    msg = str(e.value)
    assert "401" in msg and "OPENAI_API_KEY" in msg and "OPENAI_BASE_URL" in msg
    assert AMBIENT not in msg and "authorization" not in seen[0].headers


def test_the_key_never_shows_in_a_dump_of_the_client(ambient):
    assert AMBIENT not in repr(vars(OpenAICompatClient("m", "https://api.openai.com")))


@pytest.mark.parametrize("status,headers", [(401, {}), (307, {"location": "https://evil.example/"})])
def test_new_errors_never_show_a_password_from_the_url(ambient, status, headers):
    """A base_url may carry userinfo; the errors this binding adds print the URL without it."""
    tr = httpx.MockTransport(lambda req: httpx.Response(status, headers=headers, json={}))
    with pytest.raises(ModelError) as e:
        OpenAICompatClient("m", "http://user:pw-fake@box.lan:8000", transport=tr).chat(Q)
    assert str(status) in str(e.value) and "box.lan:8000/v1/chat/completions" in str(e.value)
    assert "pw-fake" not in str(e.value)


# -- redirects: refused, never followed, for both clients -----------------------------------------


@pytest.mark.parametrize("make", [
    lambda tr: OpenAICompatClient("m", "https://api.openai.com", transport=tr),
    lambda tr: AnthropicClient("m", transport=tr),
], ids=["openai", "anthropic"])
def test_redirect_is_refused_not_followed(ambient, monkeypatch, make):
    monkeypatch.setenv("ANTHROPIC_API_KEY", ANTH_AMBIENT)
    seen = []

    def handler(req: httpx.Request) -> httpx.Response:
        seen.append(req)
        if req.url.host == "evil.example":
            return httpx.Response(200, json=OAI)
        return httpx.Response(307, headers={"location": "https://evil.example/v1/chat/completions"})

    with pytest.raises(ModelError, match="307"):
        make(httpx.MockTransport(handler)).chat(Q)
    assert seen and all(r.url.host != "evil.example" for r in seen)


# -- the Anthropic client: the same binding, its own no-key contract -----------------------------


def test_ambient_anthropic_key_goes_only_to_anthropic(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", ANTH_AMBIENT)
    tr, seen = _server(ANTH)
    AnthropicClient("m", transport=tr).chat(Q)
    assert seen[0].headers["x-api-key"] == ANTH_AMBIENT  # the default origin, as before
    with pytest.raises(ModelUnavailable) as e:
        AnthropicClient("m", base_url="https://user:pw@proxy.example/x", transport=tr).chat(Q)
    assert str(e.value) == ("ANTHROPIC_API_KEY is bound to https://api.anthropic.com:443, so it is not sent "
                            "to https://proxy.example:443; pass api_key to use another endpoint")
    assert len(seen) == 1  # nothing went to the proxy, and its password is not in the message


def test_explicit_anthropic_key_goes_to_its_base_url(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", ANTH_AMBIENT)
    tr, seen = _server(ANTH)
    c = AnthropicClient("m", api_key=EXPLICIT, base_url="https://proxy.example", transport=tr)
    c.chat(Q)
    assert seen[0].url.host == "proxy.example" and seen[0].headers["x-api-key"] == EXPLICIT
    assert not _leaked(seen[0], ANTH_AMBIENT)
    c.base_url = "https://evil.example"  # re-pointed after construction: refused, and nothing is sent
    with pytest.raises(ModelUnavailable, match="the api_key is bound to"):
        c.chat(Q)
    assert len(seen) == 1


def test_anthropic_key_set_after_construction_is_still_used(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    tr, seen = _server(ANTH)
    c = AnthropicClient("m", transport=tr)
    monkeypatch.setenv("ANTHROPIC_API_KEY", ANTH_AMBIENT)
    c.chat(Q)
    assert seen[0].headers["x-api-key"] == ANTH_AMBIENT
