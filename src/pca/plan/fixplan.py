"""Planning a fix (PLAN 4.6): failing tests -> the code sites that may need to change, as nodes.

Model-free, from evidence the repository already holds:

1. **Traceback frames** in non-test code, innermost first: where the failure happened.
2. **What the failing test calls** -- the names on its failing line first, then the rest of its
   body -- resolved to their definitions (at most 3 per name; more is a guess, so it is skipped).
3. **Import errors**: the module a missing name was expected in (its import block and module code).

Each site is a node. A node whose code calls another node's code waits for it ("a callee before
its callers"), so a changed signature is fixed where it is defined before the places that use it.
The plan ends with one `check` node that waits for everything: the failing tests and the suite.

**Site recall** -- the share of a real fix's edit sites that become nodes -- scores this planner on
the labelled set (`pca eval sites`).
"""

from __future__ import annotations

from pca.context.spans import (
    MAX_DEFS_PER_NAME,
    Index,
    Span,
    _failing_line_calls,
    _import_error_targets,
    frames,
    span_for_nodeid,
)
from pca.plan.graph import Node, Plan
from pca.sandbox.verify import TEST_PATH

MAX_NODES = 6


def smallest_span(idx: Index, path: str, line: int) -> Span | None:
    """The innermost span of any kind covering `line`: method, function, class head, imports, module code."""
    best = None
    for s in idx.by_path.get(path, []):
        if s.start <= line <= s.end and (best is None or s.end - s.start < best.end - best.start):
            best = s
    return best


def _defs(idx: Index, name: str) -> list[Span]:
    found = [s for s in idx.by_name.get(name, []) if not TEST_PATH.search(s.path)
             and s.kind in ("function", "method", "class")]
    return found if len(found) <= MAX_DEFS_PER_NAME else []


def sites(idx: Index, *, nodeid: str, traceback: str) -> list[tuple[Span, str]]:
    """Candidate edit sites in evidence order, each with the reason it is there."""
    out: list[tuple[Span, str]] = []
    seen: set[tuple[str, int]] = set()

    def add(s: Span | None, why: str) -> None:
        if s is not None and s.key not in seen and not TEST_PATH.search(s.path):
            seen.add(s.key)
            out.append((s, why))

    fr = frames(traceback, idx.root)
    for path, line in reversed(fr):  # innermost first
        if not TEST_PATH.search(path):
            add(smallest_span(idx, path, line), "traceback frame")
    test_lines = [(p, ln) for p, ln in fr if TEST_PATH.search(p)]
    called: list[str] = []
    for path, line in reversed(test_lines):
        called += sorted(_failing_line_calls(idx, path, line) - set(called))
    test = span_for_nodeid(idx, nodeid) if nodeid else None
    if test is not None:
        called += sorted(set(test.calls) - set(called))
    for name in called:
        for s in _defs(idx, name):
            add(s, f"called by the failing test ({name})")
    for path in _import_error_targets(traceback, idx):
        for s in idx.by_path.get(path, []):
            if s.kind in ("imports", "module"):
                add(s, "named in an import error")
    # Weaker evidence, ranked after everything direct: one call further down from the code the
    # failure ran through (a helper the failing function uses), then the import block and module
    # code of every file already in the plan (a fix that calls something new needs an import).
    direct = list(out)
    for s, _ in direct:
        for name in sorted(s.calls):
            for d in _defs(idx, name):
                add(d, f"called by {s.name}")
    for path in dict.fromkeys(s.path for s, _ in direct):
        for s in idx.by_path.get(path, []):
            if s.kind in ("imports", "module"):
                add(s, "module code of a file in the plan")
    return out


def _reaches(edges: dict[str, set[str]], a: str, b: str) -> bool:
    """Does `a` already wait on `b`, directly or through others?"""
    stack, seen = [a], set()
    while stack:
        x = stack.pop()
        if x == b:
            return True
        if x not in seen:
            seen.add(x)
            stack.extend(edges.get(x, ()))
    return False


def plan_fix(idx: Index, *, selector: list[str], nodeid: str = "", traceback: str = "",
             max_nodes: int = MAX_NODES, budget: int = 2048) -> Plan:
    found = sites(idx, nodeid=nodeid, traceback=traceback)
    questions = []
    if not found:
        questions.append("No code site could be found from the failure: which function should change?")
    if len(found) > max_nodes:
        questions.append(f"{len(found) - max_nodes} more possible site(s) were left out of the plan; "
                         f"the run widens to them only if these do not fix it.")
    found = found[:max_nodes]
    ids = [f"n{i:02d}" for i in range(1, len(found) + 1)]
    deps: dict[str, set[str]] = {nid: set() for nid in ids}
    short = {nid: s.short for nid, (s, _) in zip(ids, found, strict=True)}
    # A caller waits for its callee, unless that would close a cycle (mutual recursion): evidence
    # order decides which edge is kept. Calls are recorded by short name, so a name the caller's own
    # file defines means that file's definition (a module's own definition shadows an import of the
    # same name in Python; TypeScript and Rust refuse the clash): only a name the file does not
    # define can mean a node in another file.
    for a, (sa, _) in zip(ids, found, strict=True):
        own = {t.short for t in idx.by_path.get(sa.path, []) if t.kind in ("function", "method", "class")}
        for b, (sb, _) in zip(ids, found, strict=True):
            if b == a or short[b] not in sa.calls or (short[b] in own and sb.path != sa.path):
                continue
            if not _reaches(deps, b, a):
                deps[a].add(b)
    nodes = [Node(nid, "edit", s.path, s.name, s.start, s.end, why, tuple(sorted(deps[nid])), budget)
             for nid, (s, why) in zip(ids, found, strict=True)]
    nodes.append(Node("check", "check", why="the failing tests pass and the suite does not regress",
                      deps=tuple(ids)))
    return Plan({"kind": "fix", "selector": list(selector), "nodeid": nodeid}, nodes, questions)
