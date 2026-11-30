"""rename_symbol: rename a module-level function or class across a project, or refuse."""

from __future__ import annotations

import keyword
import re
from collections.abc import Iterator
from dataclasses import dataclass

import tree_sitter_python as tsp
from tree_sitter import Language, Node, Parser

_PARSER = Parser(Language(tsp.language()))
_SHADOW_TYPES = {"parameters", "lambda_parameters", "default_parameter", "typed_parameter", "typed_default_parameter"}


@dataclass
class RenameResult:
    ok: bool
    files: dict[str, str]
    sites: int
    refused: str = ""


def module_name(path: str) -> str:
    """'src/humanize/number.py' -> 'humanize.number'; 'pkg/__init__.py' -> 'pkg'; 'a.py' -> 'a'."""
    p = path[:-3] if path.endswith(".py") else path
    if p.startswith("src/"):
        p = p[4:]
    p = p.replace("/", ".")
    if p.endswith(".__init__"):
        p = p[: -len(".__init__")]
    return p


def _refuse(msg: str) -> RenameResult:
    return RenameResult(False, {}, 0, msg)


def _walk(node: Node) -> Iterator[Node]:
    stack = [node]
    while stack:
        n = stack.pop()
        yield n
        stack.extend(reversed(n.children))


def _txt(node: Node | None) -> str:
    return node.text.decode() if node is not None and node.text is not None else ""


def _same(a: Node | None, b: Node) -> bool:
    return a is not None and a.start_byte == b.start_byte and a.end_byte == b.end_byte


def _is_init(path: str) -> bool:
    return path.rsplit("/", 1)[-1] == "__init__.py"


def _defines(root: Node, old: str) -> bool:
    for ch in root.children:
        d = ch.child_by_field_name("definition") if ch.type == "decorated_definition" else ch
        if (
            d is not None
            and d.type in ("function_definition", "class_definition")
            and _txt(d.child_by_field_name("name")) == old
        ):
            return True
    return False


def _resolve_from(node: Node, path: str) -> str | None:
    """Dotted module an import_from_statement names, or None if unresolvable."""
    mod = node.child_by_field_name("module_name")
    if mod is None:
        return None
    if mod.type == "dotted_name":
        return _txt(mod)
    if mod.type == "relative_import":
        prefix = "".join(_txt(c) for c in mod.children if c.type == "import_prefix")
        me = module_name(path)
        pkg = me if _is_init(path) else (me.rsplit(".", 1)[0] if "." in me else "")
        parts = pkg.split(".") if pkg else []
        drop = len(prefix) - 1
        if drop > len(parts):
            return None  # more dots than package depth
        pkg = ".".join(parts[: len(parts) - drop])
        sub = next((_txt(c) for c in mod.children if c.type == "dotted_name"), "")
        if sub:
            return f"{pkg}.{sub}" if pkg else sub
        return pkg
    return None


def _from_imports(root: Node, path: str, sources: set[str], old: str) -> list[tuple[Node, bool]]:
    """(name node, aliased) for each import of `old` from a source module."""
    out: list[tuple[Node, bool]] = []
    for n in _walk(root):
        if n.type != "import_from_statement":
            continue
        if _resolve_from(n, path) not in sources:
            continue
        for nm in n.children_by_field_name("name"):
            if nm.type == "dotted_name" and _txt(nm) == old:
                out.append((nm, False))
            elif nm.type == "aliased_import":
                inner = nm.child_by_field_name("name")
                if inner is not None and _txt(inner) == old:
                    out.append((inner, True))
    return out


def _excluded(n: Node) -> bool:
    p = n.parent
    if p is None:
        return False
    if p.type == "attribute" and _same(p.child_by_field_name("attribute"), n):
        return True
    return p.type == "keyword_argument" and _same(p.child_by_field_name("name"), n)


def _ident_edits(root: Node, old: str) -> set[tuple[int, int]]:
    return {(n.start_byte, n.end_byte) for n in _walk(root) if n.type == "identifier" and _txt(n) == old and not _excluded(n)}


def _module_aliases(root: Node, sources: set[str], path: str) -> set[str]:
    out: set[str] = set()
    for n in _walk(root):
        if n.type == "import_from_statement":
            base = _resolve_from(n, path)
            if base is None:
                continue
            for nm in n.children_by_field_name("name"):
                inner, al = (nm.child_by_field_name("name"), nm.child_by_field_name("alias")) \
                    if nm.type == "aliased_import" else (nm, None)
                if inner is None or inner.type != "dotted_name":
                    continue
                full = f"{base}.{_txt(inner)}" if base else _txt(inner)
                if full in sources:
                    out.add(_txt(al) if al is not None else _txt(inner))
            continue
        if n.type != "import_statement":
            continue
        for c in n.children:
            if c.type == "dotted_name":
                # `import a.b.c` binds `a`, so `a.<anything>` resolves at runtime: follow chains from `a`.
                imported = shown = _txt(c).split(".")[0]
            elif c.type == "aliased_import":
                nm, al = c.child_by_field_name("name"), c.child_by_field_name("alias")
                if nm is None or al is None:
                    continue
                imported, shown = _txt(nm), _txt(al)
            else:
                continue
            # `import pkg` (or `import pkg as p`) reaches every module under it as an attribute chain:
            # `pkg.core.old()` names pkg.core's old just as `import pkg.core` would. humanize's tests call
            # `humanize.i18n.activate(...)` after `import humanize` (found by `pca eval pure`, results/14).
            for src_mod in sources:
                if src_mod == imported:
                    out.add(shown)
                elif src_mod.startswith(imported + "."):
                    out.add(shown + src_mod[len(imported):])
    out |= {name for name, _ in _dynamic_imports(root, sources)}
    return out


_MODULE_FETCHERS = ("import_module", "importlib.import_module", "__import__")


def _fetches_module(string: Node) -> bool:
    """Is this string the module argument of import_module/__import__, or a sys.modules[...] key?"""
    p = string.parent
    if p is not None and p.type == "argument_list" and p.parent is not None and p.parent.type == "call":
        fn = _txt(p.parent.child_by_field_name("function"))
        return fn in _MODULE_FETCHERS or fn.endswith("modules.get")
    if p is not None and p.type == "subscript":
        return _txt(p.child_by_field_name("value")).endswith("modules")
    return False


def _dynamic_imports(root: Node, sources: set[str]) -> list[tuple[str, Node]]:
    """`name = importlib.import_module("<a source module>")` (or `import_module(...)`): (name, the string node).
    humanize's tests bind a module this way and call `i18n.activate(...)` through it (results/14)."""
    out = []
    for n in _walk(root):
        if n.type != "assignment":
            continue
        left, right = n.child_by_field_name("left"), n.child_by_field_name("right")
        if left is None or right is None or left.type != "identifier" or right.type != "call":
            continue
        fn, args = right.child_by_field_name("function"), right.child_by_field_name("arguments")
        if fn is None or args is None or _txt(fn) not in ("importlib.import_module", "import_module"):
            continue
        first = next((a for a in args.named_children if a.type != "comment"), None)
        if first is not None and first.type == "string":
            content = "".join(_txt(c) for c in first.children if c.type == "string_content")
            if content in sources:
                out.append((_txt(left), first))
    return out


def _attr_edits(root: Node, objects: set[str], old: str) -> set[tuple[int, int]]:
    out: set[tuple[int, int]] = set()
    for n in _walk(root):
        if n.type != "attribute":
            continue
        a = n.child_by_field_name("attribute")
        if a is not None and _txt(a) == old and _txt(n.child_by_field_name("object")) in objects:
            out.add((a.start_byte, a.end_byte))
    return out


def _all_edits(root: Node, old: str) -> set[tuple[int, int]]:
    out: set[tuple[int, int]] = set()
    for st in root.children:
        if st.type != "expression_statement":
            continue
        for asg in st.children:
            if asg.type != "assignment":
                continue
            left, right = asg.child_by_field_name("left"), asg.child_by_field_name("right")
            if left is None or right is None or left.type != "identifier" or _txt(left) != "__all__":
                continue
            if right.type not in ("list", "tuple"):
                continue
            for el in right.children:
                if el.type != "string":
                    continue
                for sc in el.children:
                    if sc.type == "string_content" and _txt(sc) == old:
                        out.add((sc.start_byte, sc.end_byte))
    return out


def _enclosing(n: Node) -> str | None:
    """The nearest enclosing scope of `n`: "function_definition", "class_definition", or None (module)."""
    q = n.parent
    while q is not None:
        if q.type in ("function_definition", "class_definition"):
            return q.type
        q = q.parent
    return None


def _shadow_line(root: Node, old: str) -> int | None:
    """The first line where `old` names something other than the module-level symbol: a parameter, a
    local variable, a loop variable, a method, a nested def or a class attribute. Renaming such a
    binding is wrong when its uses are attribute accesses (`obj.old()` is never renamed), so the
    rename is refused rather than half-done."""
    for n in _walk(root):
        if n.type != "identifier" or _txt(n) != old:
            continue
        p = n.parent
        while p is not None:
            if p.type in _SHADOW_TYPES:
                return n.start_point[0] + 1
            p = p.parent
        par = n.parent
        if par is None:
            continue
        line = n.start_point[0] + 1
        if par.type in ("function_definition", "class_definition") and _same(par.child_by_field_name("name"), n):
            if _enclosing(par) is not None:  # a method or a nested def/class of the same name
                return line
        elif (par.type in ("assignment", "for_statement", "for_in_clause")
              and _same(par.child_by_field_name("left"), n) and _enclosing(par) is not None):
            return line  # a local, loop or class-attribute binding
    return None


def rename_symbol(files: dict[str, str], old: str, new: str, *, defined_in: str | None = None) -> RenameResult:
    """`files` maps repo-relative paths (forward slashes) to the text of every Python file in the project."""
    if not new.isidentifier():
        return _refuse(f"'{new}' is not a Python identifier")
    if keyword.iskeyword(new):
        return _refuse(f"'{new}' is a Python keyword")
    if old == new:
        return _refuse("old and new names are the same")

    trees = {p: _PARSER.parse(t.encode()) for p, t in files.items()}
    roots = {p: t.root_node for p, t in trees.items()}

    defs = sorted(p for p, r in roots.items() if (defined_in is None or p == defined_in) and _defines(r, old))
    if not defs:
        return _refuse(f"no module-level def or class named '{old}'")
    if len(defs) > 1:
        return _refuse(f"'{old}' is defined in {len(defs)} modules: {', '.join(defs)}; pass defined_in")
    d = defs[0]

    for p in sorted(roots):
        for n in _walk(roots[p]):
            if n.type != "import_from_statement":
                continue
            mod = n.child_by_field_name("module_name")
            if mod is None or mod.type != "relative_import" or _resolve_from(n, p) is not None:
                continue
            names = [_txt(c.child_by_field_name("name")) if c.type == "aliased_import" else _txt(c)
                     for c in n.children_by_field_name("name")]
            if old in names or any(c.type == "wildcard_import" for c in n.children):
                return _refuse(f"{p} has a relative import deeper than its package; rename by hand")

    sources = {module_name(d)}
    grew = True
    while grew:  # a module that re-exports `old` unaliased is itself a source, to a fixed point
        grew = False
        for p in sorted(roots):
            m = module_name(p)
            if m not in sources and any(not al for _, al in _from_imports(roots[p], p, sources, old)):
                sources.add(m)
                grew = True

    for p in sorted(roots):
        for n in _walk(roots[p]):
            if n.type == "import_from_statement" and _resolve_from(n, p) in sources \
                    and any(c.type == "wildcard_import" for c in n.children):
                return _refuse(f"{p} star-imports {_resolve_from(n, p)}; rename by hand")

    edits: dict[str, set[tuple[int, int]]] = {}
    scan: set[str] = {d}  # files subject to the shadowing check
    b_files: set[str] = set()
    edits[d] = _ident_edits(roots[d], old)
    for p in sorted(roots):
        imps = _from_imports(roots[p], p, sources, old)
        if imps:
            b_files.add(p)
            e = edits.setdefault(p, set())
            if any(not al for _, al in imps):
                scan.add(p)
                e |= _ident_edits(roots[p], old)
            else:
                e |= {(n.start_byte, n.end_byte) for n, _ in imps}
    c_files: set[str] = set()
    for p in sorted(roots):
        objs = _module_aliases(roots[p], sources, p)
        if objs:
            ce = _attr_edits(roots[p], objs, old)
            if ce:
                c_files.add(p)
                edits.setdefault(p, set()).update(ce)
    for p in {d} | b_files:
        edits[p] |= _all_edits(roots[p], old)

    # Doctests run with their module's globals, so in the defining module and in a module that imports
    # `old` by name (unaliased), `old` on a >>> or ... line is the symbol itself: rewrite it there.
    # Anywhere else a doctest naming `old` imports it on its own, which cannot be followed: refuse.
    word = re.compile(rb"(?<![.\w])" + re.escape(old.encode()) + rb"(?!\w)")
    prompt = re.compile(rb"^[ \t]*(?:>>>|\.\.\.)[ \t]", re.M)
    globals_of_old = {d} | {p for p in b_files if p in scan}
    for p in sorted(roots):
        for n in _walk(roots[p]):
            if n.type != "string_content":
                continue
            raw = n.text or b""
            for line in re.finditer(rb"[^\n]*", raw):
                if not prompt.match(line.group()) or not word.search(line.group()):
                    continue
                if p not in globals_of_old:
                    return _refuse(f"a doctest at {p}:{n.start_point[0] + 1} uses '{old}'; rename by hand")
                for m in word.finditer(line.group()):
                    a = n.start_byte + line.start() + m.start()
                    edits.setdefault(p, set()).add((a, a + len(old.encode())))

    rewritten = {(p, s_, e_) for p in edits for s_, e_ in edits[p]}
    followed = {p: {node.start_byte for _, node in _dynamic_imports(roots[p], sources)} for p in roots}
    for p in sorted(roots):
        for n in _walk(roots[p]):
            if n.type != "string":
                continue
            content = "".join(_txt(c) for c in n.children if c.type == "string_content")
            # A module's name as a string is dangerous only where it FETCHES the module -- an argument to
            # `import_module` / `__import__`, or a `sys.modules[...]` key -- because attribute reads through what
            # that returns cannot be followed. A name in a set (humanize's `__lazy_modules__`) or a gettext
            # domain (`translation("humanize", ...)`) reads nothing. `m = import_module("m")` is followed.
            if content.startswith(".") and _fetches_module(n) and \
                    module_name(p).split(".")[0] in {m.split(".")[0] for m in sources}:
                return _refuse(f"relative module string '{content}' at {p}:{n.start_point[0] + 1} may reach the "
                               "module dynamically; rename by hand")
            if content in sources and _fetches_module(n) and n.start_byte not in followed.get(p, set()):
                return _refuse(f"string '{content}' at {p}:{n.start_point[0] + 1} names the module dynamically; "
                               "rename by hand")
            if content != old and not content.endswith("." + old):
                continue
            if any((p, c.start_byte, c.end_byte) in rewritten for c in n.children if c.type == "string_content"):
                continue
            return _refuse(f"string '{content}' at {p}:{n.start_point[0] + 1} may refer to '{old}'; rename by hand")

    for p in sorted({d} | b_files | c_files):
        if any(n.type == "identifier" and _txt(n) == new for n in _walk(roots[p])):
            return _refuse(f"'{new}' already exists in {p}")
    for p in sorted(scan):
        line = _shadow_line(roots[p], old)
        if line is not None:
            return _refuse(f"'{old}' is also a local name in {p}:{line}; rename it by hand")

    new_b = new.encode()
    out: dict[str, str] = {}
    sites = 0
    for p in sorted(edits):
        if not edits[p]:
            continue
        data = files[p].encode()
        for s, e in sorted(edits[p], reverse=True):
            data = data[:s] + new_b + data[e:]
        text = data.decode()
        bad = _PARSER.parse(data).root_node.has_error
        if not bad:
            try:
                compile(text, p, "exec")
            except SyntaxError:
                bad = True
        if bad:
            return _refuse(f"rename produced invalid code in {p}")
        out[p] = text
        sites += len(edits[p])
    return RenameResult(True, out, sites)
