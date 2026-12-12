# PCA — Personal Coding Agent

**A coding agent where code orchestrates and the model is one function it calls — so it wastes
less of any model's work, and a model small enough for your own machine can finish real tasks.**

Status, 2026-12-11: the sandbox, the exploit corpus, the model client, repo context, the repair
loop and atomic promotion are built and tested (`results/01`–`07`). `pca fix`, `promote`, `revert`
and `pca doctor` run from an installed wheel outside a checkout, proven by `scripts/release_gate.py`
on Python 3.12 and 3.14 ([`results/22`](results/22-phase10-packaging.md)); `pca eval`, the board
and the phase 1 suite stay checkout tools. The design was widened on
2026-11-27 to the model-independent infrastructure in
[`docs/design/infrastructure-notes.md`](docs/design/infrastructure-notes.md); `PLAN.md` is the build
order. Every number below that is not marked *measured* is a target, and stays blank until it is
measured.

---

## The product this is based on

**Cursor's agent mode** and **Claude Code** do multi-step coding: read the repo, plan a change,
edit files, run the tests, fix what broke. They work, people pay for them, and both of them send
your code to someone else's GPU and bill you per token.

## The open-source alternatives people use instead

Measured 2026-11-20 against the GitHub API, not quoted from memory.

| Project | Stars | Last push | What it is |
|---|---|---|---|
| **OpenHands** | 93,932 | 2026-11-21 | Full agent platform with a sandboxed runtime |
| **Cline** | 71,795 | 2026-11-21 | VS Code agent extension |
| **goose** (Block) | 56,838 | 2026-11-20 | Local-first CLI agent, MCP-native |
| **Aider** | 50,202 | **2026-05-22** | Terminal pair programmer. Six months without a push |
| **Continue** | 36,532 | 2026-11-20 | Autocomplete and chat inside the editor |
| **SWE-agent** | 20,840 | 2026-11-16 | Research agent, built for SWE-bench |
| ~~Roo Code~~ | 24,237 | **archived 2026-05-15** | Archived. Not a live rival, and not listed as one |

Re-checked 2026-11-27 (GitHub API): **OpenCode 229,598** (terminal agent, now the largest),
Cline 71,948, goose 57,060. Orchestrators that run those agents on worktrees — Vibe Kanban 28,841,
Claude Squad 8,876 — sit a layer above and are not rivals to the engine.

**What all of them have in common: the model is the orchestrator.** It reads the conversation,
picks the next tool every turn, explores the repository with read and grep, and decides when it
is done. The hardest job — choosing what to do next across many turns while the context grows —
goes to the model. That is why they need frontier models, and why splitting work across small
models still leaves the orchestration problem. Every one advertises local-model support, which in
practice means *you may configure one*, not *it works*.

**PCA inverts it.** Code is the main program:
- a **project index** built once and kept current — symbols, call graph, which tests run which lines;
- **context** chosen by structure under a fixed token budget, not a transcript that grows every turn;
- a **task graph** of small steps, each with its own budget, journal and resume;
- a **check chain**, cheapest first, running only the tests that cover the change, inside a sandbox
  that a model cannot talk its way past;
- the **model** asked only narrow questions code can check: which of these five symbols does
  "account" mean here, rewrite span 3.

That holds whatever model is plugged in. A small model gains tasks it could not do at all; a
frontier model gets them cheaper and faster. A model trained for those narrow questions is an
optional later layer, not the premise.

---

## What PCA outputs

*Measured* — the real output of `scripts/pca` on 2026-11-28, `qwen2.5-coder:32b` on the Mac:

```
$ pca fix tests/test_calc.py::test_total --repo ~/code/calc

  baseline  fail  0 passed, 1 failed
  read      4 spans, 196 tokens  (attempt 1)
  propose   span(s) [2] in pkg/calc.py
  verify    pass  1 passed, 0 failed  [container · no network]

  fixed     1 attempt(s)
  1 attempt · 12s · 0 tokens sent off this machine
  review    ~/.local/state/pca/runs/calc-20261128-195301/final.diff
  apply     pca promote ~/.local/state/pca/runs/calc-20261128-195301

$ pca promote ~/.local/state/pca/runs/calc-20261128-195301
  verified  1 passed in the real repository
  files     pkg/calc.py
```

`pca fix` never writes to your repository; `pca promote` is the only command that does, and
`pca revert` undoes it. Every command takes `--json` and prints one JSON object with the same
facts — the interface for scripts and for any tool built on top.

And in the editor, as you type, it fills in the code between what is above and below your
cursor in under half a second, and stays quiet when it is unsure.

Installed with one command. Runs with the network off.

---

## Where it wins, and how that gets measured

Head to head, same tasks, same hardware, **same local model**, their loop against this one.

| Axis | How it is measured | Measured against |
|---|---|---|
| **Tasks solved, at three model sizes** | One labelled set of real merged PRs, each agent on the same endpoint, at 1.5B, 7–8B and ~24B | Cline · goose · OpenCode |
| **Tokens per solved task** | A logging proxy between each rival and the same model; PCA counts its own. Local runs send **zero tokens off the machine by construction** | Same agents, same models, plus a frontier ceiling row |
| **Largest task completed** | Edit sites in the real fix, and whether the run survives being killed | Same agents |
| **Inner-loop latency** | p95 end to end on one completion, ~1,024-token prompt budget, through the shipped quantisation | Continue's default local setup |
| **Works offline** | Run the entire benchmark with the network interface down | All of them |

**The ceiling goes in the same table.** The same benchmark with a frontier model behind Cline is
the number PCA does not beat, and the leaderboard reports it anyway. A comparison that hides its
own ceiling is marketing.

The claim is narrower than "better than Cursor", and it is defensible: **with the same model
behind both, PCA's architecture solves more tasks for fewer tokens than the alternatives.** The
hypothesis to test, not yet a result: *a 7B model on PCA finishes what a standard agent loop needs
32B for.*

**And the infrastructure is measured before any model is.** An oracle model that answers right
whenever the real fix's lines are in its context turns every remaining failure into PCA's fault —
wrong context, a missed edit site, a slow check — scored against real PRs with no GPU and no tokens.

---

## Milestones, and the résumé line each one earns

Numbers in brackets stay blank until something measures them.

| | Milestone | Résumé line it earns |
|---|---|---|
| **M0** | The loop works end to end on a local model | Built a local-first coding agent that reads a repository, proposes a patch, and verifies it against the project's own tests inside a sandbox with no network access |
| **M1** | The layers, measured, then the head-to-head | Built a code-orchestrated agent engine that solved [X]% more tasks than [K] open agents at [N]x fewer tokens per solved task, driving the same local models at 1.5B, 7B and 24B |
| **M2** | Reward and execution audit | Audited [N] open code-execution paths against [M] known exploits and found [X] that accepted at least one |
| **M3** | *Optional:* the trained model | Trained a [size] model with GRPO on PCA's narrow question types, raising [metric] from [a] to [b] on the M1 board |
| **M4** | Release | Released it as a one-command install: [D] installs in the first month |

---

## What would make this fail

Written now, while it is cheap to say.

- **The infrastructure may not beat the rivals on tokens per solved task at any model size.**
  That would falsify the architecture's central claim. M1 is designed to find out, and the result
  gets published either way.
- **It is several times more system than a loop.** An index, an intent resolver, a planner and a
  check chain is where scope balloons; phase 3's oracle measurement decides what gets built first,
  so the expensive layers are built in the order the data asks for.
- **Static analysis has gaps in dynamic Python.** Runtime coverage fills part of it, not all.
- **The rivals are not standing still.** OpenCode, goose and Cline push daily. Any advantage has to
  be structural — code orchestrating over a code-built project model — not a feature they can add
  in a week.
- **Measured once already:** `qwen2.5-coder:1.5b-base` held PCA's edit format on 4 of 4 attempts but
  never produced the fix; `qwen2.5-coder:32b` fixed the same task in one (`results/06`). Small
  models need narrower questions than a span rewrite, which is what layers 3–5 are for.
- **Agents run model-written code on your machine.** That is why the sandbox came first rather
  than last, and why M2 exists at all.

---

## Install from a wheel

PCA installs as a uv tool, in an environment of its own, so its pinned dependencies never clash with
those of the project it fixes. Build the wheel in the checkout; it lands in `dist/`:

```bash
uv build
```

Install it:

```bash
uv tool install --python 3.12 dist/pca-0.0.0-py3-none-any.whl
```

`scripts/release_gate.py` runs this same command offline, in a throwaway tool directory, on Python
3.12 and 3.14.

Build the sandbox image once, from the Docker recipes inside the wheel (`docker build`; it may use the
network), then ask what this machine can run:

```bash
pca doctor --build
```

```bash
pca doctor
```

On the Mac the gate ran on (2026-12-11, the installed `pca` run from outside the checkout; the paths
are shortened to `…/venv-3.12`), every line is `ok` and it exits 0. A missing requirement makes it
exit non-zero:

```text
  ok    pca       pca 0.0.0 · Python 3.12.13 · installed · …/venv-3.12/lib/python3.12/site-packages/pca
  ok    assets    runner and 4 recipes under …/venv-3.12/lib/python3.12/site-packages/pca/_assets · recipe stamp 7f31e439f6ee6558
  ok    docker    server 29.8.2
  ok    sandbox   contained · pca-sandbox:dev stamp 7f31e439f6ee6558 · pca from /repo/src/pca/__init__.py
  ok    model     qwen3-coder:30b on http://127.0.0.1:11434 · server 0.20.0
  ok    languages python, typescript, tsx, javascript, rust parse · tree-sitter 0.26.1
  ok    images    pca-node:dev (stamp cd1fed42861509cb) · pca-rust:dev (stamp bb6c97de193f50d6) · 15 pca-env image(s)
```

Then the first fix, on a failing test of your own repository. It writes nothing to the repository and
names the run folder; `pca promote RUN` writes the fix and `pca revert RUN` undoes it. The model is
Ollama's `qwen3-coder:30b` on `http://127.0.0.1:11434` unless `--model` and `--url` say otherwise:

```bash
pca fix tests/test_calc.py::test_total --repo ~/code/calc
```

---

## Repository

| | |
|---|---|
| `src/pca/sandbox/` | Execution boundary. Score is read from a report file, **never** from the exit code. 23 inherited adversarial cases; `verify()` refuses to run outside the container |
| `src/pca/audit/` | The exploit corpus: 10 dishonest solutions that must score zero, plus one measured residual |
| `src/pca/model/` | Ollama and llama.cpp client; FIM format asserted per model |
| `src/pca/context/` | tree-sitter spans for a failure, packed into a token budget |
| `src/pca/agent/` | The repair loop, the span-edit format, the container bridge, and promotion — the only writer to your repository |
| `src/pca/eval/` | Answer extraction and pass@k. Carried over from ULTRON |
| `docs/design/` | The model-independent design, adopted 2026-11-27 |
| `src/pca/eval/` | Phase 3: the labelled-set harvester, context recall, the oracle model, the results store; phase 4: site and candidate recall |
| `src/pca/index/` | Phase 4.1: the project index — symbols, call edges and full-text search in SQLite, incremental |
| `src/pca/check/` | Phase 4.3: static checks, the tamper guard, flaky detection, new-test validation |
| `src/pca/gateway/` | Phase 4.4: answer cache, usage ledger, secret redaction for any non-local backend |
| `src/pca/intent/` | Phase 4.5: requirement → typed frame → candidate code → pick, with a glossary (types are a draft, R1) |
| `src/pca/plan/` | Phase 4.6: the fix planner, the task graph and a resumable runner with a journal |
| `src/pca/pure/` | Phase 4.7: edits that need no model — a project-wide rename that refuses when unsure |
| `src/pca/complete/` | Phase 4.8: fill-in-the-middle, quiet when unsure |
| `data/labelled/` | Validated items from real repositories' bug-fix history, with source and licence |
| `results/` | One record per step: what was measured, what broke, what is still unknown; `results/store/` holds every measurement |
| `CLAUDE.md` | What the two machines are, what fits on them, and what not to suggest |
| `PLAN.md` | The phased build, with hours |
| `DECISIONS.md` | What is still open, and what each one blocks |
| `docker/` | The Linux container the sandbox is audited in |
| `LICENSE` · `NOTICE` | Apache-2.0, verbatim; attribution in `NOTICE` |

Run it from the checkout, no install needed:

```bash
scripts/pca --help
```

Measure it, with no model (phase 3):

```bash
scripts/pca eval recall
```

```bash
scripts/pca eval oracle
```

```bash
scripts/pca eval report
```

`recall` asks whether the context shows the lines a real fix changes; `oracle` runs the real loop
with a model that is right whenever it can see the code, so anything it does not fix is PCA's
fault; `report` rebuilds `results/phase3-report.md` from the results store. The labelled set they
read is built by `pca eval harvest` from a repository's own bug-fix history. Phase 4 adds
`pca eval sites` (does the plan name every place the fix changed?), `pca eval candidates` (does a
search with the requirement's words find that code?), `pca eval runner` (tasks per hour, and work
lost after real kills), `pca eval fim` (blanked `return` expressions: exact, wrong or quiet),
`pca eval selection` (would running only the tests covering a patch's lines have missed a broken
test?), `pca eval intent` (does the requirement text resolve to the code the fix changed?) and
`pca eval pure` (do pure-code renames leave the project's real suite unchanged?). Phase 5 adds
`pca eval aider-map` (Aider's repo map against PCA's context at the same budget, no model) and
`pca eval leaderboard` (writes `results/leaderboard.md` from the board's runs), and
`pca eval rivals` (PCA, goose, OpenCode and Cline on the same items and the same local model; each
rival in a container whose only way out is a logging proxy to the model, every patch scored by the
same check, and refused on battery power).

`pca fix` runs the loop and, only when the loop is exhausted, a 3-node plan in `RUN/plan` (the
folder to promote when the plan fixed it); `--plan-nodes 0` runs the plain loop alone;
`--ladder <bigger>,<biggest>` tries bigger models in turn, only after `--model` spent every attempt
(each rung in `RUN/rung-<n>-<model>`). New behaviour
arrives as an opt-in feature, measured against the default before it becomes one (`--feature NAME`,
recorded with every result): `multi-node` runs the fix as a 6-node plan alone; `static-check`
refuses a patch that cannot run before the container is paid for; `zoom-signatures` lists the
helpers the context had no room for; `advertise-create` tells the model it may create a file.
results/13-16 have each one's numbers.

The engine, one command per layer, each `--json`, none writing to your repository:

```bash
scripts/pca index --repo ~/code/calc --search "total price"
```

```bash
scripts/pca plan tests/test_calc.py::test_total --repo ~/code/calc
```

```bash
scripts/pca explain "sum the prices of the items" --repo ~/code/calc --offline
```

```bash
scripts/pca rename total grand_total --repo ~/code/calc
```

```bash
scripts/pca do "Rename total to grand_total" --repo ~/code/calc
```

```bash
scripts/pca plan tests/test_calc.py::test_total --repo ~/code/calc --save
```

```bash
scripts/pca call '{"command": "check", "files": ["pkg/calc.py"], "repo": "/path/to/calc"}'
```

`plan` shows the task graph for approval and runs nothing (`--save` keeps it in a run folder, and
`pca run-plan RUN` runs it once you have read it); `do` turns a plain-English request into a plan from
its type's template and, with `--run`, carries out its pure-code steps with no model tokens; `rename`
prints a diff; `complete FILE LINE COL` asks a fill-in-the-middle model, finishes the line and stays
quiet when unsure (`--block` for more); `call` takes any command as one JSON object, so a tool can
drive PCA without parsing flags. `--model anthropic:<id>` or `openai:<id>` puts an API backend behind
the same loop; its prompts are redacted before they leave the machine.

Run the gates:

```bash
.venv/bin/python scripts/check_env.py
```

```bash
.venv/bin/python -m pytest -q
```

```bash
./scripts/run-in-container.sh
```

The first reports how many checks it ran and fails below the number of tests it requires
collected. The second runs everything on macOS, where the tests that need Linux skip. The third
runs the boundary suites inside Linux and requires an **exact count with nothing skipped** — a
skip in there means a test the container exists to make possible did not happen. The counts live
in the scripts, which assert them, not in this file.

ULTRON, the post-training curriculum this borrows its sandbox from, is parked as-is at
`../ULTRON` and is not a dependency.
