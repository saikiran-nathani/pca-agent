"""Aider's repo map against PCA's context at the same budget -- PLAN 3.4's one rival component.

    pca eval aider-map [--split dev] [--budgets 512,1024,2048,4096]

Both sides get the same failure for each labelled item: the failing test's id and its output, the
text the loop's first attempt starts from (`pca eval recall`). PCA builds that attempt's context.
Aider builds its repo map as it does when that text is pasted into its chat: the files and
identifiers the text mentions, by Aider 0.86.2's own rules (`file_mentions`, `ident_mentions`),
nothing added to the chat, every tracked file a candidate. Both fit the same budget, counted the
same way: Aider is handed PCA's token counter (`aider_runner.py`).

Three questions over the fix's code hunks (results/12's required lines):

    line recall        every required line is shown -- `pca eval recall`'s own metric. PCA's lines
                       must also be editable (an unwindowed span); Aider's map is read-only and its
                       lines count anyway, which favours Aider
    definition recall  the def or class line around each hunk is shown, so the model knows which
                       function to open (hunks outside any function or class are left out)
    file recall        every changed file appears (new files are left out: neither side can show one)

Model-free. Aider runs from its own venv (PCA_AIDER_PYTHON, default ~/.cache/pca/aider-venv), on a
copy of each checkout so its tags cache never lands in one, with the network denied by macOS
`sandbox-exec` wherever that exists.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

from pca.eval import labelled as L

AIDER_PYTHON = Path(os.environ.get("PCA_AIDER_PYTHON",
                                   str(Path.home() / ".cache/pca/aider-venv/bin/python")))
RUNNER = Path(__file__).with_name("aider_runner.py")
SANDBOX_EXEC = Path("/usr/bin/sandbox-exec")
NO_NETWORK = "(version 1)(allow default)(deny network*)"
MAP_ROW_CHARS = 100  # Aider cuts every map row to this many characters
_DEF = re.compile(r"\s*(?:async\s+def|def|class)\b")


def ident_mentions(text: str) -> set[str]:
    """Aider 0.86.2 `Coder.get_ident_mentions`: every run of word characters."""
    return set(re.split(r"\W+", text))


def file_mentions(text: str, rel_files: list[str]) -> set[str]:
    """Aider 0.86.2 `Coder.get_file_mentions` with no file in the chat: a word equal to a file's
    path, or to a basename that is unique and looks like a file name (it has a '.', '_' or '-').
    So pytest's `tests/test_time.py:141:` mentions nothing: the `:141` stays on the word."""
    words = {w.rstrip(",.!;:?") for w in text.split()}
    words = {w.strip("\"'`*_") for w in words}
    norm = {w.replace("\\", "/") for w in words}
    found: set[str] = set()
    by_base: dict[str, list[str]] = {}
    for rel in rel_files:
        if rel.replace("\\", "/") in norm:
            found.add(rel)
        base = os.path.basename(rel)
        if any(c in base for c in "/\\._-"):
            by_base.setdefault(base, []).append(rel)
    for base, rels in by_base.items():
        if len(rels) == 1 and base in words:
            found.add(rels[0])
    return found


def _matches(row: str, line: str) -> bool:
    if line.rstrip() == row.rstrip():
        return True
    return len("│" + row) >= MAP_ROW_CHARS and line.startswith(row)


def parse_map(text: str, root: Path) -> tuple[set[str], dict[str, set[int]]]:
    """(the files the map names, the original line numbers it shows in each).

    The map prints a file as `path:` followed by `│<line>` rows and `⋮` gaps, and a file with no
    definitions as a bare `path`. Rows are matched back to the file in order: a row right after
    another row must be the next line, and a row after a gap may be any later line."""
    files: set[str] = set()
    shown: dict[str, set[int]] = {}
    current: str | None = None
    lines: list[str] = []
    pos, after_gap = 0, True
    for row in text.split("\n"):
        if not row.strip():
            continue
        if row.startswith("⋮"):
            after_gap = True
            continue
        if row.startswith("│"):
            if current is None:
                continue
            code = row[1:]
            if not after_gap and pos < len(lines) and _matches(code, lines[pos]):
                j = pos
            else:
                j = next((k for k in range(pos, len(lines)) if _matches(code, lines[k])), -1)
            if j >= 0:
                shown.setdefault(current, set()).add(j + 1)
                pos = j + 1
            after_gap = False
            continue
        current = row[:-1] if row.endswith(":") else row
        files.add(current)
        f = root / current
        lines = f.read_text(encoding="utf-8", errors="replace").split("\n") if f.is_file() else []
        pos, after_gap = 0, True
    return files, shown


def enclosing_def(idx, path: str, line: int) -> int | None:
    """The def or class line of the smallest function, method or class span around `line`."""
    around = [s for s in idx.by_path.get(path, []) if s.kind != "imports" and s.start <= line <= s.end]
    if not around:
        return None
    span = min(around, key=lambda s: s.end - s.start)
    for i, text in enumerate(span.text.split("\n")):
        if _DEF.match(text):
            return span.start + i
    return span.start


def pca_shown(ctx) -> dict[str, set[int]]:
    """Every line PCA's context shows, windows included: a window shows its lines, if read-only."""
    out: dict[str, set[int]] = {}
    for c in ctx.chosen:
        out.setdefault(c.span.path, set()).update(range(c.start, c.end + 1))
    return out


def failure_text(item: L.Item, checkout: str | Path) -> str:
    """What both sides start from: the failing test's id and the failure output."""
    from pca.agent.loop import nodeid_from_junit
    fails = item.baseline_failures
    nodeid = nodeid_from_junit(fails[0]["test"], str(checkout)) if fails else ""
    return "\n".join([nodeid, *(f["text"] for f in fails)])


def run_aider(root: Path, budget: int, other_files: list[str], fnames: set[str],
              idents: set[str]) -> dict:
    req = {"root": str(root), "budget": budget, "other_files": other_files,
           "mentioned_fnames": sorted(fnames), "mentioned_idents": sorted(idents)}
    cmd = [str(AIDER_PYTHON), "-I", str(RUNNER)]
    denied = SANDBOX_EXEC.exists()
    if denied:
        cmd = [str(SANDBOX_EXEC), "-p", NO_NETWORK, *cmd]
    p = subprocess.run(cmd, input=json.dumps(req), capture_output=True, text=True, timeout=600)
    if p.returncode != 0:
        raise RuntimeError(f"Aider's repo map failed (exit {p.returncode}): {p.stderr[-500:]}")
    return {**json.loads(p.stdout), "network_denied": denied}


def _probe(h: L.Hunk, doc: set[int]) -> int:
    deleted, inserts = h.required(doc)
    return (deleted or [k + 1 for k in inserts] or [h.old_start])[0]


def score_item(item: L.Item, checkout: str | Path, budget: int, aider_root: Path,
               rel_files: list[str], run=run_aider) -> dict:
    from pca.eval import recall
    pca = recall.score(item, checkout, budget)  # PCA's line recall, exactly `pca eval recall`'s
    ctx, idx = recall.context_for(item, checkout, budget)
    hunks = L.parse_patch(item.src_patch)
    by_path: dict[str, list[L.Hunk]] = {}
    for h in hunks:
        by_path.setdefault(h.path, []).append(h)
    docs = {p: recall.doc_lines_of(checkout, p, hs) for p, hs in by_path.items()}
    blanks = {h.path: recall.blank_lines_of(checkout, h.path) for h in hunks}
    code = [h for h in hunks if not recall.doc_only(h, docs[h.path])]
    old = [h for h in code if not (h.old_start == 0 and h.old_count == 0)]
    defs = [(h.path, d) for h in old
            if (d := enclosing_def(idx, h.path, _probe(h, docs[h.path]))) is not None]
    changed = sorted({h.path for h in old})

    text = failure_text(item, checkout)
    out = run(aider_root, budget, [str(aider_root / r) for r in rel_files],
              file_mentions(text, rel_files), ident_mentions(text))
    a_files, a_shown = parse_map(out["map"], aider_root)
    p_shown = pca_shown(ctx)
    return {
        "item": item.id, "budget": budget, "hunks": len(code), "defs": len(defs),
        "files": len(changed),
        "pca": {"line": pca.covered, "def": sum(d in p_shown.get(p, set()) for p, d in defs),
                "file": sum(p in p_shown for p in changed), "tokens": pca.tokens},
        "aider": {"line": sum(recall.covered(h, a_shown, docs[h.path], blanks[h.path]) for h in code),
                  "def": sum(d in a_shown.get(p, set()) for p, d in defs),
                  "file": sum(p in a_files for p in changed), "tokens": out["tokens"],
                  "network_denied": bool(out.get("network_denied"))},
    }


def _tracked(checkout: Path) -> list[str]:
    out = subprocess.run(["git", "-C", str(checkout), "ls-files", "-z"], capture_output=True,
                         check=True).stdout
    return [p for p in out.decode().split("\0") if p]


def summarize(rows: list[dict], budgets: list[int]) -> list[dict]:
    summary = []
    for b in budgets:
        at = [r for r in rows if r["budget"] == b]
        if not at:
            continue

        def full(side: str, key: str, total: str, at=at) -> int:
            return sum(1 for r in at if r[total] and r[side][key] == r[total])

        summary.append({
            "budget": b, "items": len(at),
            "line_full": {"pca": full("pca", "line", "hunks"), "aider": full("aider", "line", "hunks")},
            "def_full": {"pca": full("pca", "def", "defs"), "aider": full("aider", "def", "defs"),
                         "of": sum(1 for r in at if r["defs"])},
            "file_full": {"pca": full("pca", "file", "files"), "aider": full("aider", "file", "files"),
                          "of": sum(1 for r in at if r["files"])},
            "mean_tokens": {side: round(sum(r[side]["tokens"] for r in at) / len(at))
                            for side in ("pca", "aider")},
        })
    return summary


def cmd_aider_map(a: argparse.Namespace, log, run=run_aider) -> tuple[dict, int]:
    from pca.eval import store
    if run is run_aider and not AIDER_PYTHON.exists():
        return {"error": f"no Aider at {AIDER_PYTHON}: install aider-chat 0.86.2 in its own venv "
                         "there, or point PCA_AIDER_PYTHON at one"}, 2
    items = L.load_all(split=a.split)
    if not items:
        return {"error": f"no {a.split} items in {L.DATA_DIR}; run `pca eval harvest` first"}, 2
    budgets = [int(b) for b in a.budgets.split(",")]
    root = L.default_root()
    rows: list[dict] = []
    missing: list[str] = []
    for item in items:
        checkout = L.checkout_path(item, root)
        if not checkout.exists():
            missing.append(item.id)
            continue
        rel = _tracked(checkout)
        with tempfile.TemporaryDirectory(prefix="pca-aider-") as tmp:
            copy = Path(tmp) / "repo"
            shutil.copytree(checkout, copy, ignore=shutil.ignore_patterns(".git"))
            for b in budgets:
                r = score_item(item, checkout, b, copy, rel, run=run)
                rows.append(r)
                store.record("aider-map", item.id, {k: v for k, v in r.items() if k != "item"})
        log(f"{item.id}: {len(budgets)} budgets")
    if not rows:
        return {"error": "no checkouts found", "missing_checkouts": missing}, 2
    denied = all(r["aider"]["network_denied"] for r in rows)
    return {"split": a.split, "network_denied": denied, "summary": summarize(rows, budgets),
            "rows": rows, "missing_checkouts": missing}, 0
