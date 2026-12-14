"""The container side of the agent's bridge: run verify() once and print the report as JSON.

    python -m pca.sandbox.verify_cli [--lang NAME] [--tests-sha256 HEX] /target [selector ...]   # patch from /in/patch.diff

Only ever invoked by `pca.agent.bridge` through `scripts/run-in-container.sh`. The report goes
on ONE line prefixed with `MARKER`, so pytest output or a warning on stdout cannot be mistaken
for it, and the bridge treats a missing marker as a harness failure rather than a result.
`--lang` names the language adapter; without it verify() detects the language from the repository.
`--tests-sha256` names the sha256 of /in/tests.diff, the approved test as its own patch; verify() applies it
before the candidate patch and refuses it (tests_rejected) on a mismatch (D1).
An inbox this side cannot read prints no report and exits 3 (`INBOX_UNREADABLE`), the reason on stderr, so the
bridge names it a harness failure; it never runs as "no patch".
"""

from __future__ import annotations

import json
import os
import sys

from pca.sandbox.verify import Report, verify

MARKER = "PCA-REPORT-JSON "
PATCH_FILE = "/in/patch.diff"
TESTS_FILE = "/in/tests.diff"
USAGE = "usage: verify_cli [--lang NAME] [--tests-sha256 HEX] REPO [SELECTOR ...]"
OPTIONS = ("--lang", "--tests-sha256")
INBOX_UNREADABLE = 3


def read_inbox(path: str, **open_kw) -> str | None:
    """The text of one inbox file; None when the inbox does not hold it, or holds it empty.

    Only a file that is not there is None. One this side cannot read raises: a patch the container cannot see
    must stop the run, never run as "no patch", where the unpatched code fails and the right fix reads as wrong
    (CI 2026-12-14: a 0700 inbox of the GitHub runner's uid 1001, read here as uid 1000). `os.path.exists`
    cannot tell the two apart: it answers False for both.
    """
    try:
        with open(path, **open_kw) as fh:
            return fh.read() or None
    except FileNotFoundError:
        return None


def inbox_unreadable(e: OSError) -> int:
    """Say why on stderr and print no report line: the bridge raises VerifierUnavailable, a harness failure."""
    print(f"cannot read the inbox as uid {os.getuid()}: {e}. The host must leave /in readable by this user.",
          file=sys.stderr)
    return INBOX_UNREADABLE


def main(argv: list[str]) -> int:
    opts: dict[str, str] = {}
    while argv[:1] and argv[0] in OPTIONS:
        if len(argv) < 2 or argv[0] in opts:
            print(USAGE, file=sys.stderr)
            return 2
        opts[argv[0]], argv = argv[1], argv[2:]
    if not argv:
        print(USAGE, file=sys.stderr)
        return 2
    repo, selector = argv[0], argv[1:]
    try:
        patch = read_inbox(PATCH_FILE)
        # newline="" keeps the bytes the host hashed: a CRLF test must not change its own hash here.
        tests = read_inbox(TESTS_FILE, encoding="utf-8", newline="")
    except OSError as e:
        return inbox_unreadable(e)
    try:
        extra = {}
        if tests is not None or "--tests-sha256" in opts:  # only when asked: the call is unchanged otherwise
            extra = {"tests_patch": tests, "tests_sha256": opts.get("--tests-sha256")}
        report = verify(patch, repo, selector or None, lang=opts.get("--lang"), **extra)
    except Exception as e:  # NotContained included: report it, never print a fake pass
        report = Report(status="error", applied=False, detail=f"{type(e).__name__}: {e}")
    print(MARKER + json.dumps(report.to_dict()))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
