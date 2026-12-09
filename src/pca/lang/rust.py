"""The Rust adapter: stable `cargo test` text output, read as counts and failures.

Stdlib-only at import time. libtest's JSON needs nightly and no reporter crate may be downloaded,
so the run's merged stdout and stderr is the report (`from_stdout=True`). A node id is
`TARGET::NAME` (D10): TARGET is the source path in the binary's `Running` header (`src/lib.rs`,
`tests/it.rs`) or
`doctest`, prefixed `MEMBER/` for a workspace member's run (`crates/toml/tests/serde/main.rs`,
`crates/toml/doctest`); NAME is libtest's test name. Every binary must reach its
`test result:` line and a nonzero exit must be explained by a failed test (D4), command by command:
a cargo command that exits nonzero without a failed test of its own (a crate that did not compile)
makes the run a crash even when another command's test failed. With a selector, only exact identity
matches are counted (D9).
"""

from __future__ import annotations

import glob
import json
import os
import posixpath
import re
import shlex
import shutil
import subprocess
import tomllib
from collections.abc import Callable
from typing import Any, NamedTuple

from pca.lang import register
from pca.lang.base import Adapter, TestCommand, to_repo
from pca.lang.junit import Failure, clip, clip_tail

# The Rust image's layout. prepare_tree copies DEPS_TARGET_RO (prebuilt dependencies) into
# DEPS_TARGET (a tmpfs from T12's PCA_RW_DIRS) so each run reuses them.
DEPS_CARGO_HOME = "/deps/cargo-home"
DEPS_TARGET = "/deps/target"
DEPS_TARGET_RO = "/deps/target-ro"
IMAGE_CARGO_HOME = "/usr/local/cargo"  # the rust image's own CARGO_HOME (measured read-only, works)
RUSTUP_HOME = "/usr/local/rustup"  # /usr/local/cargo/bin/cargo is a rustup proxy and needs it

# Reports over this size are refused before reading: 5,000 failing tests in 7.9 MB parsed in
# about 23 ms (budget 100 ms). verify's own output cap is 64 MiB.
CARGO_MAX_BYTES = 8 * 1024 * 1024

CARGO_TEST = ["cargo", "test", "--offline", "--frozen", "--no-fail-fast"]

# Tier 3 (D43): cargo check always; clippy with the same flags only when the image has it.
CARGO_CHECK = ["cargo", "check", "--offline", "--frozen", "--all-targets", "--message-format=json"]
CARGO_CLIPPY = ["cargo", "clippy", *CARGO_CHECK[2:]]
CLIPPY_PROBE_S = 30  # wall-clock seconds for `cargo clippy --version`

# tests.rs / test.rs at any depth: the files `#[cfg(test)] mod tests;` declares.
TEST_PATH = re.compile(r"(^|/)(tests|benches|examples)/|(^|/)[^/]*_test\.rs$|(^|/)tests?\.rs$")

# `     Running unittests src/lib.rs (target/...)`, `     Running tests/it.rs (target/...)`,
# `   Doc-tests demo`. Cargo prints these on stderr; the command merges stderr into stdout.
_HEADER = re.compile(r"^\s+(?:Running (?:unittests )?(\S+) \(|Doc-tests \S+\s*$)")
_SUMMARY = re.compile(
    r"^test result: (?:ok|FAILED)\. (\d+) passed; (\d+) failed; (\d+) ignored; "
    r"\d+ measured; \d+ filtered out"
)
_BLOCK = re.compile(r"^---- (.+) stdout ----$")
# libtest appends the test's mode to the name on the result line only (measured, cargo 1.94.1).
_MODE = re.compile(r" - (?:should panic|compile fail|compile)$")
_DOCTEST = re.compile(r"^(\S+\.rs) - (.+?) \(line \d+\)$")
_FRAMES = (
    re.compile(r"panicked at ([^\s:']+\.rs):(\d+):\d+"),
    re.compile(r"did not panic as expected at ([^\s:']+\.rs):(\d+):\d+"),
    re.compile(r"^\s*--> ([^\s:']+\.rs):(\d+):\d+", re.MULTILINE),
    re.compile(r"^\s+at ([^\s:']+\.rs):(\d+):\d+\s*$", re.MULTILINE),
)
_FOREIGN = ("/rustc/", "/registry/src/", "/.cargo/", "/cargo-home/", "/rustlib/")
_TARGETS = (
    (re.compile(r"^src/bin/([^/]+)\.rs$"), "--bin"),
    (re.compile(r"^src/bin/([^/]+)/main\.rs$"), "--bin"),
    (re.compile(r"^tests/([^/]+)\.rs$"), "--test"),
    (re.compile(r"^tests/([^/]+)/main\.rs$"), "--test"),
    (re.compile(r"^benches/([^/]+)\.rs$"), "--bench"),
    (re.compile(r"^benches/([^/]+)/main\.rs$"), "--bench"),
    (re.compile(r"^examples/([^/]+)\.rs$"), "--example"),
    (re.compile(r"^examples/([^/]+)/main\.rs$"), "--example"),
)
# Lines the test script echoes into the report, never cargo's: a package marker before each workspace
# member's command, one alias per selector target that names a non-target file, and an exit line
# (`@@pca-exit RC COMMAND`) after each command that exits nonzero.
PACKAGE_TAG = "@@pca-package"
ALIAS_TAG = "@@pca-target"
EXIT_TAG = "@@pca-exit"
_PACKAGE_LINE = re.compile(r"^@@pca-package (.+)$")
_ALIAS_LINE = re.compile(r"^@@pca-target (.+) => (.+)$")
_EXIT_LINE = re.compile(r"^@@pca-exit (\d+) (.*)$")
# A file inside a directory target: src/bin/NAME/**, tests/NAME/**, benches/NAME/**, examples/NAME/**.
_DIR_TARGET = re.compile(r"^(src/bin|tests|benches|examples)/([^/]+)/.+\.rs$")
_KIND_FLAG = {"src/bin": "--bin", "tests": "--test", "benches": "--bench", "examples": "--example"}
_NO_BLOCK = "test failed; libtest printed no output block for it"
# rustc's closing tallies: span-less records that repeat counts, never a diagnostic of their own.
_TALLY = re.compile(r"^aborting due to |^\d+ warnings? emitted$")
# read_outcomes' values, mildest first: one identity reported twice keeps its most severe outcome.
_SEVERITY = {"passed": 0, "skipped": 1, "failed": 2, "errored": 3}


class _Case(NamedTuple):
    target: str  # src/lib.rs | tests/it.rs | doctest, prefixed MEMBER/ in a member
    name: str  # libtest's name, mode suffix removed
    outcome: str  # passed | failed | skipped
    failure: Failure | None


class _Target(NamedTuple):
    member: str  # "" for the root package, else the member directory (repo-relative, no slash)
    head: str  # the canonical id head: src/lib.rs, crates/toml/tests/serde/main.rs, crates/toml/doctest
    flags: list[str]  # the cargo flags that select it; -p NAME first for a member


def _is_doctest(head: str) -> bool:
    return head == "doctest" or head.endswith("/doctest")


def split_id(entry: str) -> tuple[str | None, str | None]:
    """`TARGET::NAME` -> (TARGET, NAME), TARGET a .rs path, `doctest` or `MEMBER/doctest`; a bare
    `TARGET` (a .rs path) -> (TARGET, None); anything else is a NAME in every target -> (None, entry)."""
    head, sep, rest = entry.partition("::")
    if sep and (head.endswith(".rs") or _is_doctest(head)):
        return head, rest
    if not sep and entry.endswith(".rs"):
        return entry, None
    return None, entry


def _load_manifest(manifest: str) -> dict[str, Any]:
    try:
        with open(manifest, "rb") as fh:
            return tomllib.load(fh)
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise ValueError(f"cannot read {manifest}: {exc}") from None


def _manifest_package(manifest: str) -> str | None:
    """The [package] name in `manifest`; None when it has no [package]."""
    package = _load_manifest(manifest).get("package")
    if package is None:
        return None
    name = package.get("name") if isinstance(package, dict) else None
    if not isinstance(name, str) or not name:
        raise ValueError(f"{manifest} has a [package] without a string name")
    return name


def _owner(tree: str, rel: str, cache: dict[str, str | None]) -> tuple[str, str] | None:
    """(directory, package name) of the nearest Cargo.toml with [package], from `rel`'s directory up
    to the tree root ("" is the root); None when none has one. `cache` maps a directory to its
    package name (None: no manifest, or one without [package]), so each manifest is read once."""
    d = posixpath.dirname(rel)
    while True:
        if d not in cache:
            manifest = os.path.join(tree, d, "Cargo.toml")
            cache[d] = _manifest_package(manifest) if os.path.isfile(manifest) else None
        name = cache[d]
        if name is not None:
            return d, name
        if not d:
            return None
        d = posixpath.dirname(d)


def _canonical(rel: str) -> list[str] | None:
    """The flags of a package-relative canonical target path (the _TARGETS shapes); else None."""
    for rx, flag in _TARGETS:
        m = rx.match(rel)
        if m is not None:
            return [flag, m.group(1)]
    return None


def resolve_target(tree: str, head: str, cache: dict[str, str | None] | None = None) -> _Target:
    """The cargo target that owns `head`: a repo-relative .rs path, `doctest` or `MEMBER/doctest`.
    Canonical paths need no file on disk; a file inside a target does. ValueError names `head`."""
    cache = {} if cache is None else cache
    if head == "doctest":
        return _Target("", "doctest", ["--doc"])
    if head.startswith("/") or posixpath.normpath(head) != head or head.startswith("../"):
        raise ValueError(f"cannot select cargo target {head!r}: not a normalized repo-relative path")
    if head.endswith("/doctest"):
        member = head[: -len("/doctest")]
        manifest = os.path.join(tree, member, "Cargo.toml")
        name = _manifest_package(manifest) if os.path.isfile(manifest) else None
        if name is None:
            raise ValueError(f"cannot select cargo target {head!r}: {member}/Cargo.toml has no [package]")
        return _Target(member, head, ["-p", name, "--doc"])
    owner = _owner(tree, head, cache)
    if owner is None:
        raise ValueError(
            f"cannot select cargo target {head!r}: no [package] name in any Cargo.toml from its "
            "directory up to the tree root"
        )
    member, name = owner
    prefix = f"{member}/" if member else ""
    rel = head[len(prefix) :]
    pkg = os.path.join(tree, member)
    canon = rel
    canonical = _canonical(rel)
    dir_target = _DIR_TARGET.match(rel)
    if rel == "src/lib.rs":
        flags = ["--lib"]
    elif rel == "src/main.rs":
        flags = ["--bin", name]
    elif canonical is not None:
        flags = canonical
    elif dir_target is not None:
        kind, stem = dir_target.group(1), dir_target.group(2)
        main, single = f"{kind}/{stem}/main.rs", f"{kind}/{stem}.rs"
        if kind == "src/bin":
            canon = single if os.path.isfile(os.path.join(pkg, single)) else main
        elif os.path.isfile(os.path.join(pkg, main)):
            canon = main
        elif os.path.isfile(os.path.join(pkg, single)):
            canon = single
        else:
            raise ValueError(
                f"cannot select cargo target {head!r}: neither {prefix}{main} nor {prefix}{single} "
                f"exists, so {prefix}{kind}/{stem}/ is no target"
            )
        flags = [_KIND_FLAG[kind], stem]
    elif rel.startswith("src/"):
        if os.path.isfile(os.path.join(pkg, "src", "lib.rs")):
            canon, flags = "src/lib.rs", ["--lib"]
        elif os.path.isfile(os.path.join(pkg, "src", "main.rs")):
            canon, flags = "src/main.rs", ["--bin", name]
        else:
            raise ValueError(
                f"cannot select cargo target {head!r}: its package has neither {prefix}src/lib.rs "
                f"nor {prefix}src/main.rs"
            )
    else:
        raise ValueError(
            f"cannot select cargo target {head!r}: not src/lib.rs, src/main.rs, src/bin/, tests/, "
            "benches/ or examples/ of a package"
        )
    return _Target(member, prefix + canon, ["-p", name, *flags] if member else flags)


def target_flags(tree: str, target: str | None) -> list[str]:
    """The cargo flags that select the target owning `target`; [] for None (every target)."""
    return [] if target is None else resolve_target(tree, target).flags


def workspace_members(tree: str) -> list[tuple[str, str]]:
    """[(member dir, package name)] of a virtual workspace, in [workspace] members order (a glob's
    directories sorted), [workspace] exclude removed; [] when the root Cargo.toml is absent, has
    [package], or has no [workspace]. ValueError names a member with no [package] manifest."""
    manifest = os.path.join(tree, "Cargo.toml")
    if not os.path.isfile(manifest):
        return []
    data = _load_manifest(manifest)
    ws = data.get("workspace")
    if "package" in data or not isinstance(ws, dict):
        return []
    members, exclude = ws.get("members", []), ws.get("exclude", [])
    for value in (members, exclude):
        if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
            raise ValueError(f"{manifest}: [workspace] members and exclude must be lists of strings")
    skip = {posixpath.normpath(e) for e in exclude}
    out: list[tuple[str, str]] = []
    for entry in members:
        magic = any(c in entry for c in "*?[")
        found = sorted(glob.glob(entry, root_dir=tree)) if magic else [entry]
        for d in (posixpath.normpath(x) for x in found):
            if d in skip or any(d == m for m, _ in out):
                continue
            if magic and not os.path.isdir(os.path.join(tree, d)):
                continue
            member_manifest = os.path.join(tree, d, "Cargo.toml")
            name = _manifest_package(member_manifest) if os.path.isfile(member_manifest) else None
            if name is None:
                raise ValueError(f"workspace member {d!r} in {manifest} has no Cargo.toml with [package]")
            out.append((d, name))
    return out


def _whole(tree: str) -> list[tuple[str, list[str]]]:
    """(member, flags) for every target: one marked `-p NAME` per member of a virtual workspace,
    else the root package's single unmarked command."""
    return [(d, ["-p", n]) for d, n in workspace_members(tree)] or [("", [])]


def _command_line(argv: list[str]) -> str:
    """`ARGV || { echo "@@pca-exit $?" 'ARGV'; rc=1; }`: a command that exits nonzero records its own
    exit code and its text in the report (`$?` there is the command's status), so read_report can
    tell which command ended without a failed test of its own."""
    text = shlex.join(argv)
    return f'{text} || {{ echo "{EXIT_TAG} $?" {shlex.quote(text)}; rc=1; }}'


def _script(cmds: list[tuple[str, list[str]]], aliases: dict[str, str] | None = None) -> str:
    """One sh script: stderr merged into stdout, every command run, nonzero if any failed. It first
    echoes `@@pca-target GIVEN => CANONICAL` per alias, then runs each (member, argv), echoing
    `@@pca-package MEMBER` before it when member is not "" (the root package prints no marker), and
    `@@pca-exit RC ARGV` after it when it exits nonzero."""
    lines = ["exec 2>&1", "rc=0"]
    lines += [shlex.join(["echo", f"{ALIAS_TAG} {g} => {c}"]) for g, c in (aliases or {}).items()]
    for member, argv in cmds:
        if member:
            lines.append(shlex.join(["echo", f"{PACKAGE_TAG} {member}"]))
        lines.append(_command_line(argv))
    lines.append("exit $rc")
    return "\n".join(lines) + "\n"


def _env(home: str, tree: str | None) -> dict[str, str]:
    """An allowlist: no proxy, registry or RUST_BACKTRACE variables reach cargo. RUSTUP_TOOLCHAIN is
    carried when the container defines it (only a pinned project's environment image does, see
    cargo_env.PIN_OVERRIDE), so cargo runs on the image's toolchain, not the project's pin.

    Without /deps/target and without a tree, CARGO_TARGET_DIR is left unset, so cargo uses the
    tree's own target/ (the directory the test env names explicitly)."""
    env = {
        "PATH": "/usr/local/cargo/bin:/usr/local/bin:/usr/bin:/bin",
        "HOME": home,
        "TMPDIR": home,
        "LC_ALL": "C.UTF-8",
        "LANG": "C.UTF-8",
        "CARGO_TERM_COLOR": "never",
    }
    if os.path.isdir(DEPS_TARGET):
        env["CARGO_TARGET_DIR"] = DEPS_TARGET
    elif tree is not None:
        env["CARGO_TARGET_DIR"] = os.path.join(tree, "target")
    if os.path.isdir(DEPS_CARGO_HOME):
        env["CARGO_HOME"] = DEPS_CARGO_HOME
    elif os.path.isdir(IMAGE_CARGO_HOME):
        env["CARGO_HOME"] = IMAGE_CARGO_HOME
    if os.path.isdir(RUSTUP_HOME):
        env["RUSTUP_HOME"] = RUSTUP_HOME
    toolchain = os.environ.get("RUSTUP_TOOLCHAIN")
    if toolchain:
        env["RUSTUP_TOOLCHAIN"] = toolchain
    return env


def _failure(test: str, block: list[str] | None) -> Failure:
    """A Failure from a `---- NAME stdout ----` block (its first line is that header)."""
    lines = block or []
    message = ""
    for i, line in enumerate(lines):
        if "panicked at " in line:
            message = next((x.strip() for x in lines[i + 1 :] if x.strip()), line.strip())
            break
    if not message:
        message = next((x.strip() for x in lines[1:] if x.strip()), _NO_BLOCK)
    text = "\n".join(lines).rstrip()
    return Failure(test=test, kind="failure", message=clip(message, 500), text=clip_tail(text, 2000))


def parse_cargo(
    path: str, aliases: dict[str, str] | None = None, silent: list[str] | None = None
) -> list[_Case]:
    """Every test line of every binary, in report order. One forward pass over the file.

    A `@@pca-package MEMBER` line prefixes the target of every later binary with `MEMBER/`; a
    `@@pca-target GIVEN => CANONICAL` line is stored in `aliases` when given.

    `silent`, when given, receives one description per command that ended without a test outcome
    of its own: an `@@pca-exit RC ARGV` line with no failed test since the previous exit line (a
    command that exits 0 has no failed test, so those are exactly this command's), and a
    `@@pca-package MEMBER` section that holds no binary and no exit line (a report written without
    exit lines). read_report decides what they mean.

    ValueError (a crash, never a zero) when: the file is over CARGO_MAX_BYTES; it has no binary;
    a binary does not reach its `test result:` line (before the next binary, package or exit
    line, or the end); a summary is unreadable or its passed + failed + ignored differs from the
    binary's test lines; a result word is unknown.
    """
    size = os.path.getsize(path)  # a missing report raises OSError: a crash
    if size > CARGO_MAX_BYTES:
        raise ValueError(f"cargo test report {path} is {size} bytes, over the {CARGO_MAX_BYTES}-byte limit")
    cases: list[_Case] = []
    target: str | None = None  # the open binary
    state = "out"  # out | run | fail | block | list
    mine: list[tuple[str, str]] = []  # the open binary's (name, outcome)
    blocks: dict[str, list[str]] = {}
    block: list[str] = []
    binaries = 0
    prefix = ""
    failed_since_exit = 0  # failed cases since the last @@pca-exit line
    section: str | None = None  # the open @@pca-package section's member
    section_seen = False  # that section holds a binary or an exit line
    found_silent: list[str] = []
    with open(path, encoding="utf-8", errors="replace") as fh:
        for raw in fh:
            line = raw.rstrip("\r\n")
            if state == "block":
                m = _BLOCK.match(line)
                if m is not None:
                    block = blocks.setdefault(m.group(1), [line])
                elif line == "failures:":
                    state = "list"
                else:
                    block.append(line)
                continue
            if line.startswith("@@pca-"):
                m = _PACKAGE_LINE.match(line)
                if m is not None:
                    if target is not None:
                        raise ValueError(
                            f"cargo test report {path}: binary {target} has no 'test result:' line "
                            "before the next package (incomplete)"
                        )
                    if section is not None and not section_seen:
                        found_silent.append(f"the cargo test command of package {section} ran no test binary")
                    prefix, section, section_seen = m.group(1) + "/", m.group(1), False
                    continue
                m = _ALIAS_LINE.match(line)
                if m is not None:
                    if aliases is not None:
                        aliases[m.group(1)] = m.group(2)
                    continue
                m = _EXIT_LINE.match(line)
                if m is not None:
                    if target is not None:
                        raise ValueError(
                            f"cargo test report {path}: binary {target} has no 'test result:' line "
                            "before its command exited (incomplete)"
                        )
                    if failed_since_exit == 0:
                        found_silent.append(f"`{m.group(2)}` exited {m.group(1)} with no failed test of its own")
                    failed_since_exit, section_seen = 0, True
                    continue
            m = _HEADER.match(line)
            if m is not None:
                if target is not None:
                    raise ValueError(
                        f"cargo test report {path}: binary {target} has no 'test result:' line "
                        "before the next binary (incomplete)"
                    )
                target, state, mine, blocks = prefix + (m.group(1) or "doctest"), "run", [], {}
                binaries += 1
                section_seen = True
                continue
            if target is None:
                continue
            if line.startswith("test result: "):
                s = _SUMMARY.match(line)
                if s is None:
                    raise ValueError(f"cargo test report {path}: unreadable summary {line!r}")
                want = int(s.group(1)) + int(s.group(2)) + int(s.group(3))
                if want != len(mine):
                    raise ValueError(
                        f"cargo test report {path}: binary {target} lists {len(mine)} tests "
                        f"but its summary counts {want}"
                    )
                for name, outcome in mine:
                    test = f"{target}::{name}"
                    failure = _failure(test, blocks.get(name)) if outcome == "failed" else None
                    cases.append(_Case(target, name, outcome, failure))
                    failed_since_exit += outcome == "failed"
                target, state = None, "out"
                continue
            if state == "run" and line.startswith("test ") and " ... " in line:
                name, _, word = line[5:].rpartition(" ... ")
                name = _MODE.sub("", name)
                if word == "ok":
                    mine.append((name, "passed"))
                elif word == "FAILED":
                    mine.append((name, "failed"))
                elif word == "ignored" or word.startswith("ignored, "):
                    mine.append((name, "skipped"))
                else:
                    raise ValueError(f"cargo test report {path}: unknown result {word!r} for {name}")
            elif state == "run" and line == "failures:":
                state = "fail"
            elif state == "fail":
                m = _BLOCK.match(line)
                if m is not None:
                    block = blocks.setdefault(m.group(1), [line])
                    state = "block"
    if target is not None:
        raise ValueError(f"cargo test report {path}: binary {target} has no 'test result:' line (incomplete)")
    if section is not None and not section_seen:
        found_silent.append(f"the cargo test command of package {section} ran no test binary")
    if binaries == 0:
        raise ValueError(f"cargo test report {path} has no test binary")
    if silent is not None:
        silent += found_silent
    return cases


class StaticCheck(NamedTuple):
    """One tier-3 check, the same shape as pca.lang.typescript.StaticCheck. An empty argv means the
    tool is absent from the image: check_cli reports it as skipped (not run), never as passed."""

    name: str
    argv: list[str]
    parse: Callable[[str, str], tuple[list[dict[str, Any]], list[dict[str, Any]]]]


def _tree_rel(path: str, tree: str) -> str:
    """A relative path unchanged; an absolute one inside `tree` (or its real path) made relative."""
    if not os.path.isabs(path):
        return path
    for root in (tree, os.path.realpath(tree)):
        prefix = root.rstrip(os.sep) + os.sep
        if path.startswith(prefix):
            return os.path.relpath(path, root).replace(os.sep, "/")
    return path


def _primary(msg: dict[str, Any]) -> dict[str, Any]:
    """The span with is_primary true, or {} when there is none."""
    spans = msg.get("spans")
    if not isinstance(spans, list):
        return {}
    return next((s for s in spans if isinstance(s, dict) and s.get("is_primary") is True), {})


def _diagnostic(msg: dict[str, Any], tree: str) -> dict[str, Any]:
    """{file, line, code, message} from a compiler-message's `message`: file and line from the
    span with is_primary true ("" and 0 when there is none), code from code.code ("" when null)."""
    primary = _primary(msg)
    file = primary.get("file_name")
    line = primary.get("line_start")
    code = msg.get("code")
    code_text = code.get("code") if isinstance(code, dict) else None
    return {
        "file": _tree_rel(file, tree) if isinstance(file, str) else "",
        "line": line if isinstance(line, int) else 0,
        "code": code_text if isinstance(code_text, str) else "",
        "message": str(msg.get("message", "")),
    }


def parse_cargo_messages(text: str, tree: str) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """`cargo check|clippy --message-format=json` stdout -> (issues, warnings), one pass over lines.

    Only `compiler-message` records count: level `error` (or an ICE's `error: internal compiler
    error`) is an issue, `warning` is a warning that never fails the check; `failure-note`, `note`,
    `help`, rustc's span-less tallies, other reasons and non-JSON lines are ignored. A
    compiler-message whose `message` is not an object with a string `level` raises ValueError.
    A diagnostic two compiled units emit is counted once: `--all-targets` builds the lib and its
    unit-test harness, and both report the same message at the same primary span, so an entry
    whose kind, file, line, primary column, code and message equal one already seen is dropped,
    and first-seen order is kept. Two diagnostics on one line at different columns are both kept.
    """
    issues: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []
    seen: set[tuple[str, str, int, Any, str, str]] = set()
    for raw in text.splitlines():
        line = raw.strip()
        if not line.startswith("{"):
            continue
        try:
            rec = json.loads(line)
        except ValueError:
            continue
        if not isinstance(rec, dict) or rec.get("reason") != "compiler-message":
            continue
        msg = rec.get("message")
        if not isinstance(msg, dict) or not isinstance(msg.get("level"), str):
            raise ValueError("a cargo compiler-message record has no message object with a string level")
        level = msg["level"]
        if level == "warning":
            bucket, kind = warnings, "warning"
        elif level == "error" or level.startswith("error:"):
            bucket, kind = issues, "issue"
        else:
            continue
        if not msg.get("spans") and _TALLY.match(str(msg.get("message", ""))):
            continue
        diag = _diagnostic(msg, tree)
        key = (kind, diag["file"], diag["line"], _primary(msg).get("column_start"), diag["code"], diag["message"])
        if key in seen:
            continue
        seen.add(key)
        bucket.append(diag)
    return issues, warnings


def _clippy_available(tree: str, env: dict[str, str]) -> bool:
    """True only when `cargo clippy --version` exits 0. rustup installs a cargo-clippy proxy even
    without the component, so finding a file proves nothing; running it does."""
    cargo = shutil.which("cargo", path=env.get("PATH", ""))
    if cargo is None:
        return False
    try:
        proc = subprocess.run(
            [cargo, "clippy", "--version"],
            cwd=tree,
            env=env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=CLIPPY_PROBE_S,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return proc.returncode == 0


def _hit(case: _Case, target: str | None, name: str | None) -> bool:
    return (target is None or case.target == target) and (name is None or case.name == name)


def _tally(
    cases: list[_Case], selector: list[str], aliases: dict[str, str] | None = None
) -> tuple[dict[str, int], list[Failure], dict[str, str]]:
    """Counts, failures and per-test outcomes, keeping only exact selector matches (D9). A selector
    entry that no executed (non-ignored) case answers makes the whole run 0 of 0 with no outcomes,
    which verify reports as no_tests. A target in `aliases` (a non-target file the test command
    resolved) is matched as its canonical target. Outcomes map each counted case's `TARGET::NAME`
    (the string its Failure.test carries) to passed, failed or skipped; an identity counted twice
    keeps its most severe outcome."""
    if selector:
        known = aliases or {}
        entries = [(None if t is None else known.get(t, t), n) for t, n in map(split_id, selector)]
        cases = [c for c in cases if any(_hit(c, t, n) for t, n in entries)]
        ran = [c for c in cases if c.outcome != "skipped"]
        for t, n in entries:
            if not any(_hit(c, t, n) for c in ran):
                return {"total": 0, "failed": 0, "errored": 0, "skipped": 0, "passed": 0}, [], {}
    counts = {"total": len(cases), "failed": 0, "errored": 0, "skipped": 0}
    failures: list[Failure] = []
    outcomes: dict[str, str] = {}
    for c in cases:
        if c.outcome != "passed":
            counts[c.outcome] += 1
        if c.failure is not None:
            failures.append(c.failure)
        test = f"{c.target}::{c.name}"
        if test not in outcomes or _SEVERITY[c.outcome] > _SEVERITY[outcomes[test]]:
            outcomes[test] = c.outcome
    counts["passed"] = counts["total"] - counts["failed"] - counts["errored"] - counts["skipped"]
    return counts, failures, outcomes


class RustAdapter(Adapter):
    name = "rust"
    extensions = (".rs",)
    markers = ("Cargo.toml",)
    ignore = ("target",)
    syntax_module = "pca.lang.rust_syntax"
    skip_marks = ("#[ignore", "#[cfg(any())]")
    assert_starts = ("assert!", "assert_eq!", "assert_ne!", "panic!")
    line_comment = ("//",)  # covers /// and //!

    def is_test_path(self, rel: str) -> bool:
        return TEST_PATH.search(rel) is not None

    def test_command(self, tree: str, home: str, selector: list[str], report_dir: str) -> TestCommand:
        cache: dict[str, str | None] = {}  # directory -> package name, for _owner
        resolved: dict[str, _Target] = {}  # canonical head -> its target
        aliases: dict[str, str] = {}  # a selector head naming a non-target file -> canonical head
        groups: dict[str | None, list[str] | None] = {}  # head -> names; None = the whole target
        for given, name in (split_id(e) for e in selector):
            target = given
            if given is not None:
                t = resolve_target(tree, given, cache)
                target = t.head
                resolved[target] = t
                if target != given:
                    aliases[given] = target
            if target not in groups:
                groups[target] = []
            names = groups[target]
            if name is None:
                groups[target] = None
            elif names is not None and name not in names:
                names.append(name)
        cmds: list[tuple[str, list[str]]] = []
        for target, names in groups.items():
            if not names:
                tail = ["--test-threads=1"]
            elif target is not None and _is_doctest(target):  # rustdoc's --exact matches no doctest
                tail = [*names, "--test-threads=1"]
            else:
                tail = [*names, "--exact", "--test-threads=1"]
            if target is None:
                cmds += [(d, [*CARGO_TEST, *flags, "--", *tail]) for d, flags in _whole(tree)]
            else:
                t = resolved[target]
                cmds.append((t.member, [*CARGO_TEST, *t.flags, "--", *tail]))
        if not cmds:
            cmds = [(d, [*CARGO_TEST, *flags, "--", "--test-threads=1"]) for d, flags in _whole(tree)]
        cmds.sort(key=lambda c: c[0] != "")  # root-package commands first: nothing resets a marker
        return TestCommand(
            argv=["sh", "-c", _script(cmds, aliases)],
            env=_env(home, tree),
            report=os.path.join(report_dir, "cargo-test.txt"),
            from_stdout=True,
        )

    def prepare_tree(self, tree: str) -> None:
        if (
            os.path.isdir(DEPS_TARGET_RO)
            and os.path.isdir(DEPS_TARGET)
            and os.access(DEPS_TARGET, os.W_OK)
        ):
            # copy2 keeps mtimes, which cargo's fingerprints compare (cp -a semantics).
            shutil.copytree(DEPS_TARGET_RO, DEPS_TARGET, symlinks=True, dirs_exist_ok=True)

    def static_checks(self, tree: str) -> list[StaticCheck]:
        """cargo check always; cargo clippy with the same flags when the image has clippy, else
        an empty argv, which check_cli reports as skipped. The probe's HOME is the tree: it only
        has to exist, and `--version` writes nothing."""
        clippy = list(CARGO_CLIPPY) if _clippy_available(tree, _env(tree, tree)) else []
        return [
            StaticCheck("cargo check", list(CARGO_CHECK), parse_cargo_messages),
            StaticCheck("cargo clippy", clippy, parse_cargo_messages),
        ]

    def static_env(self, home: str) -> dict[str, str]:
        """The test env's PATH, CARGO_HOME, RUSTUP_HOME, RUSTUP_TOOLCHAIN (when the container sets it)
        and CARGO_TARGET_DIR (unset without /deps/target, so cargo uses the tree's target/, as the test
        env does)."""
        return _env(home, None)

    def read_report(
        self, path: str, selector: list[str] | None = None, exit_code: int | None = None
    ) -> tuple[dict[str, int], list[Failure]]:
        counts, failures, _ = self._read(path, selector, exit_code)
        return counts, failures

    def read_outcomes(
        self, path: str, selector: list[str] | None = None, exit_code: int | None = None
    ) -> dict[str, str]:
        """`Report.outcomes` (verify finds this method with getattr): each counted test's
        `TARGET::NAME`, the string its Failure.test carries, -> passed | failed | skipped, under
        read_report's selector rule; {} when the selector matched nothing. Raises what read_report
        raises."""
        return self._read(path, selector, exit_code)[2]

    def _read(
        self, path: str, selector: list[str] | None, exit_code: int | None
    ) -> tuple[dict[str, int], list[Failure], dict[str, str]]:
        """Counts, failures and outcomes from one read of the report."""
        aliases: dict[str, str] = {}
        silent: list[str] = []
        cases = parse_cargo(path, aliases, silent)
        if exit_code not in (None, 0) and not any(c.outcome == "failed" for c in cases):
            raise ValueError(
                f"cargo test exited {exit_code} but {path} counts no failed test: a build error "
                "or a crashed binary, so the run is a harness failure"
            )
        if exit_code not in (None, 0) and silent:
            raise ValueError(
                f"cargo test exited {exit_code} and {path} has a command without a test outcome of "
                f"its own: {'; '.join(silent)}. A crate that did not compile, or a crashed binary, "
                "hides its tests, so the run is a harness failure even though another command "
                "reported a failing test"
            )
        return _tally(cases, selector or [], aliases)

    def nodeid(self, report_name: str, repo: str) -> str:
        """Report names are already `TARGET::NAME`."""
        return report_name

    def span_ref(self, nodeid: str, *, repo: str | None = None) -> tuple[str, str] | None:
        """`src/lib.rs::foo::tests::adds` -> (`src/foo.rs`, `tests::adds`) when src/foo.rs (or
        src/foo/mod.rs) exists in `repo`; the longest module prefix with a file wins, and inline
        modules stay in the name. Targets outside src/ keep their file; a doctest maps to its item.
        Without `repo` the disk is not read: the first module segment's `.rs` file is returned.
        A member's ids (`crates/x/src/lib.rs::...`, `crates/x/doctest::...`) resolve the same way."""
        target, name = split_id(nodeid)
        if target is None or not name:
            return None
        if _is_doctest(target):
            m = _DOCTEST.match(name)
            if m is None:
                return None
            member = target[: -len("doctest")]  # "" or "crates/toml/"
            file = m.group(1)
            return (file if file.startswith(member) else member + file), m.group(2)
        if not (target.startswith("src/") or "/src/" in target):
            return target, name
        root_file = os.path.basename(target) in ("lib.rs", "main.rs", "mod.rs")
        base = os.path.dirname(target) if root_file else target[: -len(".rs")]
        parts = name.split("::")
        if repo is None:
            return (f"{base}/{parts[0]}.rs", "::".join(parts[1:])) if len(parts) > 1 else (target, name)
        for i in range(len(parts) - 1, 0, -1):
            stem = "/".join([base, *parts[:i]])
            for cand in (stem + ".rs", stem + "/mod.rs"):
                if os.path.isfile(os.path.join(repo, cand)):
                    return cand, "::".join(parts[i:])
        return target, name

    def frames(self, text: str, repo: str) -> list[tuple[str, int]]:
        """Panic locations, `-->` compiler spans and backtrace frames inside `repo`, in text order."""
        root = os.path.abspath(repo)
        hits = sorted(
            (m.start(), m.group(1), int(m.group(2))) for rx in _FRAMES for m in rx.finditer(text)
        )
        seen: list[tuple[str, int]] = []
        for _, p, line in hits:
            if any(part in p for part in _FOREIGN):
                continue
            rel = to_repo(p, root)
            if rel is not None and (rel, line) not in seen:
                seen.append((rel, line))
        return seen

    # The four hooks T16 left to the base class, which raises; T15 found the TypeScript twins
    # stopping `pca fix` before any attempt, so every base hook is implemented here too (T29).

    def test_name(self, line: str) -> str | None:
        """The name of a test fn on this line: `#[test] fn name(` or `fn name(` after a test attribute.

        The hook sees one line, so a bare `fn name(` is not known to be a test and gives None.
        """
        m = _TEST_FN.match(line)
        return m.group(1) if m else None

    def import_error_modules(self, text: str) -> list[str]:
        """Paths named by rustc's unresolved-import (E0432, E0433) and missing-module (E0583) errors."""
        return [m.group(1) or m.group(2) for m in _IMPORT_ERROR.finditer(text)]

    def module_files(self, dotted: str) -> list[str]:
        """`crate::a::b` or `a::b` -> the files that module can live in, deepest first."""
        parts = [p for p in dotted.split("::") if p and p not in ("crate", "self", "super")]
        if not parts:
            return []
        out = []
        for n in range(len(parts), 0, -1):
            stem = "src/" + "/".join(parts[:n])
            out += [stem + ".rs", stem + "/mod.rs"]
        return out

    def suite_args(self, repo: str) -> list[str]:
        return []  # the whole suite is cargo test with no filter


_TEST_FN = re.compile(r"^\s*#\[(?:\w+::)*test\]\s*(?:pub\s+)?(?:async\s+)?fn\s+(\w+)")
_IMPORT_ERROR = re.compile(
    r"error\[E04(?:32|33)\]: [^`\n]*`([^`]+)`|error\[E0583\]: file not found for module `([^`]+)`")


RUST = RustAdapter()
register(RUST)
