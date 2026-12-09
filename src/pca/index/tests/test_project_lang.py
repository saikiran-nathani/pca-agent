"""Tests for the project index through the language adapter: unchanged Python rows, a non-Python
adapter's rows, and the 'lang' meta row with the D17 reopen rule."""

from __future__ import annotations

import argparse
import shutil
import sqlite3
import subprocess
from types import ModuleType

import pytest

from pca import engine_cli
from pca.index import project
from pca.index.project import ProjectIndex
from pca.lang import REGISTRY, Adapter

FILES = {
    "pyproject.toml": '[project]\nname = "demo"\n',
    "pkg/__init__.py": "from .core import run\n",
    "pkg/core.py": (
        "import os\n"
        "from . import util\n"
        "from .util import helper as h\n"
        "\n"
        "\n"
        "def run(x):\n"
        '    """Run it."""\n'
        "    if not x:\n"
        '        raise ValueError("empty input")\n'
        "    return os.path.join(x, h())\n"
    ),
    "pkg/util.py": 'def helper():\n    return "h"\n',
}


def _write(root, files: dict[str, str]) -> None:
    for rel, text in files.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text)


def _git(root, *a: str) -> None:
    subprocess.run(["git", "-C", str(root), *a], check=True, capture_output=True)


def _git_init_commit(root, msg: str) -> None:
    _git(root, "init", "-q")
    _git(root, "config", "user.email", "t@example.com")
    _git(root, "config", "user.name", "T")
    _git(root, "add", "-A")
    _git(root, "commit", "-m", msg)


def _rows(db: str, sql: str) -> list[tuple]:
    conn = sqlite3.connect(db)
    try:
        return conn.execute(sql).fetchall()
    finally:
        conn.close()


def _meta(db: str) -> dict[str, str]:
    return dict(_rows(db, "SELECT key, value FROM meta"))


def _legacy_db(db: str) -> None:
    """A version-3 index as phase 7 wrote it: today's schema, no 'lang' row."""
    conn = sqlite3.connect(db)
    conn.executescript(project._SCHEMA)
    conn.execute("INSERT INTO files VALUES ('pkg/core.py', 'stale')")
    conn.execute("INSERT INTO meta VALUES ('head', 'abc')")
    conn.execute("PRAGMA user_version = 3")
    conn.commit()
    conn.close()


class _FakeTS(Adapter):
    """A stand-in non-Python adapter: claims .ts files; its analyse records every call."""

    name = "typescript"
    extensions = (".ts",)

    def __init__(self) -> None:
        self.calls: list[str] = []

    def syntax(self) -> ModuleType:
        mod = ModuleType("fake_ts_syntax")

        def analyse(data: bytes, path: str):
            self.calls.append(path)
            return [(path, "./dep", "x", "", 1)], [("x", path, 1)], []

        mod.analyse = analyse
        return mod


def _use_fake_ts(monkeypatch) -> _FakeTS:
    fake = _FakeTS()
    monkeypatch.setitem(REGISTRY, "typescript", fake)
    # Spans are T4's concern; keep the Python span parser away from .ts text here.
    monkeypatch.setattr(project, "index_source", lambda path, src, idx: None)
    return fake


def test_python_rows_unchanged(tmp_path):
    r = tmp_path / "py"
    _write(r, FILES)
    _git_init_commit(r, "add core and util")
    db = str(tmp_path / "idx.sqlite")
    p = ProjectIndex.open(str(r), db)
    st = p.update()
    p.close()
    assert (st.files_seen, st.files_indexed, st.files_skipped, st.symbols) == (4, 4, 0, 6)
    assert _rows(
        db, "SELECT path, kind, name, short, start, end, doc FROM symbols ORDER BY path, start, name"
    ) == [
        ("pkg/__init__.py", "imports", "<imports>", "<imports>", 1, 1, ""),
        ("pkg/core.py", "imports", "<imports>", "<imports>", 1, 3, ""),
        ("pkg/core.py", "function", "run", "run", 6, 10, "Run it."),
        ("pkg/util.py", "function", "helper", "helper", 1, 2, ""),
        ("pyproject.toml", "config", "project", "project", 1, 1, ""),
        ("pyproject.toml", "config", "project.name", "name", 2, 2, ""),
    ]
    assert _rows(db, "SELECT * FROM imports ORDER BY path, line, module, name") == [
        ("pkg/__init__.py", "pkg.core", "run", "", 1),
        ("pkg/core.py", "os", "", "", 1),
        ("pkg/core.py", "pkg", "util", "", 2),
        ("pkg/core.py", "pkg.util", "helper", "h", 3),
    ]
    assert _rows(db, "SELECT * FROM refs ORDER BY path, line, name") == [
        ("core", "pkg/__init__.py", 1),
        ("run", "pkg/__init__.py", 1),
        ("os", "pkg/core.py", 1),
        ("util", "pkg/core.py", 2),
        ("h", "pkg/core.py", 3),
        ("helper", "pkg/core.py", 3),
        ("util", "pkg/core.py", 3),
        ("x", "pkg/core.py", 6),
        ("x", "pkg/core.py", 8),
        ("ValueError", "pkg/core.py", 9),
        ("h", "pkg/core.py", 10),
        ("join", "pkg/core.py", 10),
        ("os", "pkg/core.py", 10),
        ("path", "pkg/core.py", 10),
        ("x", "pkg/core.py", 10),
    ]
    assert _rows(
        db,
        "SELECT s.path, s.name, f.words FROM fts f JOIN symbols s ON s.id = f.symbol_id"
        " ORDER BY s.path, s.start, s.name",
    ) == [
        ("pkg/core.py", "run", "run run Run it. pkg core empty input"),
        ("pkg/util.py", "helper", "helper helper  pkg util"),
        ("pyproject.toml", "project", "project pyproject toml"),
        ("pyproject.toml", "project.name", "project name pyproject toml"),
    ]
    assert _rows(db, "SELECT subject, ord FROM commits") == [("add core and util", 0)]
    assert _rows(db, "SELECT path FROM commit_files ORDER BY path") == [
        ("pkg/__init__.py",), ("pkg/core.py",), ("pkg/util.py",), ("pyproject.toml",),
    ]
    assert _meta(db)["lang"] == "python"


def test_meta_records_python_on_open(tmp_path):
    r = tmp_path / "py"
    _write(r, {"pyproject.toml": "[project]\n", "pkg/a.py": "def f():\n    pass\n"})
    db = str(tmp_path / "idx.sqlite")
    p = ProjectIndex.open(str(r), db)
    assert p.adapter.name == "python"
    assert _meta(db) == {"lang": "python"}
    p.update()
    p.close()
    assert _meta(db) == {"lang": "python"}


def test_lang_survives_leaving_git(tmp_path):
    r = tmp_path / "py"
    _write(r, FILES)
    _git_init_commit(r, "add core and util")
    db = str(tmp_path / "idx.sqlite")
    p = ProjectIndex.open(str(r), db)
    p.update()
    assert set(_meta(db)) == {"head", "lang"}
    shutil.rmtree(r / ".git")
    p.update()
    assert p.stats()["commits"] == 0
    p.close()
    assert _meta(db) == {"lang": "python"}


def test_fake_adapter_rows_for_its_own_extension_only(tmp_path, monkeypatch):
    fake = _use_fake_ts(monkeypatch)
    r = tmp_path / "ts"
    _write(r, {
        "package.json": '{"name": "demo"}\n',
        "a.ts": "import { x } from './dep';\n",
        "b.py": "import os\n",
    })
    db = str(tmp_path / "idx.sqlite")
    p = ProjectIndex.open(str(r), db)
    assert p.adapter is fake
    st = p.update()
    p.close()
    assert fake.calls == ["a.ts"]
    assert st.files_indexed == 2
    assert _rows(db, "SELECT path FROM files ORDER BY path") == [("a.ts",), ("package.json",)]
    assert _rows(db, "SELECT * FROM imports") == [("a.ts", "./dep", "x", "", 1)]
    assert _rows(db, "SELECT * FROM refs") == [("x", "a.ts", 1)]
    assert _rows(db, "SELECT path, kind, name FROM symbols ORDER BY id") == [
        ("package.json", "config", "name"),
    ]
    assert _meta(db) == {"lang": "typescript"}


def test_legacy_v3_index_kept_for_python(tmp_path):
    r = tmp_path / "py"
    _write(r, {"pyproject.toml": "[project]\n", "pkg/core.py": "def f():\n    pass\n"})
    db = str(tmp_path / "idx.sqlite")
    _legacy_db(db)
    p = ProjectIndex.open(str(r), db)
    p.close()
    assert _rows(db, "SELECT path, sha FROM files") == [("pkg/core.py", "stale")]
    assert _meta(db) == {"head": "abc", "lang": "python"}
    assert _rows(db, "PRAGMA user_version") == [(4,)]


def test_legacy_v3_index_rebuilt_for_other_adapter(tmp_path, monkeypatch):
    _use_fake_ts(monkeypatch)
    r = tmp_path / "ts"
    _write(r, {"package.json": '{"name": "demo"}\n', "a.ts": "let x = 1;\n"})
    db = str(tmp_path / "idx.sqlite")
    _legacy_db(db)
    p = ProjectIndex.open(str(r), db)
    p.close()
    assert _rows(db, "SELECT path, sha FROM files") == []
    assert _meta(db) == {"lang": "typescript"}
    assert _rows(db, "PRAGMA user_version") == [(4,)]


def test_adapter_change_rebuilds_and_same_adapter_keeps(tmp_path, monkeypatch):
    r = tmp_path / "repo"
    _write(r, {"pyproject.toml": "[project]\n", "a.py": "def f():\n    pass\n"})
    db = str(tmp_path / "idx.sqlite")
    p = ProjectIndex.open(str(r), db)
    p.update()
    p.close()
    assert _rows(db, "SELECT path FROM files ORDER BY path") == [("a.py",), ("pyproject.toml",)]
    _use_fake_ts(monkeypatch)
    (r / "pyproject.toml").unlink()
    _write(r, {"package.json": '{"name": "demo"}\n', "a.ts": "let x = 1;\n"})
    p = ProjectIndex.open(str(r), db)
    assert _rows(db, "SELECT path FROM files") == []
    assert _meta(db) == {"lang": "typescript"}
    p.update()
    p.close()
    p = ProjectIndex.open(str(r), db)
    assert _rows(db, "SELECT path FROM files ORDER BY path") == [("a.ts",), ("package.json",)]
    assert p.update().files_indexed == 0
    p.close()


def test_python_helpers_left_project():
    for name in ("_analyse", "_import_rows", "_module_name", "_resolve_relative", "_PARSER"):
        assert not hasattr(project, name), name
    assert project.split_words("HTTPServer") == "http server"


# --- FX6 (4a): the persistent index parses each file with the detected adapter's syntax -------

_HELLO = {
    "python": ({"pyproject.toml": '[project]\nname = "d"\n', "pkg/m.py": "def hello():\n    return 1\n"},
               ("pkg/m.py", 1, 2)),
    "typescript": ({"package.json": '{"name": "d"}\n',
                    "src/m.ts": "export function hello(): number {\n  return 1;\n}\n"},
                   ("src/m.ts", 1, 3)),
    "rust": ({"Cargo.toml": '[package]\nname = "d"\nversion = "0.1.0"\n',
              "src/lib.rs": "pub fn hello() -> i32 {\n    1\n}\n"},
             ("src/lib.rs", 1, 3)),
}


@pytest.mark.parametrize("lang", sorted(_HELLO))
def test_index_symbol_finds_a_named_function_in_every_language(tmp_path, lang):
    files, (path, start, end) = _HELLO[lang]
    r = tmp_path / lang
    _write(r, files)
    a = argparse.Namespace(repo=str(r), k=8, measure=False, db=str(tmp_path / "i.sqlite"),
                           search="", symbol="hello", callers="")
    out, code = engine_cli.cmd_index(a, None, None)
    assert code == 0
    assert [(s["path"], s["kind"], s["name"], s["start"], s["end"]) for s in out["results"]] == [
        (path, "function", "hello", start, end)
    ]


def test_v3_index_of_another_language_with_a_lang_row_is_rebuilt(tmp_path):
    files, _ = _HELLO["typescript"]
    r = tmp_path / "ts"
    _write(r, files)
    db = str(tmp_path / "idx.sqlite")
    _legacy_db(db)
    conn = sqlite3.connect(db)
    conn.execute("INSERT INTO meta VALUES ('lang', 'typescript')")  # as phase 8 wrote it before FX6
    conn.commit()
    conn.close()
    p = ProjectIndex.open(str(r), db)
    p.close()
    assert _rows(db, "SELECT path, sha FROM files") == []
    assert _meta(db) == {"lang": "typescript"}
    assert _rows(db, "PRAGMA user_version") == [(4,)]


def test_the_walk_skips_the_adapters_ignored_folders_but_python_keeps_target(tmp_path, monkeypatch):
    fake = _use_fake_ts(monkeypatch)
    fake.ignore = ("target", "dist")
    ts = tmp_path / "ts"
    _write(ts, {"a.ts": "x\n", "target/debug/b.ts": "x\n", "dist/c.ts": "x\n", "src/target_list.ts": "x\n"})
    seen = [rel for _, rel in project._walk(str(ts), fake.is_source, fake)]
    assert seen == ["a.ts", "src/target_list.ts"]
    py = tmp_path / "py"
    _write(py, {"target/m.py": "x = 1\n", "a.py": "x = 1\n"})
    from pca.lang import for_name
    adapter = for_name("python")
    assert [rel for _, rel in project._walk(str(py), adapter.is_source, adapter)] == ["a.py", "target/m.py"]
