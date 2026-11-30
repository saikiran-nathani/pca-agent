# 09 — The M0 gate, first attempt: humanize PR #392

**2026-11-28 · Mac + container · network off for every test run.** Repository:
[python-humanize/humanize](https://github.com/python-humanize/humanize), cloned at `a950045`
(2026-11-12). Approved by SK: the clone, and `pca env` downloading the test dependencies.

**Verdict: the gate is not met.** Neither local model closed the bug in 4 attempts. Along the way the
real repository exposed **three infrastructure bugs** that none of PCA's own fixtures could have,
and all three are fixed. That is the result this phase was for, ahead of the headline.

## The task

[PR #392](https://github.com/python-humanize/humanize/pull/392), commit `984526c`: `intcomma()`
raised `OverflowError` on integers too large for a float (`10**400 + 123`). The human fix is one line
in `src/humanize/number.py` — skip the `float()` finiteness check for real integers
(`else:` → `elif not isinstance(value, int):`).

**Setup, the way phase 3 will build its labelled set:** the repo at `984526c^`, plus *only* the PR's
new test (`test_intcomma_large_integer`, parametrized ±), which fails on the old code with a real
traceback. The developer's one-time `_version.py` (see below) was written by hand.

## Three infrastructure bugs, found in order

| # | What happened | Cause | Fix |
|---|---|---|---|
| 1 | Four answers refused as "does not parse (line 116)" | `intcomma`'s docstring contains a ```` ```pycon ```` example. `parse_edits` ended the code block at the **first** ``` anywhere — inside the docstring | CommonMark rule: the closing fence is unindented (≤ 3 spaces) and at least as long as the opening one. Spans that contain ``` are rendered with a longer fence |
| 2 | Re-parsing the saved answers found **no** block at all | Every answer was cut off mid-line at ~1,800 bytes. Rewriting `intcomma` (1,910 bytes with its docstring, ~650 tokens) needs more than the CLI's **512-token** answer limit — and the loop discarded the client's `stop="length"` and called it a syntax error | Answer limit 512 → **2,048** (`--answer-tokens`); the loop reads `.stop` and says "cut off at the output limit" when that is what happened |
| 3 | The model never saw which line raised | `verify()` kept the **first** 2,000 chars of a traceback. pytest's long format prints the whole function first, docstring included, so the raising line was the part cut. The context packer lost the frame too: `intcomma` was seeded as "called by", not "raised here" | pytest `--tb=short`, and `_clip_tail` keeps the **end** of a traceback. Container gate 48 → **49** |

Plus one gap, found before any code ran: humanize generates `src/humanize/_version.py` at install
time (hatch-vcs, git-ignored) and imports it. PCA never installs the project, so a fresh clone fails
every test at import. `pca env` now **warns** when a hatch-vcs or setuptools-scm version file is
configured and missing — verified live on the fresh clone.

## The runs, after the fixes

`pca env`: 4 requirements from `pyproject.toml` (freezegun, pytest-benchmark, pytest-codspeed,
pytest-cov; the project's `pytest>=9` pin ignored, as designed), all from wheels, **3.5 s**.

What the model was shown on attempt 1, after fix 3:

```
FAILING: tests.test_number::test_intcomma_large_integer[1]
OverflowError: int too large to convert to float
src/humanize/number.py:164: in intcomma
    if not math.isfinite(float(value)):
E   OverflowError: int too large to convert to float
```

Context: `intcomma` (raised here) · `thousands_separator` (called by intcomma) · the failing test —
985 tokens.

| Model | Attempts | Best | What it tried |
|---|---|---|---|
| `qwen2.5-coder:32b` | 4 · 207 s | 0 / 2 | Removed `float()` but kept `math.isfinite(value)`, which converts to float internally and overflows the same way; then repeated an already-failed patch |
| `qwen3-coder:30b` | 4 · 91 s | **1 / 2** | Attempt 2 special-cased `value > 10**308` and formatted directly: the positive case passed, the negative one (`-10**400`) fell through. Attempt 3 regressed to 0 / 2 |

Every test run happened in the env image with `--network none`; 0 tokens left the machine.

## What this says about the design

- **Real repositories find infrastructure faults that fixtures do not.** All three bugs made a
  correct-looking pipeline silently worse; none crashed. This is the case for phase 3's oracle model:
  under an oracle, bugs 1–3 would each have shown up as a context or parse failure, with no model
  in the way.
- **The edit format has a cost proportional to the span.** Changing one line of `intcomma` meant
  re-emitting ~650 tokens, most of them docstring. Docstring elision or sub-span edits belong in
  phase 4.2's zoom levels.
- **Partial credit is information the loop throws away.** `qwen3-coder` reached 1 / 2 and then
  regressed. Keeping the best partial patch as the next attempt's starting point is a phase 4.6
  candidate.

## Next

The gate stays open. The honest options, for SK to choose: a different real bug-fix PR, more
attempts stated **before** running, or both. Not done: raising the attempt count after seeing these
results and re-running until something passes.

## Gates

| | |
|---|---|
| Host | **140 passed, 11 skipped**; `check_env.py` minimum 142 → **151** collected |
| Container | **49 ran, 49 passed** (was 48): `_clip_tail` |
