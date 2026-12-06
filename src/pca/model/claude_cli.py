"""A model backend that answers through the Claude Code CLI in print mode.

It uses the user's Claude subscription and serves the board's frontier ceiling row.
`temperature` and `seed` cannot be set through the CLI and are ignored, so the ceiling row
samples at the service's default; `pins_temperature = False` says so, and the gateway never
caches its answers. `max_tokens` is NOT sent: the CLI's only output limit,
`CLAUDE_CODE_MAX_OUTPUT_TOKENS`, is a hard maximum that fails the whole request when an answer is
longer (measured live 2026-12-05 with CLI 2.1.322 and a 40-token limit: exit 1, "exceeded the 40
output token maximum"), where PCA expects a cut answer it can refuse and retry. `caps_output = False`
says so; the CLI's own default limit applies, as when the ceiling row was measured. The client has no
`base_url` and no `num_ctx`: the gateway therefore treats it as remote, and the token budget is used
as given.
"""

from __future__ import annotations

import json
import subprocess
import tempfile
import time

from pca.model.client import Completion, ModelError, ModelUnavailable

_JSON_NOTE = "\n\nAnswer with one JSON object and nothing else."


class ClaudeCliClient:
    pins_temperature = False  # the CLI samples at the service's default whatever temperature says
    caps_output = False  # max_tokens is not sent: the CLI's limit fails the request instead of cutting the answer

    def __init__(
        self,
        model: str,
        *,
        binary: str = "claude",
        timeout_s: float = 600.0,
        run=subprocess.run,
    ):
        self.model = model
        self.binary = binary
        self.timeout_s = timeout_s
        self._run = run
        self.spent_usd: float = 0.0

    def chat(
        self,
        messages,
        max_tokens: int = 2048,
        temperature: float = 0.0,
        seed=None,
        stop=None,
        format=None,
        **kw,
    ) -> Completion:
        system = "\n\n".join(m["content"] for m in messages if m["role"] == "system")
        prompt = "\n\n".join(
            f"{m['role'].upper()}:\n{m['content']}" for m in messages if m["role"] != "system"
        )
        if format == "json" or isinstance(format, dict):
            prompt += _JSON_NOTE
        argv = [
            self.binary, "-p", "--output-format", "json", "--tools", "",
            "--no-session-persistence", "--model", self.model,
        ]  # fmt: skip
        if system:
            argv += ["--system-prompt", system]

        t0 = time.monotonic()
        with tempfile.TemporaryDirectory() as cwd:
            try:
                proc = self._run(
                    argv,
                    input=prompt,
                    capture_output=True,
                    text=True,
                    timeout=self.timeout_s,
                    cwd=cwd,
                )
            except FileNotFoundError as e:
                raise ModelUnavailable("the claude CLI is not installed") from e
            except subprocess.TimeoutExpired as e:
                raise ModelError(f"claude timed out after {self.timeout_s}s") from e
        wall_ms = int((time.monotonic() - t0) * 1000)

        out = proc.stdout or ""
        err = proc.stderr or ""
        if proc.returncode != 0:
            raise ModelUnavailable(f"claude exited {proc.returncode}: {(err or out)[-300:]}")
        try:
            data = json.loads(out)
            if not isinstance(data, dict):
                raise ValueError("not an object")
        except ValueError as e:
            raise ModelUnavailable(f"claude output unparseable: {(out or err)[-300:]}") from e

        result = str(data.get("result") or "")
        if data.get("is_error"):
            raise ModelError(result[:300])

        usage = data.get("usage") or {}
        prompt_tokens = sum(
            int(usage.get(k) or 0)
            for k in ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens")
        )
        self.spent_usd += float(data.get("total_cost_usd") or 0.0)

        text = result
        if stop:
            cuts = [i for s in stop if s and (i := text.find(s)) >= 0]
            if cuts:
                text = text[: min(cuts)]
        return Completion(
            text=text,
            stop="length" if data.get("stop_reason") == "max_tokens" else "stop",
            prompt_tokens=prompt_tokens,
            completion_tokens=int(usage.get("output_tokens") or 0),
            wall_ms=wall_ms,
            model=self.model,
            raw_text=result,
        )
