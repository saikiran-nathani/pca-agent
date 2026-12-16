"""Every model call of a run, in the run's folder (H2, invariant 8).

`usage.jsonl` is append-only: one JSON line per call, written with O_APPEND and never rewritten. A call that
fails (the model server is down, the prompt is too long) is a line too, with "unknown" usage and the error, so
an outage is never a silent zero. `totals` is the run's lifetime: every invocation, resumes included."""

from __future__ import annotations

import json
import os
import time
import uuid

USAGE = "usage.jsonl"
UNKNOWN = "unknown"


class UsageLog:
    """The usage log of one run folder, for one model of one invocation."""

    def __init__(self, run_dir: str, model: str, *, off_machine: bool, invocation: str = ""):
        self.path = os.path.join(run_dir, USAGE)
        self.model, self.off_machine = model, off_machine
        self.invocation = invocation or uuid.uuid4().hex[:12]

    def record(self, *, prompt: int | None = None, completion: int | None = None,
               cost_usd: float | None = None, error: str = "") -> None:
        row = {"at": round(time.time(), 3), "invocation": self.invocation, "model": self.model,
               "off_machine": self.off_machine,
               "prompt": UNKNOWN if prompt is None else int(prompt),
               "completion": UNKNOWN if completion is None else int(completion),
               "cost_usd": UNKNOWN if cost_usd is None else float(cost_usd), "error": error}
        fd = os.open(self.path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o644)
        try:
            os.write(fd, (json.dumps(row, sort_keys=True) + "\n").encode())
        finally:
            os.close(fd)


def read(run_dir: str) -> list[dict]:
    """The rows that parse; `totals` counts the ones that do not. A missing log is []; any other OSError
    propagates, as from `_rows` (D10: an unreadable log is not an empty one)."""
    return [r for r in _rows(run_dir) if r is not None]


def _rows(run_dir: str) -> list[dict | None]:
    """Every line of the log, None for one that does not parse. Only a missing log is [] (D10): any other
    OSError (a permission error, a folder in its place) propagates. Invalid UTF-8 is replaced, so a corrupted
    line fails to parse and is counted unreadable while the rest of the log still sums (D10)."""
    try:
        with open(os.path.join(run_dir, USAGE), encoding="utf-8", errors="replace") as fh:  # D10: bad bytes
            lines = [ln for ln in fh.read().splitlines() if ln.strip()]  # make a line unreadable, not an error
    except FileNotFoundError:
        return []
    out: list[dict | None] = []
    for ln in lines:
        try:
            row = json.loads(ln)
        except ValueError:
            row = None
        out.append(row if isinstance(row, dict) else None)
    return out


def _known(n: object) -> bool:
    return isinstance(n, int) and not isinstance(n, bool)


def totals(run_dir: str) -> dict:
    """The run's lifetime usage. `calls` counts answered calls (the same meaning as a result's `tokens.calls`),
    `errors` failed ones. `prompt` and `completion` are summed independently, each from the rows that know it;
    `unknown_usage` counts rows missing either one, and `sent_off_machine` sums the known counts of off-machine
    rows (D9). `cost_usd` is None when rows exist and none reported a cost, 0.0 when there are no rows, else
    the sum of the known costs with `unknown_cost` counting the rest. `unreadable_lines` counts lines that do
    not parse; `logged` is False when the run has no usage log at all (a run from before H2). A log that exists
    but cannot be read gives these keys zeroed, `logged` True and `read_error` "Type: message"; the key exists
    only then (D10). The cost is linear in the persisted rows, every invocation's (D11: 10,000 rows < 0.5 s)."""
    out: dict = {"prompt": 0, "completion": 0, "calls": 0, "errors": 0, "unknown_usage": 0, "cost_usd": 0.0,
                 "unknown_cost": 0, "sent_off_machine": 0, "unreadable_lines": 0,
                 "logged": os.path.exists(os.path.join(run_dir, USAGE))}
    try:
        rows = _rows(run_dir)
    except OSError as e:
        out.update(logged=True, read_error=f"{type(e).__name__}: {e}")
        return out
    known_cost = 0
    for r in rows:
        if r is None:
            out["unreadable_lines"] += 1
            continue
        out["errors" if r.get("error") else "calls"] += 1
        p, c = r.get("prompt"), r.get("completion")
        sent = 0
        for key, n in (("prompt", p), ("completion", c)):
            if _known(n):
                out[key] += n
                sent += n
        if not (_known(p) and _known(c)):
            out["unknown_usage"] += 1
        if r.get("off_machine"):
            out["sent_off_machine"] += sent
        cost = r.get("cost_usd")
        if isinstance(cost, (int, float)) and not isinstance(cost, bool):
            out["cost_usd"] += float(cost)
            known_cost += 1
        else:
            out["unknown_cost"] += 1
    out["cost_usd"] = None if out["unknown_cost"] and not known_cost else round(out["cost_usd"], 6)
    return out


def stamp(run_dir: str) -> dict:
    """Write the lifetime totals into state.json's `usage` (a copy for `pca status` and readers of state.json;
    usage.jsonl stays the record) and return them. No state.json: nothing is written. Totals with a
    `read_error` are returned and not written, so state.json keeps the last `usage` read (D10)."""
    t = totals(run_dir)
    if "read_error" in t:
        return t
    path = os.path.join(run_dir, "state.json")
    try:
        with open(path, encoding="utf-8") as fh:
            st = json.load(fh)
    except (OSError, ValueError):
        return t
    if isinstance(st, dict):
        st["usage"] = t
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            fh.write(json.dumps(st, indent=2, default=str) + "\n")
        os.replace(tmp, path)
    return t
