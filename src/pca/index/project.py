"""A persistent project index: symbols, call edges and full-text search in SQLite.

Why: later layers (context, intent, planning) should query symbols, callers and words instead of
re-parsing the repository on every request. The index is built once and kept current by hashing
file bytes, so an update with no edits re-parses nothing. The database lives under
~/.cache/pca/index, never inside the repository, so indexing cannot dirty the user's tree.
"""

from __future__ import annotations

import configparser
import fnmatch
import hashlib
import json
import os
import re
import shutil
import sqlite3
import statistics
import subprocess
import tempfile
import time
import tomllib
from dataclasses import dataclass

import tree_sitter_python as tsp
from tree_sitter import Language, Parser

from pca.context.spans import Index, index_source
from pca.sandbox.verify import IGNORE

MAX_FILE_BYTES = 1_000_000
SCHEMA_VERSION = 3
MAX_JSON_BYTES = 200_000
HISTORY_COMMITS = 2000
HISTORY_WORDS_COMMITS = 20
_PARSER = Parser(Language(tsp.language()))
_TABLES = ("files", "symbols", "calls", "fts", "imports", "refs", "commits", "commit_files", "meta")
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
    symbol_id UNINDEXED, words, hist, tokenize='porter unicode61');
CREATE TABLE IF NOT EXISTS imports(path TEXT, module TEXT, name TEXT, alias TEXT, line INTEGER);
CREATE INDEX IF NOT EXISTS imports_module ON imports(module);
CREATE INDEX IF NOT EXISTS imports_path ON imports(path);
CREATE TABLE IF NOT EXISTS refs(name TEXT, path TEXT, line INTEGER);
CREATE INDEX IF NOT EXISTS refs_name ON refs(name);
CREATE INDEX IF NOT EXISTS refs_path ON refs(path);
CREATE TABLE IF NOT EXISTS commits(sha TEXT PRIMARY KEY, subject TEXT, ord INTEGER);
CREATE TABLE IF NOT EXISTS commit_files(sha TEXT, path TEXT);
CREATE INDEX IF NOT EXISTS commit_files_path ON commit_files(path);
CREATE INDEX IF NOT EXISTS commit_files_sha ON commit_files(sha);
CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT);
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
            if fn in ignored:
                continue
            full = os.path.join(dirpath, fn)
            rel = os.path.relpath(full, root).replace(os.sep, "/")
            if fn.endswith(".py") or _config_kind(rel):
                yield full, rel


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


_CONFIG_EXT = {
    ".toml": "toml", ".yaml": "yaml", ".yml": "yaml", ".json": "json", ".ini": "ini", ".cfg": "ini",
}


def _config_kind(rel: str) -> str | None:
    """Which config parser a repo-relative path needs, or None if it is not a config file."""
    fn = rel.rsplit("/", 1)[-1]
    if fn == "Dockerfile" or fn.startswith("Dockerfile."):
        return "docker"
    if rel.startswith(".github/workflows/"):
        return "yaml"
    return _CONFIG_EXT.get(os.path.splitext(fn)[1].lower())


_TOML_TABLE = re.compile(r"^\s*\[+([^\]]+)\]")
_TOML_KEY = re.compile(r'^\s*([A-Za-z0-9_.\-"]+)\s*=')
_YAML_TOP = re.compile(r"^([A-Za-z0-9_.\-]+):")
_YAML_SUB = re.compile(r"^  ([A-Za-z0-9_.\-]+):")
_INI_KEY = re.compile(r"^([^\s=:#;\[][^=:]*?)\s*[=:]")


def _config_symbols(rel: str, data: bytes) -> list[tuple[str, int]] | None:
    """[(dotted key path, 1-based line)] for a config file; None if it cannot be parsed."""
    kind = _config_kind(rel)
    try:
        text = data.decode("utf-8", errors="replace")
        lines = text.splitlines()
        out: list[tuple[str, int]] = []
        if kind == "toml":
            tomllib.loads(text)
            table = ""
            for i, ln in enumerate(lines, 1):
                if m := _TOML_TABLE.match(ln):
                    table = m.group(1).strip().replace(" ", "").replace('"', "")
                    out.append((table, i))
                elif m := _TOML_KEY.match(ln):
                    key = m.group(1).replace('"', "")
                    out.append((f"{table}.{key}" if table else key, i))
        elif kind == "yaml":
            parent = ""
            for i, ln in enumerate(lines, 1):
                if m := _YAML_TOP.match(ln):
                    parent = m.group(1)
                    out.append((parent, i))
                elif parent and (m := _YAML_SUB.match(ln)):
                    out.append((f"{parent}.{m.group(1)}", i))
        elif kind == "json":
            obj = json.loads(text)
            if isinstance(obj, dict):
                for key in obj:
                    needle = json.dumps(key, ensure_ascii=False)
                    line = next((i for i, ln in enumerate(lines, 1) if needle in ln or f'"{key}"' in ln), 1)
                    out.append((str(key), line))
        elif kind == "ini":
            cp = configparser.ConfigParser(interpolation=None, strict=False)
            cp.read_string(text)
            section = ""
            for i, ln in enumerate(lines, 1):
                if m := _TOML_TABLE.match(ln):
                    section = m.group(1).strip()
                    out.append((section, i))
                elif section and (m := _INI_KEY.match(ln)):
                    out.append((f"{section}.{m.group(1).strip()}", i))
        elif kind == "docker":
            cont = False
            for i, ln in enumerate(lines, 1):
                was_cont, cont = cont, ln.rstrip().endswith("\\")
                st = ln.strip()
                if was_cont or not st or st.startswith("#"):
                    continue
                parts = st.split(None, 1)
                instr = parts[0].upper()
                if instr in ("ENV", "ARG") and len(parts) > 1:
                    var = re.split(r"[=\s]", parts[1], maxsplit=1)[0]
                    out.append((f"{instr}.{var}", i))
                else:
                    out.append((instr, i))
        else:
            return None
        return out
    except Exception:
        return None


def _git(repo: str, *args: str) -> str | None:
    try:
        r = subprocess.run(
            ["git", "-C", repo, *args], capture_output=True, text=True, timeout=60, errors="replace"
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return r.stdout if r.returncode == 0 else None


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
            self._update_history()
            hist = self._history_words()
            for full, rel in _walk(self.repo):
                st.files_seen += 1
                if _is_ignored(rel, rules):
                    st.files_skipped += 1
                    continue
                if os.path.islink(full) or os.path.getsize(full) > MAX_FILE_BYTES:
                    st.files_skipped += 1
                    continue
                is_py = rel.endswith(".py")
                if not is_py and _config_kind(rel) == "json" and os.path.getsize(full) > MAX_JSON_BYTES:
                    st.files_skipped += 1
                    continue
                with open(full, "rb") as fh:
                    data = fh.read()
                sha = hashlib.sha256(data).hexdigest()
                if known.get(rel) == sha:
                    seen.add(rel)
                    continue
                keys = None
                if not is_py:
                    keys = _config_symbols(rel, data)
                    if keys is None:
                        st.files_skipped += 1
                        continue
                seen.add(rel)
                if rel in known:  # a first build has nothing to delete; each delete scans the FTS table
                    self._delete_file(rel)
                if keys is not None:
                    pw = _path_words(rel)
                    for name, line in keys:
                        short = name.rsplit(".", 1)[-1]
                        cur = c.execute(
                            "INSERT INTO symbols(path, kind, name, short, start, end, doc)"
                            " VALUES (?,?,?,?,?,?,?)",
                            (rel, "config", name, short, line, line, ""),
                        )
                        st.symbols += 1
                        c.execute(
                            "INSERT INTO fts(rowid, symbol_id, words, hist) VALUES (?,?,?,?)",
                            (cur.lastrowid, cur.lastrowid, f"{split_words(name)} {pw}", hist.get(rel, "")),
                        )
                    c.execute("INSERT OR REPLACE INTO files(path, sha) VALUES (?,?)", (rel, sha))
                    st.files_indexed += 1
                    continue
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
                    c.execute(
                        "INSERT INTO fts(rowid, symbol_id, words, hist) VALUES (?,?,?,?)",
                        (sid, sid, words, hist.get(rel, "")),
                    )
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

    def _update_history(self) -> None:
        c = self._conn
        stored = c.execute("SELECT value FROM meta WHERE key = 'head'").fetchone()
        head = None
        if _git(self.repo, "rev-parse", "--git-dir") is not None:
            out = _git(self.repo, "rev-parse", "HEAD")
            head = out.strip() if out and out.strip() else None
        if head is None:
            if stored is not None:
                for t in ("commits", "commit_files", "meta"):
                    c.execute(f"DELETE FROM {t}")
                self._refresh_hist({})
            return
        if stored is not None and stored[0] == head:
            return
        log = _git(
            self.repo, "-c", "core.quotepath=off", "log", "--no-merges", "--relative",
            "--format=%x1e%H%x1f%s", "--name-only", "-n", str(HISTORY_COMMITS),
        )
        if log is None:
            return
        c.execute("DELETE FROM commits")
        c.execute("DELETE FROM commit_files")
        order = 0
        for chunk in log.split("\x1e"):
            lines = chunk.splitlines()
            if not lines or "\x1f" not in lines[0]:
                continue
            sha, subject = lines[0].split("\x1f", 1)
            c.execute("INSERT OR IGNORE INTO commits VALUES (?,?,?)", (sha, subject, order))
            c.executemany(
                "INSERT INTO commit_files VALUES (?,?)", [(sha, p) for p in lines[1:] if p.strip()]
            )
            order += 1
        c.execute("INSERT OR REPLACE INTO meta VALUES ('head', ?)", (head,))
        self._refresh_hist(self._history_words())

    def _history_words(self) -> dict[str, str]:
        """path -> words of the subjects of the newest commits that touched it."""
        subjects: dict[str, list[str]] = {}
        rows = self._conn.execute(
            "SELECT f.path, c.subject FROM commit_files f JOIN commits c ON c.sha = f.sha ORDER BY c.ord"
        )
        for path, subject in rows:
            lst = subjects.setdefault(path, [])
            if len(lst) < HISTORY_WORDS_COMMITS:
                lst.append(subject)
        return {p: split_words(" ".join(v)) for p, v in subjects.items()}

    def _refresh_hist(self, hist: dict[str, str]) -> None:
        c = self._conn
        current = dict(c.execute("SELECT rowid, hist FROM fts"))
        for sid, path in c.execute("SELECT id, path FROM symbols").fetchall():
            new = hist.get(path, "")
            if sid in current and current[sid] != new:
                c.execute("UPDATE fts SET hist = ? WHERE rowid = ?", (new, sid))

    def commits_for(self, path: str, k: int = 10) -> list[tuple[str, str]]:
        rows = self._conn.execute(
            "SELECT c.sha, c.subject FROM commit_files f JOIN commits c ON c.sha = f.sha"
            " WHERE f.path = ? ORDER BY c.ord LIMIT ?",
            (path, k),
        )
        return [(sha, subj) for sha, subj in rows]

    def cochanged(self, path: str, k: int = 5) -> list[tuple[str, int]]:
        rows = self._conn.execute(
            "SELECT f2.path, COUNT(DISTINCT f2.sha) AS n FROM commit_files f1"
            " JOIN commit_files f2 ON f1.sha = f2.sha"
            " WHERE f1.path = ? AND f2.path != ? AND f2.path IN (SELECT path FROM files)"
            " GROUP BY f2.path ORDER BY n DESC, f2.path LIMIT ?",
            (path, path, k),
        )
        return [(p, n) for p, n in rows]

    def stats(self) -> dict:
        q = self._conn.execute
        return {
            "files": q("SELECT COUNT(*) FROM files").fetchone()[0],
            "symbols": q("SELECT COUNT(*) FROM symbols").fetchone()[0],
            "calls": q("SELECT COUNT(*) FROM calls").fetchone()[0],
            "config_symbols": q("SELECT COUNT(*) FROM symbols WHERE kind = 'config'").fetchone()[0],
            "commits": q("SELECT COUNT(*) FROM commits").fetchone()[0],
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
