# 17 · The board: an independent review first, then PCA against goose, OpenCode and Cline

*2026-11-30 into 2026-12-01, overnight. Mac (M5 Pro, 48 GB) on AC, Ollama, the board's containers on
OrbStack. The board is dev half only (22 humanize items); PCA's one scoring of the held-out half is in section 4. The board runs from a
frozen copy of the code (snapshot `e5f607991632`) so that development could go on beside it; its rows
go to `results/store/records.jsonl` and regenerate into `results/leaderboard.md` (`pca eval
leaderboard`).*

## 1. The review, before a single board number counts

An independent review of the day's code (a separate agent, no edits, the diff and its call sites)
found 13 problems: 2 security holes, 5 bugs that would have skewed the board, 6 minor ones. All 13
were fixed, test first, before the board ran again; a first board start, already under way, was
stopped for it.

| # | What | Found | Fixed |
|---|---|---|---|
| 1 | **security** | A rival could write a git `filter` or `fsmonitor` command into `/work/.git/config`; the harness then ran `git add` on the Mac inside that folder, which runs it. Reproduced in a scratch repository | The agent's copy gets a fresh repository of its own; the host's git works only in a separate bare repository, with no system or global config, no hooks, no fsmonitor, no external diff. A test writes both attacks and checks that nothing runs |
| 2 | fairness | Each checkout is a full clone at the fix's parent, so `git log --all` showed the human fix | Every agent, PCA included, gets the same copy: the files at the parent and one commit, no history |
| 3 | **security** | The proxy forwarded every Ollama API call: a rival could delete the board's model, or make the Mac's Ollama pull from any host on the internet | An allowlist: the model calls and read-only queries; anything else is refused (403) and recorded |
| 4 | fairness | A rival's patch was scored even when it ran past the cap (killed at cap + 30 s); PCA's was not | One rule for every agent: a run that reaches the cap is not fixed; rivals are stopped at the cap exactly |
| 5 | fairness | Patches could change how the tests run (a root `pytest.ini`, a line of pyproject's `[tool.pytest]`, a `.pth`) and turn a test green with no code fixed | Changes to test files and to the files that configure tests are dropped before scoring, for every agent |
| 6 | measurement | A large non-streaming OpenAI-style answer arrived in chunks and was never read | The proxy reads a body by its Content-Type: SSE, NDJSON, or one JSON document |
| 7 | measurement | An eval run's record did not say which procedure ran, so the default and the plain-loop baseline hid each other | Every record carries its procedure (`loop`, `loop+plan-3`, `plan-6`, a ladder); the report keys and labels by it |
| 8–13 | minor | Missing-token counts not summed per cell; coverage data scattered by a project's `parallel = true`; no `--init`, CPU or file-size limits in a rival's container; 204/304/HEAD replies framed as streams; a cached coverage map unread when Docker is down; `--plan-nodes 0` overridden by `--feature multi-node` | Each fixed with a test |

And one claim the review could not check without Docker, checked: from the board's internal network a
container cannot resolve the Mac (`host.docker.internal`), cannot reach a public address (network
unreachable) and has no DNS. The proxy is its only way out.

## 2. The board

### 7B (`qwen2.5-coder:7b`), finished 02:24

| Agent | Fixed | Tokens per fix | Median time to a fix | Calls per item | Time per item | Tool calls answered in text instead |
|---|---|---|---|---|---|---|
| **PCA** | **2/22** (`0a06a3d`, `c2c410c`) | 214k | 46.8 s | 7.8 | 95 s | — (PCA asks for no tool calls) |
| goose | 0/22 | — | — | 2.0 | 10 s | 22 of 22 |
| OpenCode | 0/22 | — | — | 2.0 | 8 s | 22 of 22 |
| Cline | 0/22 | — | — | 162.5 | 301 s (every run at the cap) | 3,576 of 3,576 |

**What happened.** `qwen2.5-coder:7b` does not make native tool calls: asked through a tool-calling
API, it writes the call into its text instead — a JSON object or a shell block of made-up `edit`
commands in a code fence. The three rivals drive the model only through tool calls. goose and
OpenCode take a text answer as the end of the task and stop after two calls; Cline answers each one
with a reminder to use a tool and loops until the cap, 162 calls and 2.2M tokens an item, 48.5M in
all, for nothing. PCA never asks for a tool call — the model answers its narrow questions in plain
text, which PCA's code checks — and fixes 2 items.

So at 7B the board measures the agents' dependence on native tool calling as much as anything else:
that is the dependence PCA was built not to have, and it is also a property of this particular model.
A 7–9B model with reliable tool calling (`qwen3.5:9b` is installed) would show how much of the gap is
tool calling and how much is PCA; that column is not in B2 and is SK's call.

### 30B (`qwen3-coder:30b`), finished 07:40

| Agent | Fixed | **Tokens per fix** | Median time to a fix | Calls per item | Time per item | Timed out |
|---|---|---|---|---|---|---|
| **PCA** | **10/22** | **33k** | **29.9 s** | 6.0 | 61 s | 0 |
| OpenCode | 6/22 | 781k | 89.1 s | 13.6 | 264 s | 15 |
| Cline | 6/22 | 731k | 124.6 s | 11.8 | 257 s | 15 |
| goose | 4/22 | 936k | 118.4 s | 16.5 | 269 s | 16 |

Who fixed what:

| | Items |
|---|---|
| PCA | `08cf2c3` `0a06a3d` `38c9968` `392aef7` `906a38c` `984526c` `a79fb3a` `b48b37b` `c2c410c` `ffdf407` |
| goose | `0a06a3d` `ba532d9` `d7f5dc5` `ffdf407` |
| OpenCode | `0a06a3d` `a79fb3a` `b48b37b` `ba532d9` `d7f5dc5` `ffdf407` |
| Cline | `0a06a3d` `9627694` `a79fb3a` `ba532d9` `d7f5dc5` `ffdf407` |
| PCA only | `08cf2c3` `38c9968` `392aef7` `906a38c` `984526c` `c2c410c` — six no rival fixes |
| rivals, not PCA | `9627694` `ba532d9` `d7f5dc5` — the last two fixed by all three rivals |

**Reading it.**

- **On the same model, PCA fixes the most, for a small fraction of the tokens.** 10 of 22 against the
  rivals' 4–6, at 33k tokens per fix against 731–936k (22 to 28 times fewer) and a median 30 seconds
  against 89–125. Every rival ran at least 15 of its 22 items into the 300 s cap.
- **PCA's 10/22 is the same as its dev run** (results/16), although every agent now gets a copy of
  the repository with no history: PCA's number does not lean on reading git history.
- **The rivals together reach items PCA does not.** `ba532d9` and `d7f5dc5`, which all three rivals
  fix, are the first place to look for what PCA's loop and plan miss; PCA and the rivals together fix
  13 of 22.
- **The headline hypothesis is not supported at these sizes.** PCA at 7B fixes 2/22; the rivals at 30B
  fix 4–6. The 7B column fails for every agent on one property of the model (section 7B above), so it
  says more about tool calling than about size; whether a 7–9B model with reliable tool calling
  changes the comparison is the open question.
- goose's one dropped file was `debug_test.py`, a scratch file of its own that matched the test-file
  pattern; dropping it changed nothing.

### 1.5B (`qwen2.5-coder:1.5b`), 07:40 to 08:06

| Agent | Fixed | Time per item | Tokens per item | Calls per item |
|---|---|---|---|---|
| PCA | 0/22 | 23 s | 18k | 7.9 |
| goose | 0/22 | 2 s | 3k | 2.0 |
| OpenCode | 0/22 | 17 s | 8k | 2.0 |
| Cline | 0/2, stopped | 315 s (both at the cap) | 4.5M | 246 |

No agent fixes anything at 1.5B, PCA included. The board stopped itself at 08:06, before Cline's third
item, when the Mac went onto battery power: the guard doing what it was built for (section 3). Cline's
other 20 items would cost about 1.75 hours of the Mac at full load to confirm a zero that its first
two items, and its whole 7B column, already show. SK, 2026-12-01: left at 2 items, so the
leaderboard marks that cell incomplete.

## 3. What else was built overnight

- **The leaderboard** (PLAN 5.5): `pca eval leaderboard` writes `results/leaderboard.md` from the
  store: the headline (PCA at 7B against each rival at 30B), every cell (tasks fixed, tokens per fix,
  median time to a fix, largest fix in edit sites, timed out, offline), an item-by-item matrix, and
  notes for undercounted tokens, the pinned temperature, crashes and incomplete cells.
- **The model ladder** (PLAN 5.3): `pca fix --model <small> --ladder <bigger>,<biggest>` and the same
  for `pca eval run`. Each rung is the default procedure; the next rung runs only when one spent every
  attempt. The record names the rungs and the model that fixed it. Measured in section 4.
- **The board's own guards**: Cline's temperature pinned to 0 by the proxy (DECISIONS B2), a 300 s cap,
  a run that spans a sleep run again, the board refused on battery power.

## 4. Phase 5's last measurements (2026-12-01, snapshots `ebdb508a8e44` and `5c64703101ec`)

| | Result |
|---|---|
| **Frontier ceiling** (PCA on `claude-opus-5-5` through the user's Claude subscription, `claude -p`, no tools) | **22/22**, 11k tokens per fix, median 20.6 s: the oracle's 22/22, reached by a real model. The infrastructure loses no fix; at 30B the gap is the model's. PCA only: the rivals need an API key |
| **Model ladder** (PLAN 5.3: 1.5B → 7B → 30B, the next rung only after one spent every attempt) | **10/22**, the same items as 30B alone, but median **127 s** to a fix against **30.3 s**. 1.5B fixed none, 7B 2, 30B 8. On this set the small rungs only cost time: **not adopted** |
| **Survives a kill** (killed at 45 s, resumed with its own option) | PCA 1/1, goose 3/3, OpenCode 0/1; Cline untestable — no session id in its output for `--id`, a harness limit. 6 runs finished before the kill |
| **PCA's held-out half, scored once** (PLAN 5.4; 30B; run `2026-12-01T14:09:42`) | **17/92 (18%)**: marshmallow 10/43, cachetools 7/44, python-slugify 0/5; median fix 23 s, 81k tokens per fix; 16 unseeded, 58 exhausted, 1 crash. Against dev's 10/22 (45%): **the dev set flattered PCA**, which is what this run exists to measure |

Before it ran, an external review (`docs/codex review.md`) found four things that would have spent it badly, all fixed with tests first: a verifier run whose every selected test is skipped counted as a pass; the fallback plan skipped the whole-suite check for a project with no addopts; 7 held-out items had empty selectors (their test modules fail at import: now the module's file); and the one-shot run could not resume (now one manifest, one run id, resumable, refused once complete). Still open from that review: promotion recovery after an exception mid-write, credential binding for the OpenAI-compatible backend, recorded subscription spend, packaging, run-id grouping of results, and the index on the repair path.

**The phase 5 gate:** one command per measurement, one number per cell ✓ · the report and `results/leaderboard.md` regenerate from the store ✓ · the format gate fails on a missing cell ✓ (it fails now, on Cline at 1.5B, left at 2 items by SK's choice) · the held-out half scored exactly once ✓ (`check_env`: "held-out half scored at most once") · tokens and wall clock together ✓ · **CPU time ✗**: no stored run has it. The board's harness has recorded it (a rival's container cgroup, PCA's own process) only since the review's fixes, after the board ran, and `pca eval run`, which ran the ladder, the ceiling and the held-out half, does not measure it. The leaderboard's CPU column is blank, and its notes say so.

## 5. Next

Phase 5's measurements are in; what it leaves open:

1. **CPU time per run**, the gate's one unmet item (section 4). Before a board runs again: record it in
   `pca eval run` too, and count PCA's sandbox containers in PCA's figure, as a rival's figure counts
   the test runs inside its own container.
2. **Why PCA misses `ba532d9` and `d7f5dc5`**, which all three rivals fix at 30B: read the three
   rivals' patches against PCA's attempts. The first concrete lead the board gives for PCA itself.
3. **A 7–9B model with reliable tool calling** (`qwen3.5:9b` is installed): the 7B column failed
   every rival on the model's tool calling, so it cannot say whether PCA's design lets a small model
   do more than a standard agent. One more column answers that. Not in B2; SK, 2026-12-01: not now.
4. **A fresh held-out set before the next final score.** This one is spent: scored once on
   2026-12-01, and tuning PCA on its 75 misses would make it a second dev set.
5. **The Codex review's six open items** (section 4).
6. **Cline at 1.5B**, left at 2 of 22 by SK's choice: the format gate fails on that cell until it
   runs or B2 drops it.

Next in PLAN.md: phase 6, the audit (M2), which blocks nothing.
