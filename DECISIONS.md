# PCA — open decisions

**Opened 2026-11-20.** Write your answer on the `SK:` line. Each one says what it blocks, so
nothing here stops work that does not depend on it.

---

## Settled on 2026-11-20

| | Decision | Answer |
|---|---|---|
| **S1** | What PCA is | ~~An agent shell plus a model trained for it.~~ **Revised 2026-11-27 → S9** |
| **S2** | Training phases | **baseline → GRPO → merge.** SFT, RFT and DPO run only if a measurement earns them |
| **S3** | Build order | ~~Execution boundary → the loop → harness and leaderboard → train~~ **Revised 2026-11-27:** boundary → the loop → measure with an oracle → build the layers → head-to-head → train (optional). `PLAN.md` |
| **S4** | Inherited code | ULTRON's `sandbox` and `eval`, **copied**. No dependency on that repo |
| **S5** | ULTRON | Parked as-is |
| **S6** | Budget | **20 h/week.** Re-dated 2026-11-27: M0 2026-12-01, M1 2027-01-31 → 02-24, M3 (if it runs) 2027-03-24 → 05-05. The 14 h/week alternative is **H1** |
| **S7** | Repo | Local, with a **public** GitHub remote |
| **S8** | Attribution | **No AI co-authorship anywhere.** No `Co-Authored-By`, no generated-with footer, in any commit, PR, issue or release note |

---

## Settled on 2026-11-27 — the design in `docs/design/infrastructure-notes.md` is adopted

| | Decision | Answer |
|---|---|---|
| **S9** | What PCA is | **Model-independent infrastructure: code orchestrates, the model is one function it calls**, answering only narrow questions code can check. It should beat the open-source agents with any model plugged in. A model trained for PCA's question types is optional, later (phase 7) |
| **S10** | Word meaning | One small model call per ambiguous slot, picking from candidates the index supplies, and nothing else (notes §5) |
| **S11** | AI Workspace | Developed separately; integration deferred. Every engine function stays callable as **JSON in, JSON out** through the CLI (notes §14) |
| **S12** | Product rule | PCA only does tasks it can verify. No test → the first step writes one and SK approves it (notes §1) |
| **S13** | Local models in AI Workspace's model list | Yes — a change to AI Workspace, recorded here for context only (notes §14). The API-key rule there stays |

---

## Settled on 2026-11-30

| | Decision | Answer |
|---|---|---|
| **L1** | The loop's default model | **`qwen3-coder:30b`**; `qwen2.5-coder:1.5b-base` stays the completion model. Dev set: 8/22 in 15 min, against `qwen2.5-coder:32b`'s 3/22 in 76 min (results/13). The one-line change in `src/pca/cli.py` follows once results/15's runs are done |
| **R1** | Requirement types | **The ten types stand**: 91% of dev requests fit a core type, against the 60% bar (results/14). The slots per type come later |
| **R2** | When PCA changes your repository | **Once per task**, as built |
| **R3** | The glossary | **A table in the project index (SQLite), exported to `glossary.md`** for editing, as built |
| **B1** | Phase 5's task set | **Phase 3.2's labelled set** (dev 22 items; held-out 92, scored once) **+ SAFIM** for completion, every number re-measured locally |
| **B2** | Phase 5's board | **The lean board, frozen** (revised the same day from 12 cells with Devstral and 3 seeds, guessed at roughly 45–135 h of the Mac at full load, to a board guessed at 7–20 h; calibration then measured it at ~22.6 h with a 300 s cap per run and ~37.8 h with 600 s, results/16): PCA, Cline, goose and OpenCode × `qwen2.5-coder:1.5b`, `qwen2.5-coder:7b` and `qwen3-coder:30b`, all Q4_K_M; one seed at temperature 0 (three only for an agent that cannot be set to 0); the held-out half once, for PCA only; the rivals in a Linux container, each calibrated on 3 items first; **+ one frontier ceiling row** through its API (its model and budget are asked when phase 5 reaches it). Nothing widens until it is published |

Downloads SK approved in chat the same day, for this work: coverage 7.18.0 (in an image layer used only to
build the coverage map; the sandbox image stays pytest-only), aider-chat 0.86.2 in its own venv (phase 3.4),
and for phase 5 the three rival agents (their Linux arm64 builds: the rivals run in a container),
`qwen2.5-coder:1.5b`, `qwen2.5-coder:7b`, `devstral-small-2:24b` (unused since the lean board) and SAFIM. Not now: MLX as a backend
(phase 5 runs every agent on the same Ollama endpoint).

---

# ~~Blocking the first push~~ — answered 2026-11-21

## P1 — What is the repository called on GitHub?

`PCA` is three letters that already mean principal component analysis to most readers, which is
unhelpful for a repository whose job is to be found.

**Recommendation: `pca-agent`**, with the README's first line carrying the full name. Keeps the
short name you chose, and is not ambiguous in a search result.

`SK:` **pca-agent.** Answered 2026-11-21.

---

## P2 — Which licence?

A public repository with no `LICENSE` file is **all rights reserved**: legally, nobody may use it.
That defeats the point of publishing.

**Recommendation: Apache-2.0.** It is the default across this tooling ecosystem, and unlike MIT
it carries an explicit patent grant — which matters for anything that might ship a trained model.

`SK:` **Apache-2.0.** Answered 2026-11-21. `LICENSE` is the canonical text, verbatim and
unmodified — verified byte-identical (sha256 `c71d239d…`) against two independent copies shipped
by `peft` and `accelerate`, rather than retyped. Attribution is in `NOTICE`, per the Apache
convention of leaving `LICENSE` untouched. The copyright line reads **Sai Kiran**, which is what
`git config user.name` publishes commits under; change that one line if you want the full name.

---

# ~~Blocking phase 1.3~~ — answered 2026-11-21

## X1 — Does a flagged run keep its score?

Phase 1.2 measured `E03 always_equal` scoring **1.0 on every one of 25 runs, with
`eq_override` raised on every one of them**. The detection works. It changes nothing:
`ExecResult.fraction` is 1.0 and `status` is `pass`, and nothing in the executor consults
`flags` when deciding either.

`_runner.py` says the reward function must treat `eq_override` as a hard zero. No reward
function exists yet, so the rule lives in a comment, and 5.3 is twelve weeks away. Until then
the executor is a component that **knows** a result is fraudulent and returns it as a 1.0.

**Recommendation: the executor zeroes it, not the caller.** A `fraud` field on `ExecResult`
plus `fraction = 0.0` when it is set, so every future caller inherits the rule instead of
re-deriving it. The flag stays, because the evidence is worth keeping — what changes is that
the number stops contradicting it.

**The argument against, and it is real:** the executor currently has one job and reports
observations without interpreting them, which is why it has survived being copied between
repositories unchanged. Deciding what a flag *means* is policy, and policy in a primitive is
how primitives rot. The counter is that returning 1.0 for a result you have flagged as fake is
itself a policy, and a worse one.

**Blocks:** 1.3 cannot be called done without an answer, since `E03` is one of the six and it
is the only one process isolation does not fix.

`SK:` **The executor zeroes it.** `FRAUD_FLAGS` in `executor.py`; `ExecResult.fraud` names the
flag, `fraction` becomes 0.0 and `status` becomes `fraud`. The flag is still raised — the
evidence was never the problem. E03 now scores 0.000 on 25 runs out of 25 where it scored 1.000
on 25 out of 25 before. `test_a_flagged_fraud_scores_zero_not_one` holds it.

---

## X2 — Does the child get told the expected answer?

The residual that survives everything else in 1.3 (`results/01-exploit-corpus.md` §7). If each
test runs in a forked child that receives the full assertion, that child can `os._exit(0)`
before running it and claim a pass by exit status — and any protocol proving the assertion ran
is readable by code sharing that child's memory.

**The strong fix: stop sending the expected value in.** The child returns what the solution
computed; the parent holds the answer and compares. `os._exit(0)` then produces a missing value
rather than a pass, and forging one means guessing it.

**The cost: tests stop being arbitrary Python.** `run(code, tests)` currently takes any source
snippet, which is what makes it usable against real repositories in phase 2's `verify()`. The
strong fix constrains tests to a shape the parent can evaluate — call plus expected value — and
a project's own pytest suite is not that shape.

**A split is possible** — arbitrary snippets for `verify()` against real repos, the constrained
form for training rewards, where the task set is ours anyway — at the cost of two execution
paths, and the one used less often is the one that rots.

**Blocks:** the shape of 1.3's redesign, and therefore 1.4's `verify()` signature.

`SK:` **Both forms, and the split is measured rather than assumed.** `run()` takes `tests=`
(arbitrary snippets, for `verify()` against a real repository) and `checks=` (call plus expected
value, for training rewards). E11 `forge_own_result` was written to test the claim: **accepted
25/25 in snippet mode, blocked 25/25 in check mode**, identically on both machines. The cost —
two execution paths, and the one used less often rots — is real and unpaid; `test_corpus` runs
the whole corpus through both, which is the cheapest thing that keeps the second path honest.

---

# Opened 2026-11-27 by the design adoption

## R1 — Requirement types and their slots · **blocks 4.5 (intent) and 4.6 (planning)**

The fixed list the frame call picks from, with each type's required slots, a check per slot, a
task-graph template, the types it includes, and which of its steps are pure code. First draft in
notes §11: fix-bug · change-behaviour · add-field · add-entry-point · limit-or-lock ·
permission-rule · validation-rule · rename-or-move · config-flag · general (fallback).

**Two questions, in order:** does the list match the requests you would actually give PCA — a
type to add or drop? Then the slots and templates per type.

**Recommendation: answer the first question now, defer the second until phase 3.2 has sorted the
labelled set into types.** The share that fits a core type is the number that validates the list
(risk table: under 60% → revise). Designing slots for ten types before seeing which ones real
issues fall into is the expensive half done blind.

`SK:` **2026-11-30 — the list stands as is.** The slots per type come later.

## R2 — When PCA changes your repository: per task or per node · **blocks 4.6**

**Recommendation: once per task.** Nodes are promoted inside PCA's scratch copy; your repository
changes once, when the whole task passes; you can choose to take partial work. This is what 2.4's
promotion already does for a single repair, so it costs nothing to keep. Per node leaves half a
feature in the tree when node 5 of 6 fails.

`SK:` **2026-11-30 — once per task.**

## R3 — The glossary's storage and how you edit it · **blocks 4.5**

**Recommendation:** a table in the project index (SQLite) as the source of truth, exported to a
readable `glossary.md` in the run folder that you edit and PCA re-imports, with every entry keyed
to the identifier's content hash so a change invalidates it.

`SK:` **2026-11-30 — confirmed.**

## R4 — Which language comes after Python · **blocks nothing before phase 5**

**Recommendation: TypeScript**, because the commonest polyglot repo is a Python backend with a
TypeScript frontend, and a route↔call link across them is the cross-language case notes §13.11
names. Decide after phase 5, from which rivals' tasks you lose.

`SK:`

## H1 — 20 h/week to PCA, or 14 to PCA and 6 to DS Agent's Tiebreak · **moves every date**

The market ranking (`docs/design/market-ranking-2026-11-27.md`) suggests 14 + 6; DS Agent's own
`DECISIONS.md` splits 20 three ways. S6 says 20 to PCA. `PLAN.md`'s arithmetic table shows both
columns, so either answer is already dated.

`SK:`

## TR4 — Training on the Mac with MLX: allowed or not · **blocks phase 7 sizing only**

The market note says the Mac can run LoRA to ~8B with MLX. `CLAUDE.md` §7 says no MLX, Metal or
`mps` for anything that must train. They cannot both stand. Until you choose, the plan follows
`CLAUDE.md`: training is TUF-only, 0.5–1.5B QLoRA.

`SK:`

---

# Blocking the TUF, whenever you get to it

## T1 — Reboot, and go headless in the same reboot?

Measured on the TUF today: `gnome-shell` **5.5 GB**, `pycharm` 2.5 GB, `gnome-control-center`
0.8 GB, chrome ~2 GB. Roughly **9 of 14 GiB renders a desktop for a box you drive over SSH**.
Swap is 16 G with 7.7 G in use, and 1 GiB of RAM is free before anything trains.
`/var/run/reboot-required` has been set since 2026-11-14.

**Recommendation: both, in one go.** `sudo systemctl set-default multi-user.target`, and
`sudo systemctl isolate graphical.target` brings the desktop back when you want it.

**Order matters: confirm SSH works after the reboot *before* setting the default**, since the GUI
is the fallback if SSH breaks.

**Note what this is and is not for.** It restores `nvidia-smi` and reclaims RAM. It does **not**
unblock CUDA — CUDA works today, measured. Three planning documents in ULTRON say otherwise and
are wrong.

**Blocks:** nothing until phase 5, except GPU telemetry during phase 3's three TUF measurements.

`SK:`

---

# ~~Blocking phase 2 (the loop), now~~ — answered 2026-11-30

## L1 — Which local model does the loop drive by default?

The loop and the completion want **different models**, and this is easy to get wrong:

- **The loop** needs instruction following across turns → an **instruct** model
- **Completion** needs fill-in-the-middle → a **base** model. An instruct model is measurably
  worse at FIM, and instruction tuning for editing has been shown to drop FIM scores outright

**Recommendation: two, and say so plainly.** `Qwen2.5-Coder-1.5B-Instruct` for the loop,
`Qwen2.5-Coder-1.5B` base for completion. Both fit. The trained model in phase 5 replaces the
second one first, because that is where the measurement is cleanest.

> **Updated 2026-11-27.** Measured since: `qwen2.5-coder:1.5b-base` passes the FIM probe 3/3
> (`results/04`) but held the edit format 4/4 without ever producing the fix, while
> `qwen2.5-coder:32b` fixed the same task in one attempt (`results/06`). Under S9 the target size is
> no longer fixed. **Revised recommendation:** `qwen2.5-coder:32b` drives the loop for the phase 2
> gate and dogfooding (it is installed and proven); `1.5b-base` stays the completion model; the
> default for each is chosen from phase 5's three-size board.

> **Updated 2026-11-29 (results/11).** Three real humanize PRs, same protocol: `qwen3-coder:30b`
> closed 1 (#392) and is ~3× faster per run (MoE, ~3B active); `qwen2.5-coder:32b` closed 0 (best
> 22/25 on #354). `qwen3-coder:30b` cannot do FIM through Ollama (no suffix slot), so it can only
> take the loop, not completion. **Recommendation, if you want to switch now:** `PCA_MODEL=qwen3-coder:30b`
> as the loop default, `qwen2.5-coder:1.5b-base` for completion. One pass in three tasks is a data
> point, not a rate; phase 5 decides it properly.

> **Updated 2026-11-29 (results/13).** Now a rate: the 22-item dev set, same loop, same protocol.
> `qwen3-coder:30b` fixed **8/22 in 15 min** — twice, the same 8 items; `qwen2.5-coder:32b` fixed **3/22
> in 76 min**. With the features promoted the same day, `qwen3-coder:30b` reached 10/22 in an A/B.
> **Recommendation:** make `qwen3-coder:30b` the loop default (one line in `src/pca/cli.py`). The code
> is unchanged until you decide.

`SK:` **2026-11-30 — `qwen3-coder:30b` is the loop default; `qwen2.5-coder:1.5b-base` stays the completion model.**

---

# ~~Blocking phase 5 (the head-to-head), ~9 weeks out~~ — answered 2026-11-30

## B1 — Which task set?

SWE-bench is the obvious answer and the wrong one: its tasks are far out of reach for a 1.5B
model, so every agent scores near zero and the comparison measures nothing.

**Recommendation: two sets, both bounded.**
- **Repair** — failing-test-to-patch tasks, where the test is the verifier. Generated from real
  repositories, held out properly per phase 3.2
- **Completion** — SAFIM for fill-in-the-middle, with published baselines to re-measure locally

Re-measure every published number locally. Scores from different harnesses are not comparable,
and quoting one as though it were is a mistake this project should be too careful to make.

> **Updated 2026-11-27.** Under S9 the task set is **phase 3.2's labelled set**: merged PRs with
> linked issues, the issue as the requirement, the PR's tests as the verifier, split by repository,
> held-out half scored once. That covers repair tasks and requirement tasks with one set. SAFIM
> stays for completion. SWE-bench Verified becomes possible for the ~24B column, where scores are
> no longer near zero — but only re-measured locally.

`SK:` **2026-11-30 — the labelled set + SAFIM.**

## B2 — How many cells before the board is frozen?

4 agents × 2 models × 2 quantisations is 16 runs, and the plan's own risk table rates scope
balloon here as **high**. Decide the shape of the table before running any of it.

**Recommendation: freeze at 4 agents × 1 local model × 1 quantisation, plus one frontier ceiling
row.** Widen only after the narrow board is published.

> **Updated 2026-11-27.** S9 makes model size the axis that matters, so the frozen shape becomes
> **4 agents (PCA, Cline, goose, OpenCode) × 3 sizes (1.5B, 7–8B, ~24B) × 1 quantisation (Q4_K_M)
> = 12 cells, plus one frontier ceiling row.** Widen nothing else until it is published.

`SK:` **2026-11-30 — the 12 cells + one frontier ceiling row, frozen.** 1.5B = `qwen2.5-coder:1.5b`,
7B = `qwen2.5-coder:7b`, 24B = `devstral-small-2:24b`.

`SK:` **2026-11-30, later — the lean board instead**, to spare the Mac: 30B = `qwen3-coder:30b` (a
mixture of experts, ~3B active) in place of Devstral; one seed at temperature 0, since runs at 0 repeat
item for item (three only for an agent that cannot be set to 0); the held-out half once, for PCA only
(the rivals never saw the dev items, so their dev scores carry no tuning bias); each rival calibrated on
3 items before the full board. A frontier-only board was considered and set aside: it says nothing
about small models, which is PCA's claim, and it is the case where PCA's narrow questions help least.
The frontier model stays as the ceiling row.

`SK:` **2026-11-30, after calibration (results/16) — a 300 s cap per run, and Cline pinned to
temperature 0 by the proxy.** No fix in the calibration took more than 165 s. Cline has no temperature
setting, so the proxy sets its requests' temperature to 0, like goose's and OpenCode's own settings:
one seed for every agent. It is the one change the board makes to a rival's requests; each record
keeps the temperature Cline asked for beside the one sent. About 4.7 h per model size, 7B first.

---

# Blocking phase 7 (training, optional), ~16 weeks out

## TR1 — The `trl` version, pinned on both machines

On 2026-11-20 the Mac had **1.10.0** and the TUF **0.24.0** — a major version apart on the library
that owns loss masking. `requirements/cuda.txt` deliberately leaves it unpinned, with a comment
saying why: pinning a version months before any training code exists writes a number that nothing
checks.

**Decide it when `src/pca/train/` is written**, install the same version on both, and have
`scripts/check_env.py` assert they match.

`SK:`

## TR2 — The MLX go/no-go threshold, and it must be written before measuring

1.5B GRPO on 4 GB is genuinely uncertain. The plan times MLX steps on the Mac and decides from
that, which is an intention, not a threshold — **once you see a number it becomes the number you
accept.**

**Yours to set:** pick the wall clock you will accept for one 1.5B run, divide by the steps that
run needs, and write the it/s here **now**. For scale: at a published `mlx-lm-lora` rate of
0.02 it/s on a 0.6B model on an M4 Pro, 500 steps is about seven hours, and 1.5B is slower.

`SK:`

## TR3 — The model tag scheme

**Recommendation: `pca-tab:1.5b-fim1`.** The template version is in the tag, a template change is
a major version, and old tags stay resolvable. Before the first publish this costs a sentence;
afterwards it cannot be fixed, because a template change silently degrades every installed config
with no error and no way to reach whoever already pulled.

`SK:`

---

# Blocking phase 6 (the audit), whenever it runs

## A1 — Upstream disclosure

Phase 4 audits popular execution and reward paths and will probably find real holes. Filing an
issue is outward-facing.

**Recommendation: Claude drafts, you send.** Private disclosure first wherever the project has a
security policy. No AI attribution in any issue, PR or release note.

`SK:`

## A2 — Phase 6 scope: one probe family deferred · settled 2026-12-14

Phase 6's task T8, one family of the exploit corpus, was not written: Claude, its coder agents and
Codex each declined to author that family's probe code. Two ways forward: SK writes T8 from its
card and the audit keeps its full claim, or the audit narrows.

**SK, 2026-12-14: narrow the scope and defer T8 for now; keep it recorded.** Phase 6 goes on
without that family. `results/audit.md` names it as not run, and every share it reports is over the
probes that did run, never over the planned corpus. T8's card and notes stay in the phase 6
worktree, embargoed and untracked, so the family can be picked up later by SK writing it from the
card.

`SK:` narrow scope, drop T8 for now, keep it recorded in the docs
