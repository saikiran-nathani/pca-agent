# 16 · Phase 5 begins: the fallback becomes the default, Aider's repo map is scored, the board runs

*2026-11-30. Mac (M5 Pro, 48 GB), Ollama serving the models, the sandbox and the board's containers
on OrbStack. Dev half only (22 humanize items); the held-out half is never scored (the environment
gate asserts it). Every number below is in `results/store/records.jsonl` and regenerates into
`results/phase3-report.md` (`pca eval report`).*

results/15 left the loop-then-plan fallback opt-in (+2 of 22 for 2.2× the time) and named a cheaper
variant the stored runs predicted would keep both items: a 3-node plan. SK chose to measure it first
and make the cheaper of the two the default, made the decisions phase 5 was waiting on (DECISIONS L1,
R1-R3, B1, B2), and then traded the frozen 12-cell board for a lean one to spare the Mac.

**In short:**

| | |
|---|---|
| The fallback with a 3-node plan | **10/22**, the same items as with 6 nodes, in **22.5 min** against 30.8 (131 model calls against 179); the stored runs predicted ~23 min. **It is the default now**; `--plan-nodes 0` runs the plain loop alone |
| The loop's default model (L1) | `qwen3-coder:30b` |
| Aider's repo map at PCA's budget (PLAN 3.4, closed) | at 2,048 tokens PCA shows every line the fix changes for **21/22** items, Aider's map for **0/22**; on a tiny budget the map is the better pointer to *which function* (30 of 35 hunks' definitions at 512 tokens, against PCA's 13) |
| The logging proxy (PLAN 5.1) | built: tokens, repeated prompt prefix, malformed tool calls and the temperature of every model call, the stream passed through untouched |
| The board (PLAN 5.2) | PCA, goose, OpenCode and Cline run by one command; each rival in a container whose only way out is the proxy; every patch scored by the same check |
| Calibration | on 3 dev items at `qwen3-coder:30b`, PCA fixes 2 with **26k tokens per fix**; goose 2 with 235k, OpenCode 1 with 593k, Cline 1 with 808k. The full lean board measures out at **~22.6 h** of the Mac with a 300 s cap per run, ~37.8 h with 600 s: more than the 7–20 h guessed before measuring |
| The coverage layer | coverage-based test selection now works for a project whose dependencies have neither coverage.py nor pytest-cov, from the one pinned wheel, offline |
| Tests | **585 passed, 12 skipped** (597 collected, 61 new); ruff clean; the environment gate 7/7, its floor raised to 597 |

---

## 1. The fallback with a 3-node plan, and its promotion

Same code (fingerprint `7e8a90db92be`), same model, same 22 items; only `--plan-nodes` differs:

| | Fixed | Wall time | Model calls | Tokens |
|---|---|---|---|---|
| The plain loop (results/14) | 8/22 | 14.3 min | 69 | 194k |
| The loop, then a 6-node plan (results/15) | 10/22 | 30.8 min | 179 | 446k |
| **The loop, then a 3-node plan** | **10/22** | **22.5 min** | **131** | **328k** |

The 3-node run fixes exactly the 6-node run's items: the loop's 8 plus `906a38c` and `984526c`,
none lost. results/15 predicted it from the stored runs (both items' fixes sit in the first three
nodes the plan builds) at about 23 minutes; it took 22.5.

**Promoted** as SK decided ("the cheaper of the two becomes the default"):

- `pca fix` and `pca eval run` run the loop and, only when it ends exhausted, a 3-node plan in
  `RUN/plan` with what is left of the run's call budget (4 + 3 × 2 = 10 calls, 6 for the plan).
- `--plan-nodes 0` runs the plain loop alone: the baseline every later change is measured against.
- `--feature multi-node` still runs the plan alone, with 6 nodes (9/22 at 6, 7/22 at 3: results/14).
- `--feature multi-node-fallback` is now an error that says it is the default since 2026-11-30.
- The constants live in `pca.plan.loopstep` (`PLAN_NODES = 6`, `FALLBACK_NODES = 3`) beside the
  measurements that set them. A resume hint carries `--plan-nodes` only when it was given.

And **L1**: the loop's default model is `qwen3-coder:30b` (8/22 in 15 minutes on dev, against
`qwen2.5-coder:32b`'s 3/22 in 76; results/13). `qwen2.5-coder:1.5b-base` stays the completion model.

## 2. Aider's repo map against PCA's context at the same budget (PLAN 3.4)

`pca eval aider-map` gives both sides the same failure for each item: the failing test's id and its
output, the text the loop's first attempt starts from. PCA builds that attempt's context (`pca eval
recall`). Aider (aider-chat 0.86.2, in its own venv) builds its repo map as it does when that text
is pasted into its chat: the files and identifiers the text mentions, by Aider's own rules
(`get_file_mentions`, `get_ident_mentions`, copied and tested), nothing added to the chat, every
tracked file a candidate. Both fit the same budget with the same counter: Aider is handed PCA's
`estimate_tokens`. Aider runs on a copy of each checkout (its tags cache never lands in one), with
the network denied by macOS `sandbox-exec`. No model; 88 maps in 25 seconds.

Three questions over each fix's code hunks (results/12's required lines):

| Budget | Lines shown: PCA | Aider | Definition shown: PCA | Aider | Files: PCA | Aider | Mean tokens: PCA | Aider |
|---|---|---|---|---|---|---|---|---|
| 512 | 17/40 (9 items) | 3/40 (0) | 13/35 | **30/35** | 22/22 | 21/22 | 466 | 509 |
| 1,024 | 28/40 (17) | 3/40 (0) | 24/35 | **33/35** | 22/22 | 21/22 | 911 | 960 |
| 2,048 | **37/40 (21)** | 4/40 (0) | 32/35 | 34/35 | 22/22 | 21/22 | 1,547 | 2,044 |
| 4,096 | **40/40 (22)** | 4/40 (0) | 35/35 | 34/35 | 22/22 | 21/22 | 2,282 | 4,086 |

*Lines*: every required line of a hunk is shown (for PCA also editable, an unwindowed span; Aider's
map is read-only and counts anyway, which favours it). *Definition*: the `def` or `class` line
around the hunk. *Files*: every file the fix changes appears; Aider's map misses one, on
`d7f5dc5`.

**Reading it.** The two do different jobs. A repo map is a table of contents: it names the function
to fix more often than PCA's context on a small budget (30 of 35 at 512 tokens, against 13),
because a signature costs a line and a body costs the budget. It never shows the lines to change:
no item has all of its hunks in the map, at any budget. PCA's context is the edit itself, the
function in full, which is what the model has to rewrite. The map's strength is the idea behind
`zoom-signatures`; results/15 showed why a reserve for signatures costs PCA the body it must edit,
and this table is the other half of that trade.

## 3. The logging proxy (PLAN 5.1)

`pca.board.proxy`, standard library only so it also runs in the sandbox image. It sits between any
agent and Ollama, forwards every request (Ollama's own API and the OpenAI-style one) and streams the
answer back as it arrives, and writes one record per call: prompt and completion tokens, the
prompt's size and how much of it repeats the previous one, the tools offered, the tool calls in the
answer and which are malformed (arguments that are not a JSON object, a tool never offered), the
temperature asked for, and the time.

- **One change on the wire, invisible to the client.** An OpenAI-style stream reports tokens only if
  the client asked; the proxy asks for it and strips the extra chunk before the client sees anything.
- **Stopping waits for calls in flight**, so the record of the last call is in the log by the time
  the board reads it (a race the first version had; found in review, fixed with a test).
- **A miscount it found in itself.** On PCA's first board run, 13 of its 15 calls had no token count:
  Ollama sends a large non-streaming answer in chunks, with no length and no trailing newline, and the
  proxy forwarded that last piece without reading it. Fixed with a test that sends exactly that. Every
  row now says how many of its calls lack a count, and the command and the report name them: one is
  left, a Cline answer cut off by Cline's own timeout, which has no count to read.
- Every count is the full prompt: Ollama reports the whole prompt's tokens on both of its APIs even
  when the prefix comes from its cache (8,442 on a first and a second identical call, measured).
- 21 tests, against a fake Ollama on 127.0.0.1.

## 4. The board's harness (PLAN 5.2)

`pca eval rivals --agents pca,goose,opencode,cline --model M --items N`:

- **Each rival runs in a Linux container**: the project's own environment image (so it can run the
  tests), no network but an internal Docker network whose only other host is the logging proxy (the
  proxy alone also reaches Ollama on the Mac), a read-only root, every capability dropped,
  `no-new-privileges`, 4 GB and 512 processes, killed at its time limit. These agents run shell
  commands a small model wrote, with auto-approve on. The three builds are the Linux arm64 ones
  (goose 1.61.1, OpenCode 1.19.6, Cline 3.0.76), each checked against its published hash; all three
  are self-contained binaries, so no Node.js is needed.
- **The same task for every agent**: the failing test's id and its output, and "change the code so
  that this test passes; do not change any test file".
- **PCA is a column of the same command**: its default procedure, its model calls through a proxy on
  the host, its final patch scored like the rivals'.
- **The same score for everyone**: the agent's diff, test files left out, must make the item's tests
  pass and the whole suite fail nothing new (the verifier `pca eval run` uses). A fix after the time
  limit does not count.
- **Fairness fixes found by the smoke test.** goose could not run the tests at first: the
  environment image installs a project's dependencies, never the project. Every rival now gets the
  import path PCA's verifier gives the tests.
- **Temperature.** The proxy records what each agent sends. goose sends `GOOSE_TEMPERATURE` (0.0
  recorded). OpenCode sends a temperature only from the model's provider options: probed through
  the proxy, its `agent` and `mode` settings are not sent. Cline has no temperature setting and sends
  none, so it samples at the server's default: under B2 its cells need three seeds.
- **Cline needed two more fixes.** Its `auth` step insists on an API key even for Ollama (a
  placeholder, which Ollama ignores). And its Ollama provider takes no server address: `-b` is for
  OpenAI-style providers only, and two settings keys were ignored (probed through the proxy). It
  always calls 127.0.0.1:11434, so its container runs a small forwarder from that address to the
  proxy. Cline runs as a person would run it with Ollama, and every call still passes the proxy.

## 5. Calibration, and what the lean board will cost

`pca eval rivals` on the first three dev items at `qwen3-coder:30b`, 600 s per run. Each agent's
latest clean run: OpenCode's first run of `08cf2c3` was cut by the Mac's sleep (section 7) and is
replaced, as is its first `0a06a3d`, run before its temperature was pinned.

| | `08cf2c3` | `0a06a3d` | `0f5d294` |
|---|---|---|---|
| PCA | **fixed** · 57 s · 4 calls · 10k tokens | **fixed** · 17 s · 1 call · 1k | out of attempts · 223 s · 10 calls · 41k |
| goose | **fixed** · 165 s · 13 calls · 83k | **fixed** · 75 s · 11 calls · 54k | the cap · 641 s · 22 calls · 332k |
| OpenCode | the cap · 661 s · 13 calls · 267k | **fixed** · 115 s · 7 calls · 51k | gave up · 384 s · 14 calls · 276k |
| Cline | its own timeout · 602 s · 17 calls · 364k, nothing changed | **fixed** · 57 s · 8 calls · 77k | its own timeout · 613 s · 16 calls · 367k |

| Agent | Fixed | Mean s per item | Tokens per item | **Tokens per fix** | Calls per item | Prompt prefix repeated | Temperature sent |
|---|---|---|---|---|---|---|---|
| PCA | 2/3 | 99 | 17k | **26k** | 5.0 | 0.37 | 0, then 0.4 / 0.7 / 0.9 on retries, with a fixed seed |
| goose | 2/3 | 294 | 156k | 235k | 15.3 | 0.81 | 0.0 |
| OpenCode | 1/3 | 387 | 198k | 593k | 11.3 | 0.82 | 0 |
| Cline | 1/3 | 424 | 269k | 808k | 13.7 | 0.89 | none: it samples |

**Reading it.** Three items are a sample, not a rate: the board measures 22 per cell. What the
sample already shows:

- **Tokens.** At the same model, each rival spends 9 to 31 times PCA's tokens per fix. Most of it is
  prompt: a rival sends its whole conversation every turn, so 81–89% of each prompt repeats the one
  before, while PCA rebuilds a small prompt for each attempt.
- **Failures are what cost time.** Every fix took 17 to 165 seconds. Every run that failed went on
  until a cap or gave up after 384 s or more, burning 266–367k tokens. PCA's call budget ends its
  failure after 10 calls (41k tokens, 223 s).
- `0f5d294` is fixed by no agent; it is also the one item whose fix lines PCA's context misses at
  2,048 tokens (results/12).
- No patch touched a test file.

**What the lean board will cost**, from these mean times applied to 22 items per cell, three seeds
for Cline and one for the others, and 10 s of scoring per run:

| Cap per run | Hours per model size | The board's three sizes | If every rival run hit the cap |
|---|---|---|---|
| 600 s | 12.6 | **37.8** | 19.3 per size |
| 300 s | 7.5 | **22.6** | 10.1 per size |

The 7B and 1.5B columns are assumed to take as long per item as 30B, which is unmeasured: a smaller
model is faster per token, but its agents may take more turns or run to the cap more often. Cline's
three seeds are 5.2 h of each size at 600 s and 2.8 h at 300 s. No fix here took longer than 165 s,
so a 300 s cap would have cost none. Both figures are above the 7–20 h guessed before measuring
(DECISIONS B2, corrected).

## 6. The coverage layer

Coverage-based test selection (results/14: 0 tests wrongly skipped in 110 checks) needed a project
whose own test dependencies include coverage.py and pytest-cov; humanize's do. Now:

- **coverage.py from the one approved wheel**, pinned by its sha256
  (`coverage-7.18.0-cp312-...aarch64.whl`, 9a63d93b…), installed with no network and no index in an
  image layer on top of the project's image (`pca-cov:<hash>`, built in 1.3 s). The sandbox image
  `verify()` runs in is untouched: it stays pytest-only.
- **No pytest-cov needed**: when it is missing, a 30-line PCA plugin gives each test phase its own
  coverage context through coverage.py's `switch_context`, in the form pytest-cov writes, so the rest
  of the map is unchanged. humanize still takes the pytest-cov path, so its measured maps are the same.
- End to end on a throwaway project in the layered image, offline: a map in 0.7 s with parametrized
  tests as separate contexts, and a changed line selects exactly the tests that run it.

## 7. The Mac, the battery, and a guard

The calibration's first part ran on battery power: the Mac slept from 12:45 to 14:46 and woke with
the lid, and at 14:51 it was at 3%, running a 30B model flat out. The run was stopped and the model
unloaded. Durations are counted on the monotonic clock, which does not run during sleep, so the rows
that finished stand; the one the sleep interrupted (OpenCode on `08cf2c3`) was run again.

`pca eval rivals` now refuses to start on battery, checks again before every run, and stops between
runs (keeping every finished row) if the Mac is unplugged or its battery is discharging on a charger
too weak for the load. `--allow-battery` overrides it.

## 8. Decisions and downloads today

Decisions (DECISIONS.md): L1 `qwen3-coder:30b`; R1 the ten requirement types; R2 the repository
changes once per task; R3 the glossary in SQLite with a `glossary.md` export; B1 the labelled set
plus SAFIM; **B2 the lean board** (4 agents × `qwen2.5-coder:1.5b`, `qwen2.5-coder:7b`,
`qwen3-coder:30b`, all Q4_K_M; one seed at temperature 0, three only for an agent that cannot be set
to 0; the held-out half once, for PCA only; plus one frontier ceiling row). A frontier-only board was
considered and set aside: it says nothing about small models, which is PCA's claim.

Downloads SK approved, each checked against its published hash: the coverage.py wheel (0.27 MB),
aider-chat 0.86.2 in its own venv (119 MB), the three rivals' Linux builds (goose 56.8 MB, OpenCode
78.1 MB, Cline 55.2 MB compressed), `qwen2.5-coder:1.5b` (0.99 GB), `qwen2.5-coder:7b` (4.68 GB),
`devstral-small-2:24b` (15.18 GB, unused since the lean board) and SAFIM (13.4 MB, CC-BY-4.0,
pinned to revision `be132cc153`). Not now: MLX.

## 9. What changed in the code

| File | Change |
|---|---|
| `src/pca/agent/features.py` | `multi-node-fallback` promoted; no exclusive pairs left |
| `src/pca/plan/loopstep.py` | `PLAN_NODES = 6`, `FALLBACK_NODES = 3` |
| `src/pca/cli.py` | the default model; the fallback as the default path; `--plan-nodes` default None (0 = the plain loop); the resume hint |
| `src/pca/eval/commands.py` | the same default path in `eval run`; `eval aider-map`; `eval rivals` |
| `src/pca/eval/aider_map.py`, `aider_runner.py` | the repo-map comparison; the runner lives in Aider's venv and imports nothing from PCA |
| `src/pca/board/proxy.py` | the logging proxy |
| `src/pca/board/rivals.py` | the board: launchers, containers, scoring, PCA's column, the battery guard |
| `src/pca/index/coverage.py`, `src/pca/sandbox/coverage_cli.py`, `src/pca/sandbox/cov_plugin.py` | the coverage layer and per-test contexts without pytest-cov |
| `src/pca/eval/store.py` | the report's phase 5 section; board rows kept apart per agent |
| `README.md`, `PLAN.md`, `DECISIONS.md` | the new commands; phase 5's lean board and gate; the decisions |
| tests | 61 new: the proxy 21, the board 14, the Aider comparison 16, the coverage layer 6, and 4 for the promotion, the plain-loop switch and the report; the fallback's CLI tests now run it as the default |
| `scripts/check_env.py` | the collected-tests floor 516 → 597 |

## 10. Next

1. **The board, once its two settings are chosen** (SK): the cap per run, 300 s or 600 s; and Cline's
   seeds, three as B2 says, or one with the proxy pinning its temperature to 0 like goose's and
   OpenCode's (the one change the board would make to a rival's requests, and it would be stated).
   Run plugged in, one model size per session, 7B first: the headline compares PCA at 7B with the
   rivals at 30B.
2. **The board's last two columns**: survives a kill (each agent killed mid-run and resumed with its
   own resume option) and works offline (every run is offline by construction; an agent that cannot
   start offline gets no cells).
3. PLAN 5.3, the model ladder; 5.4, PCA's held-out half, once; 5.5, `results/leaderboard.md`.
4. **The frontier ceiling row**: its model, its budget, and an API key that SK sets.
