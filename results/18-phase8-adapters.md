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

## TypeScript: the labelled set v2-ts, its oracle and its board (T23)

**The set.** 23 items from four TypeScript/JavaScript projects, each a real fix commit whose own tests fail
before it and pass after (`data/labelled/v2-ts/*.json`): the dev half is cheerio 5 (Vitest) and dayjs 5 (Jest);
the held-out half is htmlparser2 7 (Vitest) and yaml 6 (Jest). Fuse was dropped: its tests import the built
bundle (`../dist/fuse.mjs`), which the sandbox copy leaves out, so no source fix can reach them (12 tried, 0
items). The six dependency images are within D47 (the largest 26,993 files, 239 MB).

### The oracle: does PCA's context show the fix site?

The oracle runs PCA's loop with the known fix in place of a model: it delivers when the context shows the fix
site and the checks accept the fix. Two attempts, at 2,048 tokens, then 4,096 (`loop.py:427`).

| Measurement | Command | Result |
|---|---|---|
| TS dev oracle, first run (2026-12-02 18:50, code `a53b2e0fc254`) | `scripts/pca eval oracle --set v2-ts --split dev --json` | **4 of 10**; 6 lost "context: fix site not shown" |
| after T23-context (code `db8493a201e3`) | the same | **7 of 10** |
| after T23-context-2 (code `fb7ce1b9d24f`) | the same | **8 of 10** |
| after T23-vitest, final (2026-12-03 13:10, code `0cdca932e8c6`) | the same | **8 of 10**: lost `cheerio-815ba8a`, `dayjs-b575c81`, both accepted |
| v1 dev oracle on the same code | `scripts/pca eval oracle --set v1 --split dev --json` | **22 of 22**: Python unchanged |

What the six first losses were, and what closed four of them: `export const wrap = _wrap((...) => {...})` had
no span named `wrap` (cheerio-815ba8a); `proto.tz = function (...) {}` inside an exported arrow function had no
span (dayjs timezone, 2 items); the context never offered the module span of a file the test imports (dayjs
locales, 2 items, where the fix is in `const locale = {...}`); and cheerio-d44af0f's `setProp`, a two-hop
callee, lost the tie-break at 4,096 tokens. T23-context gave these definitions spans, ranked callees by the
caller's imports and offered imported modules (4 → 7); T23-context-2 resolved aliases and kept one fence
table (7 → 8). T23-prompt gave each language its own instructions and code fence: until then the loop told
the model "a Python repository" and asked for a Python block whatever the language. Python's prompt and
spans are byte for byte unchanged, which the v1 oracle's 22 of 22 confirms.

**The two accepted losses** (SK, 2026-12-03, PLAN.md phase 8 "Decided 2026-12-03"): `cheerio-815ba8a`'s fix
site, `uniqueSplice`, is 702 tokens, and attempt 2's 4,096-token budget is already full (4,050 tokens) of
relevant code; `dayjs-b575c81`'s fix is three calls away through an alias (`Utils.w = wrapper`): the alias now
resolves, but `Dayjs.clone` between them is cut for budget. Reaching either means changing how the budget is
shared, which touches Python's 22 of 22, so that work moves to a later context task. Any other lost dev fix
still fails the gate.

### The board: PCA against goose, OpenCode and Cline on the dev half

Ten dev items, four agents, `qwen3-coder:30b` for all, on the lean terms (one seed, temperature 0, a 300 s
cap per run), with `.orchestrate/phase8/t23/board.sh` (it waits for AC power, passes the items and agents,
then runs `pca eval rivals` and `pca eval leaderboard`). The full board is `results/leaderboard-v2-ts.md`.

| Agent · model | Fixed | Tokens per fix | Median time to a fix | Runs at the 300 s cap | Fixed items |
|---|---|---|---|---|---|
| **PCA** · `qwen3-coder:30b` | **4/10** | **48k** | **26.5 s** | 0 | cheerio-0f10a16, cheerio-87ae2f3, cheerio-d44af0f, dayjs-a9d7d03 |
| OpenCode · `qwen3-coder:30b` | 2/10 | 1,338k | 152.9 s | 6 | dayjs-361be5c, dayjs-a9d7d03 |
| goose · `qwen3-coder:30b` | 1/10 | 1,738k | 299.8 s | 8 | cheerio-87ae2f3 |
| Cline · `qwen3-coder:30b` | 1/10 | 3,736k | 213.0 s | 8 | dayjs-a9d7d03 |

From the store with `PYTHONPATH=src .venv/bin/python -m pca.cli eval leaderboard --set v2-ts`, final rows
2026-12-05 14:10; every 30B cell holds its 10 items. Every fixed row's evidence was checked: the target fails
before the patch and passes after it, the whole suite fails nothing new, and the patch touches no test. The shape
is Python's (results/17: PCA 10/22 at 33k tokens per fix, the rivals 4/22 to 6/22 at 731k to 936k).

**Three harness defects, found by the board and fixed before its final rows:**
1. **The board's scoring refused a suite status "error"** where PCA's own check accepts it. `rivals._score`
   counted a fix only when the whole suite ended pass or fail; PCA's loop also accepts "error" and compares
   failing identities (`loop.py:568-572`), and `score_patch` promises the board means what PCA means. Every
   cheerio suite ended "error" (defect 2), so no cheerio fix could score for any agent: PCA fixed
   cheerio-87ae2f3 and cheerio-d44af0f in its own loop, and the board scored both "not fixed". Fixed in
   T23-vitest: `_score` uses the loop's `_failing` and accepts pass, fail and error; a suite that did not
   finish still counts against the fix.
2. **Vitest 5's type check wrote into the read-only dependency tree.** It writes `tsconfig.tmp.tsbuildinfo`
   into its own install, `/deps/node_modules/vitest/dist/`, which the read-only `/deps` refuses (TS5033,
   EROFS), so every cheerio suite run ended "error" with one standing errored identity. Fixed in the Node
   image: when the root `package.json` declares vitest, that file is a link into `/tmp`. Four image keys moved
   (cheerio `56499f28990da7b4` → `3b6ca117510c7697`, and three htmlparser2 keys); the dayjs and yaml images are
   byte-identical, so their rows stay valid. After the rebuild, cheerio-87ae2f3's baseline is 828 passed, 1
   failed (its target), 0 errored, with no TS5033.
3. **`board.sh` ran 3 of the 10 items.** `pca eval rivals --items` defaults to "3", a smoke-test default
   (`src/pca/eval/commands.py:52`), and board.sh did not pass it, so the first run (2026-12-03 10:53) covered 3
   items and its leaderboard said "0/3 (incomplete)". board.sh now always passes the items (empty means the
   whole split).

**A battery stop.** The second run (2026-12-03 11:45) stopped at 12:55, before Cline, when the Mac went to
battery at 12:51 (pmset: "Using Batt(Charge: 80)"). `pca eval rivals` checks the power between runs and stops
there, keeping every row (the run in progress finishes); board.sh waits for AC before it starts. The remaining
runs were started again on AC. The leaderboard takes each agent's
latest row per item (`store.latest` keys rival rows without the code version), so rows from different runs make
one 10-item cell: PCA's rows carry different code hashes because T24-toolchain (Rust files only) and T23-vitest
(the board's scoring and the Node image, not the agent) landed between runs.

**Why the rivals hit the cap.** They are not stuck: over their ten runs each they made a median of 14
(goose), 16 (OpenCode) and 22 (Cline) model calls, and 73 to 84% of their run time was spent waiting on the
model. What fills the 300 s is prompt volume: a median of 150k (goose), 236k (OpenCode) and 346k (Cline) prompt
tokens per run (ranges 105k to 307k, 53k to 453k and 206k to 648k), against PCA's 22k (2k to 28k) over a median
of 8 calls. At 30B on this Mac that much prompt takes most of 300 s to read; PCA's median run took 70 s.

**A timed-out run is scored "timed out", never checked.** Its partial patch is not run against the tests, so a
rival that had a correct patch on disk at 300 s still scores "not fixed". That is the board's rule on the lean
terms (note 40(d)); in the first run the partial patches were goose 13 lines, OpenCode 78, Cline 28 and 60.
