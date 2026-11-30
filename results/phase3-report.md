# Measurement report: phases 3 and 4

Regenerated from `results/store/records.jsonl` (3409 records). Do not edit by hand.

## Context recall at budget

Share of items whose context shows every line the human fix changes, visible and editable.

| Budget | Items | Full recall | Hunks covered | Mean context tokens |
|---|---|---|---|---|
| 512 | 22 | 9 | 17/40 | 466 |
| 1024 | 22 | 17 | 28/40 | 911 |
| 2048 | 22 | 21 | 37/40 | 1547 |
| 4096 | 22 | 22 | 40/40 | 2282 |

## The oracle, end to end

A model that answers with the real fix whenever its context shows the lines the fix changes. Anything but `fixed` is an infrastructure fault.

| Item | Status | Attempts | Layer | Detail |
|---|---|---|---|---|
| `humanize-08cf2c3` | fixed | 1 | delivered |  |
| `humanize-0a06a3d` | fixed | 1 | delivered |  |
| `humanize-0f5d294` | fixed | 2 | delivered |  |
| `humanize-11e62ee` | fixed | 1 | delivered |  |
| `humanize-318888d` | fixed | 1 | delivered |  |
| `humanize-38c9968` | fixed | 1 | delivered |  |
| `humanize-392aef7` | fixed | 1 | delivered |  |
| `humanize-6d89dfa` | fixed | 1 | delivered |  |
| `humanize-7574e0c` | fixed | 1 | delivered |  |
| `humanize-823ad60` | fixed | 1 | delivered |  |
| `humanize-906a38c` | fixed | 1 | delivered |  |
| `humanize-9627694` | fixed | 1 | delivered |  |
| `humanize-984526c` | fixed | 1 | delivered |  |
| `humanize-a47a89e` | fixed | 1 | delivered |  |
| `humanize-a79fb3a` | fixed | 1 | delivered |  |
| `humanize-b48b37b` | fixed | 1 | delivered |  |
| `humanize-ba532d9` | fixed | 1 | delivered |  |
| `humanize-c2c410c` | fixed | 1 | delivered |  |
| `humanize-ca892b3` | fixed | 1 | delivered |  |
| `humanize-d7f5dc5` | fixed | 1 | delivered |  |
| `humanize-e46732e` | fixed | 1 | delivered |  |
| `humanize-ffdf407` | fixed | 1 | delivered |  |

Where fixes are lost, by layer:

- **delivered**: 22

## Real models, the real loop

Each item: the loop with the model below, whole-suite check on. One run per item per model.

| Model | Items | Fixed | Mean attempts | Mean seconds |
|---|---|---|---|---|
| `qwen2.5-coder:32b @?` | 22 | **3** | 3.7 | 207 |
| `qwen3-coder:30b + advertise-create,import-seeds,lenient-docstring,stable-prefix,widen-retry @20434e` | 22 | **10** | 3.0 | 38 |
| `qwen3-coder:30b + advertise-create,import-seeds,lenient-docstring,widen-retry @20434e` | 22 | **9** | 3.0 | 48 |
| `qwen3-coder:30b + multi-node @313e15` | 22 | **7** | 6.8 | 62 |
| `qwen3-coder:30b + multi-node @471852` | 22 | **7** | 4.7 | 37 |
| `qwen3-coder:30b + multi-node @c7b867` | 22 | **9** | 6.9 | 71 |
| `qwen3-coder:30b + multi-node-fallback @7e8a90` | 22 | **10** | 7.7 | 84 |
| `qwen3-coder:30b + static-check @471852` | 22 | **8** | 3.2 | 44 |
| `qwen3-coder:30b + static-check @8ac11b` | 22 | **8** | 3.1 | 46 |
| `qwen3-coder:30b + zoom-signatures @0f0b4e` | 22 | **8** | 3.1 | 42 |
| `qwen3-coder:30b + zoom-signatures @29a76c` | 22 | **9** | 3.0 | 40 |
| `qwen3-coder:30b + zoom-signatures @471852` | 22 | **10** | 2.9 | 43 |
| `qwen3-coder:30b + zoom-signatures @51d221` | 22 | **8** | 3.1 | 45 |
| `qwen3-coder:30b @20434e` | 22 | **8** | 3.0 | 40 |
| `qwen3-coder:30b @313e15` | 22 | **8** | 3.1 | 43 |
| `qwen3-coder:30b @471852` | 22 | **8** | 3.1 | 39 |
| `qwen3-coder:30b @?` | 22 | **8** | 3.0 | 41 |
| `qwen3-coder:30b @d08bd6` | 22 | **8** | 3.1 | 44 |

| Item | `qwen2.5-coder:32b @?` | `qwen3-coder:30b + advertise-create,import-seeds,lenient-docstring,stable-prefix,widen-retry @20434e` | `qwen3-coder:30b + advertise-create,import-seeds,lenient-docstring,widen-retry @20434e` | `qwen3-coder:30b + multi-node @313e15` | `qwen3-coder:30b + multi-node @471852` | `qwen3-coder:30b + multi-node @c7b867` | `qwen3-coder:30b + multi-node-fallback @7e8a90` | `qwen3-coder:30b + static-check @471852` | `qwen3-coder:30b + static-check @8ac11b` | `qwen3-coder:30b + zoom-signatures @0f0b4e` | `qwen3-coder:30b + zoom-signatures @29a76c` | `qwen3-coder:30b + zoom-signatures @471852` | `qwen3-coder:30b + zoom-signatures @51d221` | `qwen3-coder:30b @20434e` | `qwen3-coder:30b @313e15` | `qwen3-coder:30b @471852` | `qwen3-coder:30b @?` | `qwen3-coder:30b @d08bd6` |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| `humanize-08cf2c3` | exhausted | **fixed** | exhausted | exhausted | exhausted | **fixed** | **fixed** | **fixed** | **fixed** | **fixed** | **fixed** | **fixed** | **fixed** | exhausted | **fixed** | **fixed** | exhausted | **fixed** |
| `humanize-0a06a3d` | **fixed** | **fixed** | **fixed** | **fixed** | **fixed** | **fixed** | **fixed** | **fixed** | **fixed** | **fixed** | **fixed** | **fixed** | **fixed** | **fixed** | **fixed** | **fixed** | **fixed** | **fixed** |
| `humanize-0f5d294` | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted |
| `humanize-11e62ee` | exhausted | **fixed** | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | **fixed** | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted |
| `humanize-318888d` | exhausted | exhausted | **fixed** | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | **fixed** | exhausted | exhausted | **fixed** | exhausted |
| `humanize-38c9968` | exhausted | **fixed** | **fixed** | **fixed** | **fixed** | **fixed** | **fixed** | **fixed** | **fixed** | **fixed** | **fixed** | **fixed** | **fixed** | **fixed** | **fixed** | **fixed** | **fixed** | **fixed** |
| `humanize-392aef7` | exhausted | **fixed** | exhausted | **fixed** | **fixed** | **fixed** | **fixed** | **fixed** | **fixed** | **fixed** | **fixed** | **fixed** | **fixed** | **fixed** | **fixed** | **fixed** | **fixed** | **fixed** |
| `humanize-6d89dfa` | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted |
| `humanize-7574e0c` | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted |
| `humanize-823ad60` | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted |
| `humanize-906a38c` | exhausted | **fixed** | **fixed** | exhausted | **fixed** | **fixed** | **fixed** | exhausted | exhausted | exhausted | **fixed** | **fixed** | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted |
| `humanize-9627694` | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted |
| `humanize-984526c` | exhausted | exhausted | **fixed** | **fixed** | **fixed** | **fixed** | **fixed** | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted |
| `humanize-a47a89e` | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted |
| `humanize-a79fb3a` | exhausted | **fixed** | **fixed** | **fixed** | **fixed** | **fixed** | **fixed** | **fixed** | **fixed** | **fixed** | **fixed** | **fixed** | **fixed** | **fixed** | **fixed** | **fixed** | **fixed** | **fixed** |
| `humanize-b48b37b` | **fixed** | **fixed** | **fixed** | **fixed** | exhausted | **fixed** | **fixed** | **fixed** | **fixed** | **fixed** | **fixed** | **fixed** | **fixed** | **fixed** | **fixed** | **fixed** | **fixed** | **fixed** |
| `humanize-ba532d9` | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted |
| `humanize-c2c410c` | exhausted | **fixed** | **fixed** | **fixed** | **fixed** | **fixed** | **fixed** | **fixed** | **fixed** | **fixed** | **fixed** | **fixed** | **fixed** | **fixed** | **fixed** | **fixed** | **fixed** | **fixed** |
| `humanize-ca892b3` | **fixed** | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted |
| `humanize-d7f5dc5` | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted |
| `humanize-e46732e` | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted |
| `humanize-ffdf407` | exhausted | **fixed** | **fixed** | exhausted | exhausted | exhausted | **fixed** | **fixed** | **fixed** | **fixed** | **fixed** | **fixed** | **fixed** | **fixed** | **fixed** | **fixed** | **fixed** | **fixed** |

## The phase 4 floor

Written 2026-11-29T13:59:15 (code `20434e9cfa4d`), before the project index joined the loop. The gate: context recall and site recall above it.

| Budget | Context recall |
|---|---|
| 512 | 9/22 |
| 1024 | 16/22 |
| 2048 | 20/22 |
| 4096 | 21/22 |

Site recall: 0.0 (phase 4 gate floor, written before the project index (4.1) joins the loop. Site recall is 0 by construction: one node per task, so no edit site becomes a node (PLAN 3.4).)

## Site recall: the plan's nodes against the real fix's edit sites

| Node cap | Items | Sites covered | Items complete | Mean nodes |
|---|---|---|---|---|
| 3 | 22 | 31/38 | 18 | 3.0 |
| 6 | 22 | 36/38 | 20 | 5.3 |
| 10 | 22 | 37/38 | 21 | 6.3 |

Missed at a cap of 10:

- `humanize-d7f5dc5` src/humanize/lists.py:0 <new file> — a new file: no plan names one yet

## Candidate recall: the fix's code among the index's top hits for the requirement

| Query | Items | Top 1 | Top 3 | Top 8 |
|---|---|---|---|---|
| title | 22 | 9 | 15 | 17 |
| title+body | 22 | 10 | 14 | 16 |

## Test selection by coverage, against the whole suite

110 whole-suite checks in the stored runs; 9 broke a test. Had only the tests covering the changed lines run: **0 tests wrongly skipped** (target 0), 29.1 tests per check instead of 770.3.

## Intent: the requirement text resolved to code

| Model | Items | Core type | Picked a real edit site | Asked | Calls per item |
|---|---|---|---|---|---|
| `qwen2.5:1.5b` | 22 | 22 | 9 | 18 | 3.00 |
| `qwen3-coder:30b` | 22 | 20 | 12 | 15 | 2.27 |

## Pure-code steps against the project's real suite

`humanize-08cf2c3`: 20 renames — **19 left the suite's results unchanged**, 0 broke it, 1 refused ({"'ordinal' is also a local name in src/humanize/number.py:249": 1}).

## Completion (fill in the middle) on blanked return expressions

| Model | Mode | Holes | Exact | Wrong | Quiet |
|---|---|---|---|---|---|
| `qwen2.5-coder:1.5b-base` | block | 30 | 4 | 4 | 22 |
| `qwen2.5-coder:1.5b-base` | line | 30 | 11 | 10 | 9 |

## The plan runner (fixed-speed fake model)

fake: 20 ms per call + 10 ms per node, 8 edit nodes + 1 check per task. Work lost after 10 random SIGKILLs: **0 finished nodes run again** (target 0); files identical to a run never killed: True; in-flight steps re-run: 7.

| Mode | Tasks/hour |
|---|---|
| serial_size_1 | 11606 |
| serial_adaptive | 16289 |
| parallel_4_size_1 | 19850 |
| parallel_4_adaptive | 17113 |

Recall and oracle runs with opt-in features are in the store too (import-seeds; import-seeds,widen-retry; zoom-signatures); the tables above show the default code.

PCA commit(s) behind these numbers: `142d126-dirty`, `a0244d9-dirty`, `d077b5a-dirty`.
A `-dirty` commit means uncommitted code produced the number; re-run after committing.
