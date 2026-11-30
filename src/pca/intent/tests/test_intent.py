"""Intent tests: fakes only, no model and no index."""

from __future__ import annotations

from dataclasses import dataclass

from pca.intent import (
    REQUIREMENT_TYPES,
    Glossary,
    GlossaryEntry,
    Pick,
    frame,
    pick,
    resolve,
    structure_check,
)

SENT = "Lock a user's account for 15 minutes after 5 failed login attempts"
FRAME_REPLY = (
    '{"type": "limit-or-lock", "slots": {"counted": "failed login attempts", "threshold": "5",'
    ' "window": "15 minutes", "per": "per IP", "effect": null, "reset": null}}'
)


@dataclass(frozen=True)
class Sym:
    path: str
    kind: str
    name: str
    short: str
    start: int
    end: int
    doc: str = ""


@dataclass(frozen=True)
class Cand:
    symbol: Sym
    score: float = 1.0


@dataclass
class Reply:
    text: str


class FakeClient:
    def __init__(self, replies):
        self.replies = list(replies)
        self.calls = 0

    def chat(self, messages, *, max_tokens=512, temperature=0.0, seed=0, stop=None):
        self.calls += 1
        return Reply(self.replies.pop(0))


class FakeSearcher:
    def __init__(self, cands, callers=None, callees=None):
        self.cands = cands
        self._callers = callers or {}
        self._callees = callees or {}

    def search(self, words, k=8):
        return self.cands[:k]

    def callers(self, name):
        return self._callers.get(name, [])

    def callees(self, path, start):
        return self._callees.get((path, start), [])


A = Sym("a.py", "function", "record_failure", "record_failure", 1, 5, "counts failures")
B = Sym("b.py", "function", "login", "login", 10, 20, "logs in")
CANDS = [Cand(A), Cand(B)]


def test_types():
    assert list(REQUIREMENT_TYPES) == [
        "fix-bug", "change-behaviour", "add-field", "add-entry-point", "limit-or-lock",
        "permission-rule", "validation-rule", "rename-or-move", "config-flag", "general",
    ]
    assert REQUIREMENT_TYPES["limit-or-lock"].required == (
        "counted", "per", "threshold", "window", "effect", "reset")


def test_frame_drops_uncopied_value():
    c = FakeClient([FRAME_REPLY])
    fr, calls = frame(c, SENT)
    assert fr.slots["per"] is None
    assert any("per: not copied" in p for p in fr.problems)
    assert fr.missing() == ["per", "effect", "reset"]
    assert calls == 1


def test_frame_unparseable():
    fr, _ = frame(FakeClient(["I think it is a lock."]), SENT)
    assert fr.type == "general"
    assert "unparseable frame" in fr.problems


def test_pick_votes():
    p, _ = pick(FakeClient(["1", "1", "2"]), SENT, "counted", "x", CANDS)
    assert p.choice == A
    assert abs(p.confidence - 2 / 3) < 1e-9
    assert not p.ask
    p, _ = pick(FakeClient(["1", "2", "3"]), SENT, "counted", "x", CANDS)
    assert p.ask
    p, _ = pick(FakeClient(["3", "3", "3"]), SENT, "counted", "x", CANDS)
    assert p.is_new
    assert p.choice is None


def test_pick_no_candidates():
    c = FakeClient([])
    p, n = pick(c, SENT, "counted", "x", [])
    assert c.calls == 0
    assert n == 0
    assert p.ask


def _p(sym, slot):
    return Pick(slot, "x", sym, False, [1], 1.0, False)


def test_structure_check():
    connected = FakeSearcher(CANDS, callees={("b.py", 10): [A]})
    assert structure_check(connected, [_p(A, "s1"), _p(B, "s2")]) == []
    lone = FakeSearcher(CANDS)
    assert len(structure_check(lone, [_p(A, "s1"), _p(B, "s2")])) == 1
    assert structure_check(lone, [_p(A, "s1")]) == []


def test_resolve_and_glossary(tmp_path):
    gl = Glossary(str(tmp_path / "g.db"), lambda path, sym: "sha1")
    s = FakeSearcher(CANDS)
    r = resolve(FakeClient([FRAME_REPLY, "1", "1", "1"]), s, SENT, gl)
    assert r.picks[0].choice == A
    assert len([q for q in r.questions if q.startswith("What is the")]) == 3
    assert r.calls == 4
    c2 = FakeClient([FRAME_REPLY])
    r2 = resolve(c2, s, SENT, gl)
    assert r2.calls == 1
    assert r2.picks[0].choice == A


def test_glossary_stale_and_roundtrip(tmp_path):
    sha = {"v": "s1"}
    gl = Glossary(str(tmp_path / "g.db"), lambda path, sym: sha["v"])
    gl.save(GlossaryEntry("Login", "fix-bug", "login", "b.py", "s1", "pick"))
    assert gl.lookup("login", "fix-bug") is not None
    md = gl.to_markdown()
    gl2 = Glossary(str(tmp_path / "g2.db"), lambda path, sym: "s1")
    assert gl2.import_markdown(md) == 1
    e = gl2.lookup("LOGIN", "fix-bug")
    assert e is not None
    assert e.decided_by == "user"
    sha["v"] = "s2"
    assert gl.lookup("login", "fix-bug") is None


def test_structure_check_finds_callers_of_a_method_by_its_short_name():
    meth = Sym("c.py", "method", "Account.lock", "lock", 3, 9, "locks")
    caller = Sym("d.py", "function", "handle", "handle", 1, 4, "")
    # The index keys call edges by the name as written at the call site: "lock".
    s = FakeSearcher(CANDS, callers={"lock": [caller], "record_failure": [caller]})
    assert structure_check(s, [_p(A, "s1"), _p(meth, "s2")]) == []  # a shared caller connects them
