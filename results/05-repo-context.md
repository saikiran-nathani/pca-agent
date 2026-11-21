# 05 — Repo context (phase 2.2)

**2026-11-21 · Mac.** `src/pca/context/spans.py`, 20 tests in `src/pca/context/tests/`.

## What it does

```
index(repo)  →  every function, method, class header and import block (tree-sitter)
build_context(index, nodeid=, traceback=, budget=)
   seed    the failing test (node id) + every traceback frame inside the repo, innermost highest
   expand  callees by name, one hop (50) and two (20); import block and class header of seeds (40)
   rank    raised-here 100 · failing test 95 · other frames 90−depth
   pack    greedy into the budget; a seed too big is WINDOWED around its failing line, never dropped
   render  file order, "# path:start-end name  (why)" headers, no line numbers inside the code
```

Every chosen span says why it was chosen; every span left out is listed with `budget`. No seed
means `seeded=False`, empty text and a `detail` naming what failed to resolve — never a handful of
plausible spans that look like a selection.

## On a real failure, at two budgets

Fixture: a nested-block parser whose top level raises `ValueError` on balanced input, and the test
that catches it. The traceback is pytest's own output, not hand-written.

| Budget | Used | Chosen |
|---|---|---|
| 1,024 | 418 | `_block` (raised here) · `test_nested_blocks` (failing test) · `parse` (frame) · `tokenize` (callee) · `Parser` header · both import blocks. `unrelated_report` and three ambiguous `run`s correctly absent |
| 160 | 140 | `_block` only, whole. The other six listed as dropped, with reasons |

## The token estimate, measured rather than assumed

Counted every span in this repository (239 spans, 18 files, zero parse errors) with
`qwen2.5-coder:1.5b-base`'s own tokenizer via Ollama's `prompt_eval_count`:

| Bytes per token | Under-counts | Worst est/real | Median est/real |
|---|---|---|---|
| 3.0 (first cut) | **8 of 239** | **0.91** | 1.27 |
| **2.7 (shipped)** | **0** | 1.02 | 1.41 |

Real median is 3.79 bytes/token, densest 2.72. An under-count is the dangerous direction: the
server truncates an over-long prompt **without an error**, so a budget that is quietly 9% too
generous corrupts the context the model sees. 2.7 costs ~40% of budget on the median span; that is
the price of a guarantee, and a real counter (`count=`) removes it where one is available.

**Caveat on the measurement:** 239 spans of one repository's Python, written in one style. A repo
dense with long identifiers or non-ASCII will differ; the render-time assert below is the backstop.

## Three things the tests caught

- **The fixture had a real bug the author did not intend.** Re-iterating a list made the parser
  recurse to `RecursionError` at line 26 instead of raising `ValueError` at 31. A hand-written
  traceback would have encoded the author's belief and passed. This is why the traceback is real.
- **Budget drift between what was charged and what was sent.** Spans were charged as
  `text + "\n"` but rendered as `text.rstrip() + "\n\n"`: **67 tokens rendered against a 64
  budget.** Caught by the assert added for exactly this, not by any reading of the code. Fixed by
  having one function, `_chunk()`, build the string that is both counted and rendered.
- **A helper named `test_span`** would have been collected as a test wherever it was imported.
  Renamed `span_for_nodeid`.

## What is not measured yet

**Whether these are the right spans.** Everything above proves the selection is honest, bounded
and deterministic. Whether it is *good* — whether the model repairs more often with it than with
the whole file — is a loop-level number, and arrives with 2.3 and the harness in 3.1.

## Gates

| | |
|---|---|
| Host | **72 passed, 10 skipped**; `check_env.py` minimum 62 → **82** collected |
| Container | **47 ran, 47 passed**, unchanged — host-only code, not collected there |
