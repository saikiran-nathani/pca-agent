# 11 — Optimizing what exists, and the M0 gate met

**2026-11-28 → 29 · Mac + container · network off for every test run.** SK's instruction: fix and
optimize everything present before going further. Each change below answers a defect measured in
`results/06`–`10`; each was re-measured under the **same protocol, fixed before any change**: both
gate PRs (humanize #354, #392) × both local models (`qwen2.5-coder:32b`, `qwen3-coder:30b`) ×
4 attempts. Then **one held-out PR (#329), chosen before any result and never tuned on**, run once.

**Verdict: the M0 gate is met.** `qwen3-coder:30b` closed humanize #392 — offline, 3 attempts,
51 s, 0 tokens off the machine — with a patch whose whole-suite result is identical to the human
fix's, then promoted `verified` and reverted. It is the only model and task that passed; the other
five task × model runs did not, and the held-out PR was not closed by either model.

## What changed, and the evidence for each

| # | Defect, as measured | Change |
|---|---|---|
| 1 | **Partial progress thrown away** — 32B climbed 17 → 22 of 25 on #354 with every attempt starting from scratch; qwen3 reached 1/2 on #392, then 0 | **The best patch so far is kept and built on.** An overlay on the index shows the next attempt the improved code ("PROGRESS: … 22 of 25 pass. Build on it"); an attempt that does no better is discarded. Diffs stay cumulative against the original repository, and pre-images stay the original files', so promotion is unchanged. An unfixed run still reports its best partial patch (`best.diff`) |
| 2 | **Only the first failing case shown** | Every failing case, one line each, then the first traceback; a discarded attempt's feedback names the tests it **broke** |
| 3 | **"Fixed" meant only the selected tests.** qwen3's patch for #392 was reported `fixed` while breaking `test_intcomma[test_args16-None]` | **Whole-suite regression check.** The project's suite runs once at the baseline (pre-existing failures recorded) and again whenever the selected tests pass; a newly failing test makes the attempt `regressed` and names it in the next prompt. Doctests are included when the project's own pytest config turns them on. `--no-suite-check` turns it off, and says a fix is then only proven on the selected tests |
| 4 | **Retries repeated themselves** (temperature 0 → 0.4) | Temperature 0 → 0.4 → 0.7 → 0.9, seeded per attempt. **Verified live that Ollama honours it** (same prompt, three seeds at 0.9: three different sentences) |
| 5 | **Two repeats ended the run** before the hottest attempts | A repeat is detected and never re-verified, but no longer stops the run |
| 6 | **A right edit under the wrong span number was wasted** (results/06) | Retargeted when the code's `def` name matches exactly one editable span and the label disagrees — reported in the transcript, never silent |
| 7 | **Context-window overflow was silent** — 4,096 tokens, and Ollama cuts the prompt's start without an error | `num_ctx` 8,192, and the client **refuses** a call whose prompt + answer cannot fit, before sending it |
| 8 | **The context budget was the old 1.5B number** — #354 used 1,016 of 1,024 and dropped the imports | Default 2,048 (≈1,450 real tokens) |
| 9 | **CRLF files: every edit refused as stale** (text-mode reads turned `\r\n` into `\n`; the index reads bytes) | Files read with `newline=""` |
| 10 | **Two runs in the same second shared a run folder** | Suffixed: `…-2`, `…-3` |
| 11 | **`pydantic` listed as "tool-call schemas, validated at the boundary"** — imported nowhere | Removed from `requirements/agent.txt` |

### One change measured, and reverted

**Showing the model its failed patch.** The design notes (§6) predicted that a retry should carry
"the diff that failed". Measured on #354, attempt 2, same temperature and seed:

| Attempt 2 prompt | qwen2.5-coder:32b, attempt 2 |
|---|---|
| Text feedback only (score, tests broken) | a **new** patch, **22/25** |
| The same, **plus the failed diff** | a **byte-identical copy** of the failed patch |

Models copy what they are shown. The diff is described in words and never displayed; a test pins
it. A design claim the measurement contradicted, recorded as such.

## The protocol, final version

All test runs in the env image, `--network none`; whole-suite check on.

| PR | Model | Result | Per attempt (passed / total) |
|---|---|---|---|
| #354 | `qwen2.5-coder:32b` | exhausted, best 22/25 | 17 · **22 kept** · 22 · 22 (baseline 20) |
| #354 | `qwen3-coder:30b` | exhausted | 20 · repeat · repeat · repeat — the same code at T = 0.4, 0.7 **and 0.9** |
| #392 | `qwen2.5-coder:32b` | exhausted | 0 · repeat · 0 · 0 of 2 |
| #392 | `qwen3-coder:30b` | **fixed** | refused (dropped the folded docstring) · **regressed** (breaks `test_intcomma[test_args16-None]`) · **pass**, whole suite clean |

**The fix, checked independently** against humanize's full suite at that commit:

| | Unpatched | qwen3's patch | Human fix |
|---|---|---|---|
| The project's own config (`tests/`) | 724 passed, 2 failing | **726 passed, 0 failing** | 726, 0 |
| Stricter: + doctests in `src/` | 738 passed, 3 failing | **740 passed, 1 failing** | 740, 1 |

The one remaining failure is a `naturaldelta` doctest that fails before any patch (fixed upstream
separately). The patch catches `OverflowError` around the `float()` finiteness check and skips the
check for huge values — in effect the human fix's one line, plus the same guard for huge integer
strings. No test values are special-cased. Then `pca promote` → `verified · 2 passed in the real
repository`, and `pca revert` → the checkout clean.

**Without change #3 the gate would have "passed" in the previous round on a broken patch.** That is
the single most important result in this record.

## The held-out PR — #329, run once

`naturalsize()` printing `1000.0 kB` instead of carrying to `1.0 MB` — a different file
(`filesize.py`) from both tuning PRs. Baseline 70 / 76.

| Model | Result | Per attempt |
|---|---|---|
| `qwen2.5-coder:32b` | exhausted | 8 · repeat · 8 · repeat of 76 |
| `qwen3-coder:30b` | exhausted | 8 · 8 · 65 · refused (unchanged) of 76 |

**Infrastructure checked, and correct:** `naturalsize` in context (called on the failing line,
docstring folded), all six failing cases listed with expected and actual, nothing dropped, 1,883
tokens. Every patch broke cases that already passed; none beat the baseline, so none was kept.
This is the honest generalisation number for this version: **0 of 2 on unseen work.**

## Caveats, said plainly

- **Two of the three PRs are now development items.** The changes were measured against #354 and
  #392; the one clean generalisation check (#329) was not closed. Phase 3's split exists for this.
- **One pass is one data point.** qwen3 1 of 3 tasks, 32B 0 of 3. Not a pass rate.
- **The default model is still `qwen2.5-coder:32b`** (DECISIONS L1). The evidence now favours
  `qwen3-coder:30b` for the loop — the only pass, and ~3× faster per run (MoE, ~3B active) — but it
  cannot do fill-in-the-middle through Ollama (no suffix slot, `results/04`). L1 is updated with
  this and left for SK.

## Gates

| | |
|---|---|
| Host | **170 passed, 11 skipped**; `check_env.py` minimum 155 → **181** collected |
| Container | **49 ran, 49 passed** (the sandbox was not changed this round) |
