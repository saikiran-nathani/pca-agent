"""The task graph (PLAN 4.6): a task's nodes, why each is there, and the order they may run in.

A plan is shown before it runs -- every node, the evidence that put it there, what it waits for --
so a long run can go unattended once it is approved. Order comes from two kinds of edge:

* **declared** dependencies, such as "a callee before its callers";
* one **implicit** rule: nodes that edit the same file run one after another, in plan order, so
  two steps running in parallel never write the same file.

A cycle is refused when the plan is built, never discovered half-way through a run.
"""

from __future__ import annotations

import graphlib
import itertools
from dataclasses import asdict, dataclass, field

KINDS = ("edit", "pure", "check")


@dataclass(frozen=True)
class Node:
    id: str
    kind: str  # edit | pure | check
    path: str = ""  # the file it edits; "" for a check
    symbol: str = ""  # the site: "parse", "Parser.parse", "<module>", "<imports>"
    start: int = 0  # 1-based lines of the site in the file as it was when planned
    end: int = 0
    why: str = ""  # the evidence that put it in the plan
    deps: tuple[str, ...] = ()  # nodes that must finish first
    budget: int = 2048  # context tokens for its first attempt
    pure: str = ""  # a pure-code step that solves it with zero tokens, e.g. "rename:old:new"

    def to_dict(self) -> dict:
        d = asdict(self)
        d["deps"] = list(self.deps)
        return d

    @classmethod
    def from_dict(cls, d: dict) -> Node:
        return cls(**{**d, "deps": tuple(d.get("deps", ()))})


@dataclass
class Plan:
    task: dict  # what the plan is for: {"kind": "fix", "selector": [...]} and the like
    nodes: list[Node]
    questions: list[str] = field(default_factory=list)  # for the user, before anything runs

    def __post_init__(self) -> None:
        ids = [n.id for n in self.nodes]
        if len(set(ids)) != len(ids):
            raise ValueError(f"duplicate node ids in {ids}")
        bad = [n.id for n in self.nodes if n.kind not in KINDS]
        if bad:
            raise ValueError(f"unknown node kind on {bad}; known: {KINDS}")
        unknown = sorted({d for n in self.nodes for d in n.deps if d not in set(ids)})
        if unknown:
            raise ValueError(f"unknown dependencies {unknown}")
        self.edges()  # refuse a cycle now, not mid-run

    def node(self, nid: str) -> Node:
        return next(n for n in self.nodes if n.id == nid)

    def position(self) -> dict[str, int]:
        return {n.id: i for i, n in enumerate(self.nodes)}

    def edges(self) -> dict[str, set[str]]:
        """Every node -> the nodes it waits for: declared deps plus the same-file chain."""
        g = {n.id: set(n.deps) for n in self.nodes}
        try:
            graphlib.TopologicalSorter(g).prepare()
        except graphlib.CycleError as e:
            raise ValueError(f"the plan has a dependency cycle: {' -> '.join(e.args[1])}") from None
        # Chain each file's nodes in an order that respects the declared deps (plan order breaks
        # ties), so the added edges can never close a cycle.
        order = self._ordered(g)
        pos = {nid: i for i, nid in enumerate(order)}
        by_file: dict[str, list[str]] = {}
        for n in sorted(self.nodes, key=lambda n: pos[n.id]):
            if n.path:
                by_file.setdefault(n.path, []).append(n.id)
        for chain in by_file.values():
            for a, b in itertools.pairwise(chain):
                g[b].add(a)
        return g

    def _ordered(self, g: dict[str, set[str]]) -> list[str]:
        """Kahn's algorithm, always taking the earliest ready node in plan order: deterministic."""
        pos = self.position()
        waiting = {k: set(v) for k, v in g.items()}
        out: list[str] = []
        while waiting:
            ready = sorted((k for k, v in waiting.items() if not v), key=pos.__getitem__)
            nxt = ready[0]
            out.append(nxt)
            del waiting[nxt]
            for v in waiting.values():
                v.discard(nxt)
        return out

    def order(self) -> list[str]:
        """One valid serial order, deterministic."""
        return self._ordered(self.edges())

    def batches(self) -> list[list[str]]:
        """Groups that may run in parallel: everything in a batch waits only on earlier batches."""
        pos = self.position()
        waiting = {k: set(v) for k, v in self.edges().items()}
        out: list[list[str]] = []
        while waiting:
            ready = sorted((k for k, v in waiting.items() if not v), key=pos.__getitem__)
            out.append(ready)
            for k in ready:
                del waiting[k]
            for v in waiting.values():
                v.difference_update(ready)
        return out

    def to_dict(self) -> dict:
        return {"task": self.task, "nodes": [n.to_dict() for n in self.nodes], "questions": list(self.questions)}

    @classmethod
    def from_dict(cls, d: dict) -> Plan:
        return cls(dict(d["task"]), [Node.from_dict(n) for n in d["nodes"]], list(d.get("questions", [])))

    def render(self) -> str:
        """The plan as the user approves it: one line per node, in the order it will run."""
        edges = self.edges()
        lines = [f"PLAN for {self.task.get('kind', 'task')}: {len(self.nodes)} node(s)"]
        for nid in self.order():
            n = self.node(nid)
            where = f"{n.path}:{n.start}-{n.end} {n.symbol}" if n.path else "(whole task)"
            waits = f"  after {', '.join(sorted(edges[nid]))}" if edges[nid] else ""
            pure = f"  [pure: {n.pure}]" if n.pure else ""
            lines.append(f"  {n.id} {n.kind:5} {where}  -- {n.why}{waits}{pure}")
        lines += [f"  QUESTION: {q}" for q in self.questions]
        return "\n".join(lines)
