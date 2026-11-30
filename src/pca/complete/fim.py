"""FIM completion through a small local model; a wrong suggestion costs more than none."""

from __future__ import annotations

import re
from dataclasses import dataclass

import tree_sitter_python as tsp
from tree_sitter import Language, Parser

_PARSER = Parser(Language(tsp.language()))


@dataclass
class Suggestion:
    text: str
    quiet: str
    model: str
    ms: int
    prompt_tokens: int
    completion_tokens: int


def split_at(
    text: str, line: int, col: int, *, before: int = 60, after: int = 30
) -> tuple[str, str]:
    """(prefix, suffix) at 1-based `line`, 0-based `col`."""
    lines = _lines(text)
    if line < 1 or line > len(lines):
        raise ValueError(f"line {line} is past the end of the text")
    cur = lines[line - 1]
    if col < 0 or col > len(cur.rstrip("\r\n")):
        raise ValueError(f"col {col} is past the end of line {line}")
    start = max(0, line - 1 - before)
    prefix = "".join(lines[start : line - 1]) + cur[:col]
    suffix = cur[col:] + "".join(lines[line : line + after])
    return prefix, suffix


def _lines(text: str) -> list[str]:
    """Lines as an editor counts them: split after "\n" only, keeping it. str.splitlines() also
    splits on form feeds and Unicode separators, which PEP 8 allows in source, so its line numbers
    drift from the editor's. A text ending in "\n" has an empty last line: the cursor can sit there."""
    return re.split(r"(?<=\n)", text)


def _errors(text: str) -> int:
    root = _PARSER.parse(text.encode()).root_node
    n = 0
    stack = [root]
    while stack:
        node = stack.pop()
        if node.type == "ERROR" or node.is_missing:
            n += 1
        stack.extend(node.children)
    return n


def _offset(text: str, line: int, col: int) -> int:
    return sum(len(x) for x in _lines(text)[: line - 1]) + col


def suggest(
    client,
    text: str,
    line: int,
    col: int,
    *,
    max_tokens: int = 64,
    max_lines: int = 8,
    before: int = 60,
    after: int = 30,
    stop: list[str] | None = None,
) -> Suggestion:
    prefix, suffix = split_at(text, line, col, before=before, after=after)
    # stop=["\n"] is line mode: the model finishes the line and stops, instead of writing on until the
    # token limit -- 16 of 30 holes ran out of tokens without it (results/13).
    c = client.fim(prefix, suffix, max_tokens=max_tokens, temperature=0.0, seed=0, stop=stop)

    quiet = ""
    if c.stop == "length":
        quiet = "ran out of tokens: an unfinished completion is a guess"
    elif c.text.strip() == "" and c.stop == "ran_on":
        quiet = "echoed the code below the cursor"
    elif c.text.strip() == "":
        quiet = "empty"
    elif len(c.text.rstrip("\n").splitlines()) > max_lines:
        quiet = f"too long: more than {max_lines} lines"
    else:
        off = _offset(text, line, col)
        if _errors(text[:off] + c.text + text[off:]) > _errors(text):
            quiet = "does not parse where the code did"

    return Suggestion(
        "" if quiet else c.text,
        quiet,
        c.model or client.model,
        c.wall_ms,
        c.prompt_tokens,
        c.completion_tokens,
    )


def suggest_file(client, path: str, line: int, col: int, **kw) -> Suggestion:
    """Read the file as UTF-8 and call suggest."""
    with open(path, encoding="utf-8") as f:
        text = f.read()
    return suggest(client, text, line, col, **kw)
