"""Rust's syntax side: the functions pca.lang.python_syntax has, for tree-sitter-rust.

In this grammar attributes (`#[test]`, `#[cfg(test)]`, `#[inline]`) and outer doc comments (`///`,
`/** */`) are siblings that precede an item, not wrappers as Python's decorated_definition is, so every
function here first groups each item with the attributes and doc comments above it (`_units`). One
Parser, made at import and reused (indexing is serial). Every function that takes a path accepts it
for the shared interface (D24); Rust has one grammar, so the path never changes the parse.
"""

import os
import re

import tree_sitter_rust as tsr
from tree_sitter import Language, Node, Parser

from pca.context.spans import Span

LANGUAGE = Language(tsr.language())
PARSER = Parser(LANGUAGE)

_IMPORTS = ("use_declaration", "extern_crate_declaration")
_COMMENTS = ("line_comment", "block_comment")
_FUNCTIONS = ("function_item", "function_signature_item")
_TYPES = ("struct_item", "enum_item", "union_item")
_REF_TYPES = ("identifier", "type_identifier", "field_identifier")
_NAMED_DEFS = (*_FUNCTIONS, *_TYPES, "trait_item", "mod_item", "const_item", "static_item",
               "type_item", "macro_definition")
_PANIC_MACROS = ("panic",)
_MESSAGE_METHODS = ("expect",)


def grammar_for(path: str) -> str:
    """Always 'rust': one grammar for every .rs file."""
    return "rust"


def parser_for(path: str) -> Parser:
    return PARSER


def _text(src: bytes, start_byte: int, end_byte: int) -> str:
    return src[start_byte:end_byte].decode(errors="replace")


def _line_start(src: bytes, byte: int) -> int:
    return src.rfind(b"\n", 0, byte) + 1


def _last_line(node: Node) -> int:
    """1-based last line of `node`; a line comment ends at column 0 of the next row."""
    row, col = node.end_point
    return row if col == 0 and row > node.start_point[0] else row + 1


def _is_doc(node: Node) -> bool:
    """An outer doc comment (`/// ...` or `/** ... */`); `//!` inner docs and plain comments are not."""
    return node.type in _COMMENTS and node.child_by_field_name("outer") is not None


def _units(nodes: list[Node]) -> list[tuple[list[Node], Node]]:
    """Each item with the attribute_items and outer doc comments above it: [(lead, item)].
    A plain comment after a lead joins it; a plain comment with no lead is a unit of its own; a lead
    with no item after it ends as units of their own."""
    out: list[tuple[list[Node], Node]] = []
    lead: list[Node] = []
    for n in nodes:
        if n.type == "attribute_item" or _is_doc(n) or (lead and n.type in _COMMENTS):
            lead.append(n)
        elif n.type in _COMMENTS:
            out.append(([], n))
        else:
            out.append((lead, n))
            lead = []
    out.extend(([], n) for n in lead)
    return out


def _head(unit: tuple[list[Node], Node]) -> Node:
    lead, node = unit
    return lead[0] if lead else node


def _name(node: Node) -> str:
    nm = node.child_by_field_name("name")
    return nm.text.decode(errors="replace") if nm is not None else ""


def _type_name(node: Node | None) -> str:
    """`S` for S, S<T> and a::S; any other type (`&S`, `[u8]`) is its text with spaces collapsed."""
    if node is None:
        return ""
    if node.type == "generic_type":
        return _type_name(node.child_by_field_name("type"))
    if node.type == "scoped_type_identifier":
        return _type_name(node.child_by_field_name("name"))
    return " ".join(node.text.decode(errors="replace").split())


def _impl_name(node: Node) -> str:
    """'Type' for `impl Type`, 'Trait for Type' for `impl Trait for Type`."""
    ty = _type_name(node.child_by_field_name("type"))
    tr = node.child_by_field_name("trait")
    return f"{_type_name(tr)} for {ty}" if tr is not None else ty


def _is_def(node: Node) -> bool:
    """Items that are spans of their own: functions, types, traits, impls and modules with a body."""
    if node.type == "mod_item":
        return node.child_by_field_name("body") is not None
    return node.type in (*_FUNCTIONS, *_TYPES, "trait_item", "impl_item")


def _callee(fn: Node | None) -> str | None:
    """`f` -> f, `a.f` -> f, `a::f` -> f, `f::<T>` -> f."""
    if fn is None:
        return None
    if fn.type == "identifier":
        return fn.text.decode(errors="replace")
    if fn.type == "field_expression":
        field = fn.child_by_field_name("field")
        return field.text.decode(errors="replace") if field is not None else None
    if fn.type == "scoped_identifier":
        nm = fn.child_by_field_name("name")
        return nm.text.decode(errors="replace") if nm is not None else None
    if fn.type == "generic_function":
        return _callee(fn.child_by_field_name("function"))
    return None


def _calls(node: Node) -> frozenset[str]:
    """Names called anywhere under `node`: call_expression functions, macro names without '!', and,
    inside a macro's token tree (where calls are not parsed), an identifier directly followed by `(...)`."""
    out: set[str] = set()
    stack = [node]
    while stack:
        n = stack.pop()
        name = None
        if n.type == "call_expression":
            name = _callee(n.child_by_field_name("function"))
        elif n.type == "macro_invocation":
            name = _callee(n.child_by_field_name("macro"))
        elif n.type == "token_tree" and n.text.startswith(b"("):
            prev = n.prev_sibling
            if prev is not None and prev.type == "identifier":
                name = prev.text.decode(errors="replace")
        if name:
            out.add(name)
        stack.extend(n.children)
    return frozenset(out)


def _doc_end(src: bytes, doc: Node) -> int:
    """End byte of a doc comment without the newline a line comment carries."""
    end = doc.end_byte
    while end > doc.start_byte and src[end - 1:end] in (b"\n", b"\r"):
        end -= 1
    return end


def _doc_range(lead: list[Node], src: bytes, span_start_byte: int) -> tuple[int, int] | None:
    """Character offsets, within the span's text, from the first to the last outer doc comment."""
    docs = [n for n in lead if _is_doc(n)]
    if not docs:
        return None
    a = len(src[span_start_byte:docs[0].start_byte].decode(errors="replace"))
    return a, a + len(src[docs[0].start_byte:_doc_end(src, docs[-1])].decode(errors="replace"))


def _runs(path: str, src: bytes, units: list[tuple[list[Node], Node]], skip: set[int],
          out: list[Span]) -> None:
    """'<module>' spans for each run of units that are not definitions (and not in `skip`);
    comment-only runs are dropped, as in python_syntax."""
    run: list[tuple[list[Node], Node]] = []

    def flush() -> None:
        if run and any(n.type not in _COMMENTS for _, n in run):
            first, last = _head(run[0]), run[-1][1]
            sb = _line_start(src, first.start_byte)
            out.append(Span(path, "module", "<module>", first.start_point[0] + 1, _last_line(last),
                            _text(src, sb, last.end_byte).rstrip("\r\n")))
        run.clear()

    for i, unit in enumerate(units):
        if i in skip or _is_def(unit[1]):
            flush()
            continue
        run.append(unit)
    flush()


def _defs(path: str, src: bytes, units: list[tuple[list[Node], Node]], prefix: str,
          out: list[Span]) -> None:
    """Definition spans in source order. `prefix` is the enclosing module path ('' or 'tests::')."""
    for lead, n in units:
        if not _is_def(n):
            continue
        head = lead[0] if lead else n
        sb = _line_start(src, head.start_byte)
        start = head.start_point[0] + 1
        doc = _doc_range(lead, src, sb)
        if n.type in _FUNCTIONS:
            out.append(Span(path, "function", prefix + _name(n), start, n.end_point[0] + 1,
                            _text(src, sb, n.end_byte), _calls(n), doc))
            continue
        if n.type in _TYPES:
            out.append(Span(path, "class", prefix + _name(n), start, n.end_point[0] + 1,
                            _text(src, sb, n.end_byte), frozenset(), doc))
            continue
        # trait, impl and mod: a header span, then the members.
        body = n.child_by_field_name("body")
        inner = _units(body.named_children) if body is not None else []
        if n.type == "mod_item":
            first = next((i for i, u in enumerate(inner) if _is_def(u[1])), None)
        else:
            first = next((i for i, u in enumerate(inner) if u[1].type in _FUNCTIONS), None)
        name = prefix + (_impl_name(n) if n.type == "impl_item" else _name(n))
        if first is not None:
            # The header runs to just before the first member (or its attributes and docs).
            head_text = _text(src, sb, _line_start(src, _head(inner[first]).start_byte)).rstrip()
        else:
            head_text = _text(src, sb, n.end_byte)
        out.append(Span(path, "class", name, start, start + head_text.count("\n"), head_text,
                        frozenset(), doc))
        if first is None:
            continue
        if n.type == "mod_item":
            _runs(path, src, inner[first:], set(), out)
            _defs(path, src, inner[first:], name + "::", out)
            continue
        owner = prefix + (_type_name(n.child_by_field_name("type")) if n.type == "impl_item" else _name(n))
        for mlead, m in inner[first:]:
            if m.type not in _FUNCTIONS:
                continue
            mhead = mlead[0] if mlead else m
            msb = _line_start(src, mhead.start_byte)
            out.append(Span(path, "method", f"{owner}.{_name(m)}", mhead.start_point[0] + 1,
                            m.end_point[0] + 1, _text(src, msb, m.end_byte), _calls(m),
                            _doc_range(mlead, src, msb)))


def spans(path: str, src: bytes) -> tuple[list[Span], bool]:
    """Every span of one Rust file, in index order, and whether tree-sitter had to recover."""
    root = PARSER.parse(src).root_node
    out: list[Span] = []
    units = _units(root.named_children)

    # The imports span: the first run of `use` and `extern crate` items, comments allowed between
    # them. Later ones fall into "<module>" runs.
    first = next((i for i, u in enumerate(units) if u[1].type in _IMPORTS), None)
    in_imports: set[int] = set()
    if first is not None:
        last = first
        for j in range(first, len(units)):
            t = units[j][1].type
            if t in _IMPORTS:
                last = j
            elif t not in _COMMENTS:
                break
        in_imports = set(range(first, last + 1))
        a, b = _head(units[first]), units[last][1]
        out.append(Span(path, "imports", "<imports>", a.start_point[0] + 1, _last_line(b),
                        _text(src, a.start_byte, b.end_byte)))

    _runs(path, src, units, in_imports, out)
    _defs(path, src, units, "", out)
    return out, root.has_error


def _attribute(node: Node) -> tuple[str, str]:
    """(last path segment, argument text without spaces) of one attribute_item:
    `#[test]` -> ('test', ''), `#[tokio::test]` -> ('test', ''), `#[cfg(test)]` -> ('cfg', '(test)')."""
    attr = next((c for c in node.named_children if c.type == "attribute"), None)
    if attr is None or not attr.named_children:
        return "", ""
    name = _callee(attr.named_children[0]) or ""
    args = attr.child_by_field_name("arguments")
    return name, "".join(args.text.decode(errors="replace").split()) if args is not None else ""


def _test_units(units: list[tuple[list[Node], Node]], found: list[tuple[int, int]]) -> None:
    for lead, n in units:
        attrs = [_attribute(a) for a in lead if a.type == "attribute_item"]
        start = _head((lead, n)).start_point[0] + 1
        is_test_mod = n.type == "mod_item" and ("cfg", "(test)") in attrs
        is_test_fn = n.type == "function_item" and any(name == "test" for name, _ in attrs)
        if is_test_mod or is_test_fn:
            found.append((start, n.end_point[0] + 1))
        elif n.type == "mod_item" and (body := n.child_by_field_name("body")) is not None:
            _test_units(_units(body.named_children), found)


def test_ranges(src: str | bytes) -> list[tuple[int, int]]:
    """1-based inclusive line ranges of in-file test code: each `#[cfg(test)]` module and each
    `#[test]` (or `#[x::test]`) function outside one, each with its attributes and doc comments,
    in line order, ranges that touch or overlap merged. [] when there is none."""
    data = src.encode() if isinstance(src, str) else src
    found: list[tuple[int, int]] = []
    _test_units(_units(PARSER.parse(data).root_node.named_children), found)
    merged: list[tuple[int, int]] = []
    for a, b in sorted(found):
        if merged and a <= merged[-1][1] + 1:
            merged[-1] = (merged[-1][0], max(merged[-1][1], b))
        else:
            merged.append((a, b))
    return merged


def module_name(path: str) -> tuple[str, bool]:
    """'src/a/b.rs' -> ('crate::a::b', False); 'src/a/mod.rs' -> ('crate::a', True);
    'src/lib.rs' and 'src/main.rs' -> ('crate', True). The path after the first 'src' directory
    counts, so 'crates/x/src/a.rs' -> ('crate::a', False). A path with no 'src' directory
    ('tests/it.rs') is its own crate root: the path without '.rs', ('tests/it', False)."""
    stem = path[:-3] if path.endswith(".rs") else path
    parts = stem.split("/")
    if "src" not in parts:
        return stem, False
    segs = parts[parts.index("src") + 1:]
    if segs in (["lib"], ["main"]):
        return "crate", True
    if segs and segs[-1] == "mod":
        return "::".join(["crate", *segs[:-1]]), True
    return "::".join(["crate", *segs]), False


def _join(prefix: str, rest: str) -> str:
    rest = "".join(rest.split())
    return f"{prefix}::{rest}" if prefix and rest else prefix or rest


def _split(full: str) -> tuple[str, str]:
    """'a::b::c' -> ('a::b', 'c'); 'a' -> ('a', '') as Python's `import a`."""
    if "::" in full:
        mod, name = full.rsplit("::", 1)
        return mod, name
    return full, ""


def _use_rows(node: Node | None, path: str, line: int, prefix: str, rows: list[tuple]) -> None:
    """Rows (path, module, name, alias, line) of one use tree, nested lists flattened."""
    if node is None:
        return
    t = node.type
    if t == "scoped_use_list":
        p = node.child_by_field_name("path")
        new = _join(prefix, p.text.decode(errors="replace") if p is not None else "")
        _use_rows(node.child_by_field_name("list"), path, line, new, rows)
    elif t == "use_list":
        for c in node.named_children:
            _use_rows(c, path, line, prefix, rows)
    elif t == "use_as_clause":
        p, al = node.child_by_field_name("path"), node.child_by_field_name("alias")
        mod, name = _split(_join(prefix, p.text.decode(errors="replace") if p is not None else ""))
        rows.append((path, mod, name, al.text.decode(errors="replace") if al is not None else "", line))
    elif t == "use_wildcard":
        text = node.text.decode(errors="replace")
        rows.append((path, _join(prefix, text[:-1].rstrip(": ")), "*", "", line))
    else:  # identifier, scoped_identifier, self, crate, super
        mod, name = _split(_join(prefix, node.text.decode(errors="replace")))
        rows.append((path, mod, name, "", line))


def _import_rows(node: Node, path: str) -> list[tuple]:
    line = node.start_point[0] + 1
    rows: list[tuple] = []
    if node.type == "extern_crate_declaration":
        nm, al = node.child_by_field_name("name"), node.child_by_field_name("alias")
        rows.append((path, nm.text.decode(errors="replace") if nm is not None else "", "",
                     al.text.decode(errors="replace") if al is not None else "", line))
    else:
        _use_rows(node.child_by_field_name("argument"), path, line, "", rows)
    return rows


def analyse(data: bytes, path: str):
    """(imports, refs, panic!/expect message words by line) from one tree-sitter pass."""
    # function-level: importing this module never loads the index
    from pca.index.project import split_words

    imports: list[tuple] = []
    refs: set[tuple] = set()
    messages: list[tuple[int, str]] = []
    stack = [(PARSER.parse(data).root_node, False)]
    while stack:
        node, in_message = stack.pop()
        t = node.type
        if t in _IMPORTS:
            imports.extend(_import_rows(node, path))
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
        elif t == "string_content" and in_message:
            messages.append((node.start_point[0] + 1, split_words(node.text.decode("utf-8", "replace"))))
        if (t == "macro_invocation" and _callee(node.child_by_field_name("macro")) in _PANIC_MACROS) or (
            t == "call_expression" and _callee(node.child_by_field_name("function")) in _MESSAGE_METHODS
        ):
            in_message = True
        # reversed, so rows and messages come out in source order
        stack.extend((ch, in_message) for ch in reversed(node.children))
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
    """'line N' of the first ERROR or MISSING node, '' if none. `path` is accepted and ignored."""
    tree = PARSER.parse(src.encode())
    if not tree.root_node.has_error:
        return ""
    hit = first_error(tree.root_node)
    return f"line {hit.start_point[0] + 1}" if hit is not None else "somewhere"


def compile_error(src: str, path: str) -> str:
    """No compiler runs on the host (cargo check is a static check of its own, in the sandbox): ''."""
    return ""


def _definitions(code: str) -> tuple[bytes, list[tuple[str, list[Node], Node]]]:
    """(the bytes parsed, [(name, lead, item)]) of the top-level definitions in `code`: functions,
    signatures, structs, enums, unions, traits and modules by name, impls by their type. A bare method
    (indented, taking &self) parses at the top level in this grammar, so no wrapper is needed."""
    raw = code.encode()
    found = []
    for lead, n in _units(PARSER.parse(raw).root_node.named_children):
        if n.type in (*_FUNCTIONS, *_TYPES, "trait_item", "mod_item"):
            found.append((_name(n), lead, n))
        elif n.type == "impl_item":
            found.append((_type_name(n.child_by_field_name("type")), lead, n))
    return raw, found


def defines(code: str, name: str, path: str = "") -> bool:
    """Does `code` still define `name`? A qualified name ('S.m', 'tests::it_works') matches by its
    last segment, which is what the code of one method or one module function defines."""
    short = name.rsplit("::", 1)[-1].rsplit(".", 1)[-1]
    return any(n == short for n, _, _ in _definitions(code)[1])


def defined_name(code: str, path: str = "") -> str:
    """The name of the first function, type, trait, module or impl `code` defines, or ''."""
    found = _definitions(code)[1]
    return found[0][0] if found else ""


def restore_docstring(code: str, original: str, path: str = "") -> str | None:
    """Put the original doc comments back on a rewrite that dropped the folded marker: replace the
    first definition's doc comments if it has any, else insert the original above its first
    attribute (or the item) at that line's indentation. None if `code` defines nothing."""
    raw, found = _definitions(code)
    if not found:
        return None
    _, lead, item = found[0]
    docs = [n for n in lead if _is_doc(n)]
    if docs:
        a, b = docs[0].start_byte, _doc_end(raw, docs[-1])
        return (raw[:a] + original.encode() + raw[b:]).decode()
    at = (lead[0] if lead else item).start_byte
    line_start = raw.rfind(b"\n", 0, at) + 1
    indent = raw[line_start:at].decode()
    return (raw[:line_start] + f"{indent}{original}\n".encode() + raw[line_start:]).decode()


# -- a binary driven from tests/ (T24-context) ------------------------------------------------------

# clap's derive: `#[derive(Parser)]` / `#[derive(Args)]` (with other derives in the list), or the
# `#[command(...)]` / `#[arg(...)]` / `#[clap(...)]` attributes it reads.
_CLAP = re.compile(r"#\[\s*derive\s*\([^)\]]*\b(?:Parser|Args)\b|#\[\s*(?:command|arg|clap)\s*\(")
_FLAG = re.compile(r"-{1,2}[A-Za-z][\w-]*")
_STRINGS = ("string_literal", "raw_string_literal")


def binary_package(path: str, root: str) -> str | None:
    """The package directory ('' or 'crates/x/') of an integration test file (`tests/it.rs`,
    `crates/x/tests/env/mod.rs`) whose package is binary-only: its `src/main.rs` exists and its
    `src/lib.rs` does not. None for any other path, or a package with a library."""
    parts = path.split("/")
    if "tests" not in parts[:-1]:
        return None
    pkg = "".join(p + "/" for p in parts[:parts.index("tests")])
    main, lib = (os.path.join(root, pkg, "src", f) for f in ("main.rs", "lib.rs"))
    return pkg if os.path.isfile(main) and not os.path.isfile(lib) else None


def is_cli_struct(text: str) -> bool:
    """Does this span carry clap's derive or its attributes?"""
    return _CLAP.search(text) is not None


def test_strings(text: str) -> list[str]:
    """The string literals in a span's text (its attributes included: `#[test_case(&["-u"])]`), in
    source order, each once: every flag (`-u`, `--no-hidden`) and every other string of 3 or more
    characters."""
    out: list[str] = []
    stack = [PARSER.parse(text.encode()).root_node]
    while stack:
        n = stack.pop()
        if n.type in _STRINGS:
            v = "".join(c.text.decode(errors="replace") for c in n.named_children if c.type == "string_content")
            if v not in out and (_FLAG.fullmatch(v) or len(v) >= 3):
                out.append(v)
            continue
        stack.extend(reversed(n.children))
    return out


def string_match(value: str, text: str, cli: bool | None = None) -> int:
    """How a span's text answers one test string: 2 when `value` is a flag that a clap struct declares
    (`long = "name"`, a field named `name_with_underscores` (`name:`, never a type path
    `name::`) in a struct carrying clap, `short = 'x'`), 1 when
    the text contains it quoted (`"--name"` or `"name"` for a long flag, `"-x"` or `'x'` for a short
    one) or, for any other string, contains the value itself; else 0. A bare identifier `name` is not
    a match outside a clap struct: fd's `glob` names a field of a 1,675-token Config as well.
    `cli`, when given, is the clap status of the struct the text belongs to, and replaces
    `is_cli_struct(text)`: a single field's text is scored as its owner is."""
    if value.startswith("--") and _FLAG.fullmatch(value):
        name = value[2:]
        ident = re.escape(name.replace("-", "_"))
        field = r"(?<![\w:.])" + ident + r"\s*:(?!:)"  # `name:` declares; `name::` is a type path
        if re.search(r'long\s*[=(]\s*"' + re.escape(name) + '"', text) or (
            (is_cli_struct(text) if cli is None else cli) and re.search(field, text)
        ):
            return 2
        return int(f'"{value}"' in text or f'"{name}"' in text)
    if value.startswith("-") and len(value) == 2 and _FLAG.fullmatch(value):
        if re.search(r"short\s*[=(]\s*'" + re.escape(value[1]) + "'", text):
            return 2
        return int(f'"{value}"' in text or f"'{value[1]}'" in text)
    return int(value in text)


_MEMBER_LISTS = ("field_declaration_list", "enum_variant_list")
_MEMBERS = ("field_declaration", "enum_variant")


def parts(text: str, start: int) -> list[tuple[int, int, str]]:
    """The members of one struct or enum span as file-line ranges, [(first, last, name)] in source order.
    `text` is the span's text and `start` its first file line. Each member keeps the attributes and doc
    comments above it (`_units`). Members that share a physical line are one part named 'a+b', so no line
    is ever in two parts. A tuple or unit struct, a union and any other item give []. One parse, one visit
    per direct child of the member list; nothing is cached."""
    root = PARSER.parse(text.encode()).root_node
    items = [n for _lead, n in _units(root.named_children) if n.type not in _COMMENTS]
    if not items or items[0].type not in ("struct_item", "enum_item"):
        return []
    body = items[0].child_by_field_name("body")
    if body is None or body.type not in _MEMBER_LISTS:
        return []
    out: list[tuple[int, int, str]] = []
    for unit in _units(body.named_children):
        node = unit[1]
        if node.type not in _MEMBERS:
            continue
        first = start + _head(unit).start_point[0]
        last = start + node.end_point[0]
        if out and first <= out[-1][1]:
            a, b, name = out[-1]
            out[-1] = (a, max(b, last), f"{name}+{_name(node)}")
        else:
            out.append((first, last, _name(node)))
    return out


def is_parametrised(text: str) -> bool:
    """Does this test item carry `#[test_case(`? fd's runner appends the case name to the test id for these
    (verified on fd's two test_case ids). rstest's runner ids are not verified, so `#[rstest]` is not
    claimed and gives False. Only the attribute items attached to the first top-level function count
    (`#[test_case(` or `#[test_case::test_case(`); its body, comments, strings and nested items never
    do. A text with no top-level function gives False. One parse."""
    root = PARSER.parse(text.encode()).root_node
    for lead, node in _units(root.named_children):
        if node.type == "function_item":
            attrs = [_attribute(a) for a in lead if a.type == "attribute_item"]
            return any(name == "test_case" and args.startswith("(") for name, args in attrs)
    return False
