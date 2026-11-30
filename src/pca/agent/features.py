"""Opt-in behaviour switches: a change is measured against a baseline before it becomes the default.

    PCA_FEATURES=lenient-docstring,import-seeds pca fix ...     or     pca fix ... --feature import-seeds

Every switch here changes what the loop or the model sees, so it is OFF until a measurement on the
labelled set says it helps; then it becomes the default and leaves this list. Every result in the
store records which switches were on, so a number is never attributed to the wrong code.

An unknown name is an error, not a no-op: a typo that silently measured nothing would read as
"the feature made no difference".
"""

from __future__ import annotations

import os

KNOWN = {
    "advertise-create": "the instructions tell the model it can CREATE a new module (no answer used CREATE "
                        "in three 22-item runs, results/13: unproven, so it stays opt-in)",
    "static-check": "parse, compile and ruff's can-not-run rules run on the patched files before the "
                    "container: a patch with an undefined name is refused in milliseconds (PLAN 4.3)",
    "multi-node": "`pca fix` plans the fix as nodes (one per likely edit site) and runs them one at a time "
                  "through a short focused loop, then a final check (PLAN 4.6)",
    "zoom-signatures": "spans dropped for budget still appear, as read-only signature lines, so the model "
                       "knows the helpers it cannot see in full (PLAN 4.2)",
}

# Measured on the development set and made the default (results/13, 2026-11-29). Asking for one is an
# error that says so: it is always on now, and "turning it on" would measure nothing.
PROMOTED = {
    "import-seeds": "2026-11-29: context recall 20 -> 21 of 22 at 2,048 tokens",
    "widen-retry": "2026-11-29: oracle 21 -> 22 of 22 (the retry sees 4,096 tokens)",
    "lenient-docstring": "2026-11-29: refusals for a dropped docstring marker 7 -> 0 per 22-item run",
    "stable-prefix": "2026-11-29: prompt processing 201 -> 109 s per 22-item run, wall 17.5 -> 13.8 min",
}


def _unknown(names: list[str]) -> str:
    promoted = [n for n in names if n in PROMOTED]
    if promoted:
        return "; ".join(f"{n!r} is the default since {PROMOTED[n]}" for n in promoted)
    return f"unknown PCA feature(s) {names}; known: {sorted(KNOWN)}"


def active() -> list[str]:
    names = sorted({n.strip() for n in os.environ.get("PCA_FEATURES", "").split(",") if n.strip()})
    unknown = [n for n in names if n not in KNOWN]
    if unknown:
        raise ValueError(_unknown(unknown))
    return names


def enabled(name: str) -> bool:
    if name not in KNOWN:
        raise ValueError(_unknown([name]))
    return name in active()


def turn_on(names: list[str]) -> list[str]:
    """Add features for this process (the CLI's --feature); returns the active list."""
    current = set(active())
    for n in names:
        if n not in KNOWN:
            raise ValueError(_unknown([n]))
        current.add(n)
    os.environ["PCA_FEATURES"] = ",".join(sorted(current))
    return active()
