"""Aider's repo map, run inside Aider's own venv for `pca eval aider-map` (PLAN 3.4).

    <aider venv>/bin/python -I aider_runner.py  < request.json  > response.json

Request: {"root": str, "budget": int, "other_files": [absolute paths],
          "mentioned_fnames": [paths relative to root], "mentioned_idents": [str]}
Response: {"map": str, "tokens": int, "aider": "<version>"}

This file imports nothing from pca: Aider and PCA live in separate environments, and PCA's own venv
never imports this module. Tokens are counted exactly as PCA's context packer counts them
(`pca.context.spans.estimate_tokens`: ceil(UTF-8 bytes / 2.7)), and Aider fits its map with that
counter, so a budget means the same number of tokens on both sides of the comparison.
"""

from __future__ import annotations

import json
import math
import os
import sys

# litellm, if anything pulls it in, would otherwise fetch a price list from the network at import.
os.environ.setdefault("LITELLM_LOCAL_MODEL_COST_MAP", "True")

BYTES_PER_TOKEN = 2.7  # must equal pca.context.spans.BYTES_PER_TOKEN; a test asserts it


class _Model:
    """The one method RepoMap calls on its model: a token count."""

    def token_count(self, text) -> int:
        if not isinstance(text, str):
            text = json.dumps(text)
        return math.ceil(len(text.encode()) / BYTES_PER_TOKEN)


class _IO:
    """The four methods RepoMap calls on Aider's InputOutput."""

    def read_text(self, fname, silent=False):
        try:
            with open(fname, encoding="utf-8", errors="replace") as f:
                return f.read()
        except OSError:
            return None

    def tool_output(self, *args, **kwargs) -> None:
        pass

    def tool_warning(self, *args, **kwargs) -> None:
        pass

    def tool_error(self, *args, **kwargs) -> None:
        print(*args, file=sys.stderr)


def main() -> int:
    req = json.load(sys.stdin)
    import aider
    from aider.repomap import RepoMap

    # max_context_window=None: Aider multiplies the map budget by 8 when no file is in the chat, but
    # only when it knows the model's window. Without one the map gets exactly `budget`, as PCA does.
    rm = RepoMap(map_tokens=int(req["budget"]), root=req["root"], main_model=_Model(), io=_IO(),
                 max_context_window=None, refresh="always")
    out = rm.get_repo_map([], list(req["other_files"]), set(req["mentioned_fnames"]),
                          set(req["mentioned_idents"])) or ""
    json.dump({"map": out, "tokens": _Model().token_count(out), "aider": aider.__version__},
              sys.stdout)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
