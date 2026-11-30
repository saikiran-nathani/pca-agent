"""The project's shared vocabulary: phrase -> symbol, one sqlite3 file per repository.

WHY: asking the model the same "what does 'login' mean here" twice wastes calls and can give
two answers. A decision is stored with the sha of the code it pointed at; if that code
changes, the entry is stale and ignored, so an old answer never silently outlives its target.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable
from dataclasses import dataclass


@dataclass(frozen=True)
class GlossaryEntry:
    phrase: str
    context: str
    symbol: str
    path: str
    code_sha: str
    decided_by: str  # "pick" | "user"


class Glossary:
    def __init__(self, db_path: str, code_sha_of: Callable[[str, str], str]):
        self._code_sha_of = code_sha_of
        self._db = sqlite3.connect(db_path)
        self._db.execute(
            "CREATE TABLE IF NOT EXISTS glossary (phrase TEXT, context TEXT, symbol TEXT,"
            " path TEXT, code_sha TEXT, decided_by TEXT, PRIMARY KEY (phrase, context))"
        )
        self._db.commit()

    def save(self, entry: GlossaryEntry) -> None:
        self._db.execute(
            "INSERT OR REPLACE INTO glossary VALUES (?,?,?,?,?,?)",
            (entry.phrase.lower(), entry.context, entry.symbol, entry.path,
             entry.code_sha, entry.decided_by),
        )
        self._db.commit()

    def lookup(self, phrase: str, context: str) -> GlossaryEntry | None:
        row = self._db.execute(
            "SELECT phrase, context, symbol, path, code_sha, decided_by FROM glossary"
            " WHERE phrase = ? AND context = ?",
            (phrase.lower(), context),
        ).fetchone()
        if row is None:
            return None
        entry = GlossaryEntry(*row)
        if self._code_sha_of(entry.path, entry.symbol) != entry.code_sha:
            return None  # stale: the code moved on since this was decided
        return entry

    def _all(self) -> list[GlossaryEntry]:
        rows = self._db.execute(
            "SELECT phrase, context, symbol, path, code_sha, decided_by FROM glossary"
            " ORDER BY phrase, context"
        ).fetchall()
        return [GlossaryEntry(*r) for r in rows]

    def to_markdown(self) -> str:
        lines = ["| phrase | context | symbol | path | decided by |", "|---|---|---|---|---|"]
        lines += [
            f"| {e.phrase} | {e.context} | {e.symbol} | {e.path} | {e.decided_by} |"
            for e in self._all()
        ]
        return "\n".join(lines) + "\n"

    def import_markdown(self, text: str) -> int:
        n = 0
        for line in text.splitlines():
            line = line.strip()
            if not line.startswith("|"):
                continue
            cells = [c.strip() for c in line.strip("|").split("|")]
            if len(cells) != 5 or cells[0] == "phrase" or set(cells[0]) <= set("-: "):
                continue
            phrase, context, symbol, path, _ = cells
            self.save(GlossaryEntry(phrase, context, symbol, path,
                                    self._code_sha_of(path, symbol), "user"))
            n += 1
        return n
