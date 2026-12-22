from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from pca.agent import receipt as R
from pca.agent import snapshot
from pca.agent.bridge import VerifierUnavailable
from pca.hooks.verify import on_stop
from pca.sandbox.verify import Failure, Report

SEL = ["tests/test_mod.py::test_add"]
ORIG_MOD = b"def add(a, b):\n    return a - b\n"


def sh(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), *args], check=True, capture_output=True, text=True
    ).stdout


@pytest.fixture
def repo(tmp_path, monkeypatch):
    for k, v in {
        "GIT_AUTHOR_NAME": "t",
        "GIT_AUTHOR_EMAIL": "t@example.invalid",
        "GIT_COMMITTER_NAME": "t",
        "GIT_COMMITTER_EMAIL": "t@example.invalid",
    }.items():
        monkeypatch.setenv(k, v)
    p = tmp_path / "proj"
    (p / "pkg").mkdir(parents=True)
    (p / "tests").mkdir()
    (p / "pkg" / "__init__.py").write_text("")
    (p / "pkg" / "mod.py").write_bytes(ORIG_MOD)
    (p / "tests" / "test_mod.py").write_text(
        "from pkg.mod import add\n\n\ndef test_add():\n    assert add(1, 2) == 3\n"
    )
    (p / "old.txt").write_text("old\n")
    sh(tmp_path, "init", "-q", str(p))
    sh(p, "add", "-A")
    sh(p, "-c", "commit.gpgsign=false", "commit", "-q", "-m", "base")
    return p


@pytest.fixture
def state(tmp_path):
    return tmp_path / "state" / "s1"


def write_selector(state: Path, ids):
    state.mkdir(parents=True, exist_ok=True)
    (state / "selector.json").write_text(json.dumps({"selector": ids}))


PASS = Report(status="pass", applied=True, passed=1, total=1)
FAIL = Report(
    status="fail", applied=True, failed=1, total=1,
    failures=[Failure(test=SEL[0], kind="failure", message="assert -1 == 3", text="assert -1 == 3")],
)


class FakeVerifier:
    def __init__(self, report=None, raise_on_call=None, raise_on_init=None):
        self.report = report
        self.raise_on_call = raise_on_call
        self.raise_on_init = raise_on_init
        self.factory_calls = 0
        self.repo = None
        self.base_files = {}
        self.patch = None
        self.selector = None
        self.apply_rc = None

    def factory(self, repo):
        self.factory_calls += 1
        self.repo = repo
        root = Path(repo)
        self.base_files = {
            p.relative_to(root).as_posix(): p.read_bytes() for p in root.rglob("*") if p.is_file()
        }
        if self.raise_on_init:
            raise self.raise_on_init
        return self

    def __call__(self, patch, selector):
        self.patch = patch
        self.selector = selector
        if patch:
            self.apply_rc = subprocess.run(
                ["git", "apply", "--check", "-p1", "-"],
                cwd=self.repo, input=patch.encode(), capture_output=True,
            ).returncode
        else:
            self.apply_rc = 0
        if self.raise_on_call:
            raise self.raise_on_call
        return self.report


def events(state: Path):
    return [json.loads(x) for x in (state / "events.jsonl").read_text().splitlines()]


def stop(repo, state, fake, cwd=None, **extra):
    payload = {"cwd": str(cwd or repo), "session_id": "s1", "stop_hook_active": False, **extra}
    return on_stop(payload, state, verifier_factory=fake.factory)


def change_mod(repo, body="return a + b"):
    (repo / "pkg" / "mod.py").write_text(f"def add(a, b):\n    {body}\n")


def test_stop_hook_active_returns_none(repo, state):
    write_selector(state, SEL)
    fake = FakeVerifier(PASS)
    assert stop(repo, state, fake, stop_hook_active=True) is None
    assert fake.factory_calls == 0
    assert not (state / "events.jsonl").exists()
    assert not (state / "receipt").exists()


@pytest.mark.parametrize(
    ("case", "detail"),
    [
        ("absent", "verify skipped: no selector"),
        ("empty", "verify skipped: no selector"),
        ("broken", "verify skipped: unreadable selector.json"),
    ],
)
def test_no_selector_skips(repo, state, case, detail):
    if case == "empty":
        write_selector(state, [])
    elif case == "broken":
        state.mkdir(parents=True)
        (state / "selector.json").write_text("{")
    fake = FakeVerifier(PASS)
    assert stop(repo, state, fake) is None
    ev = events(state)
    assert len(ev) == 1
    assert ev[0]["decision"] == "skipped"
    assert ev[0]["detail"] == detail
    assert fake.factory_calls == 0


def test_pass_writes_valid_receipt(repo, state, monkeypatch):
    change_mod(repo)
    write_selector(state, SEL)
    (state / "start.json").write_text(json.dumps({"pkg/mod.py": "a" * 64}))
    fake = FakeVerifier(PASS)
    result = stop(repo, state, fake)
    assert result["systemMessage"] == f"PCA verify: 1/1 passed, receipt {state}/receipt/001/final.json"
    assert "decision" not in result
    rec = json.loads((state / "receipt" / "001" / "final.json").read_text())
    monkeypatch.setattr(R, "PRODUCERS", (*R.PRODUCERS, "pca-hooks-claude"))
    assert R.validate(rec) == rec
    assert rec["producer"] == "pca-hooks-claude"
    assert rec["base"] == snapshot.digest({"pkg/mod.py": "a" * 64})
    assert rec["preimages"] == {"pkg/mod.py": R.sha256(ORIG_MOD.decode())}
    assert rec["patch_sha256"] == R.sha256(fake.patch)
    assert (state / "receipt" / "001" / "final.diff").read_text() == fake.patch
    assert fake.selector == SEL
    assert rec["checks"][1] == {
        "kind": "suite", "status": "waived", "reason": "the Stop hook runs only the selected tests",
    }
    last = events(state)[-1]
    assert last["decision"] == "passed"
    assert set(last) == {"event", "switch", "decision", "detail", "ms"}
    assert last["event"] == "Stop"
    assert last["switch"] == "verify"
    assert isinstance(last["ms"], int)
    assert last["ms"] >= 0


def test_fail_records_failure_and_never_blocks(repo, state, monkeypatch):
    change_mod(repo)
    write_selector(state, SEL)
    fake = FakeVerifier(FAIL)
    result = stop(repo, state, fake)
    assert result["systemMessage"] == (
        f"PCA verify: 0/1 passed, status fail, receipt {state}/receipt/001/final.json"
        " (base unknown: no start manifest)"
    )
    assert "decision" not in result
    rec = json.loads((state / "receipt" / "001" / "final.json").read_text())
    assert rec["checks"][0]["outcome"] == "fail"
    assert rec["checks"][0]["failing"] == SEL
    assert rec["base"] is None
    monkeypatch.setattr(R, "PRODUCERS", (*R.PRODUCERS, "pca-hooks-claude"))
    with pytest.raises(R.ReceiptError, match="outcome"):
        R.validate(rec)
    assert events(state)[-1]["decision"] == "failed"


def test_unavailable_on_call(repo, state):
    change_mod(repo)
    write_selector(state, SEL)
    fake = FakeVerifier(raise_on_call=VerifierUnavailable("docker is not on PATH"))
    result = stop(repo, state, fake)
    assert result == {
        "systemMessage": "PCA verify: unverified (docker is not on PATH); no receipt written"
    }
    assert "passed" not in result["systemMessage"]
    assert not (state / "receipt").exists()
    ev = events(state)[-1]
    assert ev["decision"] == "unavailable"
    assert ev["detail"] == "verify unavailable: docker is not on PATH"
    assert not list(state.glob("base-*"))


def test_unavailable_on_construction(repo, state):
    change_mod(repo)
    write_selector(state, SEL)
    fake = FakeVerifier(raise_on_init=VerifierUnavailable("no environment is built"))
    result = stop(repo, state, fake)
    assert "unverified (no environment is built)" in result["systemMessage"]
    assert not (state / "receipt").exists()
    assert not list(state.glob("base-*"))


def test_new_module_deletion_and_binary_are_carried(repo, state):
    write_selector(state, SEL)
    (repo / "pkg" / "helper.py").write_text("def h():\n    return 1\n")
    (repo / "old.txt").unlink()
    change_mod(repo)
    (repo / "data.bin").write_bytes(bytes(range(256)))
    fake = FakeVerifier(PASS)
    stop(repo, state, fake, cwd=repo / "pkg")
    assert "diff --git a/pkg/helper.py b/pkg/helper.py" in fake.patch
    assert "new file mode" in fake.patch
    assert "deleted file mode" in fake.patch
    assert "GIT binary patch" in fake.patch
    assert fake.apply_rc == 0
    assert fake.base_files["pkg/mod.py"] == ORIG_MOD
    assert "pkg/helper.py" not in fake.base_files
    assert "old.txt" in fake.base_files
    rec = json.loads((state / "receipt" / "001" / "final.json").read_text())
    assert rec["preimages"]["pkg/helper.py"] is None
    assert rec["preimages"]["data.bin"] is None
    assert rec["preimages"]["old.txt"] == R.sha256("old\n")
    assert "?? pkg/helper.py" in sh(repo, "status", "--porcelain")
    assert not list(state.glob("stop-index-*"))


def test_state_inside_repo_is_excluded(repo):
    state = repo / ".pca" / "hooks" / "s1"
    change_mod(repo)
    write_selector(state, SEL)
    fake = FakeVerifier(PASS)
    stop(repo, state, fake)
    assert ".pca/" not in fake.patch
    assert (repo / ".pca" / "hooks" / "s1" / "receipt" / "001" / "final.json").exists()


def test_second_stop_gets_its_own_receipt(repo, state):
    write_selector(state, SEL)
    change_mod(repo)
    stop(repo, state, FakeVerifier(PASS))
    change_mod(repo, "return b + a")
    result = stop(repo, state, FakeVerifier(PASS))
    assert result["systemMessage"].split(" (base")[0].endswith("receipt/002/final.json")
    a = json.loads((state / "receipt" / "001" / "final.json").read_text())
    b = json.loads((state / "receipt" / "002" / "final.json").read_text())
    assert a["patch_sha256"] != b["patch_sha256"]


def test_unchanged_tree_still_verifies(repo, state):
    write_selector(state, SEL)
    fake = FakeVerifier(PASS)
    result = stop(repo, state, fake)
    assert fake.patch == ""
    rec = json.loads((state / "receipt" / "001" / "final.json").read_text())
    assert rec["preimages"] == {}
    assert result["systemMessage"].startswith("PCA verify: 1/1 passed, receipt ")


def test_not_a_git_repo_is_unverified(tmp_path, repo, state):
    plain = tmp_path / "plain"
    plain.mkdir()
    write_selector(state, SEL)
    fake = FakeVerifier(PASS)
    result = stop(repo, state, fake, cwd=plain)
    assert result["systemMessage"].startswith("PCA verify: unverified (cannot build the patch:")
    assert fake.factory_calls == 0
    assert not (state / "receipt").exists()
