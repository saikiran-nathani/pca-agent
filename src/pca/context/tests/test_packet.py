"""pca context / pca expand: read-only ranked spans bound to a snapshot of the source files.

Every test builds a tiny git repository in tmp_path. No docker, no network, no model.
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import statistics
import subprocess
import sys
import time
from pathlib import Path

import pytest

from pca import cli
from pca import engine_cli as E
from pca.context import packet
from pca.context.spans import index


def _helper(name: str, nxt: str) -> str:
    body = "".join(f"    out += {i}  # padding line {i} of {name}\n" for i in range(40))
    return f"def {name}(rows):\n    out = 0\n{body}    return out + {nxt}(rows)\n\n\n"


CALC = (
    "def total(rows):\n"
    "    base = _helper_a(rows)\n"
    "    return base / 0\n"
    "\n\n"
    + _helper("_helper_a", "_helper_b")
    + _helper("_helper_b", "_helper_c")
    + "def _helper_c(rows):\n    return len(rows)\n"
)
TEST = "from pkg.calc import total\n\n\ndef test_total():\n    assert total([1, 2]) == 3\n"
OTHER = "def unrelated():\n    return 7\n"
NODE = "tests/test_calc.py::test_total"
TOP_KEYS = {"schema_version", "repo", "snapshot", "spans", "omitted", "budget", "tokens", "seeded",
            "notes"}
SPAN_KEYS = {"id", "path", "start", "end", "name", "kind", "sha256", "why", "score", "tokens",
             "truncated", "text", "handle"}


def traceback_for(repo: Path) -> str:
    return (
        "Traceback (most recent call last):\n"
        f'  File "{repo}/tests/test_calc.py", line 5, in test_total\n'
        "    assert total([1, 2]) == 3\n"
        f'  File "{repo}/pkg/calc.py", line 3, in total\n'
        "    return base / 0\n"
        "ZeroDivisionError: division by zero\n"
    )


def make_repo(root: Path, *, git: bool = True) -> Path:
    files = {"pkg/__init__.py": "", "pkg/calc.py": CALC, "pkg/other.py": OTHER,
             "tests/test_calc.py": TEST}
    for rel, src in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(src)
    if git:
        for cmd in (["git", "init", "-q"], ["git", "add", "-A"],
                    ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid",
                     "-c", "commit.gpgsign=false", "commit", "-qm", "init"]):
            subprocess.run(cmd, cwd=root, check=True, capture_output=True, timeout=30)
    return root


@pytest.fixture
def repo(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))  # nothing may land in the real home either
    return make_repo(tmp_path / "repo")


def every_path_and_byte(root: Path) -> dict[str, bytes | None]:
    """Every directory (None) and file (its bytes) under root, .git included."""
    out: dict[str, bytes | None] = {}
    for dirpath, dirnames, filenames in os.walk(root):
        for d in dirnames:
            out[os.path.relpath(os.path.join(dirpath, d), root)] = None
        for f in filenames:
            p = os.path.join(dirpath, f)
            out[os.path.relpath(p, root)] = (os.readlink(p).encode() if os.path.islink(p)
                                             else Path(p).read_bytes())
    return out


def run_cli(monkeypatch, argv: list[str], stdin: str | None = None) -> tuple[int, dict]:
    buf = io.StringIO()
    if stdin is not None:
        monkeypatch.setattr(sys, "stdin", io.StringIO(stdin))
    code = cli.main(argv, out=buf)
    return code, json.loads(buf.getvalue())


def _key(s) -> tuple:
    return (s.path, s.kind, s.name, s.start, s.end, s.text)


# -- the shared read pass ------------------------------------------------------------------------

def test_capture_indexes_exactly_what_spans_index_does(repo):
    (repo / "pkg/big.py").write_text("x = 1\n" * 200_000)  # 1.2 MB: over MAX_FILE_BYTES
    cap = packet._capture(str(repo))
    got, ref = packet._index_from(cap), index(str(repo))
    assert [_key(s) for s in got.spans] == [_key(s) for s in ref.spans]
    assert got.skipped == ref.skipped == ["pkg/big.py"] and got.lang == ref.lang == "python"
    assert not any(rel.startswith(".git/") for rel in cap.files)


def test_tree_hash_is_order_free_and_sees_one_byte():
    a = {"a.py": b"x = 1\n", "b.py": b"y = 2\n"}
    assert packet.tree_hash(a) == packet.tree_hash(dict(reversed(a.items())))
    assert packet.tree_hash(a) != packet.tree_hash({**a, "b.py": b"y = 3\n"})
    assert packet.tree_hash(a) != packet.tree_hash(a, ["big.py"])
    assert packet.tree_hash({}) == hashlib.sha256(b"").hexdigest()


def test_snapshot_rev_and_uncommitted_edits(repo, tmp_path):
    s1 = packet.snapshot(str(repo))
    assert len(s1["tree"]) == 64 and s1["rev"] is not None and len(s1["rev"]) in (40, 64)
    (repo / "pkg/other.py").write_text(OTHER + "\n")  # one byte, not committed
    s2 = packet.snapshot(str(repo))
    assert s2["rev"] == s1["rev"] and s2["tree"] != s1["tree"]
    plain = make_repo(tmp_path / "plain", git=False)
    assert packet.snapshot(str(plain))["rev"] is None


@pytest.mark.parametrize(("handle", "expected"), [
    ("pca-ctx:1:0123456789abcdef:pkg/calc.py:12", ("0123456789abcdef", "pkg/calc.py", 12)),
    ("pca-ctx:1:0123456789abcdef:a:b.py:3", ("0123456789abcdef", "a:b.py", 3)),
    ("pca-ctx:2:0123456789abcdef:pkg/calc.py:12", None),
    ("pca-ctx:1:0123456789abcde:pkg/calc.py:12", None),
    ("pca-ctx:1:0123456789ABCDEF:pkg/calc.py:12", None),
    ("pca-ctx:1:0123456789abcdef:pkg/calc.py:0", None),
    ("pca-ctx:1:0123456789abcdef:pkg/calc.py:x", None),
    ("pca-ctx:1:0123456789abcdef:12", None),
    ("nope", None),
])
def test_parse_handle(handle, expected):
    assert packet.parse_handle(handle) == expected


# -- build_packet --------------------------------------------------------------------------------

def test_packet_has_the_test_and_the_frame_function_with_hashes_and_handles(repo):
    out = packet.build_packet(str(repo), nodeid=NODE, traceback=traceback_for(repo), budget=2000)
    assert set(out) == TOP_KEYS and out["schema_version"] == 1
    assert {"test_total", "total"} <= {s["name"] for s in out["spans"]}
    tree = out["snapshot"]["tree"]
    assert tree == packet.snapshot(str(repo))["tree"]
    for i, s in enumerate(out["spans"], 1):
        assert set(s) == SPAN_KEYS and s["id"] == f"s{i}"
        assert s["sha256"] == hashlib.sha256(s["text"].encode()).hexdigest()
        assert s["handle"].startswith(f"pca-ctx:1:{tree[:16]}:{s['path']}:")


def test_a_small_budget_stays_under_it_and_lists_what_it_left_out(repo):
    out = packet.build_packet(str(repo), nodeid=NODE, traceback=traceback_for(repo), budget=300)
    assert out["tokens"] <= 300 and sum(s["tokens"] for s in out["spans"]) <= 300
    assert out["omitted"] and all(set(o) == {"span", "why"} for o in out["omitted"])


def test_an_unknown_nodeid_is_a_note_not_an_error(repo, monkeypatch):
    out = packet.build_packet(str(repo), nodeid="tests/test_calc.py::test_nope", budget=2000)
    assert "error" not in out and any("matched no span" in n for n in out["notes"])
    code, shown = run_cli(monkeypatch, ["context", "--repo", str(repo), "--nodeid",
                                        "tests/test_calc.py::test_nope", "--json"])
    assert code == 0 and isinstance(shown["spans"], list)
    assert any("matched no span" in n for n in shown["notes"])


def test_a_change_between_the_two_reads_is_retried_once(repo, monkeypatch):
    real = packet.snapshot
    calls: list[str] = []

    def edit_then_snapshot(root: str) -> dict:
        calls.append(root)
        if len(calls) == 1:  # the file changes after the capture, before the check
            (repo / "pkg/other.py").write_text(OTHER + "# changed mid-call\n")
        return real(root)

    monkeypatch.setattr(packet, "snapshot", edit_then_snapshot)
    out = packet.build_packet(str(repo), nodeid=NODE, traceback=traceback_for(repo), budget=2000)
    assert "error" not in out and len(calls) == 2
    assert out["snapshot"]["tree"] == real(str(repo))["tree"]


def test_a_repo_that_keeps_changing_is_refused(repo, monkeypatch):
    calls: list[str] = []

    def always_different(root: str) -> dict:
        calls.append(root)
        return {"rev": None, "tree": "f" * 64}

    monkeypatch.setattr(packet, "snapshot", always_different)
    out = packet.build_packet(str(repo), nodeid=NODE, traceback=traceback_for(repo), budget=2000)
    assert out["error"] == "repo changing" and "spans" not in out and len(calls) == 2
    a = argparse.Namespace(repo=str(repo), nodeid=NODE, traceback_file=None, traceback="",
                           budget=2000)
    shown, code = E.cmd_context(a, None, None)
    assert code == 1 and shown["error"] == "repo changing"


# -- expand --------------------------------------------------------------------------------------

def test_expand_returns_the_whole_span_while_the_repo_is_unchanged(repo):
    out = packet.build_packet(str(repo), nodeid=NODE, traceback=traceback_for(repo), budget=300)
    idx = index(str(repo))
    assert out["spans"]
    for s in out["spans"]:
        _, _, _, path, start = s["handle"].split(":")
        got = packet.expand(str(repo), s["handle"])
        whole = max((x for x in idx.by_path[path] if x.start == int(start)),
                    key=lambda x: x.end - x.start)
        assert "error" not in got and got["text"] == whole.text
        assert got["sha256"] == hashlib.sha256(whole.text.encode()).hexdigest()
        assert got["snapshot"]["tree"] == out["snapshot"]["tree"]


def test_expand_after_a_one_byte_edit_is_stale(repo):
    out = packet.build_packet(str(repo), nodeid=NODE, traceback=traceback_for(repo), budget=2000)
    h = next(s["handle"] for s in out["spans"] if s["name"] == "total")
    (repo / "pkg/other.py").write_text(OTHER + "\n")  # a file no span came from
    got = packet.expand(str(repo), h)
    assert got["error"] == "stale" and "text" not in got


def test_expand_cuts_the_span_from_the_bytes_it_hashed(repo, monkeypatch):
    out = packet.build_packet(str(repo), nodeid=NODE, traceback=traceback_for(repo), budget=2000)
    h = next(s["handle"] for s in out["spans"] if s["name"] == "total")
    before = packet.expand(str(repo), h)["text"]
    real = packet._capture

    def capture_then_edit(root: str) -> packet.Capture:
        cap = real(root)
        (repo / "pkg/calc.py").write_text(CALC.replace("base / 0", "base / 1"))
        return cap

    monkeypatch.setattr(packet, "_capture", capture_then_edit)
    got = packet.expand(str(repo), h)
    assert "error" not in got and got["text"] == before and "base / 0" in got["text"]
    monkeypatch.setattr(packet, "_capture", real)
    assert packet.expand(str(repo), h)["error"] == "stale"


def test_handlers_map_each_refusal_to_its_exit_code(repo, tmp_path):
    tree16 = packet.snapshot(str(repo))["tree"][:16]

    def expand(handle: str) -> tuple[dict, int]:
        return E.cmd_expand(argparse.Namespace(repo=str(repo), handle=handle), None, None)

    def context(**kw) -> tuple[dict, int]:
        base = {"repo": str(repo), "nodeid": NODE, "traceback_file": None, "traceback": "",
                "budget": 2000}
        return E.cmd_context(argparse.Namespace(**{**base, **kw}), None, None)

    assert expand("nope")[1] == 2 and expand("nope")[0]["error"] == "bad handle"
    assert expand(f"pca-ctx:1:{'0' * 16}:pkg/calc.py:1")[0]["error"] == "stale"
    assert expand(f"pca-ctx:1:{'0' * 16}:pkg/calc.py:1")[1] == 1
    assert expand(f"pca-ctx:1:{tree16}:pkg/calc.py:999") == (
        {"schema_version": 1, "handle": f"pca-ctx:1:{tree16}:pkg/calc.py:999",
         "error": "no such span", "detail": "no span starts at pkg/calc.py:999"}, 1)
    out, code = context(traceback="x", traceback_file=str(tmp_path / "tb.txt"))
    assert code == 2 and out["error"] == "give --traceback or --traceback-file, not both"
    out, code = context(budget=0)
    assert code == 2 and out["error"] == "budget must be a positive integer, not 0"
    out, code = context(repo=str(tmp_path / "missing"))
    assert code == 2 and out["error"].startswith("not a directory")
    out, code = context(traceback_file=str(tmp_path / "missing.txt"))
    assert code == 2 and out["error"].startswith("cannot read traceback file")


# -- the command line ----------------------------------------------------------------------------

def test_pca_context_and_pca_call_print_the_same_json(repo, tmp_path, monkeypatch):
    tb = tmp_path / "tb.txt"
    tb.write_text(traceback_for(repo))
    code, flags = run_cli(monkeypatch, ["context", "--repo", str(repo), "--nodeid", NODE,
                                        "--traceback-file", str(tb), "--budget", "2000", "--json"])
    req = {"command": "context", "repo": str(repo), "nodeid": NODE, "traceback_file": str(tb),
           "budget": 2000}
    code2, called = run_cli(monkeypatch, ["call", json.dumps(req)])
    assert code == code2 == 0 and flags == called and flags["command"] == "context"
    h = flags["spans"][0]["handle"]
    code, a = run_cli(monkeypatch, ["expand", h, "--repo", str(repo), "--json"])
    req = {"command": "expand", "handle": h, "repo": str(repo)}
    code2, b = run_cli(monkeypatch, ["call", "-"], stdin=json.dumps(req))
    assert code == code2 == 0 and a == b and a["command"] == "expand" and a["text"]


@pytest.mark.parametrize("entry", ["flags", "call"])
def test_a_cold_first_call_changes_nothing_under_the_repo(repo, tmp_path, monkeypatch, entry):
    tb = tmp_path / "tb.txt"
    tb.write_text(traceback_for(repo))
    before = every_path_and_byte(repo)
    if entry == "flags":
        argv = ["context", "--repo", str(repo), "--nodeid", NODE, "--traceback-file", str(tb),
                "--json"]
    else:
        argv = ["call", json.dumps({"command": "context", "repo": str(repo), "nodeid": NODE,
                                    "traceback_file": str(tb)})]
    code, out = run_cli(monkeypatch, argv)
    assert code == 0 and out["spans"]
    h = out["spans"][0]["handle"]
    if entry == "flags":
        argv = ["expand", h, "--repo", str(repo), "--json"]
    else:
        argv = ["call", json.dumps({"command": "expand", "handle": h, "repo": str(repo)})]
    code, got = run_cli(monkeypatch, argv)
    assert code == 0 and got["text"]
    assert every_path_and_byte(repo) == before


# -- scaling -------------------------------------------------------------------------------------

def growth(fn, make_input, n, k=8, repeats=5):
    """t(k*n) / t(n), each the median of `repeats` runs."""
    def t(m):
        data = make_input(m)
        runs = []
        for _ in range(repeats):
            start = time.perf_counter()
            fn(data)
            runs.append(time.perf_counter() - start)
        return statistics.median(runs)
    return t(k * n) / t(n)


def _files(m: int, size: int = 260) -> dict[str, bytes]:
    return {f"pkg/d{i // 100}/m{i}.py": (b"value = %d\n" % i).ljust(size, b"#") for i in range(m)}


def test_scaling_tree_hash():
    ratio = growth(packet.tree_hash, _files, n=20_000)
    print(f"SCALING tree_hash ratio={ratio:.1f}")  # the phase-end review reads this through `profile`
    assert ratio < 20  # O(F log F + B) gives about 8 to 10; a quadratic accident gives about 64


@pytest.mark.parametrize(("count", "size"), [(20_000, 260), (2_500, 16_384)])
def test_snapshot_latency_on_disk(tmp_path, count, size):
    root = tmp_path / "big"
    files = _files(count, size)
    for rel, data in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
    runs = []
    snap: dict = {}
    for _ in range(5):
        start = time.perf_counter()
        snap = packet.snapshot(str(root))
        runs.append(time.perf_counter() - start)
    print(f"SCALING snapshot files={count} bytes={sum(map(len, files.values()))} cache=warm "
          f"median={statistics.median(runs):.3f}s max={max(runs):.3f}s")
    assert snap["rev"] is None and snap["tree"] == packet.tree_hash(files)
    assert statistics.median(runs) < 1.0  # the approved budget: under 1 s at 20,000 files
