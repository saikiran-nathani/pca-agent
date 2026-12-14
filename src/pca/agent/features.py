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

# Switches that replace the same step: with both on, one of them would silently measure nothing.
# None at present: multi-node-fallback, the one that clashed with multi-node, is the default now.
EXCLUSIVE: list[tuple[str, str]] = []

# Measured on the development set and made the default (results/13, 16 and 21). Asking for one is an
# error that says so: it is always on now, and "turning it on" would measure nothing.
PROMOTED = {
    "import-seeds": "2026-11-29: context recall 20 -> 21 of 22 at 2,048 tokens",
    "widen-retry": "2026-11-29: oracle 21 -> 22 of 22 (the retry sees 4,096 tokens)",
    "lenient-docstring": "2026-11-29: refusals for a dropped docstring marker 7 -> 0 per 22-item run",
    "stable-prefix": "2026-11-29: prompt processing 201 -> 109 s per 22-item run, wall 17.5 -> 13.8 min",
    "multi-node-fallback": "2026-11-30: 8 -> 10 of 22 fixed on dev, none lost, with a 3-node plan after "
                           "an exhausted loop (22.5 min against the loop's 14.3; results/16). "
                           "--plan-nodes 0 runs the plain loop alone",
    "context-parts": "2026-12-10, with imports-follow and member-uses (none gains alone): v2-rust "
                     "2 -> 4 of 6 at 2,048 tokens in context recall and in the container oracle "
                     "(fd-cffdbfe, fd-8e7a1ab); v1 22/22 and v2-ts 8/10 kept (results/21)",
    "imports-follow": "2026-12-10, with context-parts: v2-rust context recall 2 -> 3 of 6 at 2,048 "
                      "tokens (fd-cffdbfe); with member-uses too, 4 of 6, and the container oracle "
                      "2 -> 4 (results/21)",
    "member-uses": "2026-12-10, with context-parts and imports-follow: v2-rust context recall "
                   "3 -> 4 of 6 at 2,048 tokens (fd-8e7a1ab); the container oracle 2 -> 4 of 6 "
                   "with all three (results/21)",
}


def _unknown(names: list[str]) -> str:
    promoted = [n for n in names if n in PROMOTED]
    if promoted:
        return "; ".join(f"{n!r} is the default since {PROMOTED[n]}" for n in promoted)
    return f"unknown PCA feature(s) {names}; known: {sorted(KNOWN)}"


def _exclusive(names) -> None:
    for pair in EXCLUSIVE:
        if set(pair) <= set(names):
            raise ValueError(f"PCA features {' and '.join(pair)} cannot both be on: pick one")


def active() -> list[str]:
    names = sorted({n.strip() for n in os.environ.get("PCA_FEATURES", "").split(",") if n.strip()})
    unknown = [n for n in names if n not in KNOWN]
    if unknown:
        raise ValueError(_unknown(unknown))
    _exclusive(names)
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
    _exclusive(current)  # before the environment is touched: a refused request changes nothing
    os.environ["PCA_FEATURES"] = ",".join(sorted(current))
    return active()
