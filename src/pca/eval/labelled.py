"""The labelled set — phase 3.2. Real bug fixes from a repository's own history, validated.

    harvest(upstream, commit, workdir, make_verifier) -> Item | Skip
    materialize(upstream, item, dest)                 the checkout the loop and the scorers run on
    pca eval harvest --set NAME                       items go to data/labelled/NAME (default v1)
    load_all(set=NAME)                                the items of one set
    parse_patch(diff) -> [Hunk]                       which ORIGINAL lines a fix changes

**An item is a commit that fixed something its tests can see.** The checkout is the commit's
parent plus *only* the commit's test changes -- the state a developer is in when a new test
exposes the bug. The item is kept only if, run in the sandbox:

    the selected tests FAIL on that checkout          (otherwise there is nothing to fix)
    the same tests PASS with the commit's source fix  (otherwise the answer key is not an answer)

This is the fail-to-pass rule SWE-bench uses. It throws out refactors, features whose tests pass
either way, and fixes that need files the agent cannot write (translations, data). Every skip
says why, so a thin set is explained rather than mysterious.

**What the checkout needs and the repository does not ship** -- a `_version.py` that hatch-vcs or
setuptools-scm generates at install time -- is written by `prepare()`, as a developer's one-time
`pip install -e .` would. Found by hand on humanize (results/09); automated here.

Every item records the source and licence of its repository. Evaluating on an item is not
redistributing the project; the item file carries only the diffs, with attribution.
"""

from __future__ import annotations

import fnmatch
import json
import os
import re
import shutil
import subprocess
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from pathlib import Path

from pca.agent.env import _generated_files, _pyproject
from pca.check.infile import _diff, _ranges_fn, protect_texts
from pca.lang import Adapter, for_repo
from pca.sandbox.verify import TEST_PATH, Report  # noqa: F401  (L.TEST_PATH stays importable)

DATASET = "v1"
DATA_ROOT = Path(__file__).resolve().parents[3] / "data" / "labelled"
DATA_DIR = DATA_ROOT / DATASET
_SET_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")


def set_dir(name: str) -> Path:
    """data/labelled/NAME. v1 is DATA_DIR, looked up at call time so it can be pointed elsewhere."""
    if not _SET_NAME.match(name) or ".." in name:
        raise ValueError(f"not a labelled set name: {name!r}")
    return DATA_DIR if name == DATASET else DATA_ROOT / name


# ---------------------------------------------------------------------------------- diffs


@dataclass
class Hunk:
    path: str
    old_start: int
    old_count: int
    new_start: int
    new_count: int
    lines: list[str]  # each starts with " ", "-" or "+"

    def ops(self) -> tuple[list[int], dict[int, list[str]]]:
        """(deleted ORIGINAL line numbers, {original line k: lines inserted after k})."""
        deleted, inserted = self.ops_text()
        return [k for k, _ in deleted], inserted

    def ops_text(self) -> tuple[list[tuple[int, str]], dict[int, list[str]]]:
        """Like ops(), with each deleted line's text."""
        deleted: list[tuple[int, str]] = []
        inserted: dict[int, list[str]] = {}
        k = self.old_start - 1  # the last original line consumed
        for ln in self.lines:
            tag, text = ln[:1], ln[1:]
            if tag == " ":
                k += 1
            elif tag == "-":
                k += 1
                deleted.append((k, text))
            elif tag == "+":
                inserted.setdefault(k, []).append(text)
        return deleted, inserted

    def required(self, doc: set[int], comments: tuple[str, ...] = ("#",)) -> tuple[list[int], list[int]]:
        """The changes a fix NEEDS: (deleted lines, insertion points), leaving out blank lines,
        comments and docstring text. Documentation a fix updates in passing is not something a model
        must see to make the tests pass -- the first recall run counted five prose docstring edits
        as context misses (results/12). Those are reported separately, never hidden."""
        deleted, inserted = self.ops_text()
        req_del = [k for k, t in deleted if not _trivial(t, comments) and k not in doc]
        req_ins = [k for k, lines in inserted.items()
                   if any(not _trivial(t, comments) for t in lines) and not (k in doc and k + 1 in doc)]
        return req_del, sorted(req_ins)


def anchors(k: int, blank: set[int]) -> tuple[int, int]:
    """The nearest non-blank original lines around an insertion after line k: (before, after).

    An insertion in a run of blank lines between two functions can be made by appending to the one
    above or prepending to the one below; humanize 9627694 inserts at a blank line 42 between two
    shown functions, and the first rule -- only the two immediate neighbours count -- called it
    invisible (results/12)."""
    j = k
    while j >= 1 and j in blank:
        j -= 1
    m = k + 1
    while m in blank:
        m += 1
    return j, m


def blank_lines(text: str) -> set[int]:
    return {i for i, ln in enumerate(text.split("\n"), 1) if not ln.strip()}


def _trivial(line: str, comments: tuple[str, ...] = ("#",)) -> bool:
    t = line.strip()
    return not t or t.startswith(comments)


def _syntax_fn(adapter: Adapter | None, name: str) -> Callable | None:
    if adapter is None:
        return None
    try:
        mod = adapter.syntax()
    except (NotImplementedError, ImportError):
        return None
    return getattr(mod, name, None)


def docstring_owners(text: str, adapter: Adapter | None = None) -> dict[int, int]:
    """{docstring line: the line of the def/class that owns it (0 for the module docstring)}."""
    fn = _syntax_fn(adapter, "docstring_owners")
    if fn is not None:
        return fn(text)
    if adapter is not None and adapter.name != "python":
        return {}
    import tree_sitter_python as tsp
    from tree_sitter import Language, Parser
    tree = Parser(Language(tsp.language())).parse(text.encode())
    out: dict[int, int] = {}

    def first_string(block, owner: int) -> None:
        kids = [c for c in block.named_children if c.type != "comment"]
        if kids and kids[0].type == "expression_statement" and kids[0].named_children \
                and kids[0].named_children[0].type == "string":
            lit = kids[0].named_children[0]
            for ln in range(lit.start_point[0] + 1, lit.end_point[0] + 2):
                out[ln] = owner

    first_string(tree.root_node, 0)
    stack = [tree.root_node]
    while stack:
        n = stack.pop()
        if n.type in ("function_definition", "class_definition"):
            body = n.child_by_field_name("body")
            if body is not None:
                first_string(body, n.start_point[0] + 1)
        stack.extend(n.children)
    return out


def defined_names(text: str, adapter: Adapter | None = None) -> set[str]:
    """Every function and class name defined anywhere in `text`."""
    fn = _syntax_fn(adapter, "defined_names")
    if fn is not None:
        return fn(text)
    if adapter is not None and adapter.name != "python":
        return set()
    import tree_sitter_python as tsp
    from tree_sitter import Language, Parser
    tree = Parser(Language(tsp.language())).parse(text.encode())
    out, stack = set(), [tree.root_node]
    while stack:
        n = stack.pop()
        if n.type in ("function_definition", "class_definition"):
            name = n.child_by_field_name("name")
            if name is not None:
                out.add(name.text.decode())
        stack.extend(n.children)
    return out


def apply_ops(text: str, deleted: set[int], inserted: dict[int, list[str]]) -> str:
    """`text` with a fix's line deletions and insertions applied."""
    old = text.split("\n")
    out = list(inserted.get(0, []))
    for i, line in enumerate(old, 1):
        if i not in deleted:
            out.append(line)
        out += inserted.get(i, [])
    return "\n".join(out)


_OWNER = re.compile(r"\s*(?:async\s+)?(?:def|class)\s+(\w+)")


def removed_owners(text: str, fixed: str, adapter: Adapter | None = None) -> set[int]:
    """Lines of the defs/classes in `text` that no longer exist, by name, in `fixed`."""
    lines, survivors = text.split("\n"), defined_names(fixed, adapter)
    out = set()
    for owner in set(docstring_owners(text, adapter).values()) - {0}:
        m = _OWNER.match(lines[owner - 1])
        if m and m.group(1) not in survivors:
            out.add(owner)
    return out


def optional_doc_lines(text: str, fixed: str, adapter: Adapter | None = None) -> set[int]:
    """Docstring lines a fix may change without the model seeing them: those whose function or class
    still exists after the fix. Two wrong rules came first (results/12): treating every docstring as
    optional left an orphaned docstring when humanize 0f5d294 deleted `_carry` outright; treating a
    deleted def LINE as a deleted function broke signature changes (ffdf407, 9627694), whose def line
    is deleted and re-inserted while the function survives. Survival is decided by name."""
    gone = removed_owners(text, fixed, adapter)
    return {ln for ln, owner in docstring_owners(text, adapter).items() if owner == 0 or owner not in gone}


def docstring_lines(text: str) -> set[int]:
    """1-based line numbers of every module, class and function docstring in `text`."""
    import tree_sitter_python as tsp
    from tree_sitter import Language, Parser
    tree = Parser(Language(tsp.language())).parse(text.encode())
    out: set[int] = set()

    def first_string(block) -> None:
        kids = [c for c in block.named_children if c.type != "comment"]
        if kids and kids[0].type == "expression_statement" and kids[0].named_children \
                and kids[0].named_children[0].type == "string":
            lit = kids[0].named_children[0]
            out.update(range(lit.start_point[0] + 1, lit.end_point[0] + 2))

    stack = [tree.root_node]
    first_string(tree.root_node)
    while stack:
        n = stack.pop()
        if n.type in ("function_definition", "class_definition"):
            body = n.child_by_field_name("body")
            if body is not None:
                first_string(body)
        stack.extend(n.children)
    return out


_HUNK = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")


def parse_patch(diff: str) -> list[Hunk]:
    """Hunks of a unified diff (git style, a/ b/ prefixes). Keeps line endings out of the text."""
    hunks: list[Hunk] = []
    path = ""
    cur: Hunk | None = None
    for raw in diff.splitlines():
        if raw.startswith("+++ "):
            target = raw[4:].strip()
            path = target[2:] if target.startswith("b/") else target
            cur = None
        elif raw.startswith("--- "):
            cur = None
        elif m := _HUNK.match(raw):
            cur = Hunk(path, int(m.group(1)), int(m.group(2) or 1), int(m.group(3)), int(m.group(4) or 1), [])
            hunks.append(cur)
        elif cur is not None and raw[:1] in (" ", "-", "+"):
            cur.lines.append(raw)
        elif cur is not None and raw.startswith("\\"):
            continue  # "\ No newline at end of file"
    return hunks


# ----------------------------------------------------------------------------------- items


@dataclass
class Item:
    id: str
    repo: str  # "owner/name"
    url: str
    licence: str
    commit: str
    parent: str
    title: str
    src_patch: str  # the human fix: non-test source changes, in-file tests split out
    test_patch: str  # applied to the checkout; never shown to the model as a fix
    src_files: list[str]
    test_files: list[str]
    selector: list[str]  # selector entries of the fail-to-pass tests (the adapter's node ids)
    fail_to_pass: list[str]  # JUnit ids that fail before and pass after
    baseline_failures: list[dict]  # what the loop sees on the unpatched checkout
    generated: list[str] = field(default_factory=list)  # files prepare() wrote
    split: str = "dev"
    dataset: str = DATASET
    body: str = ""
    notes: str = ""
    lang: str = "python"  # the adapter's name; items saved before phase 8 are Python
    env_key: str | None = None  # the dependency key of the checkout; "" = no image needed; None = not recorded
    infile_tests: list[str] = field(default_factory=list)  # source files whose in-file tests the item changes

    def to_json(self) -> str:
        return json.dumps(asdict(self), indent=2) + "\n"

    @staticmethod
    def load(path: str | Path) -> Item:
        return Item(**json.loads(Path(path).read_text()))


@dataclass
class Skip:
    commit: str
    reason: str


def git(repo: str | Path, *args: str, input: str | None = None) -> str:
    r = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, input=input, timeout=120)
    if r.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)}: {r.stderr.strip()[:400]}")
    return r.stdout


_ROOT_INPUTS: dict[str, tuple[str, ...]] = {
    "python": ("pyproject.toml", "setup.py", "setup.cfg", "uv.lock"),
    "rust": ("rust-toolchain", "rust-toolchain.toml", ".cargo/config", ".cargo/config.toml"),
    # pnpm and Yarn Berry install settings (SK allowed corepack, 2026-12-02; T33 hashes these too).
    "typescript": (".npmrc", ".yarnrc.yml", "pnpm-workspace.yaml", ".pnpmfile.cjs"),
}
_ANY_DEPTH_INPUTS: dict[str, tuple[str, ...]] = {
    "rust": ("Cargo.toml", "Cargo.lock"),
    "typescript": ("package.json", "package-lock.json", "npm-shrinkwrap.json", "yarn.lock", "pnpm-lock.yaml"),
}
# Directories whose files feed the image: a vendored Yarn release, Yarn plugins, and patched dependencies.
_PREFIX_INPUTS: dict[str, tuple[str, ...]] = {
    "typescript": (".yarn/releases/", ".yarn/plugins/", ".yarn/patches/", "patches/"),
}
_PY_REQUIREMENTS = re.compile(r"^requirements[^/]*\.txt$")


def dependency_inputs(lang: str, paths: list[str]) -> list[str]:
    """The paths among `paths` that feed `lang`'s environment image (D45): root files for Python and Rust's
    toolchain/config, manifests and lockfiles at any depth for Rust workspaces and Node, and Node's root
    install settings and input directories."""
    out = []
    for p in paths:
        base = p.rsplit("/", 1)[-1]
        if (p in _ROOT_INPUTS.get(lang, ()) or base in _ANY_DEPTH_INPUTS.get(lang, ())
                or p.startswith(_PREFIX_INPUTS.get(lang, ()))
                or (lang == "python" and _PY_REQUIREMENTS.match(p))):
            out.append(p)
    return out


def dependency_key(dest: str, lang: str) -> str:
    """The key of the environment image the checkout needs; "" when it needs none (the base image).
    UnsupportedLanguage when `lang` has no environment module."""
    from pca.agent import env
    if lang == "python":
        spec = env.detect(dest)
        return env.env_key(spec) if spec.needed else ""
    mod = env.env_module(lang)
    spec = mod.detect(dest)
    return mod.env_key(spec) if spec.needed else ""


@dataclass
class Scan:
    commits: list[str]  # candidate commits, newest first
    scanned: int  # commits git log returned, root commits included
    scan_s: float


def _kinds(adapter: Adapter, files: list[str]) -> tuple[list[str], list[str]]:
    """(non-test source files, test files) among `files`, in their order. A file under a name the sandbox
    copy drops (the adapter's `ignore`, e.g. TypeScript's dist/ and build/) is neither: a patch to it never
    applies there (Fuse commits its dist/ bundles with each fix; 2026-12-02)."""
    dropped = tuple(getattr(adapter, "ignore", ()))
    files = [f for f in files if not any(fnmatch.fnmatch(part, pat) for part in f.split("/") for pat in dropped)]
    src = [f for f in files if adapter.is_source(f) and not adapter.is_test_path(f)]
    tests = [f for f in files if adapter.is_source(f) and adapter.is_test_path(f)]
    return src, tests


def scan(upstream: str | Path, adapter: Adapter | None = None, *, since: str = "2024-01-01",
         limit: int | None = None) -> Scan:
    """Candidate fix commits from ONE batched git log of parents and changed paths (no diffs)."""
    from pca.index.project import HISTORY_COMMITS
    t0 = time.perf_counter()
    upstream = str(upstream)
    adapter = adapter or for_repo(upstream)
    in_file = _ranges_fn(adapter) is not None
    out = git(upstream, "-c", "core.quotepath=off", "log", "--no-merges", f"--since={since}",
              "-n", str(limit or HISTORY_COMMITS), "--format=%x1e%H%x1f%P", "--name-only", "--", ".")
    commits: list[str] = []
    scanned = 0
    for chunk in out.split("\x1e"):
        lines = chunk.splitlines()
        if not lines or "\x1f" not in lines[0]:
            continue
        scanned += 1
        sha, parents = lines[0].split("\x1f", 1)
        if not parents.strip():
            continue  # the root commit has no parent to be a fix against
        src, tests = _kinds(adapter, [p for p in lines[1:] if p.strip()])
        if src and (tests or in_file):
            commits.append(sha)
    return Scan(commits, scanned, time.perf_counter() - t0)


@dataclass
class Split:
    fix: str  # the source fix, applying on parent + test changes
    tests: str  # the in-file test changes, applying on the parent
    fix_files: list[str]  # source files the fix changes
    test_paths: list[str]  # source files whose in-file tests changed


def _show(upstream: str, rev: str, path: str) -> str | None:
    r = subprocess.run(["git", "-C", upstream, "show", f"{rev}:{path}"], capture_output=True, timeout=120)
    return r.stdout.decode("utf-8") if r.returncode == 0 else None


def split_in_file(upstream: str, parent: str, commit: str, src_files: list[str], adapter: Adapter,
                  scratch: Path) -> Split:
    """A commit's source changes split by T25's line split (D42): hunks inside the parent's or the fix's
    test ranges are test changes, the rest the fix. ValueError for a file this phase does not split."""
    full = git(upstream, "diff", parent, commit, "--", *src_files) if src_files else ""
    ranges = _ranges_fn(adapter)
    if ranges is None or not src_files:
        return Split(full, "", list(src_files), [])
    at_commit: dict[str, str] = {}
    if scratch.exists():
        shutil.rmtree(scratch)
    try:
        for p in src_files:
            old, new = _show(upstream, parent, p), _show(upstream, commit, p)
            if old is None or new is None:
                text = new if old is None else old
                if text and ranges(text):
                    raise ValueError(f"in-file tests in {p}, a file the fix creates or deletes, "
                                     "are not split this phase")
                continue
            target = scratch / p
            target.parent.mkdir(parents=True, exist_ok=True)
            with open(target, "w", encoding="utf-8", newline="") as fh:
                fh.write(new)
            at_commit[p] = new
        if not at_commit:
            return Split(full, "", list(src_files), [])
        reverse = git(upstream, "diff", commit, parent, "--", *at_commit)
        prot = protect_texts(str(scratch), reverse, lambda path: adapter if adapter.is_source(path) else None)
    finally:
        shutil.rmtree(scratch, ignore_errors=True)
    if not prot.texts:
        return Split(full, "", list(src_files), [])
    rest = [p for p in src_files if p not in prot.texts]
    fix = git(upstream, "diff", parent, commit, "--", *rest) if rest else ""
    tests, fix_files, test_paths = "", list(rest), []
    for p in src_files:
        if p not in prot.texts:
            continue
        middle, before, after = prot.texts[p], prot.patched[p], at_commit[p]
        if middle != before:
            tests += _diff(p, before, middle)
            test_paths.append(p)
        if middle != after:
            fix += _diff(p, middle, after)
            fix_files.append(p)
    return Split(fix, tests, [p for p in src_files if p in fix_files], test_paths)


def dev_version(describe: str) -> tuple[str, tuple]:
    """`git describe --tags --long` → the setuptools-scm guess-next-dev version, e.g.
    4.16.0-20-g14965a7 → 4.16.1.dev20. Anything unparseable → 0.0.0.dev0."""
    m = re.match(r"v?(\d+)\.(\d+)\.(\d+)-(\d+)-g[0-9a-f]+$", describe.strip())
    if not m:
        return "0.0.0.dev0", (0, 0, 0, "dev0")
    a, b, c, n = (int(x) for x in m.groups())
    return f"{a}.{b}.{c + 1}.dev{n}", (a, b, c + 1, f"dev{n}")


def prepare(dest: str | Path) -> list[str]:
    """Write the build-generated files the checkout lacks; return their paths."""
    dest = Path(dest)
    data, _ = _pyproject(dest)
    written = []
    for rel in _generated_files(data):
        target = dest / rel
        if target.exists():
            continue
        try:
            describe = git(dest, "describe", "--tags", "--long")
        except RuntimeError:
            describe = ""
        version, vt = dev_version(describe)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(
            "# Written by PCA's harvester as a developer's one-time setup: `pip install -e .`\n"
            "# would generate this file. It is git-ignored upstream.\n"
            f"__version__ = version = {version!r}\n"
            f"__version_tuple__ = version_tuple = {vt!r}\n"
        )
        written.append(rel)
    return written


def materialize(upstream: str | Path, commit_parent: str, test_patch: str, dest: str | Path) -> list[str]:
    """A fresh checkout at `commit_parent` with `test_patch` applied and generated files written."""
    dest = Path(dest)
    if dest.exists():
        shutil.rmtree(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "clone", "-q", str(upstream), str(dest)], check=True, capture_output=True, timeout=300)
    git(dest, "checkout", "-q", commit_parent)
    if test_patch.strip():
        git(dest, "apply", "--whitespace=nowarn", "-", input=test_patch)
    return prepare(dest)


def _function_ids(junit_ids: list[str], repo: str, adapter: Adapter | None = None) -> list[str]:
    if adapter is not None and adapter.name != "python":
        ids: list[str] = []
        for t in junit_ids:
            nid = adapter.nodeid(t, repo)
            if nid and nid not in ids:
                ids.append(nid)
        return ids
    from pca.agent.loop import nodeid_from_junit
    out = []
    for t in junit_ids:
        nid = re.sub(r"\[.*\]$", "", nodeid_from_junit(t, repo))
        if not nid:  # a module that fails to import: junit names the module, the selector is its file
            path = t.replace(".", "/") + ".py"
            nid = path if (Path(repo) / path).is_file() else ""
        if nid and nid not in out:
            out.append(nid)
    return out


def _failing(r: Report) -> set[str]:
    return {f.test for f in r.failures}


def _executed(r: Report) -> int:
    return r.passed + r.failed + r.errored


def _target_evidence(verify: Callable, src_patch: str, entry: str, targets: list[str]) -> str:
    """'' when the selector entry `entry` fails, executed, on the parent and passes, executed, on the fix
    (D5); else why not. A Report names only failures, so passes and skips are checked by conservation."""
    b = verify(None, [entry])
    a = verify(src_patch, [entry])
    if b.status not in ("fail", "error"):
        return f"target {entry} does not fail on its own on the parent ({b.status})"
    absent = sorted(t for t in targets if t not in _failing(b))
    if absent:
        return f"target {entry} does not fail on its own on the parent: {absent[:3]} absent"
    if a.status != "pass" or a.failed or a.errored:
        return f"target {entry} does not pass on the fix ({a.status})"
    if a.passed < 1 or a.passed != _executed(b) or a.skipped != b.skipped:
        return (f"target {entry} is not executed and passed on the fix: {a.passed} passed, {a.skipped} "
                f"skipped after; {_executed(b)} executed, {b.skipped} skipped before")
    return ""


def _parity(sel_before: Report, sel_after: Report, ref_before: Report, ref_after: Report,
            in_selector: Callable[[str], bool]) -> str:
    """'' when the selected runs agree with the reference whole-file runs (D46); else why not."""
    want = {t for t in _failing(ref_before) if in_selector(t)}
    if _failing(sel_before) != want:
        return (f"parity: the selected run fails {sorted(_failing(sel_before))[:3]}, "
                f"the whole-file run {sorted(want)[:3]}")
    left = sorted(_failing(sel_after) | {t for t in _failing(ref_after) if in_selector(t)})
    if left:
        return f"parity: selected tests still fail on the fix: {left[:3]}"
    if _executed(sel_before) != _executed(sel_after) or sel_before.skipped != sel_after.skipped:
        return (f"parity: the selected run executes {_executed(sel_before)} and skips {sel_before.skipped} "
                f"on the parent, {_executed(sel_after)} and {sel_after.skipped} on the fix")
    if _executed(sel_before) > _executed(ref_before) or sel_before.skipped > ref_before.skipped:
        return (f"parity: the selected run executes {_executed(sel_before)} and skips {sel_before.skipped}, "
                f"more than the whole-file run's {_executed(ref_before)} and {ref_before.skipped}")
    return ""


def harvest(
    upstream: str | Path,
    commit: str,
    workdir: str | Path,
    make_verifier: Callable[[str], Callable],
    *,
    repo: str,
    url: str,
    licence: str,
    split: str = "dev",
    log: Callable[[str], None] = lambda _m: None,
    dataset: str = DATASET,
    adapter: Adapter | None = None,
    dep_key: Callable[[str, str], str] | None = None,
) -> Item | Skip:
    """One commit → a validated Item, or a Skip that says why."""
    upstream = str(upstream)
    adapter = adapter or for_repo(upstream)
    dep_key = dep_key or dependency_key  # looked up at call time, so tests can replace it
    commit = git(upstream, "rev-parse", commit).strip()
    parent = git(upstream, "rev-parse", f"{commit}^").strip()
    files = [f for f in git(upstream, "diff", "--name-only", parent, commit).splitlines() if f]
    src_files, test_files = _kinds(adapter, files)
    both = f"needs both a source change and a test change in {adapter.name} files"
    if not src_files or not (test_files or _ranges_fn(adapter) is not None):
        return Skip(commit, both)
    deps = dependency_inputs(adapter.name, files)
    if deps:
        return Skip(commit, f"the fix changes dependency inputs, not rebuilt this phase: {deps[:3]}")
    short = commit[:7]
    try:
        cut = split_in_file(upstream, parent, commit, src_files, adapter, Path(workdir) / f".split-{short}")
    except ValueError as e:
        return Skip(commit, str(e))
    src_patch = cut.fix
    test_patch = (git(upstream, "diff", parent, commit, "--", *test_files) if test_files else "") + cut.tests
    if not src_patch.strip() or not test_patch.strip():
        return Skip(commit, both)
    title = git(upstream, "log", "-1", "--format=%s", commit).strip()
    body = git(upstream, "log", "-1", "--format=%b", commit).strip()

    dest = Path(workdir) / f"{repo.split('/')[-1]}-{short}"
    generated = materialize(upstream, parent, test_patch, dest)
    try:
        key = dep_key(str(dest), adapter.name)
    except Exception as e:  # no environment module for this language: a recorded skip, not a crash
        return Skip(commit, f"no dependency key: {e}")

    try:
        verify = make_verifier(str(dest))
    except Exception as e:  # an unbuilt env or no Docker is a skip with a reason, not a crash
        return Skip(commit, f"no verifier: {e}")
    present = [f for f in [*test_files, *cut.test_paths] if (dest / f).exists()]
    before = verify(None, present)
    if before.status not in ("fail", "error"):
        return Skip(commit, f"the new tests do not fail before the fix ({before.status})")
    after = verify(src_patch, present)
    if after.status == "patch_rejected":
        return Skip(commit, f"the source fix does not apply on its own: {after.detail[:200]}")
    f2p = sorted(_failing(before) - _failing(after))
    if not f2p:
        return Skip(commit, "no test goes from failing to passing with the source fix")
    newly = sorted(_failing(after) - _failing(before))
    if newly:
        return Skip(commit, f"the source fix alone breaks other selected tests: {newly[:3]}")
    selector = _function_ids(f2p, str(dest), adapter)
    seen = verify(None, selector)  # exactly what the loop's baseline will see
    if seen.status not in ("fail", "error") or not seen.failures:
        return Skip(commit, f"the selected test functions do not fail as a unit ({seen.status})")

    def in_selector(t: str) -> bool:
        ids = _function_ids([t], str(dest), adapter)
        return bool(ids) and ids[0] in selector

    for entry in selector:  # D5: every retained target fails and passes, executed
        targets = [t for t in f2p if _function_ids([t], str(dest), adapter)[:1] == [entry]]
        why = _target_evidence(verify, src_patch, entry, targets)
        if why:
            return Skip(commit, why)
    fixed = verify(src_patch, selector)
    why = _parity(seen, fixed, before, after, in_selector)  # D46: before/after are the whole-file runs
    if why:
        return Skip(commit, why)
    log(f"item      {short}  {len(f2p)} fail-to-pass · {title[:60]}")
    return Item(
        id=f"{repo.split('/')[-1]}-{short}", repo=repo, url=url, licence=licence, commit=commit, parent=parent,
        title=title, body=body, src_patch=src_patch, test_patch=test_patch, src_files=cut.fix_files,
        test_files=test_files, selector=selector, fail_to_pass=f2p,
        baseline_failures=[asdict(f) for f in seen.failures], generated=generated, split=split,
        dataset=dataset, lang=adapter.name, env_key=key, infile_tests=cut.test_paths,
    )


def save(item: Item, data_dir: Path | None = None) -> Path:
    data_dir = data_dir or set_dir(item.dataset)  # looked up at call time, so tests can point it elsewhere
    data_dir.mkdir(parents=True, exist_ok=True)
    p = data_dir / f"{item.id}.json"
    p.write_text(item.to_json())
    return p


def load_all(data_dir: Path | None = None, split: str | None = None, *, set: str | None = None) -> list[Item]:
    """The items of one set: `data_dir` if given, else data/labelled/SET, else v1 (DATA_DIR)."""
    root = data_dir or (DATA_DIR if set is None else set_dir(set))
    items = [Item.load(p) for p in sorted(root.glob("*.json"))]
    return [i for i in items if split is None or i.split == split]


def checkout_path(item: Item, root: str | Path) -> Path:
    return Path(root) / item.id


def ensure_checkout(item: Item, upstream: str | Path, root: str | Path) -> Path:
    """The item's checkout, re-created from the item file if it is missing."""
    dest = checkout_path(item, root)
    if not (dest / ".git").exists():
        materialize(upstream, item.parent, item.test_patch, dest)
    return dest


def default_root() -> Path:
    return Path(os.environ.get("PCA_LABELLED_ROOT", Path.home() / ".cache" / "pca" / "labelled"))
