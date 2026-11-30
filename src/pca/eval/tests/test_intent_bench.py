"""Intent benchmark tests: fake client, real index over a tiny repo."""

from __future__ import annotations

from dataclasses import dataclass
from types import SimpleNamespace

from pca.eval import intent_bench as B
from pca.eval import store
from pca.index.project import ProjectIndex
from pca.model.client import ModelUnavailable

FRAME = '{"type": "fix-bug", "slots": {"where": "login", "now": null, "expected": null}}'


@dataclass
class Reply:
    text: str


class FakeClient:
    def __init__(self, replies):
        self.replies = list(replies)

    def chat(self, messages, *, max_tokens=512, temperature=0.0, seed=0, stop=None):
        if isinstance(self.replies[0], Exception):
            raise self.replies[0]
        return Reply(self.replies.pop(0))


def _repo(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "m.py").write_text(
        "def login(user):\n    return user\n\n\ndef logout(user):\n    return None\n")
    return repo


def _item(i="it1"):
    return SimpleNamespace(id=i, repo="r", title="Fix the login page", body="")


def test_score_item_hit(tmp_path, monkeypatch):
    repo = _repo(tmp_path)
    pi = ProjectIndex.open(str(repo), str(tmp_path / "i.db"))
    pi.update()
    cands = pi.search("login", 8)
    login = next(c.symbol for c in cands if c.symbol.name == "login")
    number = [c.symbol.name for c in cands].index("login") + 1
    monkeypatch.setattr(B, "site_keys", lambda item, co: {(login.path, login.start, login.end)})
    client = FakeClient([FRAME, str(number), str(number)])
    r = B.score_item(client, _item(), repo, pi)
    pi.close()
    assert r["type"] == "fix-bug" and r["core"]
    assert r["hit"] is True
    assert r["picks"][0]["symbol"] == "login"
    assert r["calls"] == 3


def test_cmd_intent_summary_and_records(tmp_path, monkeypatch):
    repo = _repo(tmp_path)
    monkeypatch.setattr(B.L, "load_all", lambda split=None, data_dir=None: [_item("a"), _item("b")])
    monkeypatch.setattr(B.L, "checkout_path", lambda item, root: repo)
    monkeypatch.setattr(B, "site_keys", lambda item, co: set())
    monkeypatch.setattr(store, "STORE", tmp_path / "records.jsonl")
    client = FakeClient([FRAME, "1", "1", FRAME, "1", "1"])
    out, code = B.cmd_intent(SimpleNamespace(split="dev", model="m"), lambda s: None,
                             make_client=lambda m: client)
    assert code == 0
    assert out["items"] == 2 and out["types"] == {"fix-bug": 2}
    assert out["core_share"] == 1.0 and out["hit"] == 0
    assert out["mean_calls"] == 3.0
    lines = (tmp_path / "records.jsonl").read_text().strip().splitlines()
    assert len(lines) == 2 and all('"intent"' in ln for ln in lines)


def test_cmd_intent_model_unavailable(tmp_path, monkeypatch):
    repo = _repo(tmp_path)
    monkeypatch.setattr(B.L, "load_all", lambda split=None, data_dir=None: [_item()])
    monkeypatch.setattr(B.L, "checkout_path", lambda item, root: repo)
    monkeypatch.setattr(store, "STORE", tmp_path / "records.jsonl")
    out, code = B.cmd_intent(SimpleNamespace(split="dev", model="m"), lambda s: None,
                             make_client=lambda m: FakeClient([ModelUnavailable("down")]))
    assert code == 2 and "model unavailable" in out["error"]
