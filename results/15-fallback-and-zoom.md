# 15 · The loop, then the plan; and zoom-signatures, checked before promotion

*2026-11-30. Same machine and model as results/13-14: Mac (M5 Pro, 48 GB), Ollama 0.40.13 serving
`qwen3-coder:30b`, the sandbox on OrbStack. Dev half only (22 humanize items); the held-out half is never
scored. Every number below is in `results/store/records.jsonl` and regenerates into
`results/phase3-report.md` (`pca eval report`).*

results/14 left two measured follow-ups. The plain loop fixes 8/22 and the 6-node plan 9/22, but not the
same items, so together they fix 10: run the loop first and the plan only when the loop is exhausted.
And `zoom-signatures` fixed 10/22 with no item lost, at the cost of context recall on the gate's floor:
try a smaller reserve before promoting it.

**In short:**

| | |
|---|---|
| `multi-node-fallback` | **10/22** against the loop's 8 — the loop's items plus 906a38c and 984526c, none lost — in **30.8 min** against 14.3, with **179 model calls** against 69. Exactly what results/14 predicted: the loop part reproduced the default run attempt for attempt on all 22 items, and the plan part reproduced results/14's plan-alone run call for call on the 14 items the loop left |
| `zoom-signatures`, recall at 2,048 | **20/22 at 3%, 4% and 6% alike** (21/22 without it): the same item, 392aef7, lost at every reserve tried |
| Why a smaller reserve cannot help | in 392aef7 the function to fix fills the context with **30 tokens to spare**: any reserve over 30 tokens (above 1.5% of 2,048) pushes it out, and two-hop helpers take its place |
| `zoom-signatures`, model | 3%: **8/22**, exactly the default's items; 4%: **9/22** (+906a38c); 6% had 10. No reserve loses an item, none keeps the whole gain |
| What the 6% gain was | of its two items, **11e62ee never showed a signature**: the reserve also shrank the test's window by two lines, and that alone moved it. 906a38c's two signatures came with a one-line window shift: at 4% the byte-identical prompt fixed it again, at 3% the main signature without the shift did not |
| Decision | `zoom-signatures` **stays opt-in**: no variant keeps recall at 21/22. `multi-node-fallback` **stays opt-in for SK to decide**: +2 fixes and no item lost, for 2.2× the wall time and 2.6× the model calls, all of it spent on the items the loop gives up on |
| Tests | 536 collected: **524 passed, 12 skipped** (the container-only tests, skipped on the host), 20 of them new; `ruff check src` clean |

---

## 1. `multi-node-fallback`: the loop first, the plan only when it is exhausted

### What it does

`pca fix` and `pca eval run` with `--feature multi-node-fallback` run the plain loop exactly as the default
does. Only when the loop ends **`exhausted`** (every attempt spent, no passing patch) does
`fix_then_plan` (`src/pca/plan/loopstep.py`) run `fix_with_plan` on the same repository, in the run's
sub-folder `RUN/plan`. Any other ending is the run's ending: `fixed` needs nothing more, and `unseeded`,
`out_of_time` or a baseline that does not fail would start the plan from the same failure.

The plan starts from the repository, not from the loop's best partial patch: that is the plan results/14
measured, and the only one whose numbers predict this run. The loop's folder keeps its attempts and
`best.diff`; its `state.json` gets a `fallback` entry naming the plan's folder and how it ended. When the
plan fixes it, the plan's folder holds `final.diff`, and it is the folder `pca promote` takes — `next` in
the result says so, `pca promote` on the run's own folder refuses (the loop did not fix it) and names the
plan's folder, and `pca status` shows `exhausted, plan fixed`. `multi-node` (the plan alone) and
`multi-node-fallback` cannot both be on: each replaces the same step, so one would measure nothing.

### The attempt budget

The brief said the plan gets "the remaining attempt budget". An exhausted loop has, by definition, spent
all of its own, so the budget has to be the run's, not the loop's. It is what the two are allowed alone:

    max_attempts + max_nodes x attempts_per_node  =  4 + 6 x 2  =  16 model calls per run

and the plan gets what the loop left: **12 after an exhausted loop**. Before this, nothing bounded a plan's
calls as a whole — only each node's two attempts — so a node retried after a failure could go past 12. The
bound is now enforced (`CallBudget`): written to `RUN/plan/plan-calls.json` when the plan starts, counted as
each answer arrives, and read back on a resume, limit and spend alike, so neither a kill nor a resume with
other arguments buys a second budget. Once it is spent, the remaining edit
nodes are left as they were without a model call and the check node decides. In the measured run it cut
nothing — 0 of 101 plan steps. Two items used exactly 12 calls (318888d and a47a89e: six nodes, two
attempts each), as they did in results/14's plan-alone run: at these settings the budget is a bound the
plan reaches but does not cross, not a constraint that changed a result.

### Measured

`scripts/pca eval run --model qwen3-coder:30b --feature multi-node-fallback --json`, at fingerprint
`7e8a90db92be` — the code handed over. "The loop alone" is results/14's final default run (`47185260c71f`,
the same loop code); "the plan alone" is results/14's 6-node v2 run (`c7b8670896b0`).

| | Fixed | Wall time | Model calls | Prompt tokens |
|---|---|---|---|---|
| The loop alone (results/14) | 8/22 | 14.3 min | 69 | 157k |
| The plan alone, 6 nodes (results/14) | 9/22 | 25.9 min | 143 | 257k |
| **The loop, then the plan where it is exhausted** | **10/22** | **30.8 min** | **179** | **358k** |
| — its loop part, all 22 items | 8 | 14.2 min | 69 | |
| — its plan part, the 14 exhausted items | +2 | 16.6 min | 110 | |
| `zoom-signatures` at 6%, for comparison (results/14) | 10/22 | 15.9 min | 64 | 141k |

Per item — calls and seconds; the plan's calls against its budget of 12:

| Item | Loop alone | Plan alone | Fallback: loop | Fallback: plan | Fallback |
|---|---|---|---|---|---|
| 08cf2c3 | fixed (4 calls, 54 s) | fixed (8 calls, 70 s) | fixed (4 calls, 52 s) | not run | **fixed** |
| 0a06a3d | fixed (1 call, 16 s) | fixed (1 call, 5 s) | fixed (1 call, 16 s) | not run | **fixed** |
| 0f5d294 | exhausted (4 calls, 101 s) | exhausted (11 calls, 277 s) | exhausted (4 calls, 98 s) | exhausted (11 of 12 calls, 247 s) | exhausted |
| 11e62ee | exhausted (4 calls, 54 s) | exhausted (4 calls, 27 s) | exhausted (4 calls, 51 s) | exhausted (4 of 12 calls, 21 s) | exhausted |
| 318888d | exhausted (4 calls, 32 s) | exhausted (12 calls, 52 s) | exhausted (4 calls, 32 s) | exhausted (12 of 12 calls, 47 s) | exhausted |
| 38c9968 | fixed (1 call, 15 s) | fixed (4 calls, 38 s) | fixed (1 call, 15 s) | not run | **fixed** |
| 392aef7 | fixed (1 call, 38 s) | fixed (4 calls, 104 s) | fixed (1 call, 39 s) | not run | **fixed** |
| 6d89dfa | exhausted (4 calls, 75 s) | exhausted (7 calls, 172 s) | exhausted (4 calls, 74 s) | exhausted (7 of 12 calls, 154 s) | exhausted |
| 7574e0c | exhausted (4 calls, 31 s) | exhausted (7 calls, 55 s) | exhausted (4 calls, 32 s) | exhausted (7 of 12 calls, 49 s) | exhausted |
| 823ad60 | exhausted (4 calls, 47 s) | exhausted (8 calls, 69 s) | exhausted (4 calls, 48 s) | exhausted (8 of 12 calls, 51 s) | exhausted |
| 906a38c | exhausted (4 calls, 85 s) | fixed (6 calls, 129 s) | exhausted (4 calls, 84 s) | fixed (6 of 12 calls, 111 s) | **fixed** |
| 9627694 | exhausted (4 calls, 13 s) | exhausted (9 calls, 35 s) | exhausted (4 calls, 13 s) | exhausted (9 of 12 calls, 22 s) | exhausted |
| 984526c | exhausted (4 calls, 33 s) | fixed (1 call, 13 s) | exhausted (4 calls, 32 s) | fixed (1 of 12 calls, 11 s) | **fixed** |
| a47a89e | exhausted (4 calls, 43 s) | exhausted (12 calls, 80 s) | exhausted (4 calls, 42 s) | exhausted (12 of 12 calls, 67 s) | exhausted |
| a79fb3a | fixed (1 call, 8 s) | fixed (1 call, 11 s) | fixed (1 call, 8 s) | not run | **fixed** |
| b48b37b | fixed (2 calls, 57 s) | fixed (8 calls, 136 s) | fixed (2 calls, 57 s) | not run | **fixed** |
| ba532d9 | exhausted (4 calls, 28 s) | exhausted (9 calls, 80 s) | exhausted (4 calls, 27 s) | exhausted (9 of 12 calls, 64 s) | exhausted |
| c2c410c | fixed (1 call, 20 s) | fixed (2 calls, 12 s) | fixed (1 call, 20 s) | not run | **fixed** |
| ca892b3 | exhausted (4 calls, 31 s) | exhausted (7 calls, 40 s) | exhausted (4 calls, 31 s) | exhausted (7 of 12 calls, 38 s) | exhausted |
| d7f5dc5 | exhausted (4 calls, 17 s) | exhausted (6 calls, 26 s) | exhausted (4 calls, 17 s) | exhausted (6 of 12 calls, 21 s) | exhausted |
| e46732e | exhausted (4 calls, 41 s) | exhausted (11 calls, 111 s) | exhausted (4 calls, 41 s) | exhausted (11 of 12 calls, 96 s) | exhausted |
| ffdf407 | fixed (2 calls, 20 s) | exhausted (5 calls, 15 s) | fixed (2 calls, 23 s) | not run | **fixed** |

The loop part's attempts — status and score, one by one — are the same as the loop alone's on all 22 items.

### Reading it

* **The prediction held, item for item.** results/14's union of what the loop and the plan each fix was 10
  items; the fallback fixed exactly those 10. No item the loop fixes can be lost — the plan only runs after
  an exhausted loop — and none was: the loop part repeated the default run attempt for attempt.
* **Both halves reproduced.** The plan part spent the same calls on each of the 14 items as results/14's
  plan-alone run and fixed the same two, at a different code version and after a different sequence of
  prompts on the model server. The two are not one-offs: every v2 plan run so far fixed both (6 nodes,
  3 nodes, and this one).
* **Where the time goes.** The plan runs on the 14 items the loop gives up on, and that is all of the extra
  cost: 16.6 of 30.8 min and 110 of 179 calls. Two of the 14 were fixed — 984526c with one call in 11 s,
  906a38c with six in 111 s. The other twelve spent 103 calls and 14.6 min and ended as they started;
  0f5d294 alone took 4.1 min of plan.
* **Time per call.** The plan part took 16.6 min for work that took 19.4 min in the plan-alone run — the
  same calls on the same items, so the difference is time per call, not work done. Nothing here separates
  machine noise from the server's prompt cache; it is not a property of the fallback.
* **Against `zoom-signatures`.** Zoom at 6% also reached 10/22, in half the time — but section 2 shows that
  gain is what a one-line change of the prompt does (one of its two items never saw a signature). The
  fallback's two items come from a different procedure and reproduce across plan runs. 906a38c is in both
  sets; 984526c only the plan fixes.

**`multi-node-fallback` stays opt-in.** The measurement says what it buys and what it costs: two more items
(a quarter more than the loop fixes), none lost, for 16.5 more minutes and 110 more model calls per 22-item
run, all spent on the items the loop gave up on. Whether that trade belongs in the default is SK's call; the
cheaper version to measure first is in section 4.

---

## 2. `zoom-signatures`: a smaller reserve, checked before promotion

### Recall

`pca eval recall --feature zoom-signatures`, with `ZOOM_RESERVE` in `src/pca/context/spans.py` set to each
value in turn and back to 6% afterwards. No reserve and 6% ran at `548fd16dadb3` (the phase 4 commit: the
same context code as results/14's final runs), 3% at `0f0b4e578f48`, 4% at `1024a7a6d503`; the default,
run again on the handed-over code (`7e8a90db92be`), is still 21/22 at 2,048.

| Reserve | 512 | 1,024 | 2,048 | 4,096 | Not complete at 2,048 |
|---|---|---|---|---|---|
| none (the default) | 9 | 17 | **21** | 22 | 0f5d294 |
| 3% | 9 | 16 | **20** | 22 | 0f5d294, **392aef7** |
| 4% | 9 | 16 | **20** | 22 | 0f5d294, **392aef7** |
| 6% (results/14) | 9 | 16 | **20** | 22 | 0f5d294, **392aef7** |

At 1,024 every reserve also loses 38c9968. The promotion rule was recall 21/22 at 2,048 AND more than 8
fixed with no item lost; **no reserve tried passes its first half**, and the model runs below cannot
change that.

### Why: the reserve pushes out the function to fix

392aef7's fix is in `naturaldelta` (`src/humanize/time.py:97-259`), which with its docstring folded costs
**1,522 tokens**. Next to the failing test's window (496) it fills **2,018 of 2,048** tokens: 30 to spare.
The reserve is taken from the budget before any span is packed, so every reserve over 30 tokens — above
1.5% of 2,048 — leaves `naturaldelta` no room. It has no traceback line inside it to centre a window on,
so it is dropped, and the greedy packer fills the space it leaves with what scores far lower:

| Packed at 2,048 | No reserve | Any reserve from 3% |
|---|---|---|
| `test_naturaldelta` (score 100, windowed) | 496 | 478 |
| **`naturaldelta`, the function to fix (97)** | **1,522** | **dropped — one signature line** |
| `intcomma`, `_ngettext` (callees, 50) | – | 530 |
| imports and module code of `time.py` (35-40) | – | 310 |
| `get_translation`, `thousands_separator`, `decimal_separator`, `_format_not_finite` (two hops, 20) | – | 488 |
| the SIGNATURES section (one line: `naturaldelta`) | – | 104 |
| Total | 2,018 | 1,910 |

The edit target becomes a read-only signature and four two-hop helpers take its place. The model runs
hide this: the widened retry shows 4,096 tokens and `naturaldelta` in full, so 392aef7 is still fixed —
on attempt 2 instead of attempt 1. A smaller reserve cannot fix it either: one that leaves `naturaldelta`
in place is at most 30 tokens, less than the SIGNATURES section's header and one line (104 tokens here).

### The model runs

`scripts/pca eval run --model qwen3-coder:30b --feature zoom-signatures --json` at each reserve, measured
although recall had already ruled promotion out: they say whether the gain survives a smaller reserve,
which is what any next design needs to know. The first two columns are results/14's runs (fingerprint
`47185260c71f`); the 3% run is `0f0b4e578f48` and the 4% run `29a76cefe0ce` — the same loop, differing in
`ZOOM_RESERVE` (and, for 4%, this change's fallback code, which a zoom run does not execute).

| Item | No reserve (default, results/14) | 6% (results/14) | 3% | 4% |
|---|---|---|---|---|
| 08cf2c3 | fixed (attempt 4) | fixed (attempt 4) | fixed (attempt 4) | fixed (attempt 4) |
| 0a06a3d | fixed (attempt 1) | fixed (attempt 1) | fixed (attempt 1) | fixed (attempt 1) |
| 0f5d294 | exhausted | exhausted | exhausted | exhausted |
| 11e62ee | exhausted | **fixed (attempt 2)** | exhausted | exhausted |
| 318888d | exhausted | exhausted | exhausted | exhausted |
| 38c9968 | fixed (attempt 1) | fixed (attempt 1) | fixed (attempt 1) | fixed (attempt 1) |
| 392aef7 | fixed (attempt 1) | fixed (attempt 2) | fixed (attempt 2) | fixed (attempt 2) |
| 6d89dfa | exhausted | exhausted | exhausted | exhausted |
| 7574e0c | exhausted | exhausted | exhausted | exhausted |
| 823ad60 | exhausted | exhausted | exhausted | exhausted |
| 906a38c | exhausted | **fixed (attempt 1)** | exhausted | **fixed (attempt 1)** |
| 9627694 | exhausted | exhausted | exhausted | exhausted |
| 984526c | exhausted | exhausted | exhausted | exhausted |
| a47a89e | exhausted | exhausted | exhausted | exhausted |
| a79fb3a | fixed (attempt 1) | fixed (attempt 1) | fixed (attempt 1) | fixed (attempt 1) |
| b48b37b | fixed (attempt 2) | fixed (attempt 1) | fixed (attempt 1) | fixed (attempt 1) |
| ba532d9 | exhausted | exhausted | exhausted | exhausted |
| c2c410c | fixed (attempt 1) | fixed (attempt 1) | fixed (attempt 1) | fixed (attempt 1) |
| ca892b3 | exhausted | exhausted | exhausted | exhausted |
| d7f5dc5 | exhausted | exhausted | exhausted | exhausted |
| e46732e | exhausted | exhausted | exhausted | exhausted |
| ffdf407 | fixed (attempt 2) | fixed (attempt 2) | fixed (attempt 2) | fixed (attempt 2) |
| **Fixed** | **8/22** | **10/22** | **8/22** | **9/22** |
| Gained / lost against the default | – | +11e62ee, 906a38c / none | none / none | +906a38c / none |
| Wall time | 14.3 min | 15.9 min | 15.2 min | 14.5 min |
| Model calls | 69 | 64 | 69 | 66 |
| Prompt tokens | 157k | 141k | 156k | 146k |
| Attempts showing signatures | – | 15 of 64 | 16 of 69 | 13 of 66 |

No reserve loses an item, and none keeps the whole gain: 3% fixes exactly the default's 8, 4% the default's
8 and 906a38c. The fixed count does not follow the signatures — 3% shows them in more attempts than 6% and
gains nothing. Two changes appear in every zoom run: 392aef7 needs attempt 2 (its edit target displaced at
2,048, above) and b48b37b is fixed on attempt 1 instead of 2.

### What the 6% gain was made of

The saved context of every attempt (`attempt-NN/context.json`) says what each run showed the model.
Signatures appeared in 15 of the 6% run's 64 attempts. In the two items it gained:

* **11e62ee never showed a signature**, at any reserve, in any attempt. What changed is the failing
  test's window. The read-only share (25%) is taken of the budget *after* the reserve, so the cap fell
  from 512 tokens to 496 at 3%, 491 at 4% and 481 at 6%, and the window of `test_naturalsize` started one
  line later at 3% and 4%, and two lines later at 6%:

  | | Read-only cap | Window shown (attempt 1) | Tokens | Result |
  |---|---|---|---|---|
  | No reserve | 512 | `tests/test_filesize.py:63-93` | 507 | exhausted |
  | 3% | 496 | `:64-93` | 489 | exhausted |
  | 4% | 491 | `:64-93` | 489 | exhausted |
  | 6% | 481 | `:65-93` | 471 | **fixed** (attempt 2) |

  The same code and the same signatures (none); the outcome follows two lines of a test. The 3% and 4%
  prompts are byte-identical, attempt for attempt, and so are their outcomes. That is the sensitivity to
  prompt changes results/13 and 14 measured, not an effect of signatures.

* **906a38c** gained with two signatures (`naturaldelta`, `intcomma`) and a window one line shorter
  (`tests/test_time.py:215-236`, 462 tokens, against 214-236 and 493). At 4% the first prompt is
  **byte-identical to the 6% one** — the cap of 491 forces the same shorter window, and both signatures fit —
  and it is fixed on attempt 1 again. At 3% the window is the default's again and only `naturaldelta`'s
  signature fits: exhausted. Without the reserve, attempts 2-4 show `naturaldelta` in full and the item is
  still not fixed. So the signature most likely to matter did not fix it on its own; whether the window or
  the `intcomma` signature did cannot be told apart here.

Across the four runs every item's outcome is the outcome of its exact prompt: the same prompt gives the
same answer, and a prompt one test line longer can give a different one. On 22 items, +1 or +2 from a
change that moves windows by a line is not evidence that the change helps.

### Decision

**`zoom-signatures` stays opt-in.** No reserve tried keeps recall at 21/22, and the mechanism says none
can: the reserve competes with the very span the model must edit. Of the two items the 6% run gained, one
owes nothing to signatures and the other is confounded with the same window shift. On the model a smaller
reserve keeps less of the gain (3%: 8/22, 4%: 9/22) and loses nothing, so what the feature has shown on this
set is at most one item a signature might explain.

What would make it promotable is a change to the rule, not to the number (section 4).

---

## 3. What changed in the code

| File | Change |
|---|---|
| `src/pca/agent/features.py` | `multi-node-fallback` in `KNOWN`; `EXCLUSIVE`: it and `multi-node` cannot both be on (an error, checked before the environment is touched) |
| `src/pca/plan/loopstep.py` | `fix_then_plan`; `CallBudget`, which pins its limit on disk when the plan starts; `fix_with_plan(max_calls=...)`, recorded in the plan's `state.json` as `model_calls` |
| `src/pca/agent/loop.py` | `FixResult.fallback` (data only; the loop is unchanged) |
| `src/pca/cli.py` | `cmd_fix` runs the fallback; the result names `final_diff` and promotes from the folder that holds it; `pca promote` on the run's own folder names the plan's; `pca status` shows the plan's ending and promotion. The resume hint now carries the run's model, limits and features, shell-quoted; the features are checked when the command starts, from `--feature` or `PCA_FEATURES` alike |
| `src/pca/eval/commands.py` | `cmd_run` runs the fallback; each row records the loop's and the plan's calls and seconds |
| `src/pca/context/spans.py` | unchanged: `ZOOM_RESERVE` was 3% and 4% only for the measured runs, 6% again now |
| tests | 20 new: `test_loopstep.py` 12, `test_cli.py` 6 (and a guard so a `--feature` test cannot leak `PCA_FEATURES` into the next), `test_features.py` 1, `test_oracle_recall.py` 1 |

**Reviewed before the measurement.** An independent review of the first version found no defect in a fresh
run and none with the feature off, and five on the resume path, all fixed test-first before the measured
run started (the measured code is the code handed over):

| Found | Fixed |
|---|---|
| resuming a finished fallback ran a second plan, which could write `already_passing` (after a promotion) or `exhausted` (after a re-plan) over a verified fix | a finished run returns its stored outcome and runs nothing, as `fix()` does |
| the resume hint dropped `--feature`: followed, it ended at the loop's `exhausted` and never started the plan (and dropped `--model`, so the default model took over) | the hint carries model, limits and features; quoted, so a path with a space survives |
| after a resume, the counts in `fallback` were this process's, and `best` was lost | counts come from the run's folders; `best` from the loop's `state.json` |
| a resume with other arguments recomputed the plan's limit | the limit is pinned on disk when the plan first starts |
| both features set in `PCA_FEATURES` gave a traceback | an error, exit 2, before anything runs |

Left as it was, and older than this change: a resumed plan is refused as "a different plan" if its
co-change questions changed in between (a new commit), for `multi-node` and the fallback alike.

---

## 4. Next

| | Why |
|---|---|
| **A reserve that cannot displace a seed.** Pack the seeds (score ≥ `S_FRAME`, the failing frames and the function on the failing line) against the full budget and only the rest against the budget minus the reserve; take the read-only cap from the full budget, so the reserve never moves a test's window | it removes both effects found in section 2: 392aef7's edit target is a seed and would keep its place, and 11e62ee's window would not move — what is left to measure is what the signatures themselves do (recall has to be measured again: greedy packing is not monotonic, so other items can move) |
| **More dev items before any promotion decided by ±2.** | two lines of one test's window flip an item; on 22 items, +2 is inside what such changes produce. Harvesting another dev repository is a download (SK) |
| **The fallback with 3-node plans** (`--plan-nodes 3`). Predicted from results/14's 3-node run (`47185260c71f`) on the same 14 items, where it fixed both 906a38c (3 calls) and 984526c (1 call): 10/22 in about 23 min with about 131 calls, against 30.8 min and 179. A prediction from stored runs, not a measurement | it would cut the fallback's extra time roughly in half for the same two items — the number SK's decision should weigh. One `pca eval run` |
| A resumed plan whose co-change questions changed is refused (older than this change, `multi-node` too) | the questions are part of the plan's identity; they could be kept out of the comparison, or stored with the plan and not recomputed |
