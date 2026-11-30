# 10 — The M0 gate, second attempt: humanize PR #354, and #392 re-run

**2026-11-28 · Mac + container · network off for every test run.** Same clone and method as
`results/09`. **Protocol fixed before any run:** both local models, 4 attempts each, default
settings. After a fourth infrastructure bug was fixed, both PRs were re-run under the identical
protocol — stated before the re-runs, not chosen after seeing them.

**Verdict: the gate is not met.** No model closed either bug. The infrastructure is now behaving:
every patch in the re-runs reached verification, and each attempt was scored honestly.

## The task

[PR #354](https://github.com/python-humanize/humanize/pull/354), commit `08cf2c3`: `fractional()`
returned `"0/1"` or `"2 1/1"` when the fractional part rounds to a whole number (`2.9999999` → should
be `"3"`). The human fix is 4 lines in one function. The PR's test adds 5 cases to the existing
`test_fractional` table, so the gate is strict: the 5 new cases must pass **and** the 20 existing
ones must keep passing. Baseline: **20 / 25**.

The env image was **reused** — humanize's requirements are identical across the two commits, so the
content-hash key matched and nothing was downloaded.

## Infrastructure bug 4: the code under test never reached the model

First run, both models refused on the host every time — 32B kept editing the test file, qwen3
returned unchanged code. The context showed why:

```
_format_not_finite   called by fractional, two hops     ← got in: small
<imports>            imports of a seed file
test_fractional      raised here                        ← 25-row parametrize table
dropped: fractional  budget                             ← the function to fix: 67 lines, mostly docstring
```

The failure was an assertion *inside* the test, so the raising frame was the test itself, and
`fractional` entered only as an ordinary callee (score 50) — then lost the budget to a smaller
function two calls away.

**Two fixes, both in `pca.context.spans`, with the restore in `pca.agent.edits`:**

| Fix | What it does |
|---|---|
| **Failing-line callees rank 97** | A function called on a traceback frame's own source line (`humanize.fractional(test_input)`) is the code under test; it now ranks just below the raising frame (100), above the test (95) |
| **Long docstrings are folded** | A docstring of 6+ lines is shown as `"""[docstring unchanged; PCA keeps it]"""`. The patch builder puts the original back; a rewrite that drops the marker is **refused**, so a docstring is never deleted silently. Also cuts the output cost `results/09` measured: rewriting `intcomma` no longer re-emits ~650 tokens of docstring |

After the fix, the same failure gives: `fractional` (called on the failing line, docstring folded) ·
`_format_not_finite` · imports · `test_fractional` — 1,016 of 1,024 tokens.

## The runs, after the fix

| PR | Model | Result | Per attempt (passed / total) |
|---|---|---|---|
| #354 | `qwen2.5-coder:32b` | exhausted | 17 · 18 · 20 · **22** of 25 (baseline 20) |
| #354 | `qwen3-coder:30b` | no_progress | 20 of 25, then the same patch twice |
| #392 | `qwen2.5-coder:32b` | no_progress | 0 of 2, then the same patch twice |
| #392 | `qwen3-coder:30b` | exhausted | **1** of 2 · refused (dropped the docstring marker) · 0 · 0 |

All test runs in the env image with `--network none`; 0 tokens left the machine.

**What the numbers show:** 32B on #354 climbed 17 → 22, the last attempt fixing 2 of the 5 new
cases without breaking an old one, but never all 5. Both models gave up early by re-proposing a
failed patch twice on 2 of the 4 runs. The one refusal (#392, qwen3, attempt 2) is the new guard
working: the model dropped the folded docstring and PCA declined to delete it.

## What this says

- **Four infrastructure bugs in two real PRs**, every one silent: fence parsing, answer truncation,
  traceback clipping, and the code under test missing from the context. A repository PCA did not
  write was the only way to find them. This is the case for phase 3, and for growing the labelled
  set from real PRs rather than fixtures.
- **The remaining gap is the model's, at this loop's granularity.** With the right code, the exact
  failing line and the error in front of it, a 32B model gets close (22/25) but does not finish in
  four attempts. That is the M1 question — whether narrower questions (phase 4) let the same models
  finish — and it is measured, not argued.
- **Partial credit is still thrown away.** 32B's best patch was its last; qwen3 reached 1/2 on #392
  and regressed. Keeping the best patch as the next attempt's starting point (phase 4.6) is now
  backed by two runs.

## Not done, deliberately

Raising the attempt count, trying more models, or picking an easier PR after seeing these results.
Each would be a choice made to get a pass; the gate's next attempt should be decided by SK first.

## Gates

| | |
|---|---|
| Host | **144 passed, 11 skipped**; `check_env.py` minimum 151 → **155** collected |
| Container | **49 ran, 49 passed** (unchanged: the sandbox was not touched) |
