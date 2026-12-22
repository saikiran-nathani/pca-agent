"""python -m pca.hooks <agent> <event>: hook JSON on stdin, the hook's JSON or nothing on stdout.
Always exits 0: a broken hook must never break the agent (fail-open)."""

from __future__ import annotations

import contextlib
import json
import sys

AGENTS = ("claude", "codex")


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if len(args) != 2 or args[0] not in AGENTS:
        return 0
    event = args[1]
    payload: object = None
    try:
        payload = json.loads(sys.stdin.read())
        if not isinstance(payload, dict):
            raise ValueError("hook payload is not a JSON object")
        if args[0] == "codex":
            from pca.hooks import codex as handler
        else:
            from pca.hooks import claude as handler

        out = handler.handle(event, payload)
        text = json.dumps(out) if out is not None else ""
    except Exception as exc:
        with contextlib.suppress(Exception):
            from pca.hooks import state

            sid = payload.get("session_id") if isinstance(payload, dict) else None
            state.log_error(sid, event, exc)
        return 0
    if text:
        with contextlib.suppress(OSError):
            sys.stdout.write(text + "\n")
            sys.stdout.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
