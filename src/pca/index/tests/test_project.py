"""Tests for the project index: symbols, search, call edges, incrementality, no repo writes."""

from __future__ import annotations

import os
import sqlite3

import pytest

from pca.index.project import ProjectIndex, default_db_path, measure, split_words


def _files(root) -> set[str]:
    return {
        os.path.join(d, f) for d, _, fs in os.walk(root) for f in fs
    }


@pytest.fixture
def repo(tmp_path):
    r = tmp_path / "repo"
    (r / "pkg").mkdir(parents=True)
    (r / "tests").mkdir()
    (r / "pkg" / "lists.py").write_text(
        'def natural_list(items):\n'
        '    """Convert a list of items into a sentence."""\n'
        '    return _join(items, items)\n'
        '\n'
        'def _join(a, b):\n'
        '    return a + b\n'
    )
    (r / "pkg" / "auth.py").write_text(
        'class Lockout:\n'
        '    def record_failed_attempt(self, user):\n'
        '        """Count a failed login attempt."""\n'
        '        return user\n'
    )
    (r / "tests" / "test_lists.py").write_text("def test_natural_list():\n    pass\n")
    return r


@pytest.fixture
def pi(repo, tmp_path):
    p = ProjectIndex.open(str(repo), str(tmp_path / "idx.sqlite"))
    yield p
    p.close()


def test_split_words():
    assert split_words("failed_attempts") == "failed attempts"
    assert split_words("naturalDelta") == "natural delta"
    assert split_words("HTTPServer") == "http server"
    assert split_words("Parser.parse") == "parser parse"


def test_update_counts(pi):
    st = pi.update()
    assert st.files_indexed == 3
    assert st.symbols > 0


def test_symbols_lookup(pi):
    pi.update()
    got = pi.symbols("natural_list")
    assert len(got) == 1
    s = got[0]
    assert (s.path, s.kind, s.start) == ("pkg/lists.py", "function", 1)
    assert s.doc == "Convert a list of items into a sentence."


def test_search(pi):
    pi.update()
    assert pi.search("natural list")[0].symbol.name == "natural_list"
    assert pi.search("failed login attempts")[0].symbol.name == "Lockout.record_failed_attempt"
    assert pi.search("zzz nothing") == []


def test_callers_callees(pi):
    pi.update()
    assert [s.name for s in pi.callers("_join")] == ["natural_list"]
    nl = pi.symbols("natural_list")[0]
    assert "_join" in [s.short for s in pi.callees(nl.path, nl.start)]


def test_incremental(pi, repo):
    pi.update()
    assert pi.update().files_indexed == 0
    with open(repo / "pkg" / "auth.py", "a") as fh:
        fh.write("\ndef unlock(self):\n    pass\n")
    assert pi.update().files_indexed == 1
    assert pi.symbols("unlock")
    os.remove(repo / "pkg" / "lists.py")
    assert pi.update().files_removed == 1
    assert pi.symbols("natural_list") == []


def test_repo_never_written(repo, tmp_path):
    before = _files(repo)
    p = ProjectIndex.open(str(repo), str(tmp_path / "idx.sqlite"))
    p.update()
    p.close()
    assert _files(repo) == before


def test_default_db_path_outside_repo(repo):
    path = default_db_path(str(repo))
    assert path.startswith(os.path.join(os.path.expanduser("~"), ".cache", "pca", "index"))
    assert not path.startswith(str(repo))


def test_measure(repo):
    def snap():
        return {f: open(f).read() for f in _files(repo)}

    before = snap()
    m = measure(str(repo))
    assert m["build_ms"] > 0 and m["update_one_edit_ms"] > 0
    assert m["query_ms"] >= 0 and m["files"] == 3 and m["symbols"] > 0
    assert snap() == before


def test_empty_repo(tmp_path):
    r = tmp_path / "empty"
    r.mkdir()
    p = ProjectIndex.open(str(r), str(tmp_path / "idx.sqlite"))
    st = p.update()
    assert st.files_seen == 0
    assert p.search("x") == []
    p.close()


def _mk(tmp_path, files):
    r = tmp_path / "r"
    for rel, text in files.items():
        f = r / rel
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(text)
    p = ProjectIndex.open(str(r), str(tmp_path / "i.sqlite"))
    return r, p


def test_imports_and_importers(tmp_path):
    _, p = _mk(tmp_path, {
        "pkg/a.py": "def f(): ...\n",
        "pkg/b.py": "from pkg.a import f as g\nimport os.path as osp\n",
        "pkg/sub/c.py": "from ..a import f\nfrom . import d\n",
        "pkg/__init__.py": "from .a import *\n",
    })
    p.update()
    assert p.importers("pkg.a") == ["pkg/__init__.py", "pkg/b.py", "pkg/sub/c.py"]
    assert p.importers("pkg.a", "f") == ["pkg/__init__.py", "pkg/b.py", "pkg/sub/c.py"]
    assert p.importers("pkg.a", "zzz") == ["pkg/__init__.py"]
    got = [(i["module"], i["name"], i["alias"]) for i in p.imports_of("pkg/b.py")]
    assert got == [("pkg.a", "f", "g"), ("os.path", "", "osp")]
    assert ("pkg.sub", "d", "") in [(i["module"], i["name"], i["alias"]) for i in p.imports_of("pkg/sub/c.py")]
    p.close()


def test_references(tmp_path):
    _, p = _mk(tmp_path, {"m.py": "def f():\n    pass\n\nf()\nobj.f()\n"})
    p.update()
    assert p.references("f") == [("m.py", 4), ("m.py", 5)]
    p.close()


def test_error_message_search(tmp_path):
    _, p = _mk(tmp_path, {
        "m.py": "def check(x):\n    if x < 0:\n        raise ValueError(\"negative value not allowed\")\n\n"
                "def other():\n    return 1\n"
    })
    p.update()
    assert p.search("negative value")[0].symbol.name == "check"
    p.close()


def test_wider_test_penalty(tmp_path):
    body = "def compute_total(a):\n    return a\n"
    _, p = _mk(tmp_path, {"zz_test.py": body, "test/t.py": body, "src/real.py": body})
    p.update()
    paths = [c.symbol.path for c in p.search("compute total")]
    assert paths[0] == "src/real.py"
    assert set(paths[1:]) == {"zz_test.py", "test/t.py"}
    p.close()


def test_gitignore(tmp_path):
    r, p = _mk(tmp_path, {
        ".gitignore": "# c\nbuild/\n*_pb2.py\n!keep.py\n",
        "a.py": "def kept(): ...\n",
        "build/b.py": "def built(): ...\n",
        "x/build/c.py": "def built2(): ...\n",
        "x_pb2.py": "def gen(): ...\n",
        "gen.py": "def generated(): ...\n",
    })
    st = p.update()
    assert st.files_skipped == 3
    assert p.symbols("kept") and not p.symbols("built") and not p.symbols("gen")
    assert p.symbols("generated")
    (r / ".gitignore").write_text("gen.py\n")
    p.update()
    assert not p.symbols("generated")
    p.close()


def test_incremental_imports_refs(tmp_path):
    r, p = _mk(tmp_path, {"m.py": "import os\nx = alpha\n"})
    p.update()
    assert p.references("alpha") and p.importers("os") == ["m.py"]
    (r / "m.py").write_text("import sys\nx = beta\n")
    p.update()
    assert not p.references("alpha") and p.references("beta")
    assert p.importers("os") == [] and p.importers("sys") == ["m.py"]
    os.remove(r / "m.py")
    p.update()
    assert not p.references("beta") and p.importers("sys") == []
    p.close()


def test_old_schema_rebuilt(tmp_path):
    db = tmp_path / "old.sqlite"
    c = sqlite3.connect(db)
    c.execute("CREATE TABLE symbols(id INTEGER PRIMARY KEY, junk TEXT)")
    c.execute("INSERT INTO symbols(junk) VALUES ('old')")
    c.execute("PRAGMA user_version = 1")
    c.commit()
    c.close()
    r = tmp_path / "r"
    r.mkdir()
    p = ProjectIndex.open(str(r), str(db))
    assert p._conn.execute("SELECT COUNT(*) FROM symbols").fetchone()[0] == 0
    assert p._conn.execute("PRAGMA user_version").fetchone()[0] == 2
    p.close()
