"""Benchmark for 'nodes solved with zero tokens': rename real functions, then re-run the project's tests."""

from __future__ import annotations

import random
from collections.abc import Callable

from pca.pure.rename import _PARSER, _txt, rename_symbol
from pca.sandbox.verify import TEST_PATH


def _public_functions(files: dict[str, str]) -> list[tuple[str, str]]:
    out: list[tuple[str, str]] = []
    for path in sorted(files):
        if TEST_PATH.search(path):
            continue
        root = _PARSER.parse(files[path].encode()).root_node
        for ch in root.children:
            d = ch.child_by_field_name("definition") if ch.type == "decorated_definition" else ch
            if d is not None and d.type == "function_definition":
                nm = _txt(d.child_by_field_name("name"))
                if nm and not nm.startswith("_"):
                    out.append((path, nm))
    return sorted(set(out))


def rename_bench(files: dict[str, str], run_suite: Callable[[dict[str, str]], tuple[set[str], set[str]]],
                 *, n: int = 10, seed: int = 0) -> dict:
    cands = _public_functions(files)
    picked = random.Random(seed).sample(cands, min(n, len(cands)))
    baseline = run_suite(files)
    rows: list[dict] = []
    refusals: dict[str, int] = {}
    preserved = broken = refused = 0
    for path, name in picked:
        r = rename_symbol(files, name, name + "_renamed", defined_in=path)
        if not r.ok:
            refused += 1
            key = r.refused.split(";")[0][:60]
            refusals[key] = refusals.get(key, 0) + 1
            rows.append({"path": path, "name": name, "outcome": "refused", "sites": 0, "detail": r.refused})
            continue
        after = run_suite({**files, **r.files})
        if after == baseline:
            preserved += 1
            rows.append({"path": path, "name": name, "outcome": "preserved", "sites": r.sites, "detail": ""})
        else:
            broken += 1
            diff = sorted((baseline[0] ^ after[0]) | (baseline[1] ^ after[1]))
            rows.append({"path": path, "name": name, "outcome": "broken", "sites": r.sites,
                         "detail": ", ".join(diff)})
    return {"tried": len(picked), "refused": refused, "preserved": preserved, "broken": broken,
            "refusals": refusals, "rows": rows}


# -- the real suite, for `pca eval pure` ------------------------------------------------------------
# A pure step that renames a function also rewrites the tests that import it, so it cannot go through
# verify(): verify restores every test file a patch touches (right for a model's patch, which must not edit
# the oracle; wrong for a rename). The suite runs in the project's environment image with the sandbox's
# isolation flags instead, on a copy holding the renamed files.

DOCKER_FLAGS = ["--rm", "--network", "none", "--read-only", "--tmpfs", "/tmp:rw,size=512m",
                "--tmpfs", "/home/runner:rw,size=64m", "--tmpfs", "/repo:rw,size=256m,mode=1777",
                "--memory", "2g", "--memory-swap", "2g", "--pids-limit", "512", "--cap-drop", "ALL",
                "--security-opt", "no-new-privileges"]


class SuiteUnavailable(RuntimeError):
    """The test suite could not be run at all (docker failed, timed out, or printed no results): a harness
    failure, not a verdict on the change."""


def docker_suite(checkout: str, image: str, *, run=None, timeout_s: int = 600):
    """A run_suite for rename_bench: copy the checkout, overlay the changed files, run its whole test suite in
    `image` (the entrypoint copies /src-ro to /repo), return (passed node ids, failed node ids)."""
    import os
    import re
    import shutil
    import subprocess
    import tempfile
    from pathlib import Path

    from pca.sandbox.verify import IGNORE
    run = run or subprocess.run
    base = Path.home() / ".cache" / "pca"  # shared with the container runtime, unlike /var/folders
    base.mkdir(parents=True, exist_ok=True)

    def suite(files: dict[str, str]) -> tuple[set[str], set[str]]:
        tmp = tempfile.mkdtemp(prefix="pure-", dir=base)
        try:
            tree = os.path.join(tmp, "repo")
            shutil.copytree(checkout, tree, symlinks=True, ignore=IGNORE)
            for rel, text in files.items():
                p = Path(tree, rel)
                if not p.exists() or p.read_text(encoding="utf-8", errors="replace") != text:
                    p.parent.mkdir(parents=True, exist_ok=True)
                    p.write_text(text, encoding="utf-8")
            argv = ["docker", "run", *DOCKER_FLAGS, "--mount", f"type=bind,src={tree},dst=/src-ro,readonly",
                    "-e", "PYTHONPATH=/repo:/repo/src", "-e", "PYTHONDONTWRITEBYTECODE=1", image,
                    "python", "-m", "pytest", "-p", "no:cacheprovider", "-o", "addopts=", "-q", "-rA", "--tb=no",
                    "--color=no"]
            try:
                p = run(argv, capture_output=True, text=True, timeout=timeout_s)
            except (subprocess.TimeoutExpired, OSError) as e:
                raise SuiteUnavailable(f"the suite did not run: {type(e).__name__}: {e}") from e
            out = p.stdout
            passed = set(re.findall(r"^PASSED (\S+)", out, re.M))
            failed = set(re.findall(r"^(?:FAILED|ERROR) (\S+)", out, re.M))
            if not passed and not failed:
                raise SuiteUnavailable(f"the suite did not run (exit {p.returncode}): {(p.stderr or out)[-300:]}")
            return passed, failed
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    return suite


def cmd_pure(a, log, make_suite=None) -> tuple[dict, int]:
    """`pca eval pure`: rename n public functions of the split's first repository and check its real suite."""
    from pathlib import Path

    from pca.agent.env import image_for
    from pca.eval import labelled as L
    from pca.eval import store
    from pca.sandbox.verify import IGNORE  # noqa: F401  (the same files verify() would copy)
    items = L.load_all(split=a.split)
    if not items:
        return {"error": f"no {a.split} items"}, 2
    item = items[0]
    checkout = L.checkout_path(item, L.default_root())
    if not checkout.exists():
        return {"error": f"no checkout for {item.id}"}, 2
    files = {p.relative_to(checkout).as_posix(): p.read_text(encoding="utf-8", errors="replace")
             for p in sorted(Path(checkout).rglob("*.py")) if ".git" not in p.parts}
    if make_suite is None:
        _, image = image_for(str(checkout))
        if image is None:
            return {"error": f"no environment image for {item.id}: run `pca env --repo {checkout}`"}, 2
        suite = docker_suite(str(checkout), image)
    else:
        suite = make_suite(str(checkout))
    try:
        out = rename_bench(files, suite, n=a.n, seed=a.seed)
    except SuiteUnavailable as e:
        return {"error": f"the test suite could not run: {e}"}, 2
    store.record("pure", item.id, {k: v for k, v in out.items() if k != "rows"})
    log(f"{out['tried']} tried · {out['preserved']} preserved · {out['broken']} broken · {out['refused']} refused")
    return {"item": item.id, **out}, (0 if out["broken"] == 0 else 1)
