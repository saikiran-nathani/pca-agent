"""add_field and add_setting: mechanical additions to a class or a module, or refuse."""

from __future__ import annotations

import ast
import keyword
import re

from tree_sitter import Node

from pca.pure.move import _IMPORTS, _PARSER, _valid, module_bound_names
from pca.pure.rename import RenameResult, _txt, _walk

_UPPER = re.compile(r"^[A-Z][A-Z0-9_]*$")


def _refuse(msg: str) -> RenameResult:
    return RenameResult(False, {}, 0, msg)


_DOTTED = re.compile(r"^[A-Za-z_]\w*(\.[A-Za-z_]\w*)*$")


def _bad_expr(v: str, *, literal: bool) -> str | None:
    """Why ``v`` cannot be inserted as source, or None. Single line, one expression."""
    if "\n" in v or "\r" in v or ";" in v:
        return "must be a single-line expression"
    try:
        ast.parse(v, mode="eval")
    except SyntaxError:
        return "is not a valid expression"
    if literal and not _DOTTED.match(v):
        try:
            ast.literal_eval(v)
        except (ValueError, SyntaxError, MemoryError, RecursionError):
            return "must be a literal or a dotted name"
    return None


def _line_end(data: bytes, pos: int) -> int:
    nl = data.find(b"\n", pos)
    return len(data) if nl == -1 else nl


def _assignment(st: Node) -> Node | None:
    if st.type != "expression_statement":
        return None
    return next((c for c in st.children if c.type == "assignment"), None)


def add_field(files: dict[str, str], path: str, class_name: str, field: str, type_src: str,
              default_src: str) -> RenameResult:
    if path not in files:
        return _refuse(f"no file '{path}'")
    if not field.isidentifier() or keyword.iskeyword(field):
        return _refuse(f"'{field}' is not a usable field name")
    for label, v, lit in (("type", type_src, False), ("default", default_src, True)):
        why = _bad_expr(v, literal=lit)
        if why:
            return _refuse(f"the {label} {v!r} {why}")
    data = files[path].encode()
    root = _PARSER.parse(data).root_node
    cls = next((n for n in _walk(root) if n.type == "class_definition"
                and _txt(n.child_by_field_name("name")) == class_name), None)
    if cls is None:
        return _refuse(f"no class named '{class_name}' in {path}")
    body = cls.child_by_field_name("body")
    if body is None:
        return _refuse(f"class '{class_name}' has no body")
    anchor: Node | None = None
    for st in body.children:
        asg = _assignment(st)
        if asg is not None:
            left = asg.child_by_field_name("left")
            if left is not None and any(_txt(n) == field for n in _walk(left) if n.type == "identifier"):
                return _refuse(f"'{field}' already exists in class '{class_name}'")
            if asg.child_by_field_name("type") is not None:
                anchor = st
            continue
        d = st.child_by_field_name("definition") if st.type == "decorated_definition" else st
        if d is not None and d.type in ("function_definition", "class_definition") \
                and _txt(d.child_by_field_name("name")) == field:
            return _refuse(f"'{field}' already exists in class '{class_name}'")
    if anchor is None:
        return _refuse(f"class '{class_name}' has no annotated field to anchor on")
    line = " " * anchor.start_point[1] + f"{field}: {type_src} = {default_src}"
    e = _line_end(data, anchor.end_byte)
    text = data[:e].decode() + "\n" + line + data[e:].decode()
    if not _valid(text, path):
        return _refuse(f"add_field produced invalid code in {path}")
    return RenameResult(True, {path: text}, 1)


def add_setting(files: dict[str, str], path: str, name: str, value_src: str) -> RenameResult:
    if path not in files:
        return _refuse(f"no file '{path}'")
    if not _UPPER.match(name):
        return _refuse(f"'{name}' is not an UPPER_CASE name")
    why = _bad_expr(value_src, literal=True)
    if why:
        return _refuse(f"the value {value_src!r} {why}")
    data = files[path].encode()
    root = _PARSER.parse(data).root_node
    if name in module_bound_names(root):
        return _refuse(f"'{name}' is already bound in {path}")
    line = f"{name} = {value_src}"
    consts = []
    for st in root.children:
        asg = _assignment(st)
        left = asg.child_by_field_name("left") if asg is not None else None
        if left is not None and left.type == "identifier" and _UPPER.match(_txt(left)):
            consts.append(st)
    imps = [c for c in root.children if c.type in _IMPORTS]
    doc = None
    if root.children:
        first = root.children[0]
        if first.type == "expression_statement" and first.children and first.children[0].type == "string":
            doc = first
    if consts:
        e = _line_end(data, consts[-1].end_byte)
        sep = "\n"
    elif imps or doc is not None:
        e = _line_end(data, (imps[-1] if imps else doc).end_byte)  # type: ignore[union-attr]
        sep = "\n\n"
    else:
        rest = data.decode().lstrip("\n")
        text = line + "\n" + ("\n" + rest if rest else "")
        if not _valid(text, path):
            return _refuse(f"add_setting produced invalid code in {path}")
        return RenameResult(True, {path: text}, 1)
    tail = data[e:].decode()
    text = data[:e].decode() + sep + line + (tail if tail else "\n")
    if not _valid(text, path):
        return _refuse(f"add_setting produced invalid code in {path}")
    return RenameResult(True, {path: text}, 1)
