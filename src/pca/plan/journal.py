"""The run journal: append-only, one JSON line per event, fsync'd. A killed run resumes from it.

    {"event": "plan", "plan": {...}}                                  always first
    {"event": "start", "step": 3, "nodes": ["n02"], "budget": 2048}   a step was dispatched
    {"event": "done", "step": 3, "nodes": [...], "files": {path: text}, "tokens": 812, "seconds": 41.0}
    {"event": "failed", "step": 3, "nodes": [...], "detail": "...", "tokens": ..., "seconds": ...}
    {"event": "finished"} | {"event": "blocked", "node": "n04", "detail": "..."}

A done step records the full text of every file it changed, so replaying the journal rebuilds the
run's working files exactly: nothing a finished step produced is ever lost or redone.

A kill can tear only the line being written. A torn LAST line is dropped on load and cut off
before the next append; an unreadable line anywhere else is corruption, and loading refuses
rather than guess what the run had done.
"""

from __future__ import annotations

import contextlib
import json
import os
import time
from dataclasses import dataclass, field
from pathlib import Path


class JournalCorrupt(ValueError):
    pass


class Journal:
    def __init__(self, path: str | Path):
        self.path = Path(path)

    def exists(self) -> bool:
        return self.path.exists() and self.path.stat().st_size > 0

    def repair(self) -> bool:
        """Make the file end on a line boundary before the next append. A last line that is complete
        JSON and only lost its newline is completed -- events() already counts it, and the two must
        agree; a torn one (a write the kill interrupted) is cut. True when anything changed."""
        if not self.path.exists():
            return False
        data = self.path.read_bytes()
        if not data or data.endswith(b"\n"):
            return False
        cut = data.rfind(b"\n") + 1
        try:
            json.loads(data[cut:])
        except ValueError:
            with open(self.path, "r+b") as fh:
                fh.truncate(cut)
                fh.flush()
                os.fsync(fh.fileno())
            return True
        with open(self.path, "ab") as fh:
            fh.write(b"\n")
            fh.flush()
            os.fsync(fh.fileno())
        return True

    def append(self, event: str, **data) -> dict:
        rec = {"ts": round(time.time(), 3), "event": event, **data}
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with open(self.path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(rec, sort_keys=True) + "\n")
            fh.flush()
            os.fsync(fh.fileno())
        return rec

    def events(self) -> list[dict]:
        if not self.path.exists():
            return []
        lines = self.path.read_text(encoding="utf-8").split("\n")
        torn = lines[-1]  # "" when the file ends with a newline, as every complete write does
        out: list[dict] = []
        for i, line in enumerate(lines[:-1], 1):
            if not line.strip():
                continue
            try:
                out.append(json.loads(line))
            except json.JSONDecodeError as e:
                raise JournalCorrupt(f"{self.path}:{i}: unreadable journal line ({e.msg})") from None
        if torn.strip():
            # Complete JSON whose newline was lost survives; a write the kill interrupted does not.
            with contextlib.suppress(json.JSONDecodeError):
                out.append(json.loads(torn))
        return out


@dataclass
class RunState:
    plan: dict | None = None
    done: list[str] = field(default_factory=list)  # node ids, in the order they finished
    files: dict[str, str] = field(default_factory=dict)  # every done step's files, applied in order
    failures: dict[str, int] = field(default_factory=dict)  # node -> failed single-node steps
    steps: int = 0  # the highest step number seen
    started: set[int] = field(default_factory=set)
    completed: set[int] = field(default_factory=set)
    end: str = ""  # "" | "finished" | "blocked"
    end_detail: str = ""
    end_node: str = ""  # the node a blocked run stopped at
    tokens: int = 0
    seconds: float = 0.0

    @property
    def in_flight(self) -> set[int]:
        """Steps dispatched but never completed: the work a kill cost."""
        return self.started - self.completed


def replay(events: list[dict]) -> RunState:
    st = RunState()
    for e in events:
        ev = e.get("event")
        if ev == "plan":
            if st.plan is not None:
                raise JournalCorrupt("a second plan event in one journal")
            st.plan = e["plan"]
        elif ev == "start":
            st.started.add(e["step"])
            st.steps = max(st.steps, e["step"])
        elif ev in ("done", "failed"):
            st.completed.add(e["step"])
            st.steps = max(st.steps, e["step"])
            st.tokens += e.get("tokens", 0)
            st.seconds += e.get("seconds", 0.0)
            if ev == "done":
                st.done += [n for n in e["nodes"] if n not in st.done]
                st.files.update(e.get("files", {}))
            elif len(e["nodes"]) == 1:
                st.failures[e["nodes"][0]] = st.failures.get(e["nodes"][0], 0) + 1
        elif ev in ("finished", "blocked"):
            st.end = ev
            st.end_detail = e.get("detail", "")
            st.end_node = e.get("node", "")
    return st
