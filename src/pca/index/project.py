"""A persistent project index: symbols, call edges and full-text search in SQLite.

Why: later layers (context, intent, planning) should query symbols, callers and words instead of
re-parsing the repository on every request. The index is built once and kept current by hashing
file bytes, so an update with no edits re-parses nothing. The database lives under
~/.cache/pca/index, never inside the repository, so indexing cannot dirty the user's tree.
"""

from __future__ import annotations

import fnmatch
import hashlib
import os
import re
import shutil
import sqlite3
import statistics
import tempfile
import time
from dataclasses import dataclass

import tree_sitter_python as tsp
from tree_sitter import Language, Parser

from pca.context.spans import Index, index_source
from pca.sandbox.verify import IGNORE

MAX_FILE_BYTES = 1_000_000
SCHEMA_VERSION = 2
_PARSER = Parser(Language(tsp.language()))
_TABLES = ("files", "symbols", "calls", "fts", "imports", "refs")
_NOT_INDEXED_IN_FTS = ("imports", "module")

_SCHEMA = """
CREATE TABLE IF NOT EXISTS files(path TEXT PRIMARY KEY, sha TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS symbols(
    id INTEGER PRIMARY KEY, path TEXT, kind TEXT, name TEXT, short TEXT,
    start INTEGER, end INTEGER, doc TEXT);
CREATE INDEX IF NOT EXISTS symbols_short ON symbols(short);
CREATE INDEX IF NOT EXISTS symbols_path ON symbols(path);
CREATE TABLE IF NOT EXISTS calls(symbol_id INTEGER, callee TEXT);
CREATE INDEX IF NOT EXISTS calls_callee ON calls(callee);
CREATE VIRTUAL TABLE IF NOT EXISTS fts USING fts5(
    symbol_id UNINDEXED, words, tokenize='porter unicode61');
CREATE TABLE IF NOT EXISTS imports(path TEXT, module TEXT, name TEXT, alias TEXT, line INTEGER);
CREATE INDEX IF NOT EXISTS imports_module ON imports(module);
CREATE INDEX IF NOT EXISTS imports_path ON imports(path);
CREATE TABLE IF NOT EXISTS refs(name TEXT, path TEXT, line INTEGER);
CREATE INDEX IF NOT EXISTS refs_name ON refs(name);
CREATE INDEX IF NOT EXISTS refs_path ON refs(path);
"""


@dataclass(frozen=True)
class Symbol:
    path: str
    kind: str
    name: str
    short: str
    start: int
    end: int
    doc: str  # first docstring line, quotes stripped; "" if none


@dataclass(frozen=True)
class Candidate:
    symbol: Symbol
    score: float  # higher is better (negated bm25)


@dataclass
class UpdateStats:
    files_seen: int = 0
    files_indexed: int = 0
    files_removed: int = 0
    files_skipped: int = 0
    symbols: int = 0
    ms: int = 0


def split_words(identifier: str) -> str:
    """'failed_attempts' -> 'failed attempts'; 'HTTPServer' -> 'http server'; lower-cased."""
    s = re.sub(r"([A-Z]+)([A-Z][a-z])", r"\1 \2", identifier)
    s = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", s)
    s = re.sub(r"[^A-Za-z0-9]+", " ", s)
    return " ".join(s.lower().split())


def default_db_path(repo: str) -> str:
    digest = hashlib.sha256(os.path.abspath(repo).encode()).hexdigest()[:16]
    return os.path.join(os.path.expanduser("~"), ".cache", "pca", "index", f"{digest}.sqlite")


def _first_doc_line(text: str, doc: tuple[int, int] | None) -> str:
    if not doc:
        return ""
    lit = text[doc[0] : doc[1]].lstrip("rRuUbBfF").strip()
    lit = lit.strip("\"'").strip()
    for line in lit.splitlines():
        if line.strip():
            return line.strip()
    return ""


def _path_words(path: str) -> str:
    if path.endswith(".py"):
        path = path[:-3]
    return split_words(re.sub(r"[/_.\-]", " ", path))


def _walk(root: str):
    for dirpath, dirnames, filenames in os.walk(root):
        ignored = IGNORE(dirpath, dirnames + filenames)
        dirnames[:] = sorted(d for d in dirnames if d not in ignored)
        for fn in sorted(filenames):
            if not fn.endswith(".py") or fn in ignored:
                continue
            full = os.path.join(dirpath, fn)
            yield full, os.path.relpath(full, root).replace(os.sep, "/")


def _load_gitignore(root: str) -> tuple[list[str], list[str]]:
    """(directory names, file/path patterns) from the repo-root .gitignore; simple patterns only."""
    dirs: list[str] = []
    pats: list[str] = []
    try:
        with open(os.path.join(root, ".gitignore"), encoding="utf-8", errors="replace") as fh:
            lines = fh.read().splitlines()
    except OSError:
        return dirs, pats
    for line in lines:
        line = line.strip()
        if not line or line.startswith(("#", "!")):
            continue
        if line.endswith("/"):
            dirs.append(line.strip("/"))
        else:
            pats.append(line.lstrip("/"))
    return dirs, pats


def _is_ignored(rel: str, rules: tuple[list[str], list[str]]) -> bool:
    dirs, pats = rules
    parts = rel.split("/")
    if any(fnmatch.fnmatch(d, pat) for d in parts[:-1] for pat in dirs):
        return True
    return any(fnmatch.fnmatch(parts[-1], p) or fnmatch.fnmatch(rel, p) for p in pats)


def _module_name(path: str) -> tuple[str, bool]:
    mod = path[:-3] if path.endswith(".py") else path
    if mod.startswith("src/"):
        mod = mod[4:]
    mod = mod.replace("/", ".")
    is_init = mod == "__init__" or mod.endswith(".__init__")
    if is_init:
        mod = mod[: -len("__init__")].rstrip(".")
    return mod, is_init


def _resolve_relative(path: str, dots: int, rest: str) -> str:
    mod, is_init = _module_name(path)
    parts = mod.split(".") if mod else []
    if not is_init:
        parts = parts[:-1]
    drop = dots - 1
    if drop > len(parts):
        return "." * dots + rest
    base = parts[: len(parts) - drop]
    return ".".join(base + ([rest] if rest else []))


def _import_rows(node, path: str) -> list[tuple]:
    line = node.start_point[0] + 1

    def one(n) -> tuple[str, str]:
        if n.type == "aliased_import":
            nm, al = n.child_by_field_name("name"), n.child_by_field_name("alias")
            return (nm.text.decode() if nm else "", al.text.decode() if al else "")
        return (n.text.decode(), "")

    rows = []
    if node.type == "import_statement":
        for ch in node.named_children:
            if ch.type in ("dotted_name", "aliased_import"):
                m, a = one(ch)
                rows.append((path, m, "", a, line))
        return rows
    mod_node = node.child_by_field_name("module_name")
    if mod_node is None:
        return rows
    if mod_node.type == "relative_import":
        dots = 0
        rest = ""
        for ch in mod_node.children:
            if ch.type == "import_prefix":
                dots = ch.text.decode().count(".")
            elif ch.type == "dotted_name":
                rest = ch.text.decode()
        module = _resolve_relative(path, dots, rest)
    else:
        module = mod_node.text.decode()
    if any(ch.type == "wildcard_import" for ch in node.children):
        rows.append((path, module, "*", "", line))
    for ch in node.children_by_field_name("name"):
        n, a = one(ch)
        rows.append((path, module, n, a, line))
    return rows


def _analyse(data: bytes, path: str):
    """(imports, refs, raise-message words by line) from one tree-sitter pass."""
    imports: list[tuple] = []
    refs: set[tuple] = set()
    messages: list[tuple[int, str]] = []
    stack = [(_PARSER.parse(data).root_node, False)]
    while stack:
        node, in_raise = stack.pop()
        t = node.type
        if t in ("import_statement", "import_from_statement"):
            imports.extend(_import_rows(node, path))
        elif t == "identifier":
            par = node.parent
            is_def_name = (
                par is not None
                and par.type in ("function_definition", "class_definition")
                and (nm := par.child_by_field_name("name")) is not None
                and nm.start_byte == node.start_byte
            )
            if not is_def_name:
                refs.add((node.text.decode("utf-8", "replace"), path, node.start_point[0] + 1))
        elif t == "string_content" and in_raise:
            messages.append((node.start_point[0] + 1, split_words(node.text.decode("utf-8", "replace"))))
        if t == "raise_statement":
            in_raise = True
        for ch in node.children:
            stack.append((ch, in_raise))
    return imports, sorted(refs), messages


def _row_to_symbol(r: tuple) -> Symbol:
    return Symbol(*r)


# Test code repeats the names of what it tests, so it would outrank the real definition on
# bm25 alone; a fixed 1.0 penalty (bm25 is ~-1..-5 here) puts tests after equal-quality code.
_TEST_PENALTY = (
    "(CASE WHEN s.path LIKE 'tests/%' OR s.path LIKE '%/tests/%' OR s.path LIKE '%/test\\_%' "
    "ESCAPE '\\' OR s.path LIKE 'test\\_%' ESCAPE '\\' OR s.path LIKE 'test/%' "
    "OR s.path LIKE '%/test/%' OR s.path LIKE '%\\_test.py' ESCAPE '\\' THEN 1.0 ELSE 0.0 END)"
)
_COLS = "s.path, s.kind, s.name, s.short, s.start, s.end, s.doc"


class ProjectIndex:
    def __init__(self, repo: str, db_path: str, conn: sqlite3.Connection):
        self.repo = repo
        self.db_path = db_path
        self._conn = conn

    @classmethod
    def open(cls, repo: str, db_path: str | None = None) -> ProjectIndex:
        db_path = str(db_path) if db_path is not None else default_db_path(repo)
        os.makedirs(os.path.dirname(os.path.abspath(db_path)), exist_ok=True)
        conn = sqlite3.connect(db_path)
        # WAL: a reader (context, intent) never blocks behind an update, and a killed update
        # leaves the last committed index intact.
        conn.execute("PRAGMA journal_mode=WAL")
        version = conn.execute("PRAGMA user_version").fetchone()[0]
        if version == 0:  # unversioned: fresh, or built before versions existed
            version = 1 if conn.execute(
                "SELECT 1 FROM sqlite_master WHERE name = 'files'"
            ).fetchone() else 0
        if 0 < version < SCHEMA_VERSION:
            for t in _TABLES:
                conn.execute(f"DROP TABLE IF EXISTS {t}")
        conn.executescript(_SCHEMA)
        conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
        return cls(repo, db_path, conn)

    def close(self) -> None:
        self._conn.close()

    def _delete_file(self, path: str) -> None:
        c = self._conn
        ids = "SELECT id FROM symbols WHERE path = ?"
        c.execute(f"DELETE FROM fts WHERE symbol_id IN ({ids})", (path,))
        c.execute(f"DELETE FROM calls WHERE symbol_id IN ({ids})", (path,))
        c.execute("DELETE FROM symbols WHERE path = ?", (path,))
        c.execute("DELETE FROM imports WHERE path = ?", (path,))
        c.execute("DELETE FROM refs WHERE path = ?", (path,))
        c.execute("DELETE FROM files WHERE path = ?", (path,))

    def update(self) -> UpdateStats:
        t0 = time.perf_counter()
        st = UpdateStats()
        c = self._conn
        known = dict(c.execute("SELECT path, sha FROM files"))
        seen: set[str] = set()
        rules = _load_gitignore(self.repo)
        with c:
            for full, rel in _walk(self.repo):
                st.files_seen += 1
                if _is_ignored(rel, rules):
                    st.files_skipped += 1
                    continue
                if os.path.islink(full) or os.path.getsize(full) > MAX_FILE_BYTES:
                    st.files_skipped += 1
                    continue
                seen.add(rel)
                with open(full, "rb") as fh:
                    data = fh.read()
                sha = hashlib.sha256(data).hexdigest()
                if known.get(rel) == sha:
                    continue
                if rel in known:  # a first build has nothing to delete; each delete scans the FTS table
                    self._delete_file(rel)
                idx = Index(self.repo)
                index_source(rel, data, idx)
                imports, refs, messages = _analyse(data, rel)
                c.executemany("INSERT INTO imports VALUES (?,?,?,?,?)", imports)
                c.executemany("INSERT INTO refs VALUES (?,?,?)", refs)
                for sp in idx.by_path.get(rel, []):
                    cur = c.execute(
                        "INSERT INTO symbols(path, kind, name, short, start, end, doc)"
                        " VALUES (?,?,?,?,?,?,?)",
                        (rel, sp.kind, sp.name, sp.short, sp.start, sp.end,
                         _first_doc_line(sp.text, sp.doc)),
                    )
                    sid = cur.lastrowid
                    st.symbols += 1
                    c.executemany(
                        "INSERT INTO calls(symbol_id, callee) VALUES (?,?)",
                        [(sid, n) for n in sorted(sp.calls)],
                    )
                    if sp.kind in _NOT_INDEXED_IN_FTS:
                        continue
                    doc = _first_doc_line(sp.text, sp.doc)
                    msgs = [m for ln, m in messages if sp.start <= ln <= sp.end]
                    words = " ".join(
                        [split_words(sp.name), split_words(sp.short), doc, _path_words(rel), *msgs]
                    )
                    c.execute("INSERT INTO fts(symbol_id, words) VALUES (?,?)", (sid, words))
                c.execute("INSERT OR REPLACE INTO files(path, sha) VALUES (?,?)", (rel, sha))
                st.files_indexed += 1
            for gone in sorted(set(known) - seen):
                self._delete_file(gone)
                st.files_removed += 1
        st.ms = round((time.perf_counter() - t0) * 1000)
        return st

    def _symbols(self, sql: str, args: tuple = ()) -> list[Symbol]:
        return [_row_to_symbol(r) for r in self._conn.execute(sql, args)]

    def symbols(self, name: str) -> list[Symbol]:
        return self._symbols(
            f"SELECT {_COLS} FROM symbols s WHERE s.short = ? OR s.name = ?"
            " ORDER BY s.path, s.start",
            (name, name),
        )

    def search(self, words: str, k: int = 8) -> list[Candidate]:
        toks = re.findall(r"[A-Za-z0-9]+", split_words(words))
        if not toks:
            return []
        match = " OR ".join(f'"{t}"' for t in toks)
        rows = self._conn.execute(
            f"SELECT {_COLS}, bm25(fts) + {_TEST_PENALTY} AS b FROM fts JOIN symbols s ON s.id = fts.symbol_id"
            " WHERE fts MATCH ? ORDER BY b, s.path, s.start LIMIT ?",
            (match, k),
        ).fetchall()
        return [Candidate(_row_to_symbol(r[:7]), round(-r[7], 4)) for r in rows]

    def callers(self, name: str) -> list[Symbol]:
        return self._symbols(
            f"SELECT DISTINCT {_COLS} FROM symbols s JOIN calls c ON c.symbol_id = s.id"
            " WHERE c.callee = ? ORDER BY s.path, s.start",
            (name,),
        )

    def callees(self, path: str, start: int) -> list[Symbol]:
        # Names defined in more than 3 places are ambiguous (e.g. "get"); guessing would
        # feed the planner wrong neighbours, so they are left out.
        return self._symbols(
            f"SELECT DISTINCT {_COLS} FROM symbols src"
            " JOIN calls c ON c.symbol_id = src.id"
            " JOIN symbols s ON s.short = c.callee"
            " WHERE src.path = ? AND src.start = ?"
            " AND (SELECT COUNT(*) FROM symbols d WHERE d.short = c.callee) <= 3"
            " ORDER BY s.path, s.start",
            (path, start),
        )

    def imports_of(self, path: str) -> list[dict]:
        rows = self._conn.execute(
            "SELECT module, name, alias, line FROM imports WHERE path = ? ORDER BY line, rowid", (path,)
        )
        return [{"module": m, "name": n, "alias": a, "line": ln} for m, n, a, ln in rows]

    def importers(self, module: str, name: str | None = None) -> list[str]:
        if name is None:
            rows = self._conn.execute("SELECT DISTINCT path FROM imports WHERE module = ?", (module,))
        else:
            rows = self._conn.execute(
                "SELECT DISTINCT path FROM imports WHERE module = ? AND (name = ? OR name = '*')",
                (module, name),
            )
        return sorted(r[0] for r in rows)

    def references(self, name: str) -> list[tuple[str, int]]:
        rows = self._conn.execute(
            "SELECT DISTINCT path, line FROM refs WHERE name = ? ORDER BY path, line", (name,)
        )
        return [(p, ln) for p, ln in rows]

    def stats(self) -> dict:
        q = self._conn.execute
        return {
            "files": q("SELECT COUNT(*) FROM files").fetchone()[0],
            "symbols": q("SELECT COUNT(*) FROM symbols").fetchone()[0],
            "calls": q("SELECT COUNT(*) FROM calls").fetchone()[0],
            "db_path": self.db_path,
        }


def _ms(t0: float) -> int:
    # floor at 1: a sub-millisecond run is still a measured run, not a missing one
    return max(1, round((time.perf_counter() - t0) * 1000))


def measure(repo: str) -> dict:
    """Model-free numbers for the layer-1 metric, on a copy so repo and user cache are untouched."""
    with tempfile.TemporaryDirectory() as tmp:
        copy = os.path.join(tmp, "repo")
        shutil.copytree(repo, copy, ignore=IGNORE, symlinks=True)
        pi = ProjectIndex.open(copy, os.path.join(tmp, "measure.sqlite"))
        try:
            t = time.perf_counter()
            pi.update()
            build_ms = _ms(t)
            t = time.perf_counter()
            pi.update()
            noop_ms = _ms(t)
            row = pi._conn.execute("SELECT path FROM files ORDER BY path LIMIT 1").fetchone()
            if row:
                with open(os.path.join(copy, row[0]), "a", encoding="utf-8") as fh:
                    fh.write("\n# pca measure\n")
            t = time.perf_counter()
            pi.update()
            edit_ms = _ms(t)
            first = pi._conn.execute("SELECT short FROM symbols ORDER BY id LIMIT 1").fetchone()
            query = split_words(first[0]) if first else ""
            times = []
            for _ in range(5):
                t = time.perf_counter()
                pi.search(query)
                times.append((time.perf_counter() - t) * 1000)
            s = pi.stats()
            return {
                "build_ms": build_ms,
                "update_noop_ms": noop_ms,
                "update_one_edit_ms": edit_ms,
                "query_ms": round(statistics.median(times)),
                "files": s["files"],
                "symbols": s["symbols"],
            }
        finally:
            pi.close()
