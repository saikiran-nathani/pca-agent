"""move_symbol: move a module-level function or class to another file, or refuse."""

from __future__ import annotations

from tree_sitter import Node

from pca.pure.rename import _PARSER, RenameResult, _txt, _walk, module_name

_IMPORTS = ("import_statement", "import_from_statement", "future_import_statement")


def _refuse(msg: str) -> RenameResult:
    return RenameResult(False, {}, 0, msg)


def _unwrap(ch: Node) -> Node | None:
    return ch.child_by_field_name("definition") if ch.type == "decorated_definition" else ch


def _import_names(n: Node) -> set[str]:
    out: set[str] = set()
    for nm in n.children_by_field_name("name"):
        if nm.type == "aliased_import":
            al = nm.child_by_field_name("alias")
            if al is not None:
                out.add(_txt(al))
        elif nm.type == "dotted_name":
            out.add(_txt(nm) if n.type == "import_from_statement" else _txt(nm).split(".")[0])
    return out


def _bindings(root: Node) -> tuple[dict[str, Node], set[str]]:
    """(import-bound name -> its statement, other module-level bound names)."""
    imports: dict[str, Node] = {}
    others: set[str] = set()
    for ch in root.children:
        if ch.type in _IMPORTS:
            for nm in _import_names(ch):
                imports[nm] = ch
            continue
        d = _unwrap(ch)
        if d is not None and d.type in ("function_definition", "class_definition"):
            others.add(_txt(d.child_by_field_name("name")))
        elif ch.type == "expression_statement":
            for asg in ch.children:
                if asg.type == "assignment":
                    left = asg.child_by_field_name("left")
                    if left is not None:
                        others |= {_txt(n) for n in _walk(left) if n.type == "identifier"}
    return imports, others


_COMPOUND = ("if_statement", "try_statement", "with_statement", "for_statement", "while_statement",
             "match_statement")


def _conditional_names(root: Node) -> set[str]:
    """Names bound inside module-level if/try/with/for/while (not inside defs or classes)."""
    out: set[str] = set()

    def visit(n: Node) -> None:
        if n.type in _IMPORTS:
            out.update(_import_names(n))
        elif n.type in ("function_definition", "class_definition"):
            out.add(_txt(n.child_by_field_name("name")))
            return
        elif n.type in ("assignment", "augmented_assignment", "for_statement", "as_pattern_target"):
            left = n.child_by_field_name("left")
            if left is not None:
                out.update(_txt(i) for i in _walk(left) if i.type == "identifier")
        elif n.type == "as_pattern":
            for c in n.children:
                if c.type == "as_pattern_target":
                    out.update(_txt(i) for i in _walk(c) if i.type == "identifier")
        for c in n.children:
            visit(c)

    for ch in root.children:
        if ch.type in _COMPOUND:
            visit(ch)
    return out


def _imports_module(root: Node, mod: str) -> bool:
    for n in _walk(root):
        if n.type == "import_statement":
            for nm in n.children_by_field_name("name"):
                full = _txt(nm.child_by_field_name("name") if nm.type == "aliased_import" else nm)
                if full == mod or full.startswith(mod + "."):
                    return True
        elif n.type == "import_from_statement":
            m = n.child_by_field_name("module_name")
            base = _txt(m) if m is not None else ""
            if base == mod or base.startswith(mod + "."):
                return True
            for nm in n.children_by_field_name("name"):
                nt = _txt(nm.child_by_field_name("name") if nm.type == "aliased_import" else nm)
                if f"{base}.{nt}" == mod:
                    return True
    return False


def module_bound_names(root: Node) -> set[str]:
    imports, others = _bindings(root)
    return set(imports) | others


def _excluded(n: Node) -> bool:
    p = n.parent
    if p is None:
        return False
    if p.type == "attribute":
        a = p.child_by_field_name("attribute")
        return a is not None and a.start_byte == n.start_byte
    if p.type == "keyword_argument":
        a = p.child_by_field_name("name")
        return a is not None and a.start_byte == n.start_byte
    return False


def _valid(text: str, path: str) -> bool:
    if _PARSER.parse(text.encode()).root_node.has_error:
        return False
    try:
        compile(text, path, "exec")
    except (SyntaxError, ValueError):
        return False
    return True


def _insert_import(text: str, stmt: str) -> str:
    data = text.encode()
    root = _PARSER.parse(data).root_node
    imps = [c for c in root.children if c.type in _IMPORTS]
    anchor = imps[-1] if imps else None
    if anchor is None and root.children:
        first = root.children[0]
        if first.type == "expression_statement" and first.children and first.children[0].type == "string":
            anchor = first
    if anchor is not None:
        e = anchor.end_byte
        nl = data.find(b"\n", e)
        e = len(data) if nl == -1 else nl
        sep = "\n" if imps else "\n\n"
        tail = data[e:].decode()
        return data[:e].decode() + sep + stmt + (tail if tail else "\n")
    rest = text.lstrip("\n")
    return stmt + "\n" + (("\n\n" + rest) if rest else "")


def move_symbol(files: dict[str, str], name: str, src: str, dst: str) -> RenameResult:
    if src == dst:
        return _refuse("src and dst are the same file")
    if src not in files:
        return _refuse(f"no file '{src}'")
    data = files[src].encode()
    root = _PARSER.parse(data).root_node
    target: Node | None = None
    for ch in root.children:
        d = _unwrap(ch)
        if d is not None and d.type in ("function_definition", "class_definition") \
                and _txt(d.child_by_field_name("name")) == name:
            target = ch
            break
    if target is None:
        return _refuse(f"no module-level def or class named '{name}' in {src}")

    dst_text = files.get(dst, "")
    dst_root = _PARSER.parse(dst_text.encode()).root_node
    if name in module_bound_names(dst_root):
        return _refuse(f"'{name}' is already bound in {dst}")

    imports, others = _bindings(root)
    used = {_txt(n) for n in _walk(target) if n.type == "identifier" and not _excluded(n)}
    used.discard(name)
    for u in sorted(used & others):
        return _refuse(f"'{name}' uses '{u}', defined in {src}; move it too or by hand")
    for u in sorted(used & _conditional_names(root)):
        return _refuse(f"'{u}' is bound conditionally in {src}; move by hand")
    if _imports_module(dst_root, module_name(src)):
        return _refuse(f"{dst} imports {module_name(src)}: moving '{name}' would make a circular import")
    dst_imports, dst_others = _bindings(dst_root)
    dst_cond = _conditional_names(dst_root)
    for u in sorted(used & set(imports)):
        same = u in dst_imports and u not in dst_others and u not in dst_cond \
            and _txt(dst_imports[u]) == _txt(imports[u])
        if (u in dst_imports or u in dst_others or u in dst_cond) and not same:
            return _refuse(f"'{name}' uses '{u}', which {dst} binds to something else")

    # the span: comment lines directly above, then decorators and the definition
    start = target
    prev = target.prev_sibling
    line = target.start_point[0]
    while prev is not None and prev.type == "comment" and prev.start_point[1] == 0 and prev.end_point[0] == line - 1:
        start = prev
        line = prev.start_point[0]
        prev = prev.prev_sibling
    block = data[start.start_byte:target.end_byte].decode()

    stmts: list[Node] = []
    for u in sorted(used & set(imports)):
        st = imports[u]
        if st not in stmts:
            stmts.append(st)
    new_dst = dst_text
    have = {ln.strip() for ln in dst_text.splitlines()}
    for st in stmts:
        s_txt = _txt(st)
        if st.type == "import_from_statement":
            mod = st.child_by_field_name("module_name")
            if mod is not None and mod.type == "relative_import" and src.rpartition("/")[0] != dst.rpartition("/")[0]:
                return _refuse(f"'{name}' needs a relative import ({s_txt}); move it by hand")
        if s_txt in have:
            continue
        new_dst = _insert_import(new_dst, s_txt)
        have.add(s_txt)
    new_dst = (new_dst.rstrip("\n") + "\n\n\n" if new_dst.strip() else "") + block + "\n"

    before = data[:start.start_byte].decode()
    after = data[target.end_byte:].decode().lstrip("\n")
    new_src = before.rstrip("\n") + ("\n\n\n" if before.strip() and after.strip() else "\n" if before.strip() else "") + after
    if not before.strip():
        new_src = after
    new_src = _insert_import(new_src if new_src.strip() else "", f"from {module_name(dst)} import {name}")
    for p, t in ((src, new_src), (dst, new_dst)):
        if not _valid(t, p):
            return _refuse(f"move produced invalid code in {p}")
    return RenameResult(True, {src: new_src, dst: new_dst}, 1)
