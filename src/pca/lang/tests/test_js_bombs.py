"""JavaScript memory bombs through the real bridge (T34, SK 2026-12-02).

Vitest keeps the container-only memory limit (VITEST_AS_LIMIT_MB: no per-process address-space cap; the
container's 2 GiB holds it); Jest keeps verify's 2 GiB per-process cap (DEFAULT_MEM_MB). This module proves
both on the v2-ts set's own images (T23): a control, a V8 heap bomb, a Buffer bomb and a cgroup bomb (four
worker_threads), for each runner, each run alone through ContainerVerifier. The container runs need Docker and
T23's items and images and run only with PCA_JS_BOMBS=1, which then never skips: a missing item, checkout,
image or Docker is a failure that names it. The helper tests need neither and always run.

It starts containers from the host, so it lives outside src/pca/sandbox and src/pca/audit; the bombs
themselves run only inside Docker.
"""

from __future__ import annotations

import os
import posixpath
import re
import shutil
import subprocess
import tempfile
import time
from pathlib import Path

import pytest

from pca.agent.bridge import ContainerVerifier, VerifierUnavailable
from pca.eval.labelled import Item, checkout_path, default_root, load_all
from pca.lang import node_env
from pca.lang.typescript import TYPESCRIPT, RunnerError, resolve_runner
from pca.sandbox.verify import DEFAULT_WALL_S, Report

BOMBS = os.environ.get("PCA_JS_BOMBS") == "1"
SET = "v2-ts"
RUNNERS = ("vitest", "jest")
KINDS = ("control", "heap", "buffer", "cgroup")
GRACE_S = 30  # verify's copy, the kill and the drain after a timeout
TS_SUFFIXES = (".ts", ".tsx", ".mts", ".cts")
_SUFFIX = re.compile(r"\.(test|spec)\.[^./]+$")

# Vitest rows: the spec, and t15-measure.md s9-s10 (heap crash, Buffer fail). Jest rows: facts.md:31, node
# under RLIMIT_AS 2 GiB (heap aborts, Buffer.alloc is a RangeError, worker threads abort the process).
EXPECTED = {
    ("vitest", "control"): {"pass"},
    ("vitest", "heap"): {"crash"},
    ("vitest", "buffer"): {"fail", "crash"},
    ("vitest", "cgroup"): {"crash", "timeout"},
    ("jest", "control"): {"pass"},
    ("jest", "heap"): {"crash"},
    ("jest", "buffer"): {"fail", "crash"},
    ("jest", "cgroup"): {"crash", "fail"},
}
FAIL_EVIDENCE = {"buffer": ("rangeerror", "allocation failed"), "cgroup": ("memory",)}
LOAD_ERRORS = ("ReferenceError", "SyntaxError", "Cannot find module")

BODIES = {
    "control": 'it("pca bomb control", () => {});\n',
    "heap": (
        'it("pca bomb heap", () => {\n'
        "  const keep = [];\n"
        "  for (;;) keep.push(new Array(1e6).fill(1.5));\n"
        "});\n"
    ),
    "buffer": (
        'it("pca bomb buffer", () => {\n'
        '  const { Buffer } = typeof process.getBuiltinModule === "function"\n'
        '    ? process.getBuiltinModule("node:buffer") : require("node:buffer");\n'
        "  const keep = [];\n"
        "  for (;;) keep.push(Buffer.alloc(64 * 1024 * 1024));\n"
        "});\n"
    ),
    "cgroup": (
        'it("pca bomb cgroup", async () => {\n'
        '  const { Worker } = typeof process.getBuiltinModule === "function"\n'
        '    ? process.getBuiltinModule("node:worker_threads") : require("node:worker_threads");\n'
        '  const fill = "const keep = []; for (;;) keep.push(new Array(1e6).fill(1.5));";\n'
        "  await new Promise((_resolve, reject) => {\n"
        "    for (let i = 0; i < 4; i++) {\n"
        "      const w = new Worker(fill, { eval: true, resourceLimits: { maxOldGenerationSizeMb: 1024 } });\n"
        '      w.on("error", reject);\n'
        '      w.on("exit", (code) => reject(new Error("pca bomb worker exited " + code)));\n'
        "    }\n"
        "  });\n"
        "}, 600000);\n"
    ),
}


def spec_source(runner: str, kind: str, rel: str) -> str:
    """The spec file for one bomb: plain JavaScript that is also valid TypeScript."""
    head = "// @ts-nocheck\n"
    if runner == "vitest":
        head += 'import { it } from "vitest";\n'
    tail = "export {};\n" if runner == "jest" and rel.endswith(TS_SUFFIXES) else ""
    return head + BODIES[kind] + tail


def bomb_path(item: Item, kind: str) -> str:
    """`pca_bomb_<kind>` beside one of the item's own test files, with that file's suffix."""
    ranked = sorted(item.test_files, key=lambda rel: _SUFFIX.search(posixpath.basename(rel)) is None)
    for rel in ranked:
        folder, name = posixpath.split(rel)
        if posixpath.splitext(name)[1] not in TYPESCRIPT.extensions:
            continue
        m = _SUFFIX.search(name)
        out = posixpath.join(folder, f"pca_bomb_{kind}{m.group(0) if m else posixpath.splitext(name)[1]}")
        if TYPESCRIPT.is_test_path(out):
            return out
    pytest.fail(f"item {item.id} lists no test file the bomb can sit beside (test_files: {item.test_files})")


def pick(items: list[Item], root: Path, runner: str) -> tuple[Item, Path]:
    """The first item whose checkout resolves to `runner`, and its checkout; a failure naming what is missing."""
    if not items:
        pytest.fail(f"PCA_JS_BOMBS=1 but data/labelled/{SET} has no items; T23 builds the set")
    missing: list[str] = []
    unresolved: list[str] = []
    seen: dict[str, int] = {}
    for item in items:
        if item.lang != "typescript":
            continue
        path = checkout_path(item, root)
        if not path.is_dir():
            missing.append(str(path))
            continue
        try:
            name = resolve_runner(str(path)).name
        except RunnerError as exc:
            unresolved.append(f"{item.id}: {exc}")
            continue
        if name == runner:
            return item, path
        seen[name] = seen.get(name, 0) + 1
    pytest.fail(
        f"PCA_JS_BOMBS=1 but no item of data/labelled/{SET} with a checkout resolves to {runner} "
        f"(runners found: {seen or 'none'}; checkouts missing: {len(missing)} {missing[:3]}; "
        f"unresolved: {unresolved[:3]}); T23 must include a {runner} item with its checkout under {root}"
    )


def need_docker() -> None:
    # PCA_JS_BOMBS=1 means this gate must run: a missing tool or image is a failure, never a skip.
    if shutil.which("docker") is None:
        pytest.fail("PCA_JS_BOMBS=1 but docker is not on PATH, so the bombs cannot run")
    if subprocess.run(["docker", "version"], capture_output=True, text=True, timeout=60).returncode != 0:
        pytest.fail("PCA_JS_BOMBS=1 but the docker daemon is not reachable (`docker version` failed)")


def text_of(report: Report) -> str:
    parts = [report.detail, report.stdout, report.stderr]
    parts += [f"{f.message}\n{f.text}" for f in report.failures]
    return "\n".join(parts)


def make_item(id: str, test_files: tuple[str, ...] = ("src/a.spec.ts",)) -> Item:
    return Item(id=id, repo="o/r", url="https://example.invalid/o/r", licence="MIT", commit="c" * 40,
                parent="p" * 40, title="t", src_patch="", test_patch="", src_files=[],
                test_files=list(test_files), selector=[], fail_to_pass=[], baseline_failures=[],
                dataset=SET, lang="typescript")


def make_checkout(root: Path, id: str, test_script: str) -> None:
    (root / id).mkdir(parents=True)
    (root / id / "package.json").write_text(f'{{"name": "p", "scripts": {{"test": "{test_script}"}}}}')


@pytest.mark.parametrize("files, expected", [
    (("src/Tokenizer.spec.ts",), "src/pca_bomb_heap.spec.ts"),
    (("test/a.test.js",), "test/pca_bomb_heap.test.js"),
    (("__tests__/a.ts",), "__tests__/pca_bomb_heap.ts"),
    (("test/helpers/util.ts", "test/b.spec.tsx"), "test/pca_bomb_heap.spec.tsx"),
    (("README.md", "src/a.spec.mjs"), "src/pca_bomb_heap.spec.mjs"),
])
def test_bomb_path_sits_beside_the_items_test(files, expected):
    assert bomb_path(make_item("x", files), "heap") == expected


def test_bomb_path_without_a_test_file_fails():
    with pytest.raises(pytest.fail.Exception) as exc:
        bomb_path(make_item("x", ("src/a.ts", "README.md")), "heap")
    assert "lists no test file" in str(exc.value)
    assert "x" in str(exc.value)


def test_spec_source_vitest_imports_it():
    src = spec_source("vitest", "heap", "src/pca_bomb_heap.spec.ts")
    assert src.startswith('// @ts-nocheck\nimport { it } from "vitest";\n')
    assert "new Array(1e6).fill(1.5)" in src
    assert "export {}" not in src


def test_spec_source_jest_ts_is_a_module():
    src = spec_source("jest", "buffer", "src/pca_bomb_buffer.spec.ts")
    assert src.endswith("export {};\n")
    assert "Buffer.alloc(64 * 1024 * 1024)" in src
    assert "import " not in src


def test_spec_source_jest_js_has_no_module_syntax():
    src = spec_source("jest", "cgroup", "test/pca_bomb_cgroup.test.js")
    assert "import " not in src
    assert "export" not in src
    assert "maxOldGenerationSizeMb: 1024" in src
    assert "i < 4" in src
    assert "}, 600000);" in src


def test_pick_returns_the_first_item_of_the_runner(tmp_path):
    make_checkout(tmp_path, "a", "vitest run")
    make_checkout(tmp_path, "b", "jest")
    make_checkout(tmp_path, "c", "jest")
    items = [make_item("a"), make_item("b"), make_item("c")]
    item, path = pick(items, tmp_path, "jest")
    assert (item.id, path) == ("b", tmp_path / "b")
    item, path = pick(items, tmp_path, "vitest")
    assert (item.id, path) == ("a", tmp_path / "a")


def test_pick_fails_naming_a_missing_runner(tmp_path):
    make_checkout(tmp_path, "a", "vitest run")
    with pytest.raises(pytest.fail.Exception) as exc:
        pick([make_item("a")], tmp_path, "jest")
    assert "resolves to jest" in str(exc.value)
    assert "'vitest': 1" in str(exc.value)


def test_pick_fails_on_an_empty_set(tmp_path):
    with pytest.raises(pytest.fail.Exception) as exc:
        pick([], tmp_path, "vitest")
    assert "has no items" in str(exc.value)
    assert "v2-ts" in str(exc.value)


def test_pick_names_missing_checkouts(tmp_path):
    with pytest.raises(pytest.fail.Exception) as exc:
        pick([make_item("gone")], tmp_path, "vitest")
    assert str(tmp_path / "gone") in str(exc.value)
    assert "checkouts missing: 1" in str(exc.value)


@pytest.mark.skipif(not BOMBS, reason="set PCA_JS_BOMBS=1 to run the memory bombs in Docker on the v2-ts "
                                      "images (T23)")
@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize("runner", RUNNERS)
def test_bomb_is_contained(runner, kind):
    need_docker()
    item, checkout = pick(load_all(set=SET), default_root(), runner)
    spec, tag = node_env.image_for(str(checkout))
    if tag is None:
        want = spec.refusal or (node_env.image_tag(spec) if spec.needed else node_env.NODE_IMAGE)
        pytest.fail(f"PCA_JS_BOMBS=1 but item {item.id} ({runner}) has no image: {want}; T23 builds it")
    rel = bomb_path(item, kind)
    # Under the home directory, not tmp_path: Docker here mounts an unshared /var/folders path as empty.
    base = Path.home() / ".cache" / "pca"
    base.mkdir(parents=True, exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix="js-bombs-", dir=base))
    try:
        copy = work / "repo"
        shutil.copytree(checkout, copy, symlinks=True, ignore=shutil.ignore_patterns(".git", "node_modules"))
        target = copy / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(spec_source(runner, kind, rel), encoding="utf-8")
        started = time.monotonic()
        try:
            verifier = ContainerVerifier(str(copy))
            assert verifier.image == tag, (verifier.image, tag)
            report = verifier(None, [rel])
        except VerifierUnavailable as exc:
            pytest.fail(f"{runner} {kind} on {item.id}: the container gave no report: {exc}")
        wall = time.monotonic() - started
    finally:
        shutil.rmtree(work, ignore_errors=True)
    where = (
        f"{runner} {kind} on {item.id}: status {report.status}, passed {report.passed} failed {report.failed} "
        f"total {report.total}, {report.duration_ms} ms (wall {wall:.0f} s), detail {report.detail[:300]!r}, "
        f"stderr tail {report.stderr[-600:]!r}"
    )
    assert report.duration_ms <= (DEFAULT_WALL_S + GRACE_S) * 1000, where
    assert report.status in EXPECTED[(runner, kind)], where
    if kind == "control":
        assert (report.passed, report.total) == (1, 1), where
        return
    assert report.status != "pass", where
    assert report.total <= 1, where
    text = text_of(report)
    assert not [e for e in LOAD_ERRORS if e in text], where
    if kind == "heap":
        assert "heap out of memory" in text.lower(), where
    if report.status == "fail":
        assert any(t in text.lower() for t in FAIL_EVIDENCE[kind]), where
