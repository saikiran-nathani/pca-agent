# 18 · Phase 8: language adapters

Phase 8 (PLAN.md, "M5, any language, any task") moves Python behind a language adapter and adds
TypeScript/JavaScript, then Rust. This file collects what was measured, task by task, as the phase runs.

## The baseline, captured before any caller changed (T27)

Captured 2026-12-02 04:31-04:34, after wave 1 had added only new files under `src/pca/lang/` and before any
existing module was touched. The full outputs are in `results/18-baseline.json`; the runs wrote to a scratch
store, so `results/store/records.jsonl` is unchanged.

| Measurement | Command | Result |
|---|---|---|
| Context recall, v1 dev (22 items) | `scripts/pca eval recall --split dev --json` | full recall 9 / 17 / **21** / 22 of 22 at 512 / 1,024 / **2,048** / 4,096 tokens |
| Oracle, v1 dev | `scripts/pca eval oracle --split dev --json` | **22 of 22 delivered** |
| PCA at `qwen3-coder:30b`, v1 dev (the board's run) | from the store: code `5c64703101ec`, procedure `loop+plan-3` | **10 of 22 fixed**: 08cf2c3, 0a06a3d, 38c9968, 392aef7, 906a38c, 984526c, a79fb3a, b48b37b, c2c410c, ffdf407 |

The 8.1 gate (T11) compares the same three measurements after the callers move behind the adapter, item by
item: recall and the oracle must match exactly, and the 30B run must fix the same ten items.

## The 8.1 gate: Python unchanged behind the adapter (T11)

After wave 2 moved every Python-specific caller behind `pca.lang` (verify, spans, the project index, edits, the
check chain, the loop, the plan step and the engine CLI), the same three measurements were repeated on the
changed code, 2026-12-02 04:55-05:21, into a scratch store:

| Measurement | Before (T27) | After 8.1 | Verdict |
|---|---|---|---|
| Context recall, v1 dev, 4 budgets | 9 / 17 / 21 / 22 of 22 | identical, item by item | **identical** (all fields but timings and run folders) |
| Oracle, v1 dev | 22 of 22 delivered | identical, item by item | **identical** |
| PCA at `qwen3-coder:30b`, v1 dev, `loop+plan-3`, attempts 4, budget 2,048 | 10 of 22 fixed (board run, code `5c64703101ec`) | **10 of 22 fixed** (code `1c0607604fcf`), 23 min for the 22 items, median 38.8 s to a fix | **same 10 items**: none lost, none gained |

The suite at the close of wave 2: 897 passed, 24 skipped on the Mac; the container gate 67 of 67 (16 new
verify tests run inside it). `scripts/check_env.py` now asserts at least 921 collected tests and checks that the
TypeScript, TSX, JavaScript and Rust grammars import and parse (pyproject declares no runtime dependencies, so
check_env is the environment contract; the install command is in its failure message).

## TypeScript end to end on htmlparser2 (T15)

fb55/htmlparser2, fix commit 4428592 (`Tokenizer.ts` + `Tokenizer.spec.ts`), its dependency image
`pca-node-env:c6860320e5bbbb6d` (`npm ci --ignore-scripts`). Details and commands: `.orchestrate/phase8/t15-measure.md`.

| Check | Result |
|---|---|
| verify, parent + the fix's test changes | **fail**: 57 passed, 2 failed of 59, the two failing ids named |
| verify, the same plus the fix's source patch | **pass**: 59 of 59 |
| static checks on the fix commit (`check_cli`) | tsc and eslint both ran, 0 issues |
| the exploit corpus inside the Node image | `gate ok: 67 ran, 67 passed` |
| Vitest under an address-space cap | 3 GiB hangs; 4, 5, 6 GiB pass; 8 GiB aborts; 16 GiB fails at start; none passes. **The 16 GiB cap wave 2 shipped crashed every Vitest run**; it is now 1 TiB, in effect none |
| a Buffer bomb through verify | status **fail**, the runner's "Array buffer allocation failed" |
| a heap bomb through verify | was a **false pass** (worker aborted, runner exit 1, report said 1/1 passed); now status **crash** (a nonzero exit no counted failure explains) |
| `pca fix --model qwen3-coder:30b` on the item | runs the baseline (2 failing) and the suite (214 passing), then **unseeded**: the failing test is an `it.each` whose reported title is the expanded template, which no span is named after. Follow-up T30 |

Three defects found here and fixed in `src/pca/lang/typescript.py`: the Vitest cap, the false pass, and four
adapter hooks never implemented (`span_ref`, `import_error_modules`, `module_files`, `test_name`), plus the
adapter's syntax module was never named (`syntax_module`). The Rust adapter misses the same hooks (follow-up T29).
