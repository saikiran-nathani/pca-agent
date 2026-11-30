"""Model-free data-flow summary of one function or method.

Rule: a name that is only called (`f(...)`) is in "calls", not in "reads"; a name that is read as a value
(including passing `f` without calling it) is in "reads".
"""
from __future__ import annotations

import builtins

import tree_sitter_python as tsp
from tree_sitter import Language, Node, Parser

_P = Parser(Language(tsp.language()))
_BUILTINS = set(dir(builtins))


def _t(n: Node) -> str:
    return n.text.decode()


def _walk(n: Node):
    yield n
    for c in n.children:
        yield from _walk(c)


def _first_func(root: Node) -> Node | None:
    for n in _walk(root):
        if n.type == "function_definition":
            return n
    return None


def _own(body: Node):
    """Nodes of the body, not descending into nested function or class definitions (their names still bind)."""
    stack = [body]
    while stack:
        n = stack.pop()
        yield n
        if n.type in ("function_definition", "class_definition", "lambda") and n is not body:
            continue
        stack.extend(reversed(n.children))


def _target_names(t: Node) -> list[str]:
    if t.type == "identifier":
        return [_t(t)]
    if t.type in ("pattern_list", "tuple_pattern", "list_pattern", "list_splat_pattern", "parenthesized_expression"):
        return [x for c in t.children for x in _target_names(c)]
    return []


def _params(fn: Node) -> list[str]:
    ps = fn.child_by_field_name("parameters")
    out: list[str] = []
    if ps is None:
        return out
    for c in ps.children:
        name = None
        if c.type == "identifier":
            name = _t(c)
        elif c.type in ("default_parameter", "typed_parameter", "typed_default_parameter"):
            ident = c.child_by_field_name("name") or next((x for x in c.children if x.type in (
                "identifier", "list_splat_pattern", "dictionary_splat_pattern")), None)
            if ident is not None:
                name = _t(ident).lstrip("*")
        elif c.type in ("list_splat_pattern", "dictionary_splat_pattern"):
            name = _t(c).lstrip("*")
        if name and name not in ("self", "cls"):
            out.append(name)
    return out


def summary(code: str) -> dict:
    tree = _P.parse(code.encode())
    fn = _first_func(tree.root_node)
    if fn is None:
        return {}
    params = _params(fn)
    body = fn.child_by_field_name("body")
    assigned: set[str] = set()
    loads: list[Node] = []
    glob: set[str] = set()
    attr_r: set[str] = set()
    attr_w: set[str] = set()
    calls: set[str] = set()
    call_funcs: set[int] = set()
    raises: set[str] = set()
    returns = 0
    attr_objs: set[int] = set()
    write_attrs: set[int] = set()

    def bind(t: Node | None):
        if t is not None:
            assigned.update(_target_names(t))

    def attr_target(t: Node):
        if t.type == "attribute":
            write_attrs.add(t.id)
            obj = t.child_by_field_name("object")
            if obj is not None and obj.type == "identifier":
                attr_w.add(f"{_t(obj)}.{_t(t.child_by_field_name('attribute'))}")
        elif t.type in ("pattern_list", "tuple_pattern", "list_pattern"):
            for c in t.children:
                attr_target(c)

    for n in _own(body):
        k = n.type
        if k in ("function_definition", "class_definition") and n is not body:
            nm = n.child_by_field_name("name")
            if nm is not None:
                assigned.add(_t(nm))
        elif k in ("assignment", "augmented_assignment"):
            left = n.child_by_field_name("left")
            if left is not None:
                bind(left)
                attr_target(left)
        elif k in ("for_statement", "for_in_clause"):
            left = n.child_by_field_name("left")
            bind(left)
            if left is not None:
                attr_target(left)
        elif k == "as_pattern":
            al = n.child_by_field_name("alias") or next((c for c in n.children if c.type == "as_pattern_target"), None)
            if al is not None:
                assigned.update(_target_names(al.children[0]) if al.type == "as_pattern_target" else _target_names(al))
        elif k == "named_expression":
            bind(n.child_by_field_name("name"))
        elif k in ("global_statement", "nonlocal_statement"):
            glob.update(_t(c) for c in n.children if c.type == "identifier")
        elif k == "return_statement":
            if any(c.type != "return" for c in n.children):
                returns += 1
        elif k == "raise_statement":
            exc = next((c for c in n.children if c.type not in ("raise", "from")), None)
            if exc is not None:
                if exc.type == "call":
                    exc = exc.child_by_field_name("function")
                if exc is not None and exc.type in ("identifier", "attribute"):
                    raises.add(_t(exc))
        elif k == "call":
            f = n.child_by_field_name("function")
            if f is not None and f.type in ("identifier", "attribute"):
                if f.type == "identifier" or f.child_by_field_name("object").type == "identifier":
                    calls.add(_t(f))
                call_funcs.add(f.id)
        elif k == "attribute":
            if n.id not in write_attrs:
                obj = n.child_by_field_name("object")
                if obj is not None and obj.type == "identifier":
                    attr_objs.add(obj.id)
                    attr_r.add(f"{_t(obj)}.{_t(n.child_by_field_name('attribute'))}")
        elif k == "identifier":
            loads.append(n)

    # write targets (incl. attribute writes) are not reads of the attribute; the object identifier still is
    skip_ids: set[int] = set()
    for n in _own(body):
        if n.type == "attribute":
            attr = n.child_by_field_name("attribute")
            if attr is not None:
                skip_ids.add(attr.id)
        if n.type in ("function_definition", "class_definition") and n is not body:
            nm = n.child_by_field_name("name")
            if nm is not None:
                skip_ids.add(nm.id)
        if n.type == "keyword_argument":
            nm = n.child_by_field_name("name")
            if nm is not None:
                skip_ids.add(nm.id)
    for n in _own(body):
        if n.type == "global_statement" or n.type == "nonlocal_statement":
            skip_ids.update(c.id for c in n.children if c.type == "identifier")
    store_ids: set[int] = set()
    for n in _own(body):
        if n.type in ("assignment", "augmented_assignment", "for_statement", "for_in_clause"):
            left = n.child_by_field_name("left")
            if left is not None:
                for x in _walk(left):
                    par = x.parent
                    obj_of_attr = par is not None and par.type == "attribute" \
                        and par.child_by_field_name("object") is not None \
                        and par.child_by_field_name("object").id == x.id
                    if x.type == "identifier" and not obj_of_attr:
                        store_ids.add(x.id)
        elif n.type == "as_pattern":
            for x in _walk(n):
                if x.type == "identifier" and x.parent is not None and x.parent.type == "as_pattern_target":
                    store_ids.add(x.id)
        elif n.type == "named_expression":
            nm = n.child_by_field_name("name")
            if nm is not None:
                store_ids.add(nm.id)
    reads: set[str] = set()
    local = assigned - glob
    for n in loads:
        if n.id in skip_ids or n.id in store_ids or n.id in call_funcs:
            continue
        nm = _t(n)
        if nm in params or nm in local or nm in _BUILTINS or nm in ("self", "cls"):
            continue
        reads.add(nm)
    return {
        "params": params,
        "reads": sorted(reads),
        "writes": sorted(glob & assigned),
        "attributes_read": sorted(attr_r),
        "attributes_written": sorted(attr_w),
        "calls": sorted(calls),
        "returns": returns,
        "raises": sorted(raises),
    }
