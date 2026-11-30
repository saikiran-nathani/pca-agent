"""Requirement sentence -> typed frame -> real symbols, with every doubt turned into a question.

WHY: each model call is narrow (fill slots; choose a number) and each answer is checked by
code (value copied from the sentence; number in range; majority of votes; symbols actually
connected in the call graph). A slot the model could not fill, or a pick it was unsure of,
is a QUESTION for the user, never a guess.
"""

from __future__ import annotations

import json
import re
from collections import Counter
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Protocol

from pca.intent.glossary import GlossaryEntry
from pca.intent.types import REQUIREMENT_TYPES

if TYPE_CHECKING:
    from pca.intent.glossary import Glossary


class SymbolLike(Protocol):
    path: str
    kind: str
    name: str
    short: str
    start: int
    end: int
    doc: str


class CandidateLike(Protocol):
    symbol: SymbolLike
    score: float


class Searcher(Protocol):
    def search(self, words: str, k: int = 8) -> list[CandidateLike]: ...
    def callers(self, name: str) -> list[SymbolLike]: ...
    def callees(self, path: str, start: int) -> list[SymbolLike]: ...


class ChatClient(Protocol):
    def chat(self, messages: list[dict], *, max_tokens: int = 512, temperature: float = 0.0,
             seed: int | None = 0, stop: list[str] | None = None): ...


@dataclass
class Frame:
    type: str
    slots: dict[str, str | None]
    problems: list[str] = field(default_factory=list)  # why a value was dropped

    def missing(self) -> list[str]:
        return [s for s in REQUIREMENT_TYPES[self.type].required if self.slots.get(s) is None]


@dataclass
class Pick:
    slot: str
    phrase: str
    choice: SymbolLike | None  # None = "NEW" or undecided
    is_new: bool
    votes: list[int]
    confidence: float
    ask: bool  # needs the user


@dataclass
class Resolution:
    frame: Frame
    picks: list[Pick]
    questions: list[str]
    warnings: list[str]
    calls: int


def _first_json_object(text: str) -> dict | None:
    start = text.find("{")
    while start != -1:
        depth, in_str, esc = 0, False, False
        for i in range(start, len(text)):
            c = text[i]
            if in_str:
                if esc:
                    esc = False
                elif c == "\\":
                    esc = True
                elif c == '"':
                    in_str = False
            elif c == '"':
                in_str = True
            elif c == "{":
                depth += 1
            elif c == "}":
                depth -= 1
                if depth == 0:
                    try:
                        obj = json.loads(text[start : i + 1])
                    except ValueError:
                        break
                    return obj if isinstance(obj, dict) else None
        start = text.find("{", start + 1)
    return None


def _general(problem: str) -> Frame:
    return Frame("general", {"spec": None}, [problem])


def frame(client: ChatClient, sentence: str) -> tuple[Frame, int]:
    types = "\n".join(f"- {t.name}: {', '.join(t.required)}" for t in REQUIREMENT_TYPES.values())
    prompt = (
        "Classify the requirement and fill its slots.\n"
        f"Types and their slots:\n{types}\n\n"
        f"Requirement: {sentence}\n\n"
        'Reply with exactly one JSON object: {"type": "<name>", "slots": {"<slot>": '
        '"<value copied word for word from the requirement>" or null}}'
    )
    messages = [{"role": "user", "content": prompt}]
    if hasattr(client, "chat_json"):
        # Through the gateway: the answer is forced to JSON where the backend can do it (a frame is a short
        # structured answer, PLAN 4.4), retried once on a bad parse, and every failure is counted.
        before = client.usage.format_calls
        obj, _ = client.chat_json(messages, keys=["type"], max_tokens=300, temperature=0.0, seed=0)
        calls = client.usage.format_calls - before
    else:
        reply = client.chat(messages, max_tokens=300, temperature=0.0, seed=0)
        obj, calls = _first_json_object(getattr(reply, "text", "") or ""), 1
    if obj is None:
        return _general("unparseable frame"), calls
    problems: list[str] = []
    tname = obj.get("type")
    if tname not in REQUIREMENT_TYPES:
        problems.append(f"unknown type: {tname!r}")
        tname = "general"
    rt = REQUIREMENT_TYPES[tname]
    raw = obj.get("slots")
    raw = raw if isinstance(raw, dict) else {}
    slots: dict[str, str | None] = dict.fromkeys(rt.required)
    low = sentence.lower()
    for name in rt.required:
        val = raw.get(name)
        if val is None:
            continue
        val = str(val)
        if val.strip() and re.search(rf"(?<!\w){re.escape(val.lower())}(?!\w)", low):
            slots[name] = val
        else:
            problems.append(f"{name}: not copied from the sentence")
    return Frame(tname, slots, problems), calls


def candidates(searcher: Searcher, phrase: str, k: int = 8, *, config: bool = False) -> list[CandidateLike]:
    """The project's things a phrase may name. Config keys only when asked (a config-flag requirement): otherwise
    they would take the slots of the code (results/14)."""
    found = searcher.search(phrase, k * 3 if not config else k)
    if not config:
        found = [c for c in found if getattr(c.symbol, "kind", "") != "config"]
    return found[:k]


def pick(client: ChatClient, sentence: str, slot: str, phrase: str,
         cands: list[CandidateLike], votes: int = 3) -> tuple[Pick, int]:
    if not cands:
        return Pick(slot, phrase, None, True, [], 0.0, True), 0
    n = len(cands)
    lines = [f"{i}. {c.symbol.name} ({c.symbol.path}) {c.symbol.doc}"
             for i, c in enumerate(cands, 1)]
    lines.append(f"{n + 1}. NEW: it does not exist yet")
    prompt = (
        f"Requirement: {sentence}\n"
        f"Which option does '{phrase}' (the {slot}) refer to?\n" + "\n".join(lines)
        + "\nAnswer with the number only."
    )
    # Vote only when close: greedy answer, then one sampled answer; a third call only
    # when those two disagree or the greedy answer was invalid. `votes` is ignored.
    got: list[int] = []
    calls = 0

    def ask_once(temperature: float, seed: int) -> int | None:
        nonlocal calls
        calls += 1
        reply = client.chat([{"role": "user", "content": prompt}],
                            max_tokens=8, temperature=temperature, seed=seed)
        m = re.search(r"\d+", getattr(reply, "text", "") or "")
        if m and 1 <= int(m.group()) <= n + 1:
            return int(m.group())
        return None

    first = ask_once(0.0, 0)
    second = ask_once(0.7, 1)
    if first is not None and first == second:
        got = [first, second]
        conf = 1.0
    else:
        third = ask_once(0.7, 2)
        got = [v for v in (first, second, third) if v is not None]
        if not got:
            return Pick(slot, phrase, None, True, [], 0.0, True), calls
        winner, count = Counter(got).most_common(1)[0]
        conf = count / 3
        is_new = winner == n + 1
        return Pick(slot, phrase, None if is_new else cands[winner - 1].symbol, is_new, got,
                    conf, conf < 2 / 3), calls
    winner = got[0]
    is_new = winner == n + 1
    return Pick(slot, phrase, None if is_new else cands[winner - 1].symbol, is_new, got,
                conf, False), calls


def structure_check(searcher: Searcher, picks: list[Pick]) -> list[str]:
    chosen = [p for p in picks if p.choice is not None and not p.is_new]
    if len(chosen) < 2:
        return []

    def key(s: SymbolLike) -> tuple[str, int]:
        return (s.path, s.start)

    def neighbours(s: SymbolLike) -> list[SymbolLike]:
        return [*searcher.callers(s.short), *searcher.callees(s.path, s.start)]

    warnings = []
    for i, a in enumerate(chosen):
        for b in chosen[i + 1 :]:
            sa, sb = a.choice, b.choice
            na, nb = neighbours(sa), neighbours(sb)
            direct = key(sb) in {key(x) for x in na} or key(sa) in {key(x) for x in nb}
            # Call edges are recorded by the called name as written -- the short name, never
            # "Class.method" -- so a method looked up by its qualified name has no callers.
            shared = {key(x) for x in searcher.callers(sa.short)} & {
                key(x) for x in searcher.callers(sb.short)}
            if not direct and not shared:
                warnings.append(
                    f"'{sa.name}' ({sa.path}) and '{sb.name}' ({sb.path}) are not connected "
                    "by calls; they may belong to different features"
                )
    return warnings


def resolve(client: ChatClient, searcher: Searcher, sentence: str,
            glossary: Glossary | None = None, votes: int = 3) -> Resolution:
    fr, calls = frame(client, sentence)
    picks: list[Pick] = []
    rt = REQUIREMENT_TYPES[fr.type]
    for slot in rt.object_slots:
        phrase = fr.slots.get(slot)
        if phrase is None:
            continue
        hit = glossary.lookup(phrase, fr.type) if glossary else None
        if hit is not None:
            sym = next((c.symbol for c in candidates(searcher, hit.symbol, 8)
                        if c.symbol.name == hit.symbol and c.symbol.path == hit.path), None)
            if sym is not None:
                picks.append(Pick(slot, phrase, sym, False, [], 1.0, False))
                continue
        cands = candidates(searcher, phrase, config=fr.type == "config-flag")
        p, n = pick(client, sentence, slot, phrase, cands, votes)
        calls += n
        picks.append(p)
        if glossary and p.choice is not None and not p.is_new and not p.ask:
            glossary.save(GlossaryEntry(phrase, fr.type, p.choice.name, p.choice.path,
                                        glossary._code_sha_of(p.choice.path, p.choice.name),
                                        "pick"))
    questions = [f"What is the {s}? It is not in the requirement." for s in fr.missing()]
    for p in picks:
        if not p.ask:
            continue
        opts = " ".join(f"{i}) {c.symbol.name} ({c.symbol.path})"
                        for i, c in enumerate(candidates(searcher, p.phrase), 1))
        questions.append(f"By '{p.phrase}', do you mean: {opts} or a new {p.slot}?")
    return Resolution(fr, picks, questions, structure_check(searcher, picks), calls)
