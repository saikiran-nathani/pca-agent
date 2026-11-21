#!/usr/bin/env python3
"""Live FIM gate: prove a model's fill-in-the-middle format works BEFORE any number is recorded.

    .venv/bin/python scripts/probe-fim.py qwen2.5-coder:1.5b-base [more models...]

Per model it prints one of:
  PASS         template check passed and every probe produced the expected middle
  FAIL         the template check passed but the probes did not — a wrong format, or a weak model
  REFUSED      the template cannot do FIM for its family (e.g. an instruct tag)
  UNAVAILABLE  the server or the model is absent

Exit 0 only if every named model is PASS. Naming no model exits 2: zero models run is not a pass.
"""

from __future__ import annotations

import sys

from pca.model.client import FimUnsupported, ModelUnavailable, OllamaClient, probe_fim


def main(argv: list[str]) -> int:
    if not argv:
        print("no model named — nothing was probed, which is not a pass", file=sys.stderr)
        return 2
    verdicts = []
    for model in argv:
        c = OllamaClient(model)
        try:
            fam = c.check_fim()
            r = probe_fim(c)
            verdict = "PASS" if r.ok else "FAIL"
            print(f"{verdict:12} {model}  family={fam.name}  {r.passed}/{r.total}")
            for row in r.rows:
                mark = "ok " if row["ok"] else "BAD"
                print(f"    {mark} want={row['want']!r:18} got={row['got']!r}  stop={row['stop']}")
        except FimUnsupported as e:
            verdict = "REFUSED"
            print(f"{verdict:12} {model}  {e}")
        except ModelUnavailable as e:
            verdict = "UNAVAILABLE"
            print(f"{verdict:12} {model}  {e}")
        finally:
            c.close()
        verdicts.append(verdict)
    return 0 if all(v == "PASS" for v in verdicts) else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
