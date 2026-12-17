"""Replay archived PCA measurements and round-trip visible Python edits, offline.

The default reads only the committed store. --runs selects private artifacts explicitly.
No patch is ever applied to disk. --tokenizer is an optional local, pinned proxy.
"""
import argparse
import hashlib
import json
import re
from collections import Counter
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any

STORE = Path(__file__).parent / "store" / "records.jsonl"
PREFIX_SHA = "ab76507d7553490e3cafd2e11f8b1f7f7c832d82173cd5f5e9b042d7790711fa"
TOKENIZER_SHA = "c0382117ea329cdf097041132f6d735924b697924d6f6fc3945713e96ce87539"
ARTIFACT_SHA = "9f764d72c8817f283dee57ff6ca7e29be6f1f475fb08bbe69118a2e465ab6120"
FENCE = r"(\x60{3,})python\n([\s\S]*?)^\2$"
SPAN = re.compile(r"^\[(\d+)\][^\n]*\n" + FENCE, re.M)
EDIT = re.compile(r"^EDIT (\d+)\n" + FENCE, re.M)


def check(ok, what):
    if not ok:
        raise ValueError(what)


def usage(rows):
    totals: Counter[str] = Counter()
    for row in rows:
        if "proxy" in row:
            x = row["proxy"]
            totals.update(calls=x["model_calls"], prompt=x["prompt_tokens"],
                          output=x["completion_tokens"], missing=x["tokens_missing"])
        else:
            x = row["tokens"]
            totals.update(calls=x["calls"], prompt=x["prompt"], output=x["completion"])
    totals["total"] = totals["prompt"] + totals["output"]
    return dict(totals)


def audit(store):
    raw = store.read_bytes().splitlines()[:3858]
    check(hashlib.sha256(b"\n".join(raw)).hexdigest() == PREFIX_SHA, "unexpected store prefix")
    rows = list(map(json.loads, raw))
    qwen = "qwen3-coder:30b"
    fallback = [r for r in rows if r.get("code") == "7e8a90db92be" and r.get("model") == qwen]
    check(len(fallback) == 44, "fallback coverage")
    items = {r["item"] for r in fallback}
    check(len(items) == 22, "task coverage")
    result: dict[str, Any] = {}
    won = []
    for name, group in [("six", fallback[:22]), ("three", fallback[22:])]:
        check({r["item"] for r in group} == items, "task mismatch")
        limits = {r["fallback"]["plan_max_calls"] for r in group if "fallback" in r}
        check(limits == {12 if name == "six" else 6}, "unexpected fallback call limits")
        wins = [r for r in group if r["status"] == "fixed"]
        won.append({r["item"] for r in wins})
        result[name] = {"fixes": len(wins), "all": usage(group), "wins": usage(wins)}
    check(won[0] == won[1] and len(won[0]) == 10, "fixed items changed")

    board = {}
    for agent in ("pca", "goose", "opencode", "cline"):
        group = [r for r in rows if r.get("code") == "e5f607991632" and r["kind"] == "rival"
                 and r["model"] == qwen and r["agent"] == agent]
        check(len(group) == 22 and {r["item"] for r in group} == items, "board mismatch")
        board[agent] = {r["item"]: r for r in group if r["fixed"]}
        result[agent] = {"fixes": len(board[agent]), "all": usage(group)}
    common = set.intersection(*(set(b) for b in board.values()))
    check(common == {"humanize-0a06a3d", "humanize-ffdf407"}, "shared wins changed")
    for agent, successes in board.items():
        matched = usage([successes[i] for i in common])
        check(matched["missing"] == 0, "counts missing on shared wins")
        result[agent]["shared"] = matched
    result["shared"] = sorted(common)

    opus = [r for r in rows if r.get("code") == "0426252b2205"
            and r.get("model") == "claude-cli:claude-opus-5-5" and r["procedure"] == "loop+plan-3"]
    latest = {r["item"]: r for r in opus}
    check(len(opus) == 23 and set(latest) == items, "Opus coverage")
    runs = list(latest.values())
    check(all(r["status"] == "fixed" and r["attempts"] == r["tokens"]["calls"] for r in runs),
          "Opus outcomes")
    sums = usage(runs)
    top = sorted((r["tokens"]["completion"] for r in runs), reverse=True)
    result["opus"] = {"fixes": len(runs), "usage": sums, "top_three_output": sum(top[:3]),
                      "calls_per_task": dict(Counter(r["tokens"]["calls"] for r in runs))}
    result["hypothetical_usd_per_fix"] = {
        f"{pct}% read, rest fresh": (sums["prompt"] * (4 - 3.8 * pct / 100)
                                     + 20 * sums["output"]) / (1e6 * len(runs))
        for pct in (0, 50, 80)
    }
    return result, runs


def anchor(old, new):
    """One exact substitution per span. Keep an equal line if necessary to locate an insertion."""
    a, b = old.splitlines(True), new.splitlines(True)
    start = 0
    while start < min(len(a), len(b)) and a[start] == b[start]:
        start += 1
    end, last = len(a), len(b)
    while min(end, last) > start and a[end - 1] == b[last - 1]:
        end -= 1
        last -= 1
    while True:
        needle = "".join(a[start:end])
        if needle and old.find(needle) == old.rfind(needle) >= 0:
            return needle, "".join(b[start:last])
        if start:
            start -= 1
        elif end < len(a):
            end += 1
            last += 1
        else:
            raise ValueError("empty source")


def pack(obj):
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"))


def variants(prompt, answer, stats):
    spans = {int(i): text for i, _, text in SPAN.findall(prompt)}
    # These pinned humanize cases use src/ and tests/. A production renderer should use
    # adapter permissions and the span metadata instead of inferring them from a prompt.
    editable = {int(m[1]) for m in SPAN.finditer(prompt)
                if " src/" in m[0].splitlines()[0] and "windowed" not in m[0].splitlines()[0]}
    edits = [(int(i), text) for i, _, text in EDIT.findall(answer)]
    check(len(edits) == answer.count("EDIT ") > 0 and "CREATE " not in answer, "unparsed edit")
    headers = re.findall(r"^\[\d+\] ", prompt, re.M)
    check(len(dict(edits)) == len(edits) and len(spans) == len(headers), "incomplete span parse")
    diffs, anchors = [], []
    for i, text in edits:
        check(i in editable, "unexpected non-editable target")
        old = spans[i]
        left, right = old.splitlines(True), text.splitlines(True)
        stats.update(edits=1, code_bytes=len(text.encode()))
        for tag, x, y, u, v in SequenceMatcher(None, left, right, autojunk=False).get_opcodes():
            block = "".join(right[u:v])
            if tag == "equal":
                stats.update(unchanged_bytes=len(block.encode()))
            else:
                diffs.append([i, x, y, block])
        anchors.append([i, *anchor(old, text)])

    # Decode the serialized messages. Reconstruct against the displayed, folded source.
    back = {i: spans[i].splitlines(True) for i, _ in edits}
    for i, x, y, block in reversed(json.loads(pack(diffs))):
        back[i][x:y] = [block]
    check({i: "".join(v) for i, v in back.items()} == dict(edits), "line replay")
    back = {i: spans[i].replace(before, after, 1) for i, before, after in json.loads(pack(anchors))}
    check(back == dict(edits), "anchor replay")
    stats.update(calls=1, hunks=len(diffs), answer_bytes=len(answer.encode()))

    # Replace format instructions only. All variants keep the failure, code and history.
    intro, rest = prompt.split("Reply with one or more edits.", 1)
    _, body = rest.split("\nCODE:\n", 1)
    shared = ("Use only editable spans. Never change tests or windowed spans. Keep folded "
              "docstring markers unchanged. Reply only with a JSON array of edits. ")
    range_rule = ("Each edit is [span number, start, end, replacement]. Use original zero-based "
                  "line numbers within the span. Start inclusive, end exclusive. No overlapping "
                  "edits. Omit line labels from the replacement.")
    formats = {
        "whole": ("Each edit is [span number, complete new code].", edits),
        "anchor": ("Each edit is [span number, exact old text, new text]. The old text must "
                   "appear exactly once. Use one edit per changed span.", anchors),
        "range": (range_rule, diffs),
        "sparse": (range_rule + " Only every fifth line is labelled, starting at zero.", diffs),
    }
    yield "recorded", prompt, answer
    for name, (rule, payload) in formats.items():
        view = body
        if name in ("range", "sparse"):
            def label(m, stride=5 if name == "sparse" else 1):
                if int(m[1]) not in editable:
                    return m[0]
                lines = m[3].splitlines(True)
                return m[0][:m.start(3) - m.start()] + "".join(
                    f"{n} {line}" if n % stride == 0 else line for n, line in enumerate(lines)
                ) + m[2]
            view = SPAN.sub(label, body)
        yield name, intro + shared + rule + "\n\nCODE:\n" + view, pack(payload)


def replay(runs, root, tokenizer):
    stats: Counter[str] = Counter()
    table: dict[str, Counter[str]] = {
        name: Counter() for name in ("recorded", "whole", "anchor", "range", "sparse")
    }
    digest = hashlib.sha256()
    for row in runs:
        run = root / Path(row["run_dir"]).name
        check(run.is_dir() and not run.is_symlink(), "missing or linked run")
        folders = sorted(run.glob("attempt-*"))
        check(len(folders) == row["attempts"], "incomplete attempt folders")
        for folder in folders:
            raw = []
            for file in ("prompt.txt", "answer.txt"):
                path = folder / file
                check(path.resolve().is_relative_to(root.resolve()), "unexpected artifact location")
                raw.append(path.read_bytes())
                digest.update(hashlib.sha256(raw[-1]).digest())
            check(all(b"\r" not in part for part in raw), "unexpected line ending")
            cases = variants(raw[0].decode(), raw[1].decode(), stats)
            for name, prompt, answer in cases:
                table[name].update(input_bytes=len(prompt.encode()), output_bytes=len(answer.encode()))
                if tokenizer:
                    inp, out = [len(tokenizer.encode(s, add_special_tokens=False).ids)
                                for s in (prompt, answer)]
                    table[name].update(proxy_input=inp, proxy_output=out, proxy_total=inp + out)
                    if name == "recorded":
                        original = inp + out
                    else:
                        table[name].update(fewer_than_recorded=int(inp + out < original))
    check(digest.hexdigest() == ARTIFACT_SHA, "unexpected archived artifact contents")
    check(stats["calls"] == 24 and stats["edits"] == 27, "incomplete replay")
    return {"observations": stats, "formats": table}


def report_rows(result):
    """Numeric rows quoted in the accompanying report. No score is inferred from missing data."""
    for key, label in [("six", "Six nodes"), ("three", "Three nodes")]:
        row = result[key]
        totals, wins = row["all"], row["wins"]
        lost = totals["total"] - wins["total"]
        yield (f"| {label} | {row['fixes']} | {totals['calls']} | {totals['total']:,} "
               f"| {wins['total']:,} | {lost:,} |")
    for key, label in [("pca", "PCA"), ("goose", "goose"), ("opencode", "OpenCode"), ("cline", "Cline")]:
        common = result[key]["shared"]
        yield (f"| {label} | {common['calls']} | {common['prompt']:,} | {common['output']:,} "
               f"| {common['total']:,} |")
    opus = result["opus"]
    tokens = opus["usage"]
    yield (f"| Opus 5.5 | {opus['fixes']} | {tokens['calls']} | {tokens['prompt']:,} "
           f"| {tokens['output']:,} | {tokens['total']:,} | {opus['top_three_output']:,} |")
    for pct, amount in result["hypothetical_usd_per_fix"].items():
        yield f"| {pct} | {amount * 100:.2f}¢ |"
    replayed = result["replay"]
    stats = replayed["observations"]
    yield (f"| {stats['calls']} | {stats['edits']} | {stats['hunks']} | {stats['code_bytes']:,} "
           f"| {stats['unchanged_bytes']:,} |")
    for name, row in replayed["formats"].items():
        yield (f"| {name} | {row['output_bytes']:,} | {row['proxy_input']:,} "
               f"| {row['proxy_output']:,} | {row['proxy_total']:,} |")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runs", type=Path, help="local parent of archived eval run folders")
    parser.add_argument("--tokenizer", type=Path, help="local Qwen2.5-Coder-0.5B tokenizer.json")
    parser.add_argument("--check-doc", type=Path, help="verify report rows with both replay options")
    args = parser.parse_args()
    result, runs = audit(STORE)
    tokenizer = None
    if args.tokenizer:
        if not args.runs:
            parser.error("--tokenizer needs --runs")
        from tokenizers import Tokenizer

        data = args.tokenizer.read_bytes()
        check(hashlib.sha256(data).hexdigest() == TOKENIZER_SHA, "unexpected tokenizer")
        tokenizer = Tokenizer.from_str(data.decode())
    result["replay"] = replay(runs, args.runs, tokenizer) if args.runs else "not requested"
    if args.check_doc:
        if tokenizer is None:
            parser.error("--check-doc needs --runs and --tokenizer")
        lines = args.check_doc.read_text(encoding="utf-8").splitlines()
        for expected in report_rows(result):
            check(lines.count(expected) == 1, f"missing or duplicate report row {expected}")
        result["report_rows"] = "checked"
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
