"""Fill-in-the-middle benchmark: blank real `return` expressions and score `pca complete`."""

from __future__ import annotations

import random
from dataclasses import dataclass

import tree_sitter_python as tsp
from tree_sitter import Language, Parser

from pca.complete import suggest
from pca.eval import labelled as L
from pca.eval import store
from pca.model.client import OLLAMA_URL, ModelError, OllamaClient
from pca.sandbox.verify import TEST_PATH

_PARSER = Parser(Language(tsp.language()))
_MAX_LEN = 80


@dataclass(frozen=True)
class Hole:
    path: str
    line: int
    col: int
    truth: str


def _file_holes(path: str, text: str) -> list[Hole]:
    lines = text.splitlines()
    out: list[Hole] = []
    stack = [_PARSER.parse(text.encode()).root_node]
    while stack:
        n = stack.pop()
        stack.extend(n.children)
        if n.type != "return_statement" or not n.named_children:
            continue
        expr = n.named_children[0]
        if expr.start_point[0] != expr.end_point[0]:
            continue
        row, col = n.start_point
        if row >= len(lines) or lines[row][:col].strip():
            continue
        truth = (expr.text or b"").decode()
        if not truth or "\n" in truth or len(truth) > _MAX_LEN:
            continue
        out.append(Hole(path, row + 1, expr.start_point[1], truth))
    return out


def holes(files: dict[str, str], *, limit: int = 30, seed: int = 0) -> list[Hole]:
    found: list[Hole] = []
    for path in sorted(files):
        if TEST_PATH.search(path):
            continue
        found.extend(_file_holes(path, files[path]))
    found.sort(key=lambda h: (h.path, h.line))
    if len(found) > limit:
        found = sorted(random.Random(seed).sample(found, limit), key=lambda h: (h.path, h.line))
    return found


def blank(text: str, h: Hole) -> str:
    lines = text.splitlines(keepends=True)
    old = lines[h.line - 1]
    body = old.rstrip("\r\n")
    ending = old[len(body):]
    indent = body[: len(body) - len(body.lstrip())]
    lines[h.line - 1] = indent + "return " + ending
    return "".join(lines)


def judge(text: str, truth: str) -> str:
    if text == "":
        return "quiet"
    return "exact" if " ".join(text.split()) == " ".join(truth.split()) else "wrong"


def score(client, files: dict[str, str], hs: list[Hole], **suggest_kw) -> dict:
    rows = []
    reasons: dict[str, int] = {}
    ms: list[int] = []
    counts = {"exact": 0, "wrong": 0, "quiet": 0}
    for h in hs:
        s = suggest(client, blank(files[h.path], h), h.line, h.col, **suggest_kw)
        outcome = judge(s.text, h.truth)
        counts[outcome] += 1
        ms.append(s.ms)
        if outcome == "quiet":
            reasons[s.quiet] = reasons.get(s.quiet, 0) + 1
        rows.append({"path": h.path, "line": h.line, "truth": h.truth, "got": s.text,
                     "outcome": outcome, "quiet": s.quiet})
    a, b = counts["exact"], counts["wrong"]
    return {
        "holes": len(hs), **counts,
        "precision": round(a / (a + b), 3) if a + b else None,
        "quiet_reasons": reasons,
        "mean_ms": round(sum(ms) / len(ms)) if ms else 0,
        "rows": rows,
    }


def cmd_fim(a, log, make_client=None) -> tuple[dict, int]:
    split = getattr(a, "split", None) or "dev"
    line = bool(getattr(a, "line", False))
    items = L.load_all(split=split)
    if not items:
        return {"error": f"no items in split {split!r}"}, 2
    root = L.default_root()
    repos, seen, missing = [], set(), []
    for item in items:
        if item.repo in seen:
            continue
        seen.add(item.repo)
        repos.append(item)
    client = make_client(a.model) if make_client else OllamaClient(a.model, OLLAMA_URL)
    summaries = []
    for item in repos:
        base = L.checkout_path(item, root)
        if not base.exists():
            missing.append(item.repo)
            continue
        files = {}
        for p in sorted(base.rglob("*.py")):
            try:
                files[p.relative_to(base).as_posix()] = p.read_text(errors="replace")
            except OSError:
                continue
        try:
            res = score(client, files, holes(files, limit=a.limit), stop=["\n"] if line else None)
        except ModelError as e:
            return {"error": f"model unavailable: {e}"}, 2
        res.pop("rows")
        summ = {"model": a.model, "mode": "line" if line else "block", **res}
        store.record("fim", item.id, summ)
        summaries.append({"repo": item.repo, **summ})
    if not summaries:
        return {"error": "no checkout exists", "missing_checkouts": missing}, 2
    return {"split": split, "model": a.model, "repos": summaries, "missing_checkouts": missing}, 0
