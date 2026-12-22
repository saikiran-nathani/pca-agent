"""pca.agent.digest.lf_sha256 and every recorded digest that uses it: a CRLF and an LF copy digest the same."""

from __future__ import annotations

import hashlib

from pca.agent import promote, receipt, snapshot, testfirst
from pca.agent.digest import lf_sha256

LF = "--- a/calc.py\n+++ b/calc.py\n@@ -1,2 +1,2 @@\n def add(a, b):\n-    return a - b\n+    return a + b\n"
CRLF = LF.replace("\n", "\r\n")


def test_crlf_and_lf_copies_of_a_patch_digest_equal():
    assert lf_sha256(CRLF) == lf_sha256(LF) == hashlib.sha256(LF.encode()).hexdigest()
    assert lf_sha256(CRLF.encode()) == lf_sha256(LF)


def test_an_lf_digest_is_plain_sha256_so_old_receipts_still_match():
    assert lf_sha256(b"x = 1\n") == hashlib.sha256(b"x = 1\n").hexdigest()


def test_a_lone_cr_is_kept():
    assert lf_sha256("a\rb\n") != lf_sha256("a\nb\n")
    assert lf_sha256("a\r\r\nb") == hashlib.sha256(b"a\r\nb").hexdigest()  # one CR kept, one CRLF made LF


def test_receipt_and_testfirst_patch_digests_ignore_line_endings():
    assert receipt.sha256(CRLF) == receipt.sha256(LF)
    assert testfirst.sha256(CRLF) == testfirst.sha256(LF)


def test_file_digests_ignore_line_endings(tmp_path):
    lf, crlf = tmp_path / "lf.py", tmp_path / "crlf.py"
    lf.write_bytes(b"def f():\n    return 1\n")
    crlf.write_bytes(b"def f():\r\n    return 1\r\n")
    assert snapshot._sha(str(crlf)) == snapshot._sha(str(lf)) == promote._sha(str(crlf)) == promote._sha(str(lf))
    assert promote._sha_bytes(crlf.read_bytes()) == promote._sha_bytes(lf.read_bytes())
    assert promote._sha(str(tmp_path / "absent.py")) is None
