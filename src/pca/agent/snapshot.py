"""The run's start manifest (H5, 2026-12-14): the sha256 of every source file, hashed once as a run starts.

A run calls `take(repo, run_dir)` before its first verifier call (before any baseline). The manifest is written
once to RUN/preimages-start.json; a resume reads it back and never retakes it. The outermost run owns it: the
fallback plan after a loop and the fix of a test-first run use the manifest their run already took (D16).

What it is, exactly (D17): a per-file manifest, each file hashed in turn as the walk reaches it. It is NOT an
atomic snapshot of the repository at one point in time, and nothing here claims one. Two checks use it, and
they cover different files:

* the paths an attempt touches -- each file it edits or creates and every file of the overlay it builds on --
  are checked by `build_patch(base=...)` (pca.agent.edits) at every attempt. A path whose bytes are not the
  manifest's (changed, created or deleted since the start) refuses the attempt, so a cumulative diff can never
  revert a change PCA did not make;
* every other source file -- the untouched ones -- is checked at promotion, through the receipt's `base`,
  which is `digest(manifest)`: `pca promote` refuses when `base_sha256` of the repository then differs.

`digest` gives exactly the value `promote.base_sha256` always gave (sha256 over `rel NUL sha LF` in os.walk
order), so a digest already written keeps its value (D18). For a repository with no supported language the
manifest is None (JSON null), its digest None, and neither check applies (D19).
"""

from __future__ import annotations

import hashlib
import json
import os

from pca.agent.digest import raw_sha256_file
from pca.lang import UnsupportedLanguage, for_repo
from pca.sandbox.verify import IGNORE

FILE = "preimages-start.json"


def _sha(path: str) -> str:
    """raw_sha256 of the file's bytes: the digest edits and promote compare a file with, streamed
    in 1 MiB chunks as this hash always was."""
    return raw_sha256_file(path)


def source_hashes(repo: str) -> dict[str, str] | None:
    """{rel: sha256 hex} of every non-ignored file the repository's adapter calls source, in os.walk order (the
    walk `promote.base_sha256` always made). {} for a supported repository with no source file; None when the
    repository has no supported language (D19). A file that disappears between the listing and its read is
    left out: it is not a file of the start."""
    try:
        is_source = for_repo(repo).is_source
    except UnsupportedLanguage:
        return None
    out: dict[str, str] = {}
    for dirpath, dirnames, filenames in os.walk(repo):
        ignored = IGNORE(dirpath, dirnames + filenames)
        dirnames[:] = sorted(d for d in dirnames if d not in ignored)
        for f in sorted(filenames):
            rel = os.path.relpath(os.path.join(dirpath, f), repo).replace(os.sep, "/")
            if f not in ignored and is_source(rel):
                try:
                    out[rel] = _sha(os.path.join(dirpath, f))
                except FileNotFoundError:
                    continue
    return out


def _walk_key(rel: str) -> tuple[tuple[int, str], ...]:
    """os.walk's order as a sort key: a folder's own files, sorted, before its sub-folders, sorted. A plain sort
    of the paths is a different order ("a.py" < "a/z.py" < "ab.py"; the walk gives a.py, ab.py, a/z.py)."""
    parts = rel.split("/")
    return (*((1, d) for d in parts[:-1]), (0, parts[-1]))


def digest(hashes: dict[str, str] | None) -> str | None:
    """sha256 over `f"{rel}\\0{sha}\\n"` of every file, in os.walk order: sorted here by `_walk_key`, never by
    the dict's own order, so a manifest read back from JSON (keys sorted) digests the same (D18). None for None;
    the sha256 of no bytes for {}."""
    if hashes is None:
        return None
    h = hashlib.sha256()
    for rel in sorted(hashes, key=_walk_key):
        h.update(f"{rel}\0{hashes[rel]}\n".encode())
    return h.hexdigest()


def take(repo: str, run_dir: str) -> dict[str, str] | None:
    """The run's start manifest. When RUN/preimages-start.json exists it is read back and returned (a resume
    reads the start back, never retakes it); else `source_hashes(repo)` is computed now, written once (a
    temporary file, then os.replace, so a reader never sees half a file) and returned. None, stored as JSON
    null, for a repository with no supported language (D19)."""
    path = os.path.join(run_dir, FILE)
    if os.path.exists(path):
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    hashes = source_hashes(repo)
    os.makedirs(run_dir, exist_ok=True)
    tmp = f"{path}.{os.getpid()}.tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(hashes, fh, indent=2, sort_keys=True)
    os.replace(tmp, path)
    return hashes
