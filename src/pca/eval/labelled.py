"""The labelled set — phase 3.2. Real bug fixes from a repository's own history, validated.

    harvest(upstream, commit, workdir, make_verifier) -> Item | Skip
    materialize(upstream, item, dest)                 the checkout the loop and the scorers run on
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

import json
import os
import re
import shutil
import subprocess
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from pathlib import Path

from pca.agent.env import _generated_files, _pyproject
from pca.sandbox.verify import TEST_PATH, Report

DATASET = "v1"
DATA_DIR = Path(__file__).resolve().parents[3] / "data" / "labelled" / DATASET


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

    def required(self, doc: set[int]) -> tuple[list[int], list[int]]:
        """The changes a fix NEEDS: (deleted lines, insertion points), leaving out blank lines,
        comments and docstring text. Documentation a fix updates in passing is not something a model
        must see to make the tests pass -- the first recall run counted five prose docstring edits
        as context misses (results/12). Those are reported separately, never hidden."""
        deleted, inserted = self.ops_text()
        req_del = [k for k, t in deleted if not _trivial(t) and k not in doc]
        req_ins = [k for k, lines in inserted.items()
                   if any(not _trivial(t) for t in lines) and not (k in doc and k + 1 in doc)]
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


def _trivial(line: str) -> bool:
    t = line.strip()
    return not t or t.startswith("#")


def docstring_owners(text: str) -> dict[int, int]:
    """{docstring line: the line of the def/class that owns it (0 for the module docstring)}."""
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


def defined_names(text: str) -> set[str]:
    """Every function and class name defined anywhere in `text`."""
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


def removed_owners(text: str, fixed: str) -> set[int]:
    """Lines of the defs/classes in `text` that no longer exist, by name, in `fixed`."""
    lines, survivors = text.split("\n"), defined_names(fixed)
    out = set()
    for owner in set(docstring_owners(text).values()) - {0}:
        m = _OWNER.match(lines[owner - 1])
        if m and m.group(1) not in survivors:
            out.add(owner)
    return out


def optional_doc_lines(text: str, fixed: str) -> set[int]:
    """Docstring lines a fix may change without the model seeing them: those whose function or class
    still exists after the fix. Two wrong rules came first (results/12): treating every docstring as
    optional left an orphaned docstring when humanize 0f5d294 deleted `_carry` outright; treating a
    deleted def LINE as a deleted function broke signature changes (ffdf407, 9627694), whose def line
    is deleted and re-inserted while the function survives. Survival is decided by name."""
    gone = removed_owners(text, fixed)
    return {ln for ln, owner in docstring_owners(text).items() if owner == 0 or owner not in gone}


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
    src_patch: str  # the human fix: non-test Python files only
    test_patch: str  # applied to the checkout; never shown to the model as a fix
    src_files: list[str]
    test_files: list[str]
    selector: list[str]  # test functions with fail-to-pass cases (pytest node ids)
    fail_to_pass: list[str]  # JUnit ids that fail before and pass after
    baseline_failures: list[dict]  # what the loop sees on the unpatched checkout
    generated: list[str] = field(default_factory=list)  # files prepare() wrote
    split: str = "dev"
    dataset: str = DATASET
    body: str = ""
    notes: str = ""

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


def _function_ids(junit_ids: list[str], repo: str) -> list[str]:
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
) -> Item | Skip:
    """One commit → a validated Item, or a Skip that says why."""
    upstream = str(upstream)
    commit = git(upstream, "rev-parse", commit).strip()
    parent = git(upstream, "rev-parse", f"{commit}^").strip()
    files = [f for f in git(upstream, "diff", "--name-only", parent, commit).splitlines() if f]
    src_files = [f for f in files if f.endswith(".py") and not TEST_PATH.search(f)]
    test_files = [f for f in files if f.endswith(".py") and TEST_PATH.search(f)]
    if not src_files or not test_files:
        return Skip(commit, "needs both a source change and a test change in Python files")
    src_patch = git(upstream, "diff", parent, commit, "--", *src_files)
    test_patch = git(upstream, "diff", parent, commit, "--", *test_files)
    title = git(upstream, "log", "-1", "--format=%s", commit).strip()
    body = git(upstream, "log", "-1", "--format=%b", commit).strip()

    short = commit[:7]
    dest = Path(workdir) / f"{repo.split('/')[-1]}-{short}"
    generated = materialize(upstream, parent, test_patch, dest)

    try:
        verify = make_verifier(str(dest))
    except Exception as e:  # an unbuilt env or no Docker is a skip with a reason, not a crash
        return Skip(commit, f"no verifier: {e}")
    present = [f for f in test_files if (dest / f).exists()]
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
    selector = _function_ids(f2p, str(dest))
    seen = verify(None, selector)  # exactly what the loop's baseline will see
    if seen.status not in ("fail", "error") or not seen.failures:
        return Skip(commit, f"the selected test functions do not fail as a unit ({seen.status})")
    log(f"item      {short}  {len(f2p)} fail-to-pass · {title[:60]}")
    return Item(
        id=f"{repo.split('/')[-1]}-{short}", repo=repo, url=url, licence=licence, commit=commit, parent=parent,
        title=title, body=body, src_patch=src_patch, test_patch=test_patch, src_files=src_files,
        test_files=test_files, selector=selector, fail_to_pass=f2p,
        baseline_failures=[asdict(f) for f in seen.failures], generated=generated, split=split,
    )


def save(item: Item, data_dir: Path | None = None) -> Path:
    data_dir = data_dir or DATA_DIR  # looked up at call time, so tests can point it elsewhere
    data_dir.mkdir(parents=True, exist_ok=True)
    p = data_dir / f"{item.id}.json"
    p.write_text(item.to_json())
    return p


def load_all(data_dir: Path | None = None, split: str | None = None) -> list[Item]:
    items = [Item.load(p) for p in sorted((data_dir or DATA_DIR).glob("*.json"))]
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
