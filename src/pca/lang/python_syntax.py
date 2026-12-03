"""Python's syntax side: every tree-sitter use the core makes for Python, in one place.

Moved verbatim from pca.context.spans (index_source and its helpers), pca.index.project (_analyse,
_import_rows, _module_name, _resolve_relative), pca.agent.edits (_restore_docstring, _defines,
_compile_error, _syntax_error, _defined_name) and pca.check.chain (_first_error). Imported lazily by
the language registry, after pca.context.spans has loaded.
"""

import re

import tree_sitter_python as tsp
from tree_sitter import Language, Node, Parser

from pca.context.spans import Span

LANGUAGE = Language(tsp.language())
PARSER = Parser(LANGUAGE)


def _calls(node: Node) -> frozenset[str]:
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


def _text(src: bytes, start_byte: int, end_byte: int) -> str:
    return src[start_byte:end_byte].decode(errors="replace")


def _unwrap(node: Node) -> Node:
    """A decorated definition's span starts at its first decorator; the def is inside."""
    if node.type == "decorated_definition":
        d = node.child_by_field_name("definition")
        return d if d is not None else node
    return node


def _line_start(src: bytes, byte: int) -> int:
    return src.rfind(b"\n", 0, byte) + 1


def _doc_range(fn: Node, src: bytes, span_start_byte: int) -> tuple[int, int] | None:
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


def spans(path: str, src: bytes) -> tuple[list[Span], bool]:
    """Every span of one Python file, in index order, and whether tree-sitter had to recover."""
    tree = Parser(LANGUAGE).parse(src)
    root = tree.root_node
    out: list[Span] = []

    imports = [c for c in root.children if c.type in ("import_statement", "import_from_statement", "future_import_statement")]
    if imports:
        a, b = imports[0], imports[-1]
        out.append(Span(path, "imports", "<imports>", a.start_point[0] + 1, b.end_point[0] + 1,
                        _text(src, a.start_byte, b.end_byte)))

    # Module-level code that is neither a def, a class nor the import block -- `if TYPE_CHECKING:`
    # import blocks, `__all__`, constants -- as "<module>" spans, one per contiguous run. Before
    # these existed, a fix touching such code was "outside any span" and could not be made at all:
    # humanize's natural_list fixes needed a TYPE_CHECKING import and an `__all__` entry (results/12).
    lo, hi = (imports[0].start_byte, imports[-1].end_byte) if imports else (-1, -2)
    run: list[Node] = []

    def flush() -> None:
        if run and any(n.type != "comment" for n in run):
            first, last = run[0], run[-1]
            out.append(Span(path, "module", "<module>", first.start_point[0] + 1, last.end_point[0] + 1,
                            _text(src, first.start_byte, last.end_byte)))
        run.clear()

    for c in root.children:
        if c.type in ("function_definition", "class_definition", "decorated_definition") or lo <= c.start_byte <= hi:
            flush()
            continue
        run.append(c)
    flush()

    for outer in root.children:
        node = _unwrap(outer)
        if node.type == "function_definition":
            name = node.child_by_field_name("name").text.decode()
            out.append(Span(path, "function", name, outer.start_point[0] + 1, outer.end_point[0] + 1,
                            _text(src, outer.start_byte, outer.end_byte), _calls(node),
                            _doc_range(node, src, outer.start_byte)))
        elif node.type == "class_definition":
            cname = node.child_by_field_name("name").text.decode()
            body = node.child_by_field_name("body")
            members = [m for m in (body.children if body else []) if _unwrap(m).type == "function_definition"]
            # The class header runs to just before its first method: the bases, the docstring,
            # class attributes. Methods are spans of their own so they can be chosen singly.
            head_end_byte = members[0].start_byte if members else outer.end_byte
            head = _text(src, outer.start_byte, head_end_byte).rstrip()
            out.append(Span(path, "class", cname, outer.start_point[0] + 1,
                            outer.start_point[0] + 1 + head.count("\n"), head))
            for m in members:
                fn = _unwrap(m)
                mname = fn.child_by_field_name("name").text.decode()
                # Methods are indented; start from the line's first byte so the text keeps it.
                sb = _line_start(src, m.start_byte)
                out.append(Span(path, "method", f"{cname}.{mname}", m.start_point[0] + 1, m.end_point[0] + 1,
                                _text(src, sb, m.end_byte), _calls(fn), _doc_range(fn, src, sb)))
    return out, root.has_error


def module_name(path: str) -> tuple[str, bool]:
    mod = path[:-3] if path.endswith(".py") else path
    if mod.startswith("src/"):
        mod = mod[4:]
    mod = mod.replace("/", ".")
    is_init = mod == "__init__" or mod.endswith(".__init__")
    if is_init:
        mod = mod[: -len("__init__")].rstrip(".")
    return mod, is_init


def resolve_relative(path: str, dots: int, rest: str) -> str:
    mod, is_init = module_name(path)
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
        module = resolve_relative(path, dots, rest)
    else:
        module = mod_node.text.decode()
    if any(ch.type == "wildcard_import" for ch in node.children):
        rows.append((path, module, "*", "", line))
    for ch in node.children_by_field_name("name"):
        n, a = one(ch)
        rows.append((path, module, n, a, line))
    return rows


def analyse(data: bytes, path: str):
    """(imports, refs, raise-message words by line) from one tree-sitter pass."""
    # function-level: importing this module never loads the index
    from pca.index.project import split_words

    imports: list[tuple] = []
    refs: set[tuple] = set()
    messages: list[tuple[int, str]] = []
    stack = [(PARSER.parse(data).root_node, False)]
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


def first_error(node: Node) -> Node | None:
    if node.type == "ERROR" or node.is_missing:
        return node
    if not node.has_error:
        return None
    for child in node.children:
        hit = first_error(child)
        if hit is not None:
            return hit
    return None


def syntax_error(src: str, path: str = "") -> str:
    """`path` is accepted for languages whose grammar depends on the extension; Python ignores it."""
    tree = Parser(LANGUAGE).parse(src.encode())
    if not tree.root_node.has_error:
        return ""
    stack = [tree.root_node]
    while stack:
        n = stack.pop()
        if n.type == "ERROR" or n.is_missing:
            return f"line {n.start_point[0] + 1}"
        stack.extend(reversed(n.children))
    return "somewhere"


def compile_error(src: str, path: str) -> str:
    """What CPython's compiler rejects that a grammar does not: `return` outside a function, `await`
    outside async, bad assignment targets. Compiling executes nothing. The tree-sitter check alone
    passed a `return` at module level on humanize 0f5d294, and it cost a container run (results/12)."""
    import warnings
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")  # SyntaxWarnings (e.g. odd escapes) are not refusals
            compile(src, path, "exec", dont_inherit=True)
    except SyntaxError as e:
        return f"line {e.lineno}: {e.msg}"
    except ValueError as e:  # e.g. a null byte
        return str(e)
    return ""


def defines(code: str, name: str, path: str = "") -> bool:
    """Does `code` still define `name` (a function, method or class)?
    `path` is accepted for languages whose grammar depends on the extension; Python ignores it."""
    return bool(re.search(rf"^\s*(?:async\s+def|def|class)\s+{re.escape(name)}\b", code, re.M))


_DEF = re.compile(r"^\s*(?:async\s+def|def|class)\s+([A-Za-z_]\w*)")


def defined_name(code: str, path: str = "") -> str:
    """The name of the first def or class in `code`, skipping decorators and blank lines.
    `path` is accepted for languages whose grammar depends on the extension; Python ignores it."""
    for line in code.splitlines():
        if not line.strip() or line.lstrip().startswith("@"):
            continue
        m = _DEF.match(line)
        return m.group(1) if m else ""
    return ""


def restore_docstring(code: str, original: str, path: str = "") -> str | None:
    """Put the original docstring back into a rewrite that dropped the folded marker (the default
    since 2026-11-29, results/13): replace the function's first-statement string if it has one, else
    insert the original before the first statement. None if the code is not one function definition.
    `path` is accepted for languages whose grammar depends on the extension; Python ignores it."""
    tree = Parser(LANGUAGE).parse(code.encode())
    fn = next((n for n in tree.root_node.named_children if n.type in ("function_definition", "decorated_definition")), None)
    if fn is not None and fn.type == "decorated_definition":
        fn = fn.child_by_field_name("definition")
    body = fn.child_by_field_name("body") if fn is not None else None
    stmts = [c for c in body.named_children if c.type != "comment"] if body is not None else []
    if not stmts:
        return None
    raw = code.encode()
    first = stmts[0]
    if first.type == "expression_statement" and first.named_children and first.named_children[0].type == "string":
        lit = first.named_children[0]
        return (raw[: lit.start_byte] + original.encode() + raw[lit.end_byte:]).decode()
    line_start = raw.rfind(b"\n", 0, first.start_byte) + 1
    indent = raw[line_start: first.start_byte].decode()
    return (raw[:line_start] + f"{indent}{original}\n".encode() + raw[line_start:]).decode()
