"""The container side of the agent's bridge: run verify() once and print the report as JSON.

    python -m pca.sandbox.verify_cli /target [selector ...]     # patch read from /in/patch.diff

Only ever invoked by `pca.agent.bridge` through `scripts/run-in-container.sh`. The report goes
on ONE line prefixed with `MARKER`, so pytest output or a warning on stdout cannot be mistaken
for it, and the bridge treats a missing marker as a harness failure rather than a result.
"""

from __future__ import annotations

import json
import os
import sys

from pca.sandbox.verify import Report, verify

MARKER = "PCA-REPORT-JSON "
PATCH_FILE = "/in/patch.diff"


def main(argv: list[str]) -> int:
    if not argv:
        print("usage: verify_cli REPO [SELECTOR ...]", file=sys.stderr)
        return 2
    repo, selector = argv[0], argv[1:]
    patch = None
    if os.path.exists(PATCH_FILE):
        with open(PATCH_FILE) as fh:
            patch = fh.read() or None
    try:
        report = verify(patch, repo, selector or None)
    except Exception as e:  # NotContained included: report it, never print a fake pass
        report = Report(status="error", applied=False, detail=f"{type(e).__name__}: {e}")
    print(MARKER + json.dumps(report.to_dict()))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
