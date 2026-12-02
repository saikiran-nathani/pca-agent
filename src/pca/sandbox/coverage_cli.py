"""Container side of the coverage map: run the project's tests under coverage with per-test contexts."""

from __future__ import annotations

import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile

from pca.sandbox import verify

MARKER = "PCA-COVERAGE-JSON "


def collect(tree: str, selector: list[str], *, timeout_s: int = 900) -> dict:
    if importlib.util.find_spec("coverage") is None:
        return {
            "status": "unavailable",
            "detail": "coverage.py is not installed in this project's environment image",
        }
    home = tempfile.mkdtemp()
    env = verify._env(home, tree)
    if importlib.util.find_spec("pytest_cov") is not None:
        how = ["--cov=.", "--cov-context=test", "--cov-report="]
    else:  # coverage.py alone (PCA's coverage layer): PCA's own per-test contexts, in the same form
        shutil.copy(os.path.join(os.path.dirname(__file__), "cov_plugin.py"), os.path.join(home, "pca_cov_plugin.py"))
        env["PYTHONPATH"] = os.pathsep.join([home, env["PYTHONPATH"]])
        how = ["-p", "pca_cov_plugin"]
    argv = [
        sys.executable, "-m", "pytest", "-p", "no:cacheprovider", "-o", "addopts=", "-q", "--tb=no",
        *how, *selector,
    ]  # fmt: skip
    try:
        proc = subprocess.run(
            argv,
            cwd=tree,
            env=env,
            preexec_fn=verify._limits(2048, timeout_s, verify.default_nproc(), 512),
            timeout=timeout_s,
            capture_output=True,
            text=True,
        )
    except subprocess.TimeoutExpired:
        return {"status": "error", "detail": "timed out"}
    if proc.returncode not in (0, 1):
        out = (proc.stdout or "") + (proc.stderr or "")
        return {"status": "error", "detail": f"pytest exited {proc.returncode}: {out[-400:]}"}

    from coverage import CoverageData

    data = CoverageData(basename=os.path.join(tree, ".coverage"))
    data.read()
    measured: dict[str, dict[int, list[str]]] = {}
    for f in data.measured_files():
        rel = os.path.relpath(f, tree)
        if not rel.startswith(".."):
            measured[rel] = {line: list(ctxs) for line, ctxs in data.contexts_by_lineno(f).items()}
    result = contexts_to_map(measured)
    if result["status"] == "ok":
        result["exit"] = proc.returncode
    return result


def node_id(context: str) -> str:
    """The test id of a coverage context: drop the `|run`/`|setup`/`|teardown` phase, keep a `|` in parameters."""
    head, sep, phase = context.rpartition("|")
    return head if sep and phase in ("run", "setup", "teardown") else context


def contexts_to_map(measured: dict[str, dict[int, list[str]]]) -> dict:
    raw: dict[str, dict[int, set[str]]] = {}
    for rel, per_line in measured.items():
        for line, ctxs in per_line.items():
            ids = {node_id(c) for c in ctxs if c}
            ids.discard("")
            if ids:
                raw.setdefault(rel, {})[line] = ids
    tests = sorted({t for lines in raw.values() for ids in lines.values() for t in ids})
    code_has_contexts = any(not verify.TEST_PATH.search(rel) for rel in raw)
    if not tests or not code_has_contexts:
        return {"status": "error", "detail": "coverage measured no test contexts for code outside the tests "
                "(a coverage config with another data_file, or the package imported from site-packages?)"}
    index = {t: i for i, t in enumerate(tests)}
    files = {
        rel: {str(line): sorted(index[t] for t in ids) for line, ids in lines.items()} for rel, lines in raw.items()
    }
    return {"status": "ok", "tests": tests, "files": files}


def main(argv: list[str]) -> int:
    src = argv[0]
    tree = os.path.join(tempfile.mkdtemp(), "tree")
    shutil.copytree(src, tree, symlinks=True, ignore=verify.IGNORE)
    result = collect(tree, argv[1:])
    print(MARKER + json.dumps(result))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
