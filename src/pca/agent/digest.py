"""The one digest PCA records for a patch or a file's contents: sha256 hex of the exact bytes.

Raw bytes on purpose (SK, 2026-12-22, after the Codex design review): a digest that folded CRLF into LF would let
two different patches share one receipt value, and would let a line-ending-only edit made after verification pass
the pre-image check, so a later restore could overwrite it. Windows does not need folding: the host writes staged
files with newline="" so the bytes are the same on every OS. Every producer and consumer of a recorded digest
calls this module: receipt.sha256, testfirst.sha256, promote, edits, snapshot and plan.loopstep. Stdlib only.
"""

from __future__ import annotations

import hashlib


def raw_sha256(data: bytes | str) -> str:
    """sha256 hex of data, byte for byte (a str is UTF-8 encoded first). No line-ending folding."""
    return hashlib.sha256(data.encode() if isinstance(data, str) else data).hexdigest()


def raw_sha256_file(path: str, *, chunk: int = 1 << 20) -> str:
    """raw_sha256 of the file's bytes, streamed `chunk` bytes at a time with bounded memory."""
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(chunk), b""):
            h.update(block)
    return h.hexdigest()
