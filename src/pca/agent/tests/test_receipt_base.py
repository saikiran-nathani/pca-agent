"""Phase 11 fix F1 (phase-end findings P1, P5): a receipt's `base` is a digest or None, never any other string.

promote checks the base against the repository; a base of "" used to pass validate and then skip that check.
"""
from __future__ import annotations

import pytest

from pca.agent import receipt

DIGEST = "ab" * 32


def rec(base):
    return {"receipt": 1, "producer": "loop", "patch_sha256": "0" * 64, "preimages": {"a.py": "1" * 64},
            "base": base, "commit": None, "selector": ["t.py"], "targets": ["t.py::test_a"], "suite_args": None,
            "tier": 1, "checks": [receipt.tests_check(["t.py"], ["t.py::test_a"])]}


@pytest.mark.parametrize("base", ["", "not-a-digest", "AB" * 32, "ab" * 31, "ab" * 33, 7])
def test_validate_refuses_a_base_that_is_not_a_digest(base):
    with pytest.raises(receipt.ReceiptError, match="'base'"):
        receipt.validate(rec(base))


@pytest.mark.parametrize("base", [None, DIGEST])
def test_validate_accepts_a_digest_or_none(base):
    assert receipt.validate(rec(base))["base"] == base
