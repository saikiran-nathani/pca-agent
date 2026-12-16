"""One run, one folder (H2, invariant 1): the folder is created atomically when its name is chosen, before any
client, model or verifier exists, so two runs started in the same second -- in one process or two -- never
share a folder, a baseline or a state.json."""

from __future__ import annotations

import os
import secrets
from collections.abc import Callable
from pathlib import Path

TRIES = 1000  # names tried before giving up (D7); each try is one mkdir, so the bound is cheap


def reserve(root: Path, stem: str, *, token: Callable[[], str] = lambda: secrets.token_hex(3)) -> str:
    """Create and return a new folder `root/<stem>-<token>`; on FileExistsError try again with a fresh token
    and a counter (`-2`, `-3`, ...), so a constant token (a test's) still ends. `os.mkdir` without exist_ok
    is the reservation: exactly one caller can create a given name. At most TRIES (1000) names are tried;
    then RuntimeError names the stem, the root and the number of names tried (D7)."""
    root.mkdir(parents=True, exist_ok=True)
    for k in range(1, TRIES + 1):
        path = root / (f"{stem}-{token()}" + (f"-{k}" if k > 1 else ""))
        try:
            os.mkdir(path)
        except FileExistsError:
            continue
        return str(path)
    raise RuntimeError(f"could not reserve a run folder for stem {stem!r} under {root}: "
                       f"tried {TRIES} names, all taken")
