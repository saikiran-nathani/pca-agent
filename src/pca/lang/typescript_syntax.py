"""TypeScript's and JavaScript's syntax side: the functions pca.lang.python_syntax has, for three grammars.

The grammar is chosen by the file's extension (D24): .ts .mts .cts use tree-sitter-typescript's
typescript grammar, .tsx its tsx grammar, .js .jsx .mjs .cjs tree-sitter-javascript. Any other path,
and the empty path, uses typescript. One Parser per grammar, made at import and reused (indexing is serial).
"""

import tree_sitter_javascript as tsj
import tree_sitter_typescript as tst
from tree_sitter import Language, Node, Parser

from pca.context.spans import Span

LANGUAGES: dict[str, Language] = {
    "typescript": Language(tst.language_typescript()),
    "tsx": Language(tst.language_tsx()),
    "javascript": Language(tsj.language()),
}
PARSERS: dict[str, Parser] = {name: Parser(lang) for name, lang in LANGUAGES.items()}
_GRAMMAR_BY_EXT = {
    ".ts": "typescript", ".mts": "typescript", ".cts": "typescript",
    ".tsx": "tsx",
    ".js": "javascript", ".jsx": "javascript", ".mjs": "javascript", ".cjs": "javascript",
}
_EXTENSIONS = tuple(_GRAMMAR_BY_EXT)

_FUNCTIONS = ("function_declaration", "generator_function_declaration")
_CLASSES = ("class_declaration", "abstract_class_declaration")
_FUNCTION_VALUES = ("arrow_function", "function_expression")
_DECLARATIONS = ("lexical_declaration", "variable_declaration")
_DESCRIBE = ("describe",)
_TEST = ("it", "test")
_MODIFIERS = ("only", "skip", "concurrent", "todo")
_REF_TYPES = ("identifier", "property_identifier", "type_identifier",
              "shorthand_property_identifier", "shorthand_property_identifier_pattern")
_NAMED_DEFS = (*_FUNCTIONS, *_CLASSES, "method_definition", "interface_declaration",
               "type_alias_declaration", "enum_declaration")
_WRAP = b"class __PCA__ {\n"


def grammar_for(path: str) -> str:
    """'typescript', 'tsx' or 'javascript' by extension; typescript for anything else."""
    dot = path.rfind(".")
    return _GRAMMAR_BY_EXT.get(path[dot:].lower(), "typescript") if dot >= 0 else "typescript"


def parser_for(path: str) -> Parser:
    return PARSERS[grammar_for(path)]


def _text(src: bytes, start_byte: int, end_byte: int) -> str:
    return src[start_byte:end_byte].decode(errors="replace")


def _line_start(src: bytes, byte: int) -> int:
    return src.rfind(b"\n", 0, byte) + 1


def _calls(node: Node) -> frozenset[str]:
    """Names called anywhere under `node`: `f(...)` -> f, `obj.m(...)` -> m."""
    out: set[str] = set()
    stack = [node]
    while stack:
        n = stack.pop()
        if n.type == "call_expression":
            fn = n.child_by_field_name("function")
            if fn is not None:
                if fn.type == "identifier":
                    out.add(fn.text.decode())
                elif fn.type == "member_expression":
                    prop = fn.child_by_field_name("property")
                    if prop is not None:
                        out.add(prop.text.decode())
        stack.extend(n.children)
    return frozenset(out)


def _unwrap(node: Node) -> Node:
    """An exported definition's span starts at `export`; the declaration is inside."""
    if node.type == "export_statement":
        d = node.child_by_field_name("declaration")
        return d if d is not None else node
    return node


def _wraps_function(value: Node) -> bool:
    """`_wrap((el) => {...})`, `memo(function () {...})`: a call with a function among its direct arguments."""
    if value.type != "call_expression":
        return False
    args = value.child_by_field_name("arguments")
    return args is not None and any(a.type in _FUNCTION_VALUES for a in args.named_children)


def _function_name(node: Node) -> str | None:
    """The name if `node` is a function definition: a function or generator declaration, or a
    const/let/var with exactly one declarator whose value is an arrow function or function expression,
    or a call with one among its direct arguments (`export const wrap = _wrap((el) => {...})`)."""
    if node.type in _FUNCTIONS:
        name = node.child_by_field_name("name")
        return name.text.decode() if name is not None else None
    if node.type in _DECLARATIONS:
        decls = [c for c in node.named_children if c.type == "variable_declarator"]
        if len(decls) == 1:
            name, value = decls[0].child_by_field_name("name"), decls[0].child_by_field_name("value")
            if (name is not None and name.type == "identifier" and value is not None
                    and (value.type in _FUNCTION_VALUES or _wraps_function(value))):
                return name.text.decode()
    return None


def _is_require(node: Node) -> bool:
    """`const x = require('m')` / `var { a } = require('m')`: every declarator's value is a require call."""
    if node.type not in _DECLARATIONS:
        return False
    decls = [c for c in node.named_children if c.type == "variable_declarator"]
    for d in decls:
        v = d.child_by_field_name("value")
        fn = v.child_by_field_name("function") if v is not None and v.type == "call_expression" else None
        if fn is None or fn.type != "identifier" or fn.text != b"require":
            return False
    return bool(decls)


def _jsdoc(node: Node, src: bytes) -> Node | None:
    """The `/** ... */` comment directly above `node` (no blank line between), alone on its first line."""
    c = node.prev_sibling
    if c is None or c.type != "comment" or not c.text.startswith(b"/**"):
        return None
    if node.start_point[0] - c.end_point[0] > 1:
        return None
    if src[_line_start(src, c.start_byte):c.start_byte].strip():
        return None
    return c


def _doc_range(doc: Node | None, src: bytes, span_start_byte: int) -> tuple[int, int] | None:
    """Character offsets, within the span's text, of the attached JSDoc comment."""
    if doc is None:
        return None
    a = len(src[span_start_byte:doc.start_byte].decode(errors="replace"))
    return a, a + len(src[doc.start_byte:doc.end_byte].decode(errors="replace"))


def _each_target(fn: Node | None) -> Node | None:
    """The callee behind a table call: `X.each(TABLE)` -> X (`it`, `it.skip`, `describe`, ...).
    A callee that is some other call is no test call (None); any other callee is returned as is."""
    if fn is None or fn.type != "call_expression":
        return fn
    inner = fn.child_by_field_name("function")
    if inner is None or inner.type != "member_expression":
        return None
    prop = inner.child_by_field_name("property")
    if prop is None or prop.text.decode() != "each":
        return None
    return inner.child_by_field_name("object")


def _test_call(stmt: Node) -> tuple[str, Node | None, Node | None] | None:
    """('describe' | 'test', title node, callback node) if `stmt` is `describe(...)`, `it(...)`,
    `test(...)`, one of them with .only/.skip/.concurrent/.todo, or a table form of any of those:
    `it.each(TABLE)(title, fn)`, `test.skip.each`...`(title, fn)`, `describe.each(TABLE)(title, fn)`.
    A table test's title is its template ("emits %s"), as written; else None."""
    if stmt.type != "expression_statement" or not stmt.named_children:
        return None
    call = stmt.named_children[0]
    if call.type != "call_expression":
        return None
    fn = _each_target(call.child_by_field_name("function"))
    if fn is not None and fn.type == "member_expression":
        prop = fn.child_by_field_name("property")
        if prop is None or prop.text.decode() not in _MODIFIERS:
            return None
        fn = fn.child_by_field_name("object")
    if fn is None or fn.type != "identifier":
        return None
    word = fn.text.decode()
    kind = "describe" if word in _DESCRIBE else "test" if word in _TEST else None
    if kind is None:
        return None
    args = call.child_by_field_name("arguments")
    named = args.named_children if args is not None else []
    title = named[0] if named else None
    callback = next((a for a in named[1:] if a.type in _FUNCTION_VALUES), None)
    return kind, title, callback


def _title(node: Node | None) -> str:
    """A string or template literal without its quotes; any other expression verbatim."""
    if node is None:
        return ""
    t = node.text.decode(errors="replace")
    return t[1:-1] if node.type in ("string", "template_string") else t


def _test_spans(path: str, src: bytes, stmt: Node, titles: list[str], out: list[Span]) -> None:
    hit = _test_call(stmt)
    if hit is None:
        return
    kind, title, callback = hit
    names = [*titles, _title(title)]
    if kind == "test":
        sb = _line_start(src, stmt.start_byte)
        out.append(Span(path, "test", " > ".join(names), stmt.start_point[0] + 1, stmt.end_point[0] + 1,
                        _text(src, sb, stmt.end_byte), _calls(callback) if callback is not None else frozenset()))
        return
    body = callback.child_by_field_name("body") if callback is not None else None
    if body is not None and body.type == "statement_block":
        for child in body.named_children:
            _test_spans(path, src, child, names, out)


def _assigned_functions(path: str, src: bytes, top: Node, out: list[Span]) -> None:
    """`X.NAME = function (...) {...}` and `X.NAME = (...) => ...` statements anywhere under `top`, in
    source order, as "method" spans named by the member expression ("proto.tz"), so `short` is the
    property ("tz") and a call `.tz(` finds them by name. They nest inside the span around them."""
    stack = [top]
    while stack:
        n = stack.pop()
        if n.type == "expression_statement" and n.named_children:
            a = n.named_children[0]
            left, right = a.child_by_field_name("left"), a.child_by_field_name("right")
            if (a.type == "assignment_expression" and left is not None and left.type == "member_expression"
                    and right is not None and right.type in _FUNCTION_VALUES):
                sb = _line_start(src, n.start_byte)
                out.append(Span(path, "method", "".join(left.text.decode().split()), n.start_point[0] + 1,
                                n.end_point[0] + 1, _text(src, sb, n.end_byte), _calls(right)))
        stack.extend(reversed(n.children))


def spans(path: str, src: bytes) -> tuple[list[Span], bool]:
    """Every span of one TS/JS file, in index order, and whether tree-sitter had to recover."""
    root = parser_for(path).parse(src).root_node
    out: list[Span] = []
    children = root.children

    # The imports span: the first run of import statements and require declarations, comments
    # allowed between them. Imports after other code fall into "<module>" runs.
    first = next((i for i, c in enumerate(children) if c.type == "import_statement" or _is_require(c)), None)
    in_imports: set[int] = set()
    if first is not None:
        last = first
        for j in range(first, len(children)):
            c = children[j]
            if c.type == "import_statement" or _is_require(c):
                last = j
            elif c.type != "comment":
                break
        in_imports = set(range(first, last + 1))
        a, b = children[first], children[last]
        out.append(Span(path, "imports", "<imports>", a.start_point[0] + 1, b.end_point[0] + 1,
                        _text(src, a.start_byte, b.end_byte)))

    # Definitions (with their attached JSDoc) and test blocks are spans of their own; everything
    # else at the top level -- interfaces, types, enums, constants, other statements -- is "<module>"
    # runs, as in python_syntax.
    owned: set[int] = set()  # start bytes of top-level nodes that belong to a definition's span
    defs: list[tuple[Node, Node, Node | None]] = []  # (outer, unwrapped, jsdoc)
    for c in children:
        node = _unwrap(c)
        if _function_name(node) is not None or node.type in _CLASSES:
            doc = _jsdoc(c, src)
            defs.append((c, node, doc))
            owned.add(c.start_byte)
            if doc is not None:
                owned.add(doc.start_byte)
        elif _test_call(c) is not None:
            owned.add(c.start_byte)

    run: list[Node] = []

    def flush() -> None:
        if run and any(n.type != "comment" for n in run):
            f, last_node = run[0], run[-1]
            out.append(Span(path, "module", "<module>", f.start_point[0] + 1, last_node.end_point[0] + 1,
                            _text(src, f.start_byte, last_node.end_byte)))
        run.clear()

    for i, c in enumerate(children):
        if i in in_imports or c.start_byte in owned:
            flush()
            continue
        run.append(c)
    flush()

    by_start = {o.start_byte: (o, n, d) for o, n, d in defs}
    for c in children:
        hit = by_start.get(c.start_byte)
        if hit is None or hit[0].type != c.type:
            _test_spans(path, src, c, [], out)
            continue
        outer, node, doc = hit
        sb = doc.start_byte if doc is not None else outer.start_byte
        start = (doc or outer).start_point[0] + 1
        if node.type in _CLASSES:
            cname = node.child_by_field_name("name").text.decode()
            body = node.child_by_field_name("body")
            members = [m for m in (body.children if body is not None else []) if m.type == "method_definition"]
            docs = [_jsdoc(m, src) for m in members]
            # The class header runs to just before its first method (or that method's JSDoc).
            head_end = (docs[0] or members[0]).start_byte if members else outer.end_byte
            head = _text(src, sb, _line_start(src, head_end) if members else head_end).rstrip()
            out.append(Span(path, "class", cname, start, start + head.count("\n"), head))
            for m, mdoc in zip(members, docs, strict=True):
                msb = _line_start(src, (mdoc or m).start_byte)
                mname = m.child_by_field_name("name").text.decode()
                out.append(Span(path, "method", f"{cname}.{mname}", (mdoc or m).start_point[0] + 1,
                                m.end_point[0] + 1, _text(src, msb, m.end_byte), _calls(m),
                                _doc_range(mdoc, src, msb)))
        else:
            out.append(Span(path, "function", _function_name(node), start, outer.end_point[0] + 1,
                            _text(src, sb, outer.end_byte), _calls(node), _doc_range(doc, src, sb)))
    # Functions assigned to a property, last: they nest inside the spans above. Not inside test blocks:
    # `Date.now = () => 1` in a test is a stub, not code under test.
    for c in children:
        if _test_call(c) is None:
            _assigned_functions(path, src, c, out)
    return out, root.has_error


def module_name(path: str) -> tuple[str, bool]:
    """'src/util/index.ts' -> ('src/util', True); 'src/m.ts' -> ('src/m', False). Paths keep their
    slashes and their src/ prefix: TS and JS import by relative path, not by dotted name."""
    mod = path
    for ext in _EXTENSIONS:
        if mod.endswith(ext):
            mod = mod[: -len(ext)]
            break
    is_index = mod == "index" or mod.endswith("/index")
    if is_index:
        mod = mod[: -len("index")].rstrip("/")
    return mod, is_index


def _string_value(node: Node | None) -> str:
    return _text(node.text, 1, len(node.text) - 1) if node is not None and node.type == "string" else ""


def _import_rows(node: Node, path: str) -> list[tuple]:
    """Rows (path, module, name, alias, line) of one import statement."""
    line = node.start_point[0] + 1
    rows: list[tuple] = []
    clause = next((c for c in node.named_children if c.type in ("import_clause", "import_require_clause")), None)
    if clause is not None and clause.type == "import_require_clause":
        alias = next((c for c in clause.named_children if c.type == "identifier"), None)
        rows.append((path, _string_value(clause.child_by_field_name("source")), "",
                     alias.text.decode() if alias is not None else "", line))
        return rows
    module = _string_value(node.child_by_field_name("source"))
    if clause is None:
        return [(path, module, "", "", line)]  # import "./side-effect"
    for c in clause.named_children:
        if c.type == "identifier":
            rows.append((path, module, "default", c.text.decode(), line))
        elif c.type == "namespace_import":
            alias = next((x for x in c.named_children if x.type == "identifier"), None)
            rows.append((path, module, "", alias.text.decode() if alias is not None else "", line))
        elif c.type == "named_imports":
            for spec in c.named_children:
                if spec.type != "import_specifier":
                    continue
                nm, al = spec.child_by_field_name("name"), spec.child_by_field_name("alias")
                rows.append((path, module, nm.text.decode() if nm is not None else "",
                             al.text.decode() if al is not None else "", line))
    return rows


def relative_imports(path: str, src: bytes) -> tuple[str, ...]:
    """The './' and '../' specifiers this file imports, re-exports from or require()s, in source order,
    each once: `import x from './a'`, `import './a'`, `export { x } from './a'`, `require('./a')`."""
    out: list[str] = []
    stack = [parser_for(path).parse(src).root_node]
    while stack:
        n = stack.pop()
        spec = ""
        if n.type == "import_statement":
            rows = _import_rows(n, path)
            spec = rows[0][1] if rows else ""
        elif n.type == "export_statement":
            spec = _string_value(n.child_by_field_name("source"))
        elif n.type == "call_expression":
            fn, args = n.child_by_field_name("function"), n.child_by_field_name("arguments")
            if fn is not None and fn.type == "identifier" and fn.text == b"require" and args is not None \
                    and args.named_children:
                spec = _string_value(args.named_children[0])
        if spec.startswith(("./", "../")) and spec not in out:
            out.append(spec)
        stack.extend(reversed(n.children))
    return tuple(out)


def aliases(path: str, src: bytes) -> tuple[tuple[str, str], ...]:
    """(property, identifier) of every `X.P = ident` statement outside top-level test blocks, in source
    order, each pair once: `Utils.w = wrapper` gives ("w", "wrapper"). A pair whose two names are the same
    (`exports.parse = parse`) is left out: the function is found under that name already. Whether the
    identifier names a function of this file is the index's check (pca.context.spans.index_source)."""
    out: list[tuple[str, str]] = []
    for top in parser_for(path).parse(src).root_node.children:
        if _test_call(top) is not None:
            continue
        stack = [top]
        while stack:
            n = stack.pop()
            if n.type == "expression_statement" and n.named_children:
                a = n.named_children[0]
                left, right = a.child_by_field_name("left"), a.child_by_field_name("right")
                prop = left.child_by_field_name("property") if left is not None else None
                if (a.type == "assignment_expression" and left is not None and left.type == "member_expression"
                        and prop is not None and right is not None and right.type == "identifier"
                        and prop.text != right.text):
                    out.append((prop.text.decode(), right.text.decode()))
            stack.extend(reversed(n.children))
    return tuple(dict.fromkeys(out))


def _require_rows(node: Node, path: str) -> list[tuple]:
    """Rows of `const x = require('m')` (name '', alias x) and `const { a, b: c } = require('m')`."""
    line = node.start_point[0] + 1
    rows: list[tuple] = []
    for d in node.named_children:
        if d.type != "variable_declarator":
            continue
        args = d.child_by_field_name("value").child_by_field_name("arguments")
        module = _string_value(args.named_children[0]) if args is not None and args.named_children else ""
        name = d.child_by_field_name("name")
        if name.type == "identifier":
            rows.append((path, module, "", name.text.decode(), line))
        elif name.type == "object_pattern":
            for p in name.named_children:
                if p.type == "shorthand_property_identifier_pattern":
                    rows.append((path, module, p.text.decode(), "", line))
                elif p.type == "pair_pattern":
                    k, v = p.child_by_field_name("key"), p.child_by_field_name("value")
                    rows.append((path, module, k.text.decode(), v.text.decode(), line))
    return rows


def analyse(data: bytes, path: str):
    """(imports, refs, throw-message words by line) from one tree-sitter pass."""
    # function-level: importing this module never loads the index
    from pca.index.project import split_words

    imports: list[tuple] = []
    refs: set[tuple] = set()
    messages: list[tuple[int, str]] = []
    stack = [(parser_for(path).parse(data).root_node, False)]
    while stack:
        node, in_throw = stack.pop()
        t = node.type
        if t == "import_statement":
            imports.extend(_import_rows(node, path))
        elif _is_require(node):
            imports.extend(_require_rows(node, path))
        elif t in _REF_TYPES:
            par = node.parent
            is_def_name = (
                par is not None
                and par.type in _NAMED_DEFS
                and (nm := par.child_by_field_name("name")) is not None
                and nm.start_byte == node.start_byte
            )
            if not is_def_name:
                refs.add((node.text.decode("utf-8", "replace"), path, node.start_point[0] + 1))
        elif t == "string_fragment" and in_throw:
            messages.append((node.start_point[0] + 1, split_words(node.text.decode("utf-8", "replace"))))
        if t == "throw_statement":
            in_throw = True
        for ch in node.children:
            stack.append((ch, in_throw))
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
    """'line N' of the first ERROR or MISSING node under the grammar `path` selects, '' if none."""
    tree = parser_for(path).parse(src.encode())
    if not tree.root_node.has_error:
        return ""
    hit = first_error(tree.root_node)
    return f"line {hit.start_point[0] + 1}" if hit is not None else "somewhere"


def compile_error(src: str, path: str) -> str:
    """TS and JS have no compile step here (tsc is a static check of its own): always ''."""
    return ""


def _definitions(code: str, path: str) -> tuple[bytes, int, list[tuple[str, Node, Node]]]:
    """(the bytes parsed, the offset of `code` in them, [(name, outer node, unwrapped node)]) of the
    definitions in `code`: top-level functions and classes, or, when `code` is a bare method (it does
    not parse alone), the methods of `code` parsed inside a wrapper class body."""
    raw = code.encode()
    parser = parser_for(path)
    root = parser.parse(raw).root_node
    found = []
    for c in root.named_children:
        node = _unwrap(c)
        name = _function_name(node)
        if name is None and node.type in _CLASSES:
            nm = node.child_by_field_name("name")
            name = nm.text.decode() if nm is not None else None
        if name is not None:
            found.append((name, c, node))
    if found and not root.has_error:
        return raw, 0, found
    wrapped = _WRAP + raw + b"\n}"
    wroot = parser.parse(wrapped).root_node
    cls = wroot.named_children[0] if wroot.named_children else None
    body = cls.child_by_field_name("body") if cls is not None and cls.type == "class_declaration" else None
    methods = [(m.child_by_field_name("name").text.decode(), m, m)
               for m in (body.named_children if body is not None else []) if m.type == "method_definition"]
    if methods and not wroot.has_error:
        return wrapped, len(_WRAP), methods
    return raw, 0, found


def defines(code: str, name: str, path: str = "") -> bool:
    """Does `code` still define `name` (a function, class or method)? Parsed with `path`'s grammar."""
    return any(n == name for n, _, _ in _definitions(code, path)[2])


def defined_name(code: str, path: str = "") -> str:
    """The name of the first function, class or method `code` defines, or ''."""
    found = _definitions(code, path)[2]
    return found[0][0] if found else ""


def restore_docstring(code: str, original: str, path: str = "") -> str | None:
    """Put the original JSDoc back on a rewrite that dropped the folded marker: replace the comment
    directly above the first definition if it has one, else insert the original above it at its
    indentation. None if `code` defines nothing."""
    raw, offset, found = _definitions(code, path)
    if not found:
        return None
    _, outer, _ = found[0]
    body = code.encode()  # `raw` minus the wrapper, when there is one
    doc = _jsdoc(outer, raw)
    if doc is not None:
        a, b = doc.start_byte - offset, doc.end_byte - offset
        return (body[:a] + original.encode() + body[b:]).decode()
    at = outer.start_byte - offset
    line_start = body.rfind(b"\n", 0, at) + 1
    indent = body[line_start:at].decode()
    return (body[:line_start] + f"{indent}{original}\n".encode() + body[line_start:]).decode()
