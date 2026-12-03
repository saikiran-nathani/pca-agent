"""Check tiers: how a fix was checked, computed from what ran and never declared (PLAN phase 8; D3, D12).

    tier_of(evidence)        1 existing tests · 2 approved new test · 3 static checks only · 4 review only
    tier_for_record(rec)     a store record: its evidence, its stamped tier, else the legacy rule (D12)
    tier_for_state(state)    a run folder's state.json, the same way
    counts(records)          a fix counts only with status fixed AND tier 1, 2 or 3; tier 4 is 'unverified'

The evidence dict (D3): status, target (test identities), target_origin ('existing' | 'approved'),
before and after (identity -> 'fail' | 'pass' | 'error' | 'skip' | 'absent'), static (None or
{'passed': bool, 'ran': [check names]}) and patch_sha256. Regression results are never part of it.
"""

from __future__ import annotations

from collections.abc import Iterable

TIERS = {
    1: "existing tests",
    2: "approved new test, failing before and passing after",
    3: "build, type check and lint only",
    4: "review only",
}
COUNTED = (1, 2, 3)
# The kinds whose legacy `fixed` came only from a passing verify: `pca eval run` (model), the oracle
# and the board (rival). A legacy record of any other kind has unknown provenance (D12).
VERIFIED_KINDS = ("model", "oracle", "rival")
LEGACY_CHECKED_BY = "legacy record: marked fixed only after a passing verify; no per-test evidence stored"


def label(tier: int) -> str:
    """'tier 1 (existing tests)'; tier 4, or anything unknown, is 'unverified'."""
    return f"tier {tier} ({TIERS[tier]})" if tier in COUNTED else "unverified"


def tier_of(evidence: dict | None) -> int:
    if not evidence:
        return 4
    target = list(evidence.get("target") or [])
    before = evidence.get("before") or {}
    after = evidence.get("after") or {}
    if (evidence.get("status") == "fixed" and target
            and all(before.get(t) == "fail" for t in target)
            and all(after.get(t) == "pass" for t in target)):
        origin = evidence.get("target_origin")
        if origin == "existing":
            return 1
        if origin == "approved":
            return 2
    static = evidence.get("static")
    if isinstance(static, dict) and static.get("passed") is True and static.get("ran"):
        return 3
    return 4


def checked_by_of(evidence: dict | None) -> str:
    """One line naming what ran."""
    tier = tier_of(evidence)
    if evidence and tier in (1, 2):
        target = list(evidence["target"])
        names = ", ".join(target[:3]) + (f" and {len(target) - 3} more" if len(target) > 3 else "")
        origin = "existing" if tier == 1 else "approved new"
        return f"{len(target)} {origin} test(s), failing before and passing after: {names}"
    if evidence and tier == 3:
        return "static checks only: " + ", ".join(evidence["static"]["ran"])
    return "no check passed"


def fixed_status(rec: dict) -> bool:
    """The record's own claim: `status` 'fixed', or a board row's `fixed` True (rival rows have no status)."""
    if "status" in rec:
        return rec["status"] == "fixed"
    return rec.get("fixed") is True


def _legacy_verified(rec: dict) -> bool:
    return rec.get("kind") in VERIFIED_KINDS and fixed_status(rec)


def tier_for_record(rec: dict) -> int:
    if isinstance(rec.get("evidence"), dict) and rec["evidence"]:
        return tier_of(rec["evidence"])
    if rec.get("tier") in TIERS:  # stamped by store.record() from this same function
        return rec["tier"]
    return 1 if _legacy_verified(rec) else 4


def checked_by_for_record(rec: dict) -> str:
    if isinstance(rec.get("evidence"), dict) and rec["evidence"]:
        return checked_by_of(rec["evidence"])
    return LEGACY_CHECKED_BY if _legacy_verified(rec) else "no check recorded"


def tier_for_state(state: dict) -> int:
    """A run folder: the tier fix() stamped, else the legacy rule -- a fixed run with an attempt whose
    verify passed is tier 1, anything else is unverified."""
    if isinstance(state.get("evidence"), dict) and state["evidence"]:
        return tier_of(state["evidence"])
    if state.get("tier") in TIERS:
        return state["tier"]
    passed = any(isinstance(a, dict) and a.get("status") == "pass" for a in state.get("attempts") or [])
    return 1 if state.get("status") == "fixed" and passed else 4


def is_counted(rec: dict) -> bool:
    return fixed_status(rec) and tier_for_record(rec) in COUNTED


def counts(records: Iterable[dict]) -> dict[str, int]:
    out = {"total": 0, "fixed": 0, "unverified": 0}
    for r in records:
        out["total"] += 1
        if fixed_status(r):
            out["fixed" if tier_for_record(r) in COUNTED else "unverified"] += 1
    return out


def summary(records: Iterable[dict]) -> str:
    """The tiers of the records that claim a fix: 'tier 1 (existing tests): 2; unverified: 1', or '—'."""
    by: dict[int, int] = {}
    for r in records:
        if fixed_status(r):
            t = tier_for_record(r)
            by[t] = by.get(t, 0) + 1
    return "; ".join(f"{label(t)}: {n}" for t, n in sorted(by.items())) or "—"
