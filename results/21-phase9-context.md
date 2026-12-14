# 21 · Phase 9: context for code bigger than the budget

PLAN.md's phase 9 asks one question: can PCA show the fix site when the code around it is bigger than the budget,
without losing any fix it delivers today? SK's gate (2026-12-06): every dev fix the oracle delivers is still
delivered, and the two fd `Opts` items, `fd-cffdbfe` and `fd-8e7a1ab`, are delivered. `dayjs-b575c81` and
`insta-c688b96` are call-graph losses, reported for a later phase and outside the gate.

**The result, on the dev halves:** the gate is met. Under the container oracle, v1 stays at 22/22 and v2-ts at 8/10,
and v2-rust goes from 2/6 to 4/6 with both `Opts` items. Three features do it together, and since T9 they are the
default: `context-parts`, `imports-follow` and `member-uses`. The final run on that default, T12, ran twice. Run 2
delivered 4/6. Run 1 delivered 2/6: both `Opts` patches passed their target tests, and then the whole-suite check
refused them over one fd exec test each, a flake in the container (below). The held-out halves were not scored, by
SK's decision (below).

This file records what was measured before the work, what was built, how the default was chosen, the container
oracle on it, and what stays open. The working notes are in `.orchestrate/phase9/`, which is local and not in the
repository.

## Where every number comes from

| Source | What it holds |
|---|---|
| `results/store/records.jsonl`, cited by line | every container oracle run below |
| `results/21-phase9/fixsites-2026-12-09.json` | the model-free fix-site measurement before phase 9: the 38 dev items, on the code at HEAD 23bac85, 2026-12-09, written by `results/21-phase9/fixsites.py` |
| `results/21-phase9/recall-combos-2026-12-10.jsonl` | the 24 model-free recall runs that chose the default (T7b, 2026-12-10); each line holds its own command |

The tables are printed from those sources by `results/21-phase9/tables.py`, not typed. Its `--check` exits 1 unless
this file holds every row, and unless `src/pca/agent/features.py`'s PROMOTED lines state the same numbers. It also
asserts that the oracle runs below cover every dev oracle record of the store from 2026-12-06 to line 4582, and that
none of the records in that range is on a held-out item.

## What phase 8 left, measured with no model

**The oracle before phase 9.** `pca eval oracle` runs a model that is right whenever it can see the code: it answers
the human fix when the context shows every line the fix changes, and otherwise says it cannot see the code to change,
which the loop refuses (`src/pca/eval/oracle.py:1` and `:11`). The container then checks the patch: the item's
target tests fail before it and pass after it, and the whole suite gains no new failure. So the oracle measures the
context through the real loop, the real patch builder and the real container check. Its last runs before phase 9
are the first two rows of the oracle table below: v1 22/22, v2-ts 8/10, v2-rust 2/6.

**The fix sites, measured.** `fixsites.py` rebuilds, for every dev item, the contexts the oracle's two attempts see:
2,048 tokens, then the retry at 4,096 (`widen-retry`, the default since 2026-11-29). It builds them from the baseline
of the item's latest oracle run. For each required fix-site span (the innermost indexed span holding a line the human
fix changes, by the oracle's own required-lines rule) it records the span's size shown whole, its rank among all
context candidates, the tokens packed ahead of it, and what the packer did with it. Its coverage rule (every required
line inside a span shown whole at 2,048 or at 4,096) agrees with the oracle on every one of the 38 items:

| Set | Oracle delivered | Model-free rule agrees, items | Required fix-site spans | Median, tokens | Largest | Over 1,024 | Over 4,096 |
|---|---|---|---|---|---|---|---|
| v1 | 22/22 | 22 of 22 | 31 | 319 | 1,522 | 4 | 0 |
| v2-ts | 8/10 | 10 of 10 | 12 | 322.5 | 662 | 0 | 0 |
| v2-rust | 2/6 | 6 of 6 | 20 | 332 | 9,259 | 5 | 2 |

**The six losses**, by each required fix site at the retry's 4,096 tokens. Alternatives for an insertion are left
out: they are other places the same fix could go, not sites it must change.

| Item | Required fix site | Whole, tokens | Rank at 4,096 | Packed ahead of it at 4,096 | What the packer did |
|---|---|---|---|---|---|
| cheerio-815ba8a | `uniqueSplice` | 584 | 15 of 32 | 4,057 | dropped: budget |
| dayjs-b575c81 | `wrapper` | 109 | never offered (33 candidates) | - | not offered |
| dayjs-b575c81 | `proto.tz` | 257 | 3 of 33 | 1,272 | whole |
| fd-8e7a1ab | `<imports>` | 188 | 23 of 70 | 3,965 | dropped: budget |
| fd-8e7a1ab | `Opts` | 9,259 | 4 of 70 | 581 | dropped: budget |
| fd-8e7a1ab | `Opts.rg_alias_ignore` | 75 | 32 of 70 | 4,092 | dropped: budget |
| fd-8e7a1ab | `<imports>` | 255 | 24 of 70 | 3,965 | dropped: budget |
| fd-8e7a1ab | `run` | 419 | 6 of 70 | 757 | whole |
| fd-8e7a1ab | `construct_config` | 1,691 | 13 of 70 | 2,784 | dropped: budget |
| fd-90f6ada | `<imports>` | 261 | 31 of 81 | 4,085 | dropped: budget |
| fd-90f6ada | `run` | 458 | 11 of 81 | 1,193 | whole |
| fd-90f6ada | `patterns_match_strings_with_leading_dots` | 252 | 65 of 81 | 4,085 | dropped: budget |
| fd-cffdbfe | `<imports>` | 208 | 22 of 66 | 4,086 | dropped: budget |
| fd-cffdbfe | `Opts` | 9,253 | 4 of 66 | 581 | dropped: budget |
| fd-cffdbfe | `Opts.from_matches` | 310 | 7 of 66 | 1,189 | whole |
| fd-cffdbfe | `<imports>` | 252 | 23 of 66 | 4,086 | dropped: budget |
| fd-cffdbfe | `run` | 432 | 6 of 66 | 757 | whole |
| insta-c688b96 | `Serializer.serialize` | 1,568 | 18 of 48 | 4,052 | dropped: budget |
| insta-c688b96 | `Content.as_i64` | 455 | never offered (48 candidates) | - | not offered |
| insta-c688b96 | `Content.as_i128` | 193 | never offered (48 candidates) | - | not offered |

What the table says:
- **Four losses are the budget alone:** `fd-cffdbfe`, `fd-8e7a1ab`, `fd-90f6ada` and `cheerio-815ba8a`. Every
  required site of theirs is a candidate, and each one that is missing was dropped for budget.
- **`dayjs-b575c81` is the call graph alone.** Its `wrapper` is never a candidate, and its other site is shown whole.
- **`insta-c688b96` is both.** `Serializer.serialize` is dropped for budget, and the two `Content` methods behind
  serde's trait dispatch are never candidates.
- **This corrects PLAN.md's phase 9 paragraph,** which was written before the measurement. It files `dayjs-b575c81`
  under the budget and `insta-c688b96` under the call graph alone.
- **`Opts` ranks high and still cannot be shown.** In both fd items it is the 4th candidate, with only 581 tokens
  packed ahead of it. But it is one span of 9,253 or 9,259 tokens, more than either attempt's whole budget. No
  ordering of the packer can show it whole.
- **`fd-8e7a1ab` needs more than `Opts`.** Its `construct_config` (1,691 tokens, 13th) and both import blocks are
  dropped for budget too. So showing `Opts` alone cannot deliver it.
- **The fd tests did not feed the evidence.** The json's `nodeid_resolves` is false for both `Opts` items. Their
  failing tests are parametrised with `#[test_case(...)]`, and the runner's node id names the case, which matched no
  span. So the flag strings the test passes never reached the ranking.

## What phase 9 built

| Task | What it built | Where |
|---|---|---|
| T1 | `pca eval recall` and `pca eval oracle` take `--expect results/21-phase9-baseline.json`, the dev ids each set must keep and the two it must gain, and `--require-gain`, which also fails the run when a gain id is not shown or delivered. Recall runs every set through the loop's two attempts, so the model-free number and the oracle number are measured the same way | `src/pca/eval/recall.py`, `oracle.py`, `commands.py` |
| T2 | Rust: a struct's or enum's members as units (a field with its attributes and doc comments). The node id of a test parametrised with `#[test_case(...)]` resolves to its function, so the test's strings feed the evidence | `src/pca/lang/rust_syntax.py` |
| T3 | `context-parts`: a span too big to show whole is shown as the editable parts that hold its evidence. For a Rust struct or enum a part is a member unit; otherwise it is a window around nearby evidence lines | `src/pca/context/spans.py` |
| T4 | the patch builder applies an edit to a part | `src/pca/agent/edits.py` |
| T5 | `imports-follow`: a file's import blocks are packed right after the first editable span or part chosen from that file. `member-uses`: a span that reads a member the failing test's flags name ranks as evidence, above every callee and below every seed | `src/pca/context/spans.py` |
| T6 | context, oracle and patch builder on parts, end to end, with no model | `src/pca/eval/tests/test_parts_e2e.py`, `src/pca/eval/oracle.py` |
| T5b | added by SK on 2026-12-10, after T7's first table. `member-uses` lifts functions and methods only. A lifted reader that costs more than `READER_SHARE` of the budget (1/8, `src/pca/context/spans.py`) is shown as the parts around its reading lines | `src/pca/context/spans.py` |
| T9 | the three features promoted to the default. Naming one with `--feature` or `PCA_FEATURES` is now an error that says so | `src/pca/agent/features.py` |

## Choosing the default: every combination, with no model

**The rule, pre-registered** (T7, approved 2026-12-08). A subset of the three features passes when it loses no keep
id on any set and shows both gain ids. Among passing subsets, choose the fewest features, then the lowest rendered
tokens over the 38 items, then name order. If none passes, stop and bring the table to SK: no new mechanism without
SK.

**T7's first table** (2026-12-09, in the local notes) found no passing subset. `context-parts` with `imports-follow`
showed `fd-cffdbfe`, and no subset showed `fd-8e7a1ab`. Its `construct_config` comes in only through `member-uses`,
and `member-uses` lifted the readers of `Opts`'s members above `Opts` itself, which then no longer fit. SK added T5b
(2026-12-10).

**T7b re-ran all 24 runs** after T5b: 2026-12-10, working tree 23bac85-dirty, PCA_FEATURES unset, each run writing to
a scratch store. An item counts as shown when every line the fix changes is shown editable at either of the loop's
two attempts (2,048, then 4,096 tokens), by the oracle's rule:

| Features on | v1 | v2-ts | v2-rust | Gain ids shown | Keep ids lost |
|---|---|---|---|---|---|
| none | 22/22 | 8/10 | 2/6 | none | none |
| context-parts | 22/22 | 8/10 | 2/6 | none | none |
| imports-follow | 22/22 | 8/10 | 2/6 | none | none |
| member-uses | 22/22 | 8/10 | 2/6 | none | none |
| context-parts + imports-follow | 22/22 | 8/10 | 3/6 | fd-cffdbfe | none |
| context-parts + member-uses | 22/22 | 8/10 | 2/6 | none | none |
| imports-follow + member-uses | 22/22 | 8/10 | 2/6 | none | none |
| context-parts + imports-follow + member-uses | 22/22 | 8/10 | 4/6 | fd-8e7a1ab, fd-cffdbfe | none |

No subset loses a keep id. Exactly one shows both gain ids: all three together. So the rule chose all three.

These runs cannot be repeated as they stand on today's code. Since T9, naming a promoted feature is an error, and
nothing turns a promoted feature off. The file is the record of the choice. The oracle runs below are what measure
the default.

## The container oracle: T8 with the three as flags, T12 on the default

Every run uses `--split dev --budget 2048 --expect results/21-phase9-baseline.json --require-gain`, once per set:

| Run | Date | Store lines | Code | Features recorded | v1 | v2-ts | v2-rust | fd-8e7a1ab | fd-cffdbfe |
|---|---|---|---|---|---|---|---|---|---|
| before phase 9 | 2026-12-06 | 4362-4399 | 73e5b3aad738 (3df4182-dirty) | none | 22/22 | 8/10 | 2/6 | exhausted | exhausted |
| before phase 9, v2-rust again | 2026-12-09 | 4425-4430 | 73e5b3aad738 (3df4182-dirty) | none | not run | not run | 2/6 | exhausted | exhausted |
| T8, run 1 | 2026-12-10 | 4431-4468 | 3fd3474e4edd (23bac85-dirty) | context-parts + imports-follow + member-uses | 22/22 | 8/10 | 4/6 | fixed | fixed |
| T8, run 2 | 2026-12-10 | 4469-4506 | 3fd3474e4edd (23bac85-dirty) | context-parts + imports-follow + member-uses | 22/22 | 8/10 | 4/6 | fixed | fixed |
| T12, run 1 | 2026-12-12 | 4507-4544 | 5d7d347c4e57 (23bac85-dirty) | none | 22/22 | 8/10 | 2/6 | exhausted | exhausted |
| T12, run 2 | 2026-12-12 | 4545-4582 | 5d7d347c4e57 (23bac85-dirty) | none | 22/22 | 8/10 | 4/6 | fixed | fixed |

**"Features recorded: none" means two different things here.** The store records the switches that were on. Before
phase 9 the three features did not exist. In T12 they are the default, and a default is not a switch. The code hash
tells the runs apart: `73e5b3aad738` before, `5d7d347c4e57` in T12.

**T8**, with the three as flags. Its checks ran twice on 2026-12-10, once by the orchestrator and once by the
acceptance step. Both runs gave v1 22/22, v2-ts 8/10, v2-rust 4/6, with both `Opts` items fixed at attempt 2
(lines 4463/4465 and 4501/4503).

**T12**, on the promoted default with PCA_FEATURES unset, ran twice on 2026-12-12. The code was the same in both runs,
with nothing changed between them.
- **Run 1: v2-rust 2/6.** Both `Opts` patches passed their target tests, and the whole-suite check refused each over
  one fd exec test. Line 4539 (`fd-8e7a1ab`) reads "passes the selected tests but breaks tests that passed before: 1
  newly failing: tests/tests.rs::test_sanitize_exec_error_msg". Line 4541 (`fd-cffdbfe`) names
  `tests/tests.rs::test_exec_nulls`. Both are fd exec tests: `--exec` runs child processes.
- **What the check does with such a test.** It reruns a newly failing test once before it counts as a regression
  (`recheck_flaky`, `src/pca/agent/loop.py`). SK made that rule on 2026-12-05 for this same flake in
  `test_exec_nulls` (results/20, FX10). In run 1, neither test passed its rerun.
- **SK's decision, 2026-12-12 ("T12 A"):** re-run once and report both runs.
- **Run 2: v2-rust 4/6.** Both items were fixed at attempt 2 (lines 4577 and 4579). `test_sanitize_exec_error_msg`
  failed after the patch and passed its rerun, so the run records it as flaky: `regression.flaky` in the
  `state.json` of line 4577's `run_dir`.

**So, across the four runs with all three features** (T8 twice as flags, T12 twice as the default), both `Opts`
items were delivered in three. In all four, the oracle's patch for each item passed that item's target tests. The
oracle writes a patch only when the context shows every line the fix changes. So in every run the context reached
the fix sites, and the one miss was the container suite's.

## The numbers `features.py` cites

The PROMOTED lines for `context-parts`, `imports-follow` and `member-uses` in `src/pca/agent/features.py` point to
this file (`results/21`). Their numbers come from two tables above, and `tables.py --check` asserts that they agree:
- **Context recall, v2-rust**, from the 24 runs: 2/6 with none of the three; 3/6 with `context-parts` and
  `imports-follow` (`fd-cffdbfe`); 4/6 with all three (`fd-8e7a1ab` too). No single feature gains alone.
- **The container oracle, v2-rust:** 2/6 before phase 9, and 4/6 in both T8 runs of 2026-12-10. The lines carry
  that date. v1 22/22 and v2-ts 8/10 are kept.
- **"At 2,048 tokens"** in those lines is the run's budget: attempt 1 at 2,048, the retry at 4,096.

## Held-out: not run, by SK's decision

T10 planned the oracle once on each of the three held-out halves. On 2026-12-12 SK chose to skip it and record why
("T10 A").
- **The 1/8 `READER_SHARE` threshold was checked on dev items only.** T5b chose it on fd's dev items, and nothing
  has measured it on a held-out item.
- **The unbiased check waits for each new set's one-time model run** (`pca eval run --held-out-once`), whenever SK
  spends it.
- **No held-out guard was loosened, and nothing was spent.** No record in the store from 2026-12-06 to line 4582 is
  on a held-out item (`tables.py` asserts it), and the v2-ts and v2-rust held-out halves stay unscored. v1's
  held-out half was already spent: it was scored once on 2026-12-01 (`results/store/held-out-run.json`, results/17).
- **The planning gap.** T10 assumed an oracle path on the held-out halves that the code refuses by design.
  `pca eval oracle --split held-out` is refused before it loads an item (`src/pca/eval/commands.py:394`, PLAN 5.4):
  only `pca eval run --split held-out --held-out-once` may score a held-out half, once per set. Neither the plan's
  facts step nor the design review caught it.

## What stays open

- **Four dev losses remain.** The gate covered only the two `Opts` items. The other four, as the 2026-12-09
  measurement classified them (they were not re-measured on the default):

| Item | Set | Store line (T12, run 2) | What the 2026-12-09 measurement shows |
|---|---|---|---|
| cheerio-815ba8a | v2-ts | 4569 | budget |
| dayjs-b575c81 | v2-ts | 4576 | call graph |
| fd-90f6ada | v2-rust | 4578 | budget |
| insta-c688b96 | v2-rust | 4582 | budget and call graph |

- **The call graph:** `dayjs-b575c81` and `insta-c688b96`, out of this phase by SK's scope (2026-12-06).
- **fd's exec-test flake can outlast the one rerun** of `recheck_flaky`, as in T12's run 1. Whether a second rerun or
  a different classification is worth it is a question for after phase 9.
- **`recheck_flaky` does not save the rerun's own report.** So a refusal cannot say whether the rerun failed or gave
  no outcome for the test: it reads "1 newly failing" either way. Checked on 2026-12-12 for T12's run 1: the rerun
  ran, and was neither skipped nor empty. The after-patch suite reached a verdict with per-test outcomes, and each
  refused test had passed at baseline and failed after the patch. A refusal should say which of the two happened.
- **`READER_SHARE` on held-out items,** above.
- **Packaging is phase 10** (SK, 2026-12-06): PCA running outside a checkout, with the container runner, the Docker
  recipes and the grammars shipped. It runs on its own branch.

## Reproduce

- `python3 results/21-phase9/tables.py` prints every table in this file from its sources. With `--check` it exits 1
  unless this file holds every row and `features.py`'s PROMOTED lines state the same numbers.
- `python3 results/21-phase9/summarize.py results/21-phase9/fixsites-2026-12-09.json` prints the per-item fix-site
  tables, every site included.
- `env -u PCA_FEATURES PYTHONPATH=src .venv/bin/python results/21-phase9/fixsites.py OUT_DIR` measures the current
  code the same way. It differs from the script that wrote the json in its usage line and in the P12 count fix: it
  takes the ranked candidates, their ranks and the tokens packed ahead of each from the packer's `on_decision`
  events, one per candidate, so a part slice is no longer counted as a candidate, and it reports a fix-site span
  shown as parts with the outcome `parts`. The json, measured at 23bac85 before parts existed, is unchanged. It
  reads the dev items, their checkouts and each item's latest oracle run, and writes only `OUT_DIR`: no container,
  no model, no held-out item. On 2026-12-12 it still ran on the phase 9 code (exit 0). There it measures that code,
  with the three features on, not the code of 2026-12-09.
- The final dev oracle is T12's three checks: `env -u PCA_FEATURES PYTHONPATH=src .venv/bin/python -m pca.cli eval
  oracle --split dev --budget 2048 --expect results/21-phase9-baseline.json --require-gain`, then the same with
  `--set v2-ts` and with `--set v2-rust`. It needs Docker and the sets' container images. T8's checks added
  `--feature` for each of the three, which is an error since T9.
