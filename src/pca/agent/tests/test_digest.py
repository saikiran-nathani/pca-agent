"""pca.agent.digest: every recorded digest is of the exact bytes, so line endings are never folded."""

import hashlib

import pytest

from pca.agent import digest, receipt, testfirst

LF = "def f():\n    return 1\n"
CRLF = LF.replace("\n", "\r\n")


def test_raw_sha256_matches_hashlib_for_bytes_and_str():
    assert digest.raw_sha256(LF) == hashlib.sha256(LF.encode()).hexdigest()
    assert digest.raw_sha256(LF.encode()) == hashlib.sha256(LF.encode()).hexdigest()


def test_crlf_and_lf_copies_digest_differently_everywhere():
    assert digest.raw_sha256(CRLF) != digest.raw_sha256(LF)
    assert receipt.sha256(CRLF) != receipt.sha256(LF)
    assert testfirst.sha256(CRLF) != testfirst.sha256(LF)


@pytest.mark.parametrize("chunk", [1, 2, 7, 1 << 20])
def test_file_digest_equals_whole_bytes_for_any_chunk(tmp_path, chunk):
    data = b"a\r\nb\r" + b"x" * 5000 + b"\r\n"
    p = tmp_path / "f"
    p.write_bytes(data)
    assert digest.raw_sha256_file(str(p), chunk=chunk) == hashlib.sha256(data).hexdigest()
