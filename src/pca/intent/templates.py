"""Templates: a resolved requirement becomes a plan whose pure nodes spend zero model tokens."""

from __future__ import annotations

import re
from collections.abc import Callable

from pca.intent.resolve import Resolution
from pca.plan.graph import Node, Plan
from pca.plan.run import StepInput, StepResult
from pca.pure import add_field, add_setting, move_symbol, rename_symbol  # noqa: F401

_NEEDS = {
    "rename-or-move": ("what", ("new_name",)),
    "add-field": ("entity", ("field", "type")),
    "config-flag": ("where", ("name", "default")),
}


def _pick(res: Resolution, slot: str):
    for p in res.picks:
        if p.slot == slot:
            return p, None
    return None, f"no symbol was picked for '{slot}'"


def plan_requirement(res: Resolution, files: dict[str, str]) -> tuple[Plan | None, list[str]]:
    typ = res.frame.type
    slots = res.frame.slots
    if typ not in _NEEDS:
        return None, [f"no template for {typ}: give PCA a failing test and use `pca fix`"]
    pick_slot, plain = _NEEDS[typ]
    for s in plain:
        if not slots.get(s):
            return None, [f"required slot '{s}' is missing"]
    pick, why = _pick(res, pick_slot)
    if pick is None:
        return None, [why]
    if pick.ask or pick.choice is None:
        return None, [f"'{pick_slot}' is not settled: {pick.phrase!r} needs an answer"]
    sym = pick.choice
    if typ == "rename-or-move":
        new = slots["new_name"]
        if not new.isidentifier():
            return None, [f"'{new}' is not a Python identifier; a move needs a destination module the slots do not carry"]
        pure, why_ = f"rename:{sym.short}:{new}:{sym.path}", "rename"
    elif typ == "add-field":
        pure = f"add_field:{sym.path}:{sym.short}:{slots['field']}:{slots['type']}:{slots.get('existing_value') or 'None'}"
        why_ = "add field"
    else:
        name = re.sub(r"[^0-9A-Za-z]", "_", slots["name"]).upper()
        pure, why_ = f"add_setting:{sym.path}:{name}:{slots['default']}", "add setting"
    node = Node("p01", "pure", path=sym.path, symbol=sym.name, start=sym.start, end=sym.end, why=why_, pure=pure)
    check = Node("check", "check", why="the project's tests give the same results as before", deps=("p01",))
    task = {"kind": "requirement", "type": typ, "slots": dict(slots)}
    return Plan(task, [node, check]), []


def _run_pure(spec: str, files: dict[str, str]):
    kind = spec.split(":", 1)[0]
    if kind == "rename":
        _, old, new, path = spec.split(":", 3)
        return kind, rename_symbol(files, old, new, defined_in=path)
    if kind == "add_field":
        _, path, cls, field, typ, default = spec.split(":", 5)
        return kind, add_field(files, path, cls, field, typ, default)
    if kind == "add_setting":
        _, path, name, value = spec.split(":", 3)
        return kind, add_setting(files, path, name, value)
    return kind, None


def pure_step(
    run_suite: Callable[[dict[str, str]], tuple[set[str], set[str]]], repo_files: dict[str, str]
) -> Callable[[StepInput], StepResult]:
    cache: dict[str, tuple[set[str], set[str]]] = {}

    def step(inp: StepInput) -> StepResult:
        merged = {**repo_files, **inp.files}
        for node in inp.nodes:
            if node.kind == "pure":
                try:
                    kind, r = _run_pure(node.pure, merged)
                except ValueError as e:
                    return StepResult(False, {}, 0, f"bad pure spec {node.pure!r}: {e}")
                if r is None:
                    return StepResult(False, {}, 0, f"no pure function {kind!r}")
                if not r.ok:
                    return StepResult(False, {}, 0, r.refused)
                return StepResult(True, r.files, 0, f"pure {kind}: {r.sites} site(s)")
            if node.kind == "check":
                if "base" not in cache:
                    cache["base"] = run_suite(repo_files)
                after = run_suite(merged)
                if after == cache["base"]:
                    return StepResult(True, {}, 0, "same test results as before")
                diff: list[str] = []
                for a, b in zip(after, cache["base"], strict=True):
                    diff.extend(sorted(a ^ b))
                return StepResult(False, {}, 0, "test results changed: " + ", ".join(diff[:6]))
            return StepResult(False, {}, 0, f"no step for node kind {node.kind}")
        return StepResult(False, {}, 0, "no step for node kind (empty step)")

    return step


def zero_token_share(steps: list[tuple[str, int]]) -> float | None:
    if not steps:
        return None
    return sum(1 for _, t in steps if t == 0) / len(steps)
