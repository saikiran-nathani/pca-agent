"""JUnit XML: the report pytest writes, read the way pca.sandbox.verify reads it today."""

from __future__ import annotations

import xml.etree.ElementTree as ET
from collections.abc import Callable
from dataclasses import dataclass


@dataclass
class Failure:
    test: str
    kind: str  # failure | error
    message: str
    text: str


def clip(text: str | None, limit: int = 8000) -> str:
    if not text:
        return ""
    if len(text) <= limit:
        return text
    return text[:limit] + f"\n... [clipped {len(text) - limit} chars]"


def clip_tail(text: str, limit: int = 2000) -> str:
    """Keep the END of a traceback, where Python puts the raising line and the error.

    `clip` keeps the head, which suits stdout and is wrong for tracebacks: on humanize's
    `intcomma` the first 2,000 characters were the function's docstring and the raising line was
    the part cut off, so neither the model nor the context packer ever saw where it failed
    (M0 gate, 2026-11-28).
    """
    if len(text) <= limit:
        return text
    return f"[... {len(text) - limit} chars clipped from the start ...]\n" + text[-limit:]


def parse_junit(path: str, scrub: Callable[[str], str] | None = None) -> tuple[dict[str, int], list[Failure]]:
    """Counts come from the XML, never from the exit code.

    Same rule as the executor, for the same reason: pytest's exit status answers "did anything
    go wrong", and the loop needs "how many of which kind". A missing or unparseable file is a
    crash, not a zero -- scoring an absent result as 0/0 would make a harness failure look like
    an honest no-op.

    `scrub`, when given, is applied to each failure's full message and text BEFORE they are clipped
    (pca.failure redacts secrets with it: a clip first could cut a secret's opening delimiter off).
    """
    keep = scrub or (lambda text: text)
    tree = ET.parse(path)
    root = tree.getroot()
    suites = [root] if root.tag == "testsuite" else list(root.iter("testsuite"))

    counts = {"total": 0, "failed": 0, "errored": 0, "skipped": 0}
    failures: list[Failure] = []
    for suite in suites:
        for case in suite.iter("testcase"):
            counts["total"] += 1
            name = f"{case.get('classname', '')}::{case.get('name', '')}".strip(":")
            for node, kind in (("failure", "failure"), ("error", "error")):
                found = case.find(node)
                if found is None:
                    continue
                counts["failed" if kind == "failure" else "errored"] += 1
                failures.append(
                    Failure(
                        test=name,
                        kind=kind,
                        message=clip(keep(found.get("message", "")), 500),
                        text=clip_tail(keep(found.text or ""), 2000),
                    )
                )
                break
            else:
                if case.find("skipped") is not None:
                    counts["skipped"] += 1
    counts["passed"] = counts["total"] - counts["failed"] - counts["errored"] - counts["skipped"]
    return counts, failures
