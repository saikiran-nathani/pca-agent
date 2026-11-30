"""The model client — phase 2.1. Ollama and llama.cpp over HTTP, chat and fill-in-the-middle.

Three rules this file exists to enforce, in the order they bite:

* **FIM goes through the runtime's own FIM mode, never hand-assembled tokens.** Ollama's
  `suffix` field, llama.cpp's `/infill`. The runtime knows the model's template; this code
  only checks that the template is the one we expect. A wrong FIM template does not crash —
  it produces fluent, plausible, wrong completions, and nothing else in the stack will notice.

* **The format is asserted per model, before any completion is returned.** `check_fim()`
  reads the template (Ollama `/api/show`) or tokenizes the sentinels (llama.cpp `/tokenize`)
  and refuses unless the family's three sentinels are really there. A model whose template has
  no suffix slot gets `FimUnsupported`, not a chat completion dressed up as an infill — which is
  what Ollama would otherwise quietly do with an instruct model.

* **A completion ends at the end of the middle.** Models without a working stop rule run on and
  re-emit the suffix, which looks like a bad model and is a bad harness. `_cut_run_on()` cuts at
  the first echo of the suffix and the result says `stop="ran_on"`, so the defect is counted
  rather than hidden.

And one rule inherited from the sandbox: **absence is never success.** An unreachable server
raises `ModelUnavailable`; it never returns an empty string, because an empty completion is a
legitimate model output (abstention) and must stay distinguishable from a dead endpoint.

Deliberately synchronous and dependency-light: `httpx` only. The loop makes one call at a time.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field

import httpx

OLLAMA_URL = "http://127.0.0.1:11434"
LLAMACPP_URL = "http://127.0.0.1:8080"


class ModelError(RuntimeError):
    """Base for everything this client raises."""


class ModelUnavailable(ModelError):
    """The server could not be reached or the model is not present. Never an empty completion."""


class PromptTooLong(ModelError):
    """The prompt plus the answer cannot fit the model's window. The caller's problem to shrink, not
    an outage: the loop retries with less context instead of ending a batch over it."""


class FimUnsupported(ModelError):
    """The model's template cannot do fill-in-the-middle the way its family requires."""


# ---------------------------------------------------------------------------------------------
# FIM families. The sentinels are checked, never sent: the runtime builds the prompt.
# ---------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class FimFamily:
    name: str
    prefix: str
    suffix: str
    middle: str
    # Substrings of an Ollama model name that select this family. Order in FAMILIES matters.
    match: tuple[str, ...]

    @property
    def sentinels(self) -> tuple[str, str, str]:
        return (self.prefix, self.suffix, self.middle)


FAMILIES: tuple[FimFamily, ...] = (
    FimFamily("qwen-coder", "<|fim_prefix|>", "<|fim_suffix|>", "<|fim_middle|>", ("qwen2.5-coder", "qwen3-coder", "pca-tab")),
    FimFamily("starcoder", "<fim_prefix>", "<fim_suffix>", "<fim_middle>", ("starcoder",)),
    # DeepSeek-Coder's sentinels use fullwidth bars and a lower one-eighth block, not ASCII.
    FimFamily("deepseek-coder", "<\uff5cfim\u2581begin\uff5c>", "<\uff5cfim\u2581hole\uff5c>", "<\uff5cfim\u2581end\uff5c>", ("deepseek-coder",)),
    FimFamily("codellama", "<PRE>", "<SUF>", "<MID>", ("codellama",)),
)


def family_for(model: str) -> FimFamily:
    """The FIM family a model name belongs to. Unknown means no FIM — refused, not guessed."""
    low = model.lower()
    for fam in FAMILIES:
        if any(m in low for m in fam.match):
            return fam
    raise FimUnsupported(
        f"{model!r} is not a known FIM family ({', '.join(f.name for f in FAMILIES)}). "
        "Add it to FAMILIES with its sentinels rather than letting the runtime guess."
    )


# ---------------------------------------------------------------------------------------------
# The result.
# ---------------------------------------------------------------------------------------------


@dataclass
class Completion:
    text: str
    stop: str  # "stop" | "length" | "ran_on"
    prompt_tokens: int = 0
    completion_tokens: int = 0
    wall_ms: int = 0
    model: str = ""
    raw_text: str = ""  # before the run-on cut; kept so a transcript can show what was removed
    flags: list[str] = field(default_factory=list)
    # The server's own timings (Ollama reports them; 0 when a backend does not): prompt processing,
    # which a reused cache prefix makes cheap, and generation.
    prompt_ms: int = 0
    gen_ms: int = 0

    @property
    def empty(self) -> bool:
        return not self.text.strip()


# The suffix's opening line must be at least this long to count as an echo. Shorter lines —
# "    return x", ")" — appear legitimately inside middles all the time.
_ECHO_MIN = 12


def _cut_run_on(middle: str, suffix: str) -> tuple[str, bool]:
    """Cut `middle` where it starts re-emitting `suffix`. Returns (text, was_cut).

    Keyed to the suffix's first non-blank line, stripped. A model that has run on reproduces the
    code below the cursor; matching one distinctive line is enough to see it, and matching the
    whole suffix would miss the common case where the model drifts after a few lines.
    """
    anchor = next((ln.strip() for ln in suffix.splitlines() if ln.strip()), "")
    if len(anchor) < _ECHO_MIN:
        return middle, False
    for i, line in enumerate(middle.splitlines(keepends=True)):
        if line.strip() == anchor:
            kept = "".join(middle.splitlines(keepends=True)[:i])
            return kept, True
    return middle, False


def _post(client: httpx.Client, url: str, body: dict) -> dict:
    try:
        r = client.post(url, json=body)
    except httpx.HTTPError as e:  # connect refused, timeout, DNS — all mean "no model"
        raise ModelUnavailable(f"{url}: {type(e).__name__}: {e}") from e
    if r.status_code == 404:
        raise ModelUnavailable(f"{url}: 404 {r.text[:300]}")
    if r.status_code >= 400:
        raise ModelError(f"{url}: {r.status_code} {r.text[:300]}")
    return r.json()


# ---------------------------------------------------------------------------------------------
# Ollama.
# ---------------------------------------------------------------------------------------------


class OllamaClient:
    """`/api/generate` with `suffix` for FIM, `/api/chat` for chat. Temperature 0 by default."""

    def __init__(self, model: str, base_url: str = OLLAMA_URL, timeout_s: float = 600.0,
                 transport: httpx.BaseTransport | None = None, num_ctx: int = 8192) -> None:
        self.model = model
        # 600 s: a non-streamed answer arrives all at once, so the whole generation must finish inside
        # the read timeout. At 2,048 answer tokens a 32B model at ~15 tok/s needs ~140 s; the old 120 s
        # would abort a batch as "model unavailable" -- a harness fault, not a model result.
        # Always sent, and checked before every call (`_fits`). Ollama's default window is small
        # and it truncates an over-long prompt from the front WITHOUT an error -- the same silent
        # failure the token estimate in pca.context guards against, one layer down. 8192 holds a
        # 2,048-token context, the instructions, every failing case, history and a 2,048-token
        # answer. KV cache at 8k: ~2 GB for qwen2.5-coder:32b, ~0.8 GB for qwen3-coder:30b.
        self.num_ctx = num_ctx
        self.base_url = base_url.rstrip("/")
        self._http = httpx.Client(timeout=timeout_s, transport=transport)
        self._fim_checked: FimFamily | None = None

    def close(self) -> None:
        self._http.close()

    # -- the per-model assertion --------------------------------------------------------------

    def check_fim(self) -> FimFamily:
        """Refuse unless this model's template really does FIM for its family. Cached once."""
        if self._fim_checked is not None:
            return self._fim_checked
        fam = family_for(self.model)
        info = _post(self._http, f"{self.base_url}/api/show", {"model": self.model})
        template = info.get("template", "")
        if ".Suffix" not in template:
            raise FimUnsupported(
                f"{self.model}: template has no .Suffix slot, so Ollama would answer a FIM request "
                "as plain generation. This is usually an instruct tag; use the base tag."
            )
        missing = [s for s in fam.sentinels if s not in template]
        if missing:
            raise FimUnsupported(
                f"{self.model}: template has a suffix slot but not the {fam.name} sentinels "
                f"{missing}. A mismatched template produces fluent wrong code; refusing."
            )
        self._fim_checked = fam
        return fam

    # -- calls --------------------------------------------------------------------------------

    def _options(self, max_tokens: int, temperature: float, seed: int | None, stop: list[str] | None) -> dict:
        opts: dict = {"temperature": temperature, "num_predict": max_tokens, "num_ctx": self.num_ctx}
        if seed is not None:
            opts["seed"] = seed
        if stop:
            opts["stop"] = stop
        return opts

    def _fits(self, text: str, max_tokens: int) -> None:
        """Refuse a call whose prompt plus answer cannot fit the window, instead of letting the
        server cut the start of the prompt -- the instructions -- without saying so."""
        from pca.context.spans import estimate_tokens  # the one measured bytes-per-token constant
        need = estimate_tokens(text) + max_tokens + 64  # 64: the chat template's own tokens
        if need > self.num_ctx:
            raise PromptTooLong(
                f"prompt + answer need ~{need} tokens but the window is {self.num_ctx}; "
                "lower --budget or --answer-tokens, or raise num_ctx"
            )

    def fim(self, prefix: str, suffix: str, *, max_tokens: int = 64, temperature: float = 0.0,
            seed: int | None = 0, stop: list[str] | None = None) -> Completion:
        self.check_fim()
        self._fits(prefix + suffix, max_tokens)
        body = {
            "model": self.model,
            "prompt": prefix,
            "suffix": suffix,
            "stream": False,
            "options": self._options(max_tokens, temperature, seed, stop),
        }
        t0 = time.monotonic()
        d = _post(self._http, f"{self.base_url}/api/generate", body)
        raw = d.get("response", "")
        text, cut = _cut_run_on(raw, suffix)
        stop_reason = "ran_on" if cut else ("length" if d.get("done_reason") == "length" else "stop")
        return Completion(
            text=text, stop=stop_reason, raw_text=raw, model=self.model,
            prompt_tokens=d.get("prompt_eval_count", 0), completion_tokens=d.get("eval_count", 0),
            wall_ms=int((time.monotonic() - t0) * 1000),
            flags=["ran_on"] if cut else [],
        )

    def chat(self, messages: list[dict], *, max_tokens: int = 512, temperature: float = 0.0,
             seed: int | None = 0, stop: list[str] | None = None,
             format: dict | str | None = None) -> Completion:
        self._fits("".join(str(m.get("content", "")) for m in messages), max_tokens)
        body = {
            "model": self.model,
            "messages": messages,
            "stream": False,
            "options": self._options(max_tokens, temperature, seed, stop),
        }
        if format is not None:
            body["format"] = format
        t0 = time.monotonic()
        d = _post(self._http, f"{self.base_url}/api/chat", body)
        text = d.get("message", {}).get("content", "")
        return Completion(
            text=text, raw_text=text, model=self.model,
            stop="length" if d.get("done_reason") == "length" else "stop",
            prompt_tokens=d.get("prompt_eval_count", 0), completion_tokens=d.get("eval_count", 0),
            wall_ms=int((time.monotonic() - t0) * 1000),
            prompt_ms=int(d.get("prompt_eval_duration", 0) / 1e6), gen_ms=int(d.get("eval_duration", 0) / 1e6),
        )


# ---------------------------------------------------------------------------------------------
# llama.cpp server.
# ---------------------------------------------------------------------------------------------


class LlamaCppClient:
    """`/infill` for FIM, `/v1/chat/completions` for chat. One model per server, so the family
    is declared by the caller and then proven against the server's own tokenizer."""

    def __init__(self, family: str | FimFamily, base_url: str = LLAMACPP_URL, timeout_s: float = 120.0,
                 transport: httpx.BaseTransport | None = None) -> None:
        self.family = family if isinstance(family, FimFamily) else family_for(family)
        self.base_url = base_url.rstrip("/")
        self.model = f"llama.cpp:{self.family.name}"
        self._http = httpx.Client(timeout=timeout_s, transport=transport)
        self._fim_checked = False

    def close(self) -> None:
        self._http.close()

    def check_fim(self) -> FimFamily:
        """Each sentinel must tokenize to exactly ONE special token. If the loaded GGUF lacks it,
        the tokenizer splits it into ordinary pieces like '<', '|', 'fim' — the tell."""
        if self._fim_checked:
            return self.family
        for s in self.family.sentinels:
            d = _post(self._http, f"{self.base_url}/tokenize", {"content": s, "add_special": False, "parse_special": True})
            toks = d.get("tokens", [])
            if len(toks) != 1:
                raise FimUnsupported(
                    f"llama.cpp model does not have {s!r} as a single token (got {len(toks)} pieces): "
                    f"it is not a {self.family.name} FIM model."
                )
        self._fim_checked = True
        return self.family

    def fim(self, prefix: str, suffix: str, *, max_tokens: int = 64, temperature: float = 0.0,
            seed: int | None = 0, stop: list[str] | None = None) -> Completion:
        self.check_fim()
        body: dict = {
            "input_prefix": prefix, "input_suffix": suffix,
            "n_predict": max_tokens, "temperature": temperature, "cache_prompt": True,
        }
        if seed is not None:
            body["seed"] = seed
        if stop:
            body["stop"] = stop
        t0 = time.monotonic()
        d = _post(self._http, f"{self.base_url}/infill", body)
        raw = d.get("content", "")
        text, cut = _cut_run_on(raw, suffix)
        limited = d.get("stopped_limit") or d.get("stop_type") == "limit"
        return Completion(
            text=text, raw_text=raw, model=self.model,
            stop="ran_on" if cut else ("length" if limited else "stop"),
            prompt_tokens=d.get("tokens_evaluated", 0), completion_tokens=d.get("tokens_predicted", 0),
            wall_ms=int((time.monotonic() - t0) * 1000), flags=["ran_on"] if cut else [],
        )

    def chat(self, messages: list[dict], *, max_tokens: int = 512, temperature: float = 0.0,
             seed: int | None = 0, stop: list[str] | None = None) -> Completion:
        body: dict = {"messages": messages, "max_tokens": max_tokens, "temperature": temperature}
        if seed is not None:
            body["seed"] = seed
        if stop:
            body["stop"] = stop
        t0 = time.monotonic()
        d = _post(self._http, f"{self.base_url}/v1/chat/completions", body)
        choice = (d.get("choices") or [{}])[0]
        text = choice.get("message", {}).get("content", "")
        usage = d.get("usage", {})
        return Completion(
            text=text, raw_text=text, model=self.model,
            stop="length" if choice.get("finish_reason") == "length" else "stop",
            prompt_tokens=usage.get("prompt_tokens", 0), completion_tokens=usage.get("completion_tokens", 0),
            wall_ms=int((time.monotonic() - t0) * 1000),
        )


# ---------------------------------------------------------------------------------------------
# The behavioural probe. The template check proves the format is declared; this proves it works.
# ---------------------------------------------------------------------------------------------

# Each case has exactly one sensible middle. A wrong template typically produces a whole new
# function, a markdown fence, or the suffix again — none of which contains the expected text
# alone on the cursor line.
PROBES: tuple[tuple[str, str, str], ...] = (
    ("def add(a, b):\n    return ", "\n\n\nassert add(2, 3) == 5\n", "a + b"),
    ("def is_even(n: int) -> bool:\n    return ", "\n\n\nassert is_even(4) and not is_even(3)\n", "n % 2 == 0"),
    ("names = ['b', 'a', 'c']\nordered = ", "\nassert ordered == ['a', 'b', 'c']\n", "sorted(names)"),
)


@dataclass
class ProbeResult:
    ok: bool
    passed: int
    total: int
    rows: list[dict]


def probe_fim(client: OllamaClient | LlamaCppClient) -> ProbeResult:
    """Run PROBES at temperature 0. Pass means every middle, normalised, equals its expected text
    and no completion ran on. Zero cases run is not a pass."""
    rows = []
    for prefix, suffix, want in PROBES:
        c = client.fim(prefix, suffix, max_tokens=32, temperature=0.0, seed=0)
        got = " ".join(c.text.split())
        rows.append({"want": want, "got": c.text, "stop": c.stop, "ok": got == want and c.stop != "ran_on"})
    passed = sum(r["ok"] for r in rows)
    return ProbeResult(ok=bool(rows) and passed == len(rows), passed=passed, total=len(rows), rows=rows)
