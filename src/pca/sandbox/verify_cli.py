"""The container side of the agent's bridge: run verify() once and print the report as JSON.

    python -m pca.sandbox.verify_cli [--lang NAME] [--tests-sha256 HEX] /target [selector ...]   # patch from /in/patch.diff

Only ever invoked by `pca.agent.bridge` through `scripts/run-in-container.sh`. The report goes
on ONE line prefixed with `MARKER`, so pytest output or a warning on stdout cannot be mistaken
for it, and the bridge treats a missing marker as a harness failure rather than a result.
`--lang` names the language adapter; without it verify() detects the language from the repository.
`--tests-sha256` names the sha256 of /in/tests.diff, the approved test as its own patch; verify() applies it
before the candidate patch and refuses it (tests_rejected) on a mismatch (D1).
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
    patch = None
    if os.path.exists(PATCH_FILE):
        with open(PATCH_FILE) as fh:
            patch = fh.read() or None
    tests = None
    if os.path.exists(TESTS_FILE):
        # newline="" keeps the bytes the host hashed: a CRLF test must not change its own hash here.
        with open(TESTS_FILE, encoding="utf-8", newline="") as fh:
            tests = fh.read() or None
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
