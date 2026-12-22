"""The one digest PCA records for a patch or a file's contents: sha256 hex of the bytes with CRLF made LF.

A patch or a file that differs only in line endings (a Windows checkout with core.autocrlf, or final.diff read
back in text mode) digests the same, so a receipt, a pre-image or a start manifest written on one side of that
difference still matches on the other. Every producer and every consumer of the same recorded digest calls this
function, or none does: receipt.sha256, testfirst.sha256, promote, edits, snapshot and plan.loopstep all do.
Not used for `--tests-sha256`: the container compares that one with the raw bytes of /in/tests.diff.

A lone CR is left alone. Stdlib only.
"""

from __future__ import annotations

import hashlib


def lf_sha256(data: bytes | str) -> str:
    """sha256 hex of data (a str is UTF-8 encoded first) after every b"\\r\\n" is replaced by b"\\n"."""
    raw = data.encode() if isinstance(data, str) else data
    return hashlib.sha256(raw.replace(b"\r\n", b"\n")).hexdigest()
