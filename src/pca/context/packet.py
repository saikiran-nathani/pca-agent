"""Read-only context packets: ranked spans for a failure, bound to a snapshot of the repository.

    snapshot(repo)                                   {"rev": HEAD or None, "tree": source sha256}
    build_packet(repo, nodeid=, traceback=, budget=) ranked spans, each with a sha256 and a handle
    expand(repo, handle)                             the whole span a handle names, or "stale"

One read pass per call: every source file is read once into memory, and the tree hash, the index
and every span's text come from those same bytes, so a handle never binds to text other than the
text it was issued for (design finding D9). Nothing here writes a file anywhere.
"""

from __future__ import annotations

import hashlib
import os
import shutil
import subprocess
from collections.abc import Iterable
from dataclasses import dataclass, field

from pca.context.spans import (
    MAX_FILE_BYTES,
    Context,
    Index,
    build_context,
    estimate_tokens,
    index_source,
)
from pca.lang import for_repo
from pca.sandbox.verify import IGNORE

SCHEMA_VERSION = 1
HANDLE_PREFIX = "pca-ctx"
HANDLE_VERSION = "1"
TREE_PREFIX = 16  # hex characters of the tree hash a handle carries
RETRIES = 1  # one more read pass when the source files changed during the first
HEX = frozenset("0123456789abcdef")


@dataclass
class Capture:
    root: str
    lang: str
    files: dict[str, bytes] = field(default_factory=dict)  # repo-relative path -> bytes, walk order
    skipped: list[str] = field(default_factory=list)  # symlinks, over MAX_FILE_BYTES, unreadable


def _capture(repo: str) -> Capture:
    """Read every source file spans.index(repo) would parse, once, with the same walk and filters."""
    root = os.path.abspath(repo)
    adapter = for_repo(root)
    cap = Capture(root, adapter.name)
    extra = shutil.ignore_patterns(*adapter.ignore) if adapter.name != "python" else None
    for dirpath, dirnames, filenames in os.walk(root):
        ignored = IGNORE(dirpath, dirnames + filenames)
        if extra is not None:
            ignored |= extra(dirpath, dirnames)
        dirnames[:] = sorted(d for d in dirnames if d not in ignored)
        for fn in sorted(filenames):
            if fn in ignored:
                continue
            full = os.path.join(dirpath, fn)
            rel = os.path.relpath(full, root).replace(os.sep, "/")
            if not adapter.is_source(rel):
                continue
            try:
                if os.path.islink(full) or os.path.getsize(full) > MAX_FILE_BYTES:
                    cap.skipped.append(rel)
                    continue
                with open(full, "rb") as fh:
                    cap.files[rel] = fh.read()
            except OSError:
                cap.skipped.append(rel)
    return cap


def tree_hash(files: dict[str, bytes], skipped: Iterable[str] = ()) -> str:
    """sha256 over the sorted (path, sha256 of bytes) pairs, then the sorted skipped paths."""
    h = hashlib.sha256()
    for rel in sorted(files):
        h.update(f"{rel}\0{hashlib.sha256(files[rel]).hexdigest()}\n".encode())
    for rel in sorted(skipped):
        h.update(f"{rel}\0skipped\n".encode())
    return h.hexdigest()


def _rev(root: str) -> str | None:
    """`git rev-parse HEAD`, or None outside git, before the first commit, or without git."""
    try:
        r = subprocess.run(["git", "-C", root, "rev-parse", "--verify", "--quiet", "HEAD"],
                           capture_output=True, text=True, timeout=10, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return None
    out = r.stdout.strip()
    return out if r.returncode == 0 and out else None


def snapshot(repo: str) -> dict:
    """A fresh read pass: {"rev": HEAD or None, "tree": tree_hash of the source files}."""
    cap = _capture(repo)
    return {"rev": _rev(cap.root), "tree": tree_hash(cap.files, cap.skipped)}


def _index_from(cap: Capture) -> Index:
    """The Index spans.index(cap.root) would build, parsed from the captured bytes."""
    idx = Index(cap.root, lang=cap.lang)
    for rel, src in cap.files.items():
        index_source(rel, src, idx)
    idx.skipped = list(cap.skipped)
    return idx


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8", "surrogatepass")).hexdigest()


def handle_for(tree: str, path: str, start: int) -> str:
    return f"{HANDLE_PREFIX}:{HANDLE_VERSION}:{tree[:TREE_PREFIX]}:{path}:{start}"


def parse_handle(handle: str) -> tuple[str, str, int] | None:
    """(tree prefix, path, start) from 'pca-ctx:1:<tree16>:<path>:<start>', or None if malformed."""
    parts = handle.split(":", 3)
    if len(parts) != 4 or parts[0] != HANDLE_PREFIX or parts[1] != HANDLE_VERSION:
        return None
    tree, rest = parts[2], parts[3]
    path, sep, start = rest.rpartition(":")
    if len(tree) != TREE_PREFIX or not set(tree) <= HEX or not sep or not path:
        return None
    if not (start.isascii() and start.isdigit()) or int(start) < 1:
        return None
    return tree, path, int(start)


def _packet(root: str, rev: str | None, tree: str, idx: Index, ctx: Context) -> dict:
    spans = []
    for rank, c in enumerate(ctx.chosen, 1):
        anchor = c.owner or c.span  # a part's handle names the span it was cut from
        spans.append({
            "id": f"s{rank}", "path": c.span.path, "start": c.start, "end": c.end,
            "name": c.span.name, "kind": c.span.kind, "sha256": _sha(c.text), "why": c.why,
            "score": c.score, "tokens": c.tokens, "truncated": c.truncated, "text": c.text,
            "handle": handle_for(tree, anchor.path, anchor.start),
        })
    notes = [n for n in ctx.detail.split("; ") if n]
    if idx.skipped:
        notes.append(f"{len(idx.skipped)} source file(s) skipped: a symlink, over "
                     f"{MAX_FILE_BYTES} bytes, or unreadable")
    if idx.parse_errors:
        notes.append(f"{len(idx.parse_errors)} file(s) parsed with errors: "
                     + ", ".join(idx.parse_errors[:5]))
    return {
        "schema_version": SCHEMA_VERSION, "repo": root, "snapshot": {"rev": rev, "tree": tree},
        "spans": spans, "omitted": [{"span": s, "why": w} for s, w in ctx.dropped],
        "budget": ctx.budget, "tokens": ctx.tokens, "seeded": ctx.seeded, "notes": notes,
    }


def build_packet(repo: str, *, nodeid: str = "", traceback: str = "", budget: int = 2000) -> dict:
    """Ranked spans for a failure within `budget` tokens, bound to the snapshot they were cut from.

    The tree is hashed from the captured bytes, then a fresh snapshot() after building must agree;
    if it does not, the whole pass runs once more, then the answer is error "repo changing".
    """
    root = os.path.abspath(repo)
    for _ in range(1 + RETRIES):
        cap = _capture(root)
        tree = tree_hash(cap.files, cap.skipped)
        idx = _index_from(cap)
        ctx = build_context(idx, nodeid=nodeid, traceback=traceback, budget=budget)
        after = snapshot(root)
        if after["tree"] == tree:
            return _packet(root, after["rev"], tree, idx, ctx)
    return {"schema_version": SCHEMA_VERSION, "error": "repo changing",
            "detail": f"the source files changed during each of {1 + RETRIES} read passes; "
                      "run pca context again once they settle"}


def expand(repo: str, handle: str) -> dict:
    """The whole span `handle` names, cut from the same bytes the tree was hashed from."""
    root = os.path.abspath(repo)
    parsed = parse_handle(handle)
    if parsed is None:
        return {"schema_version": SCHEMA_VERSION, "handle": handle, "error": "bad handle",
                "detail": "expected pca-ctx:1:<16 hex of the tree>:<path>:<start line>"}
    want, path, start = parsed
    cap = _capture(root)
    tree = tree_hash(cap.files, cap.skipped)
    if tree[:TREE_PREFIX] != want:
        return {"schema_version": SCHEMA_VERSION, "handle": handle, "error": "stale",
                "detail": "the source files changed since this handle was issued; "
                          "run pca context again"}
    found = []
    src = cap.files.get(path)
    if src is not None:
        one = Index(root, lang=cap.lang)
        index_source(path, src, one)
        found = [s for s in one.by_path.get(path, []) if s.start == start]
    if not found:
        return {"schema_version": SCHEMA_VERSION, "handle": handle, "error": "no such span",
                "detail": f"no span starts at {path}:{start}"}
    s = max(found, key=lambda x: x.end - x.start)  # the whole enclosing span
    return {
        "schema_version": SCHEMA_VERSION, "handle": handle,
        "snapshot": {"rev": _rev(root), "tree": tree},
        "path": s.path, "start": s.start, "end": s.end, "name": s.name, "kind": s.kind,
        "sha256": _sha(s.text), "tokens": estimate_tokens(s.text), "text": s.text,
    }
