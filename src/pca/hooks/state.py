"""Per-session hook state under ${PCA_HOOK_STATE:-~/.cache/pca/hooks}/<session_id>/, outside any repo."""

from __future__ import annotations

import contextlib
import fcntl
import json
import os
import re
import tempfile
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path

STATE_ENV = "PCA_HOOK_STATE"
DEFAULT_ROOT = "~/.cache/pca/hooks"
ERRORS_FILE = "_errors.jsonl"
MAX_PENDING = 256
_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}")


def state_root() -> Path:
    return Path(os.environ.get(STATE_ENV) or DEFAULT_ROOT).expanduser()


def valid_name(s: object) -> bool:
    return isinstance(s, str) and _NAME.fullmatch(s) is not None


def append_jsonl(path: Path, record: dict) -> None:
    """One line {"ts": ISO-8601 UTC ms, **record}; one write() in append mode."""
    path.parent.mkdir(parents=True, exist_ok=True)
    ts = datetime.now(UTC).isoformat(timespec="milliseconds")
    line = json.dumps({"ts": ts, **record}, ensure_ascii=False, default=str) + "\n"
    with open(path, "a", encoding="utf-8") as fh:
        fh.write(line)


def atomic_write_json(path: Path, data: object) -> None:
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh)
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(tmp)
        raise


def log_error(session_id: object, event: str, exc: BaseException) -> None:
    """Never raises. The session's events.jsonl when session_id is valid, else <root>/_errors.jsonl."""
    with contextlib.suppress(Exception):
        root = state_root()
        path = root / session_id / "events.jsonl" if valid_name(session_id) else root / ERRORS_FILE
        append_jsonl(
            path,
            {
                "event": event,
                "switch": None,
                "decision": "error",
                "error": f"{type(exc).__name__}: {exc}"[:500],
            },
        )


def empty_state() -> dict:
    return {"version": 1, "prompts": 0, "reads": {}, "pending": {}}


class SessionState:
    def __init__(self, directory: Path) -> None:
        self.dir = directory
        self.state_path = directory / "state.json"
        self.lock_path = directory / "state.lock"
        self.events_path = directory / "events.jsonl"
        self.selector_path = directory / "selector.json"
        self.start_path = directory / "start.json"
        self.logs_dir = directory / "logs"

    @classmethod
    def for_session(cls, session_id: object) -> SessionState:
        if not valid_name(session_id):
            raise ValueError(f"bad session_id {session_id!r}")
        d = state_root() / session_id
        d.mkdir(parents=True, exist_ok=True, mode=0o700)
        return cls(d)

    def load(self) -> dict:
        """Missing, unparsable or non-object state.json -> empty_state(); else empty_state() | data."""
        try:
            data = json.loads(self.state_path.read_text(encoding="utf-8"))
        except (FileNotFoundError, ValueError):
            return empty_state()
        if not isinstance(data, dict):
            return empty_state()
        return {**empty_state(), **data}

    @contextlib.contextmanager
    def update(self) -> Iterator[dict]:
        """Exclusive flock on state.lock, load(), yield the dict, atomic_write_json on normal exit only."""
        with open(self.lock_path, "a+") as lock:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
            try:
                data = self.load()
                yield data
                atomic_write_json(self.state_path, data)
            finally:
                fcntl.flock(lock.fileno(), fcntl.LOCK_UN)

    def event(self, record: dict) -> None:
        append_jsonl(self.events_path, record)

    def log_path(self, tool_use_id: object) -> Path:
        """logs/<tool_use_id>.log when valid_name(tool_use_id), else logs/id-<uuid4 hex[:16]>.log.
        Does not create the directory."""
        name = tool_use_id if valid_name(tool_use_id) else f"id-{uuid.uuid4().hex[:16]}"
        return self.logs_dir / f"{name}.log"
