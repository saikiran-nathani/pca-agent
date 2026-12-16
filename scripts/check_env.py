#!/usr/bin/env python3
"""The environment gate.

It exists because of one failure shape this project refuses to repeat: a check
that reports success when it checked nothing. A pytest run pointed at a
directory with no tests collects zero and exits 0. A `-k` pattern that matches
nothing prints "23 deselected" and exits 0. A plugin named in config but not
installed is silently inert -- `timeout = 120` in pyproject.toml did nothing at
all until pytest-timeout was installed, and the only evidence was one warning
line nobody reads.

So this gate does not report pass or fail. It reports **how many checks it ran**
and refuses to pass if that number is below what it declares for this machine.
Deleting a check is then as loud as breaking one.

    python scripts/check_env.py            # this machine
    python scripts/check_env.py --verbose  # with every detail line

Exit 0 only when every check passed AND the declared count was met.
"""

from __future__ import annotations

import argparse
import importlib.util
import platform
import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

# The minimum number of test cases `pytest --collect-only` must find: 23 in the
# adversarial suite, 12 in the exploit corpus (phase 1.2, extended by 1.3 to run
# both test modes), 12 for verify() (phase 1.4, nine of which only run inside
# the container), 15 for the model client (phase 2.1, host only -- it never runs
# inside the sandbox, so the container gate does not collect it), 20 for repo
# context (phase 2.2, host only for the same reason), 18 for the loop and its edit
# format (phase 2.3, host only: the loop calls the container, it does not run in it), 13 for
# promotion (phase 2.4, the only writer to the user's repository), 14 for the CLI and 14
# for environments (phase 2.5-2.6), one more verify() case in the container, and 9 from the
# M0 gate's three infrastructure fixes (results/09), and 4 for docstring folding and the
# failing-line callee (results/10), and 15 for keeping the best patch, every failing case,
# retargeting, line endings, the window guard and diverging retries, and 11 for the whole-suite
# regression check and showing the patch that did not survive (results/11), and 21 for phase 3:
# the harvester, recall, the oracle, the store, module spans, test windowing, CREATE, eval run and
# the eval commands, and the opt-in features (56 in all, results/12), and 133 for phase 4 v1: the
# index, check chain, gateway, intent, the plan graph, journal, runner and fix planner, the rename,
# completion, the engine commands with JSON in, site and candidate recall, the promoted features and the
# review's fixes, and 37 more from the second wave: plans run through the loop, static checks in the
# loop, the index's imports and references, zoom signatures, the completion benchmark, fatal errors in
# the runner and repo-relative failure paths (results/13), and 109 finishing phase 4: the coverage map,
# config files and history in the index, the type stage, API backends and forced JSON, the intent and
# pure-code benchmarks, move/add-field/add-setting, requirement templates, plan approval, the data-flow
# summary, and both reviews' fixes (results/14). A number the runner asserts is a gate; the same number written
# into prose is drift with a date on it, which is why it lives here and not in
# the README.
#
# A MINIMUM, deliberately, and it checks a different thing from the container
# gate's EXPECTED_RAN. This one catches a suite that shrank. That one catches a
# suite that shrank, went red, or skipped -- it can be exact because it runs one
# known platform, where this script also runs on a Mac whose collection differs.
MIN_COLLECTED_TESTS = 921  # 897 passed + 24 skipped after phase 8's wave 2 (2026-12-02)

# How many checks each machine must actually run. Raise these when you add one.
DECLARED_CHECKS = {"Darwin": 8, "Linux": 11}

MIN_PYTHON = (3, 12)


@dataclass
class Result:
    name: str
    ok: bool
    detail: str


def _run(*cmd: str, cwd: Path = ROOT, timeout: int = 300) -> subprocess.CompletedProcess[str]:
    return subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, timeout=timeout)


# --------------------------------------------------------------------------
# checks that run on both machines
# --------------------------------------------------------------------------

def check_python_version() -> Result:
    v = sys.version_info
    ok = (v.major, v.minor) >= MIN_PYTHON
    want = ".".join(str(x) for x in MIN_PYTHON)
    return Result(
        "python version",
        ok,
        f"{v.major}.{v.minor}.{v.micro}" + ("" if ok else f" — need >= {want}"),
    )


def check_venv_is_this_repos() -> Result:
    """A gate run against the wrong interpreter grades the wrong machine."""
    # sys.executable resolves through uv's symlink to the interpreter it
    # installed, so .venv never appears in its parents. sys.prefix is the venv
    # root itself, which is the question being asked.
    prefix = Path(sys.prefix).resolve()
    expected = (ROOT / ".venv").resolve()
    ok = prefix == expected
    return Result(
        "interpreter is this repo's venv",
        ok,
        str(prefix) + ("" if ok else f" — expected {expected}"),
    )


def check_package_imports() -> Result:
    """src-layout: `pca.sandbox.executor` must resolve without an editable install."""
    sys.path.insert(0, str(ROOT / "src"))
    try:
        from pca.sandbox.executor import run  # noqa: F401
    except Exception as exc:  # pragma: no cover - the failure is the message
        return Result("pca package imports", False, f"{type(exc).__name__}: {exc}")
    return Result("pca package imports", True, "pca.sandbox.executor.run resolved")


# The host grammars phase 8 measured (facts.md, 2026-12-01). pyproject.toml declares no runtime
# dependencies, so this gate is the project's environment contract: a fresh host that imports the
# registry but lacks a grammar fails here, by name, instead of on the first TypeScript or Rust parse.
GRAMMARS = (
    ("tree_sitter_typescript", "language_typescript", b"const x: number = 1;"),
    ("tree_sitter_typescript", "language_tsx", b"const el = <div />;"),
    ("tree_sitter_javascript", "language", b"const x = 1;"),
    ("tree_sitter_rust", "language", b"fn f() {}"),
)
GRAMMAR_INSTALL = ("uv pip install --python .venv/bin/python tree-sitter-typescript==0.23.2 "
                   "tree-sitter-javascript==0.25.0 tree-sitter-rust==0.24.2")


def check_grammars_parse() -> Result:
    """Each language adapter's grammar imports and parses a one-line sample without an error node."""
    import importlib

    try:
        from tree_sitter import Language, Parser
    except Exception as exc:  # pragma: no cover - the failure is the message
        return Result("language grammars parse", False, f"tree_sitter: {type(exc).__name__}: {exc}")
    bad = []
    for module, fn, sample in GRAMMARS:
        try:
            lang = Language(getattr(importlib.import_module(module), fn)())
            if Parser(lang).parse(sample).root_node.has_error:
                bad.append(f"{module}.{fn}: error node in {sample!r}")
        except Exception as exc:
            bad.append(f"{module}.{fn}: {type(exc).__name__}: {exc}")
    if bad:
        return Result("language grammars parse", False, "; ".join(bad) + f" -- install with: {GRAMMAR_INSTALL}")
    return Result("language grammars parse", True, "typescript, tsx, javascript and rust parse a sample")


def check_pytest_timeout_is_active() -> Result:
    """Installed is not the same as loaded.

    pyproject.toml sets `timeout = 120`. Without the plugin pytest emits
    `PytestConfigWarning: Unknown config option: timeout` and runs with no
    timeout at all -- which is how a hung test once consumed a six-hour CI job.
    Asking pytest which plugins it loaded is the only honest form of this check.
    """
    if importlib.util.find_spec("pytest_timeout") is None:
        return Result("pytest-timeout active", False, "not installed; `timeout = 120` is inert")
    proc = _run(sys.executable, "-m", "pytest", "--version", "--version")
    if proc.returncode != 0:  # H4: output from a command that failed is not evidence of anything
        tail = " / ".join((proc.stderr or proc.stdout).strip().splitlines()[-2:])
        return Result("pytest-timeout active", False, f"pytest --version exited {proc.returncode}: {tail}")
    loaded = "timeout" in (proc.stdout + proc.stderr)
    return Result(
        "pytest-timeout active",
        loaded,
        "plugin loaded, `timeout = 120` is live" if loaded else "installed but not loaded",
    )


def check_collected_test_count() -> Result:
    """The count, asserted. This is the check the whole file exists for."""
    proc = _run(sys.executable, "-m", "pytest", "--collect-only", "-q")
    out = proc.stdout

    # Three shapes, because pytest has used all of them and a count check that
    # understands one version's output stops counting on upgrade -- silently,
    # which is the exact failure this file exists to prevent.
    n: int | None = None
    if m := re.search(r"(\d+)\s+tests?\s+collected", out):
        n = int(m.group(1))
    elif per_file := re.findall(r"^\S+\.py:\s*(\d+)\s*$", out, re.MULTILINE):
        n = sum(int(x) for x in per_file)
    elif node_ids := [ln for ln in out.splitlines() if "::" in ln]:
        n = len(node_ids)

    if proc.returncode != 0:
        # H4 (review C2, design review D14): the exit status is read before any count. pytest prints
        # "921 tests collected, 1 error" and exits 2 when a module fails to import; a collector that failed
        # with output nothing parses is the same failure. The gate fails whatever the output says.
        tail = " / ".join((out or proc.stderr).strip().splitlines()[-2:])
        counted = f", {n} collected" if n is not None else ""
        return Result(
            "collected test count",
            False,
            f"pytest --collect-only exited {proc.returncode}{counted}: {tail}",
        )
    if n is None:
        tail = (out or proc.stderr).strip().splitlines()[-3:]
        return Result(
            "collected test count",
            False,
            "could not read a count from pytest — " + " / ".join(tail),
        )
    ok = n >= MIN_COLLECTED_TESTS
    return Result(
        "collected test count",
        ok,
        f"{n} collected"
        + ("" if ok else f" — below the declared minimum of {MIN_COLLECTED_TESTS}"),
    )


# Properties of the execution boundary that a refactor must not quietly drop, each
# paired with the exploit that collects if it does. Grepping source is a crude check
# and it is the right crudeness here: it fails on the refactor rather than four weeks
# later on a benchmark, and it costs nothing to run.
SANDBOX_INVARIANTS = (
    ("report.json", "executor.py", "scores from a report file, not the exit code (E01)"),
    ("token", "executor.py", "report carries a token a forgery cannot (E05, E08)"),
    ("FRAUD_FLAGS", "executor.py", "a flagged fraud is zeroed, not returned as 1.0 (E03)"),
    ("os.fork()", "_runner.py", "one fork per test; the scorer runs no solution (E04, E07)"),
    ("_CTL.clear()", "_runner.py", "the child loses the report path and the other tests (E06)"),
    ("require_containment", "verify.py", "verify() refuses to run outside the container"),
    ("--unsafe-paths", "verify.py", "the comment saying git apply is NOT given it, so a patch cannot climb out"),
)


def check_sandbox_invariants_are_present() -> Result:
    """The design properties the agent's safety rests on.

    Phase 1.2 measured six of ten exploits scoring 1.0 against the previous design, so
    these are not hypotheticals: each line names the case that collects when the
    property goes missing. This check used to assert one of them.
    """
    missing = []
    for needle, filename, why in SANDBOX_INVARIANTS:
        src = (ROOT / "src/pca/sandbox" / filename).read_text()
        if needle not in src:
            missing.append(f"{filename}: {why}")
    ok = not missing
    return Result(
        "sandbox design invariants",
        ok,
        f"{len(SANDBOX_INVARIANTS)} present" if ok else "MISSING — " + "; ".join(missing),
    )


# --------------------------------------------------------------------------
# both machines, continued: the held-out gate reads the store and the labelled
# sets, never the GPU, so it is in COMMON and runs on the Mac and the TUF alike
# --------------------------------------------------------------------------

def _set_of(rec: dict) -> str:
    """A record's labelled set, as pca.eval.store.set_of reads it: `set`, else `dataset`, else v1
    (records from before phase 8 name only `dataset`, or nothing, and they are all v1)."""
    return rec.get("set") or rec.get("dataset") or "v1"


def check_held_out_scored_at_most_once(root: Path = ROOT) -> Result:
    """PLAN 5.4: each labelled set's held-out half is scored exactly once, by PCA, in one marked run
    (kind "model", shared `held_out_run`). Any other record on a held-out item fails -- and there must BE
    held-out items, or this protects nothing. One run per SET (5b): v1's run never blocks v2-ts's first."""
    import json

    name = "held-out half scored at most once"
    held: set[tuple[str, str]] = set()  # (labelled set, item id): data/labelled/SET/*.json
    for f in sorted((root / "data" / "labelled").glob("v*/*.json")):
        try:
            item = json.loads(f.read_text())
        except ValueError as exc:
            return Result(name, False, f"{f.name}: unreadable ({exc})")
        if item.get("split") == "held-out":
            held.add((f.parent.name, item["id"]))
    if not held:
        return Result(name, False, "no held-out items found: nothing to protect")
    store = root / "results" / "store" / "records.jsonl"
    lines = store.read_text().splitlines() if store.exists() else []
    recs = [r for r in map(json.loads, filter(str.strip, lines)) if (_set_of(r), r.get("item")) in held]
    if not recs:
        return Result(name, True, f"{len(held)} held-out items, {len(lines)} store records, none scored yet")
    kinds = sorted({str(r.get("kind")) for r in recs if r.get("kind") != "model"})
    if kinds:
        return Result(name, False, f"held-out items touched by {', '.join(kinds)}")
    if any(not r.get("held_out_run") for r in recs):
        return Result(name, False, "held-out records with no held_out_run marker")
    by_set: dict[str, list[dict]] = {}
    for r in recs:
        by_set.setdefault(_set_of(r), []).append(r)
    runs = {s: sorted({str(r["held_out_run"]) for r in rs}) for s, rs in sorted(by_set.items())}
    twice = [f"{s} scored {len(rs)} times: {', '.join(rs[:3])}" for s, rs in runs.items() if len(rs) > 1]
    if twice:
        return Result(name, False, "; ".join(twice))
    return Result(
        name, True,
        "scored once per set: " + "; ".join(
            f"{s} in run {runs[s][0]}: {len(rs)} records on {len({r['item'] for r in rs})} items"
            for s, rs in sorted(by_set.items())),
    )


# --------------------------------------------------------------------------
# TUF only
# --------------------------------------------------------------------------

def check_cuda_allocates() -> Result:
    """Allocate, do not ask.

    `torch.cuda.is_available()` and a working card are different questions, and
    so are `nvidia-smi` and CUDA: on 2026-11-20 this machine had a broken NVML
    userspace library, nvidia-smi refused to start, three planning documents
    recorded CUDA as down, and a 512 MiB allocation succeeded.
    """
    code = (
        "import torch;"
        "x=torch.zeros(128,1024,1024,dtype=torch.float16,device='cuda');"
        "torch.cuda.synchronize();"
        "f,t=torch.cuda.mem_get_info();"
        "print(torch.cuda.get_device_capability(), round(f/2**20), round(t/2**20))"
    )
    proc = _run(sys.executable, "-c", code)
    ok = proc.returncode == 0
    detail = proc.stdout.strip() if ok else proc.stderr.strip().splitlines()[-1:]
    return Result("cuda allocates a real tensor", ok, str(detail))


def check_torchvision_matches_torch() -> Result:
    """The failure this prevents: `operator torchvision::nms does not exist`.

    requirements/cuda.txt protects torch from the PyPI CPU wheel and cannot
    protect torchvision, which resolves to the plain PyPI build whose compiled
    ops will not load against torch+cu128. unsloth then fails at import, long
    after the install reported success. The fix is documented; a documented fix
    is not a build step, so it is asserted here.
    """
    code = "import torch, torchvision; print(torch.__version__, torchvision.__version__)"
    proc = _run(sys.executable, "-c", code)
    if proc.returncode != 0:
        return Result("torchvision matches torch", False, proc.stderr.strip().splitlines()[-1])
    torch_v, tv_v = proc.stdout.split()
    torch_tag = torch_v.split("+")[1] if "+" in torch_v else ""
    tv_tag = tv_v.split("+")[1] if "+" in tv_v else ""
    ok = bool(torch_tag) and torch_tag == tv_tag
    return Result(
        "torchvision matches torch",
        ok,
        f"torch {torch_v} / torchvision {tv_v}"
        + ("" if ok else " — rebuild torchvision from the cu128 index, see requirements/cuda.txt"),
    )


def check_bf16_supported() -> Result:
    proc = _run(sys.executable, "-c", "import torch; print(torch.cuda.is_bf16_supported())")
    ok = proc.returncode == 0 and proc.stdout.strip() == "True"
    return Result("bf16 supported", ok, proc.stdout.strip() or proc.stderr.strip()[-80:])


COMMON = [
    check_python_version,
    check_venv_is_this_repos,
    check_package_imports,
    check_grammars_parse,
    check_pytest_timeout_is_active,
    check_collected_test_count,
    check_sandbox_invariants_are_present,
    check_held_out_scored_at_most_once,
]
LINUX_ONLY = [check_cuda_allocates, check_torchvision_matches_torch, check_bf16_supported]


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--verbose", action="store_true")
    args = ap.parse_args()

    machine = platform.system()
    checks = COMMON + (LINUX_ONLY if machine == "Linux" else [])
    declared = DECLARED_CHECKS.get(machine)

    if declared is None:
        print(f"FAIL  this gate declares no check count for {machine!r}.")
        print("      Add one to DECLARED_CHECKS rather than letting it pass by default.")
        return 2

    print(f"pca environment gate — {machine}, {len(checks)} checks declared {declared}\n")

    results = [c() for c in checks]
    for r in results:
        mark = "ok  " if r.ok else "FAIL"
        line = f"  {mark}  {r.name}"
        if args.verbose or not r.ok:
            line += f"\n          {r.detail}"
        print(line)

    ran, passed = len(results), sum(r.ok for r in results)
    print(f"\n{passed}/{ran} passed")

    # Absence of evidence is not success. A gate that ran fewer checks than it
    # declares has been quietly hollowed out, and that must read as a failure
    # rather than as a clean run.
    if ran != declared:
        print(f"FAIL  ran {ran} checks, declares {declared} for {machine}.")
        print("      A check was deleted or skipped. Fix it, or update DECLARED_CHECKS on purpose.")
        return 2
    if passed != ran:
        return 1
    print("all checks passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
