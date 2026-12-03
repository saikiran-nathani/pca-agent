"""python_syntax against a frozen copy of the code it replaced, over every .py file in src/pca.

The legacy functions below are copied verbatim, so the equivalence keeps being checked after wave 2
deletes the originals from spans.py, project.py, edits.py and chain.py.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path

import tree_sitter_python as tsp
from tree_sitter import Language, Node, Parser

from pca.context.spans import Span
from pca.lang.python_syntax import (
    PARSER,
    analyse,
    compile_error,
    defined_name,
    defines,
    first_error,
    module_name,
    resolve_relative,
    restore_docstring,
    spans,
    syntax_error,
)

REPO = Path(__file__).resolve().parents[4]
PCA = REPO / "src" / "pca"

# ---------------------------------------------------------------------------------------------
# FROZEN copies of the legacy code as of commit 026216b. NEVER EDIT THESE: they are the reference
# python_syntax must keep matching. Sources: pca/context/spans.py (index_source and helpers),
# pca/index/project.py (_analyse and helpers, split_words), pca/agent/edits.py (_syntax_error,
# _DEF, _defined_name).
# ---------------------------------------------------------------------------------------------

_LEGACY_PY = Language(tsp.language())
_LEGACY_PARSER = Parser(Language(tsp.language()))


class _LegacyIndex:
    """The two parts of spans.Index that index_source writes to."""

    def __init__(self) -> None:
        self.spans: list[Span] = []
        self.parse_errors: list[str] = []

    def add(self, s: Span) -> None:
        self.spans.append(s)


def _legacy_calls(node: Node) -> frozenset[str]:
    """Names called anywhere under `node`: `f(...)` → f, `obj.m(...)` → m."""
    out: set[str] = set()
    stack = [node]
    while stack:
        n = stack.pop()
        if n.type == "call":
            fn = n.child_by_field_name("function")
            if fn is not None:
                if fn.type == "identifier":
                    out.add(fn.text.decode())
                elif fn.type == "attribute":
                    attr = fn.child_by_field_name("attribute")
                    if attr is not None:
                        out.add(attr.text.decode())
        stack.extend(n.children)
    return frozenset(out)


def _legacy_text(src: bytes, start_byte: int, end_byte: int) -> str:
    return src[start_byte:end_byte].decode(errors="replace")


def _legacy_unwrap(node: Node) -> Node:
    """A decorated definition's span starts at its first decorator; the def is inside."""
    if node.type == "decorated_definition":
        d = node.child_by_field_name("definition")
        return d if d is not None else node
    return node


def _legacy_line_start(src: bytes, byte: int) -> int:
    return src.rfind(b"\n", 0, byte) + 1


def _legacy_doc_range(fn: Node, src: bytes, span_start_byte: int) -> tuple[int, int] | None:
    """Character offsets, within the span's text, of a function's docstring literal."""
    body = fn.child_by_field_name("body")
    first = body.named_children[0] if body is not None and body.named_children else None
    if first is None or first.type != "expression_statement" or not first.named_children:
        return None
    lit = first.named_children[0]
    if lit.type != "string":
        return None
    a = len(src[span_start_byte:lit.start_byte].decode(errors="replace"))
    b = a + len(src[lit.start_byte:lit.end_byte].decode(errors="replace"))
    return a, b


def _legacy_index_source(path: str, src: bytes, idx: _LegacyIndex) -> None:
    tree = Parser(_LEGACY_PY).parse(src)
    root = tree.root_node
    if root.has_error:
        idx.parse_errors.append(path)

    imports = [c for c in root.children if c.type in ("import_statement", "import_from_statement", "future_import_statement")]
    if imports:
        a, b = imports[0], imports[-1]
        idx.add(Span(path, "imports", "<imports>", a.start_point[0] + 1, b.end_point[0] + 1,
                     _legacy_text(src, a.start_byte, b.end_byte)))

    lo, hi = (imports[0].start_byte, imports[-1].end_byte) if imports else (-1, -2)
    run: list[Node] = []

    def flush() -> None:
        if run and any(n.type != "comment" for n in run):
            first, last = run[0], run[-1]
            idx.add(Span(path, "module", "<module>", first.start_point[0] + 1, last.end_point[0] + 1,
                         _legacy_text(src, first.start_byte, last.end_byte)))
        run.clear()

    for c in root.children:
        if c.type in ("function_definition", "class_definition", "decorated_definition") or lo <= c.start_byte <= hi:
            flush()
            continue
        run.append(c)
    flush()

    for outer in root.children:
        node = _legacy_unwrap(outer)
        if node.type == "function_definition":
            name = node.child_by_field_name("name").text.decode()
            idx.add(Span(path, "function", name, outer.start_point[0] + 1, outer.end_point[0] + 1,
                         _legacy_text(src, outer.start_byte, outer.end_byte), _legacy_calls(node),
                         _legacy_doc_range(node, src, outer.start_byte)))
        elif node.type == "class_definition":
            cname = node.child_by_field_name("name").text.decode()
            body = node.child_by_field_name("body")
            members = [m for m in (body.children if body else []) if _legacy_unwrap(m).type == "function_definition"]
            head_end_byte = members[0].start_byte if members else outer.end_byte
            head = _legacy_text(src, outer.start_byte, head_end_byte).rstrip()
            idx.add(Span(path, "class", cname, outer.start_point[0] + 1,
                         outer.start_point[0] + 1 + head.count("\n"), head))
            for m in members:
                fn = _legacy_unwrap(m)
                mname = fn.child_by_field_name("name").text.decode()
                sb = _legacy_line_start(src, m.start_byte)
                idx.add(Span(path, "method", f"{cname}.{mname}", m.start_point[0] + 1, m.end_point[0] + 1,
                             _legacy_text(src, sb, m.end_byte), _legacy_calls(fn), _legacy_doc_range(fn, src, sb)))


def _legacy_split_words(identifier: str) -> str:
    """'failed_attempts' -> 'failed attempts'; 'HTTPServer' -> 'http server'; lower-cased."""
    s = re.sub(r"([A-Z]+)([A-Z][a-z])", r"\1 \2", identifier)
    s = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", s)
    s = re.sub(r"[^A-Za-z0-9]+", " ", s)
    return " ".join(s.lower().split())


def _legacy_module_name(path: str) -> tuple[str, bool]:
    mod = path[:-3] if path.endswith(".py") else path
    if mod.startswith("src/"):
        mod = mod[4:]
    mod = mod.replace("/", ".")
    is_init = mod == "__init__" or mod.endswith(".__init__")
    if is_init:
        mod = mod[: -len("__init__")].rstrip(".")
    return mod, is_init


def _legacy_resolve_relative(path: str, dots: int, rest: str) -> str:
    mod, is_init = _legacy_module_name(path)
    parts = mod.split(".") if mod else []
    if not is_init:
        parts = parts[:-1]
    drop = dots - 1
    if drop > len(parts):
        return "." * dots + rest
    base = parts[: len(parts) - drop]
    return ".".join(base + ([rest] if rest else []))


def _legacy_import_rows(node, path: str) -> list[tuple]:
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
        module = _legacy_resolve_relative(path, dots, rest)
    else:
        module = mod_node.text.decode()
    if any(ch.type == "wildcard_import" for ch in node.children):
        rows.append((path, module, "*", "", line))
    for ch in node.children_by_field_name("name"):
        n, a = one(ch)
        rows.append((path, module, n, a, line))
    return rows


def _legacy_analyse(data: bytes, path: str):
    """(imports, refs, raise-message words by line) from one tree-sitter pass."""
    imports: list[tuple] = []
    refs: set[tuple] = set()
    messages: list[tuple[int, str]] = []
    stack = [(_LEGACY_PARSER.parse(data).root_node, False)]
    while stack:
        node, in_raise = stack.pop()
        t = node.type
        if t in ("import_statement", "import_from_statement"):
            imports.extend(_legacy_import_rows(node, path))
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
            messages.append((node.start_point[0] + 1, _legacy_split_words(node.text.decode("utf-8", "replace"))))
        if t == "raise_statement":
            in_raise = True
        for ch in node.children:
            stack.append((ch, in_raise))
    return imports, sorted(refs), messages


def _legacy_syntax_error(src: str) -> str:
    tree = Parser(_LEGACY_PY).parse(src.encode())
    if not tree.root_node.has_error:
        return ""
    stack = [tree.root_node]
    while stack:
        n = stack.pop()
        if n.type == "ERROR" or n.is_missing:
            return f"line {n.start_point[0] + 1}"
        stack.extend(reversed(n.children))
    return "somewhere"


_LEGACY_DEF = re.compile(r"^\s*(?:async\s+def|def|class)\s+([A-Za-z_]\w*)")


def _legacy_defined_name(code: str) -> str:
    """The name of the first def or class in `code`, skipping decorators and blank lines."""
    for line in code.splitlines():
        if not line.strip() or line.lstrip().startswith("@"):
            continue
        m = _LEGACY_DEF.match(line)
        return m.group(1) if m else ""
    return ""


# ---------------------------------------------------------------------------------------------

DECORATED = '@dec\ndef f(x):\n    """Doc."""\n    return g(x)\n'
CLASS = 'class C:\n    """Doc."""\n\n    def m1(self):\n        return 1\n\n    def m2(self):\n        return 2\n'
MODULE = 'import os\nfrom x import y\n\nLIMIT = 3\n\n\ndef f():\n    return LIMIT\n\n\n__all__ = ["f"]\n'
DUP = 'def f():\n    pass\n\n\ndef f():\n    pass\n'


def _corpus() -> list[Path]:
    files = sorted(PCA.rglob("*.py"))
    assert len(files) >= 100, f"only {len(files)} .py files under {PCA}: the corpus is missing"
    return files


def _rel(p: Path) -> str:
    return p.relative_to(REPO).as_posix()


def test_spans_match_legacy_on_every_file():
    total = 0
    for p in _corpus():
        src = p.read_bytes()
        idx = _LegacyIndex()
        _legacy_index_source(_rel(p), src, idx)
        got, had_error = spans(_rel(p), src)
        assert got == idx.spans, _rel(p)
        assert had_error == (_rel(p) in idx.parse_errors), _rel(p)
        total += len(got)
    assert total >= 1000, f"only {total} spans over the corpus"


def test_analyse_matches_legacy_on_every_file():
    for p in _corpus():
        data = p.read_bytes()
        assert analyse(data, _rel(p)) == _legacy_analyse(data, _rel(p)), _rel(p)


def test_spans_decorated_function():
    out = spans("a.py", DECORATED.encode())
    assert out == (
        [Span("a.py", "function", "f", 1, 4, DECORATED.rstrip("\n"), frozenset({"g"}), (19, 29))],
        False,
    )
    assert out[0][0].text[19:29] == '"""Doc."""'


def test_spans_class_and_methods():
    out, err = spans("a.py", CLASS.encode())
    assert [(s.kind, s.name) for s in out] == [("class", "C"), ("method", "C.m1"), ("method", "C.m2")]
    assert (out[0].start, out[0].end, out[0].text) == (1, 2, 'class C:\n    """Doc."""')
    assert (out[1].start, out[1].end, out[1].text) == (4, 5, "    def m1(self):\n        return 1")
    assert (out[2].start, out[2].end, out[2].text) == (7, 8, "    def m2(self):\n        return 2")
    assert err is False


def test_spans_module_runs():
    out, _ = spans("a.py", MODULE.encode())
    assert [(s.kind, s.name, s.start, s.end) for s in out] == [
        ("imports", "<imports>", 1, 2),
        ("module", "<module>", 4, 4),
        ("module", "<module>", 11, 11),
        ("function", "f", 7, 8),
    ]
    assert out[0].text == "import os\nfrom x import y"
    assert out[1].text == "LIMIT = 3"
    assert out[2].text == '__all__ = ["f"]'


def test_spans_empty():
    assert spans("a.py", b"") == ([], False)


def test_spans_duplicate_names():
    out, _ = spans("a.py", DUP.encode())
    assert len(out) == 2
    assert [(s.kind, s.name) for s in out] == [("function", "f"), ("function", "f")]
    assert [(s.start, s.end) for s in out] == [(1, 2), (5, 6)]


def test_spans_parse_error():
    out, err = spans("a.py", b"def f(:\n")
    assert err is True
    assert len(out) == 1
    assert (out[0].kind, out[0].name, out[0].start, out[0].end) == ("function", "f", 1, 1)
    assert out[0].text == "def f(:"


def test_analyse_relative_import():
    assert analyse(b"from ..x import y as z", "pkg/sub/mod.py") == (
        [("pkg/sub/mod.py", "pkg.x", "y", "z", 1)],
        [("x", "pkg/sub/mod.py", 1), ("y", "pkg/sub/mod.py", 1), ("z", "pkg/sub/mod.py", 1)],
        [],
    )


def test_analyse_empty():
    assert analyse(b"", "a.py") == ([], [], [])


def test_analyse_imports_and_raise():
    p = "src/pkg/__init__.py"
    imports, refs, messages = analyse(
        b'import a.b as c, d\nfrom . import e\nfrom m import *\nraise ValueError("BadThing happened")\n', p
    )
    assert imports == [(p, "m", "*", "", 3), (p, "pkg", "e", "", 2), (p, "a.b", "", "c", 1), (p, "d", "", "", 1)]
    assert messages == [(4, "bad thing happened")]
    assert ("ValueError", p, 4) in refs
    assert len(refs) == 7


def test_module_name():
    assert module_name("src/pkg/__init__.py") == ("pkg", True)
    assert module_name("pkg/sub/mod.py") == ("pkg.sub.mod", False)


def test_resolve_relative():
    assert resolve_relative("a.py", 3, "x") == "...x"
    assert resolve_relative("pkg/sub/mod.py", 2, "x") == "pkg.x"


def test_syntax_error():
    assert syntax_error("def f(:") == "line 1"
    assert syntax_error("x = 1\ny = (\n") == "line 2"
    assert syntax_error("x = 1\n") == ""
    assert syntax_error("") == ""


def test_first_error():
    hit = first_error(PARSER.parse(b"def f(:").root_node)
    assert hit is not None
    assert hit.start_point[0] == 0
    assert first_error(PARSER.parse(b"x = 1\n").root_node) is None


def test_defined_name_and_defines():
    assert defined_name("async def go(x):\n    pass") == "go"
    assert defines("class K:\n    pass", "K") is True
    assert defined_name("@d\n\nclass Z: pass") == "Z"
    assert defined_name("x=1") == ""
    assert defined_name("") == ""
    assert defines("def KK(): pass", "K") is False


def test_defined_name_matches_legacy():
    for x in (
        "async def go(x):\n    pass",
        "class K:\n    pass",
        "@d\n\nclass Z: pass",
        "x=1",
        "",
        "def KK(): pass",
        "def f(:",
    ):
        assert defined_name(x) == _legacy_defined_name(x)
        assert syntax_error(x) == _legacy_syntax_error(x)


def test_syntax_error_ignores_path():
    for x, want in (("def f(:", "line 1"), ("x = 1\n", "")):
        assert syntax_error(x, path="x.py") == syntax_error(x) == want


def test_defines_ignores_path():
    assert defines("class K:\n    pass", "K", path="x.py") is True
    assert defines("class K:\n    pass", "K") is True
    assert defines("def KK(): pass", "K", path="x.py") is False
    assert defines("def KK(): pass", "K") is False


def test_defined_name_ignores_path():
    assert defined_name("async def go(x):\n    pass", path="x.py") == "go"
    assert defined_name("async def go(x):\n    pass") == "go"
    assert defined_name("x=1", path="x.py") == ""
    assert defined_name("x=1") == ""


def test_restore_docstring_ignores_path():
    want = 'def f():\n    """old"""\n    return 1\n'
    assert restore_docstring("def f():\n    return 1\n", '"""old"""', path="x.py") == want
    assert restore_docstring("def f():\n    return 1\n", '"""old"""') == want
    assert restore_docstring("x = 1\n", '"""old"""', path="x.py") is None
    assert restore_docstring("x = 1\n", '"""old"""') is None


def test_compile_error():
    assert compile_error("return 1\n", "a.py") == "line 1: 'return' outside function"
    assert compile_error("x=1\n", "a.py") == ""


def test_restore_docstring():
    want = 'def f():\n    """old"""\n    return 1\n'
    assert restore_docstring('def f():\n    """new"""\n    return 1\n', '"""old"""') == want
    assert restore_docstring("def f():\n    return 1\n", '"""old"""') == want
    assert restore_docstring("x = 1\n", '"""old"""') is None


def test_import_does_not_load_project_index():
    r = subprocess.run(
        [sys.executable, "-c", "import sys, pca.lang.python_syntax; print('pca.index.project' in sys.modules)"],
        capture_output=True,
        text=True,
        env={**os.environ, "PYTHONPATH": str(REPO / "src")},
        check=True,
    )
    assert r.stdout.strip() == "False"
