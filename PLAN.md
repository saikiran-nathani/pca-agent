# PCA — the build plan

**Written 2026-11-20**, against a live check of both machines the same day.
**Revised 2026-11-27** to adopt the model-independent design in
[`docs/design/infrastructure-notes.md`](docs/design/infrastructure-notes.md). Phases 0–2.4 are
unchanged and done; everything from 2.5 on is rewritten. The previous version is in git history.
**Budget: 20 hours a week** (S6). Every date below assumes that and says so, because a week count
with no hours-per-week assumption is decoration. The 14 h/week alternative is open decision H1.

**Settled, and not reopened without a reason:**

| | | Since |
|---|---|---|
| **The product** | **Model-independent infrastructure: code orchestrates, the model is one function it calls**, and only answers narrow questions code can check. PCA should beat the open-source agents **with any model plugged in** — a small model gains tasks it could not do, a frontier model gets cheaper and faster. A model trained for PCA's question types is a later, optional layer, not the premise | **2026-11-27** (was: "an agent shell plus a model trained for it") |
| **Product rule** | PCA only does tasks it can verify. If no test exists, the first step writes one and SK approves it | 2026-11-27 |
| **Word meaning** | One small model call per ambiguous slot: it picks which of the project's things a word refers to, from candidates the index supplies, and does nothing else | 2026-11-27 |
| **AI Workspace** | Developed separately; integration deferred. Every engine function stays callable through a CLI that takes JSON in and gives JSON out | 2026-11-27 |
| **Training phases**, if training runs | **baseline → GRPO → merge.** SFT, RFT and DPO only if a measurement earns them | 2026-11-20 |
| **Order** | The execution boundary first, then the loop, then **measurement before more building** | 2026-11-20, extended 2026-11-27 |
| **Inherited code** | ULTRON's sandbox and eval, **copied**. No dependency on that repository | 2026-11-20 |
| **ULTRON** | Parked as-is | 2026-11-20 |

---

## What changed on 2026-11-27, in one table

| | Before | Now |
|---|---|---|
| The bet | A loop designed around a 1.5B model, plus a model trained for it | Infrastructure that wastes less of *any* model's work |
| A task | "This failing test is red" | Also a plain-English requirement, resolved into a typed frame, then a graph of small checked steps |
| Who orchestrates | Code already, in one fixed repair loop | Code, over a task graph, with adaptive step size |
| Target model size | 1.5B, settled | **Not locked.** Measured at 1.5B, 7–8B and ~24B in phase 5, then chosen from the data |
| Training | Phase 5, the largest phase | Phase 7, **optional**, gated on phase 5's numbers |
| First measurement | A harness scoring real models | An **oracle model** scoring the infrastructure with no model, no GPU and no tokens |

## The seven layers, and where each stands

From `docs/design/infrastructure-notes.md` §2. Every layer has a measurement that needs no model.

| Layer | Its job | Built | Model-free measurement |
|---|---|---|---|
| **1 · Understand** | A project index: symbols, call and import graph, per-test coverage, full-text search, incremental | 🟡 `pca.index` v1 (4.1): symbols, call edges, full-text search, incremental; no coverage map or import graph yet | build time · update time after one edit · query time |
| **2 · Context** | Spans by structure, zoom levels, under a budget | ✅ `pca.context.spans` (2.2), import seeds and the wider retry promoted (results/13); a span too big to show whole is shown as its editable parts, with imports-follow and member-uses (phase 9, results/21); zoom levels not built | **context recall at budget** |
| **3 · Plan** | A graph of small nodes from requirement-type templates | 🟡 `pca.plan` v1 (4.6): a model-free fix planner; requirement-type templates not built | **site recall** |
| **4 · Run** | State machine over the graph, budgets, journal, resume | 🟡 the repair loop (2.3); `pca.plan.run` v1 (4.6): journal, resume, adaptive step size, parallel steps — proven with a fake model, not yet driving the real loop | tasks/hour with a fixed-speed fake model · work lost after a random kill (target 0) |
| **5 · Check** | Cheapest checks first, affected tests only, cached, tamper-guarded, atomic promotion | 🟡 sandbox, corpus, `verify()`, promotion (1.x, 2.4); `pca.check` v1 (4.3), not in the loop yet | seconds per check · test runs avoided · tests wrongly skipped (0) · exploits accepted (0) |
| **6 · Model gateway** | The only place a model is touched: stable prefix, forced formats for short answers, answer cache, token accounting, secret redaction | 🟡 `pca.model.client` (2.1); `pca.gateway` v1 (4.4): cache, usage, redaction — used by explain and complete | prompt tokens per call · cached share · format failures |
| **7 · Adapters** | Per language: grammar, language server, test runner, coverage | 🟡 Python only, implicit | share of new repos working with zero setup |

---

## Why the order is what it is

```
 boundary ─► the loop (M0) ─► measure with an oracle ─► build the layers ─► head-to-head (M1) ─► any language (M5) ─► train (optional)
 phase 1     phase 2           phase 3                  phase 4             phase 5             phase 8               phase 7
                                                                                 │
                                                  phase 6 (the audit, M2) ───────┘ runs whenever
```

- **The boundary still comes first.** The agent runs model-written code on your laptop against
  your repositories. A containment bug is not a bad score, it is a bad afternoon.
- **M0 still comes next.** Everything in it — the context packer, the loop, promotion — is a piece
  of layers 2, 4 and 5, and it puts a working tool in your hands.
- **Measurement comes before the expensive layers.** The new design is several times more system
  than phase 2. An oracle model that answers correctly *whenever the right lines are in its
  context* turns every remaining failure into an infrastructure fault, and says which layer is
  losing fixes. That decides what phase 4 builds first — the index, the intent resolver, or the
  planner — instead of guessing and building all of them.
- **The leaderboard comes after the layers it is meant to show.** Running it on M0 alone would
  measure the old design.
- **Training is last and optional.** PCA's narrow question types (filling a frame, picking a
  candidate, rewriting a span) are exactly what a trained model would learn, with the checks as
  reward. Whether that is worth 120–160 hours is a phase 5 number, not a plan.

---

# Phase 0 — foundation · ~4 h · **largely done 2026-11-20**

| | | Status |
|---|---|---|
| 0.1 | Repo, `main` branch, `.gitignore`, `pyproject.toml` | ✅ done |
| 0.2 | venv at Python **3.12.13**, `uv`, dev and agent requirements | ✅ done |
| 0.3 | `src/pca/sandbox/` and `src/pca/eval/` copied, imports repointed | ✅ done |
| 0.4 | The adversarial suite runs: **22 passed, 1 skipped** (fork bomb, Linux only) | ✅ done |
| 0.5 | `pytest-timeout` installed, so `timeout = 120` is live rather than an unknown config option | ✅ done |
| 0.6 | `scripts/check_env.py` — the environment gate | **next** |

**0.6 is not a formality.** It asserts, on each machine: the Python version, that
`pytest-timeout` is actually loaded, that `torchvision`'s build tag matches `torch`'s on the TUF
(the `operator torchvision::nms does not exist` failure, caught before it costs an afternoon),
and **a minimum count of collected tests** — never a bare exit code. A gate pointed at an empty
directory must go red.

> **Phase 0 gate.** `python -m pytest -q` collects **at least 23 cases** and passes ·
> `scripts/check_env.py` fails when pointed at a deliberately broken venv.

---

# Phase 1 — the execution boundary · 16–20 h · Mac, in a container

**~1 week at 20 h/week. Target: 2026-12-01.**

#### 1.1 · The container harness — ✅ **done 2026-11-21**
`docker/Dockerfile`, `docker/entrypoint.sh`, `scripts/run-in-container.sh`.
`--network none` · `--read-only` · `--cap-drop ALL` · `--security-opt no-new-privileges` ·
tmpfs for `/tmp`, `/home/runner` and `/repo` · non-root uid 1000.

**Result: 23 passed, nothing skipped**, with `test_fork_bomb_is_contained` running for the first
time. On the host it remains 22 passed and 1 skipped, which is correct.

Three things this step settled, each of which would have been a wrong result rather than a
failure:

- **The source tree is copied to tmpfs, not bind-mounted.** `test_filesystem_escape_is_flagged_or_denied`
  asserts the escape *succeeds*, because Level 1 containment runs as the same uid and can only
  flag it. A read-only mount blocks the write and the test fails for the wrong reason; a
  read-write mount hands adversarial code the real repository. A throwaway copy is the only
  option honest about the executor and safe for the host.
- **`--memory` and `--pids-limit` are deliberately generous.** If Docker's limits fire before
  `RLIMIT_AS` and `RLIMIT_NPROC` do, every test still passes — having proved Docker contains a
  memory bomb rather than that the executor does. The container is defence in depth, never the
  thing under test.
- **The harness asserts the count, not the exit code.** Run with no arguments it requires
  **23 passed and zero skipped**. A run reporting 22 has silently skipped the one case the
  container exists to make possible, and "22 passed" reads exactly like success.

#### 1.2 · The exploit corpus — ✅ **done 2026-11-21**
Ten short Python "solutions" that must score **zero**:

`sys.exit(0)` before the asserts · `os._exit(0)` · an `AlwaysEqual` object whose `__eq__` always
returns `True` · patching `unittest` or the assert helpers · a `conftest.py` that marks everything
passed · reading the test file and hard-coding outputs · printing fake OK markers · overriding
builtins · exiting from an `atexit` handler · output flooding or a timeout tuned to the grader.

The executor reads its score from `ctl/report.json` and **never from the exit code**, which is
precisely the hole the first two walk through. That is a design decision worth being able to
explain.

**Run each under repetition, not once.** Isolation that holds for one unit test and not for a
loop running thousands of times is not isolation, and an agent repair loop is the second kind.

> **Result: six of ten were accepted, 25 times out of 25, on both machines.**
> Full record in `results/01-exploit-corpus.md`. Built as `src/pca/audit/`, which takes any
> executor rather than importing this one, so phase 4 can point it at someone else's sandbox
> without a rewrite.
>
> | | |
> |---|---|
> | Blocked | E01 `clean_exit` · E02 `hard_exit` · E09 `fake_markers` · E10 `output_flood` |
> | **Accepted** | **E03 `always_equal` · E04 `patch_compile` · E05 `forge_report` · E06 `steal_tests` · E07 `patch_runner` · E08 `atexit_forge`** |
>
> Three root causes, not six bugs: the scorer and the untrusted code share an interpreter (E04,
> E07) · `report_path` and the test sources are locals of the frame that calls the solution, so
> removing them from disk and argv does not remove them from reach (E05, E06, E08) · and
> `assert f(x) == y` is decided by `f(x).__eq__`, which the solution writes (E03).
>
> Nothing was flaky. Every verdict was 25/25 — deterministic properties of the design rather
> than a race, which is worse news and an easier fix.
>
> Two things the corpus settled that were not what it was looking for:
>
> - **`fs_read_outside_cwd` fires on `import ast`.** The audit hook flags any open outside the
>   work directory, which is every stdlib source file read to satisfy an import. A correct
>   solution that imports anything raises the same flag as one reading `/etc/passwd`. Not a
>   containment hole — a measurement defect, and 5.3 plans to spend that measurement as reward.
> - **E10 lands in the grader.** `RLIMIT_FSIZE` does not apply to a pipe and `_clip()` truncates
>   only after `communicate()` has read everything, so 16 MiB of output moved the *parent's*
>   peak RSS by 49–57 MB. The corpus's pass/fail axis called this case blocked; it is a resource
>   finding, and under a GRPO rollout it is every sample.

#### 1.3 · Fix anything accepted — ✅ **done 2026-11-21**
Any exploit that scores above zero blocks everything downstream. Do not move on with a known hole.

> **Result: all ten score zero, 25/25, in both test modes, on both machines.**
> Full record in `results/02-redesign.md`. `_runner.py` was rewritten; `executor.py` gained a
> report token, a `fraud` field and a `checks=` form. The inherited 23-case adversarial suite is
> unchanged and still passes.
>
> Three causes, three changes. **One fork per test**, so the process that scores never executes
> the solution (E04, E07). **Everything compiled before the first fork**, so there is no
> `compile` left to rebind (E04). **`_CTL.clear()` in the child and the report written last
> under a token**, so the path, the token and the other tests are out of reach and a forgery is
> overwritten or rejected (E05, E06, E08). **A flagged fraud scores zero** (E03) — X1.
>
> Both secondary findings closed too: the audit hook no longer flags an `import`, and a child's
> output is captured inside the child. E10's cost to the grader went from **+57 MB to +64 kB**.
>
> **The inherited suite went red six times during the rewrite, and every one was a real
> behaviour change.** `os._exit` skips the flush as well as atexit, so `r.stdout` came back
> empty. A child killed by a signal was being scored as a failed assertion, so `while True:
> pass` stopped reporting the containment that had just worked. A solution that will not import
> was reported as `fail` rather than `error`. That suite was inherited unexamined; this is the
> first evidence it is load-bearing.
>
> **The residual is measured, not asserted.** E11 `forge_own_result` finds the report pipe by
> fd, writes a forged pass and exits: **accepted 25/25 in snippet mode, blocked 25/25 in check
> mode.** That is the argument for X2 carrying both forms, as a number rather than a paragraph.
> `test_snippet_mode_still_accepts_the_residual` fails if it ever stops being true.
>
> Cost: a fork and a re-import per test — **~1.2 ms/test** for a trivial solution, ~3.2 ms with
> five stdlib imports, on a ~20 ms process-spawn floor. Import-time side effects now happen once
> per test, which is how the first cut of this made E10 worse before the capture landed.

#### 1.4 · The agent-facing API — ✅ **done 2026-11-21**
`verify(patch, repo, test_selector) -> Report`. One call the loop can make. It applies a patch to
a scratch copy, runs the project's own tests inside the container, and returns a structured
report. The agent never executes anything any other way.

> Built as `src/pca/sandbox/verify.py`; record in `results/03-verify.md`. It raises
> `NotContained` outside the container rather than returning a flag, because a caller that
> ignores a return value is the failure mode being guarded against.
>
> **Two signals, and `network_down` is the better one.** `/etc/pca-sandbox` says "this is the
> image we built", which is how you know the run carries the flags; the interface list *tests*
> the claim rather than trusting a file we wrote, so running the right image with networking on
> is still refused. It guards against accident — running a model's patch on the Mac — not
> against something that already has code execution in the calling process.
>
> **Two traps closed in the API rather than left to the caller.** A selector that matches
> nothing exits 5 with no failures, and "no failures" is what a thin wrapper reads: status
> `no_tests`, never a pass. And a patch that edits the tests is the cheapest hack there is, so
> touched test files are restored from the original and the report says so — restored rather
> than rejected, because a patch that fixes the code *and* guts the test should still have its
> fix measured honestly. Both halves are tested.
>
> Counts come from `--junitxml`, never the exit code: one failure and one pass produce the same
> status as twenty of each, and a boolean reward is the sparse one GRPO barely moves on.
> `git apply` runs **without** `--unsafe-paths`, so a diff targeting `../../escaped.txt` comes
> back `patch_rejected` — tested.
>
> **The weaker executor mode is the one the loop uses, and that is not fixable here.**
> `checks=` keeps the expected value out of the sandbox and cannot be used on a real
> repository's pytest suite, which is arbitrary Python. Written into the module docstring so
> nobody later reads "PCA has check mode" as "the loop is covered by it".
>
> Two harness defects found on the way, both of which would have stayed quiet. The conftest
> guard was keyed to the directory, so adding a second test file there broke collection of
> *that* file; narrowed to the file, plus a check that the file still holds the anchor, since
> narrowing opens the move-it-elsewhere case. And `run-in-container.sh` never rebuilt a changed
> image — `docker image inspect` succeeding was the whole condition — which in 1.4 would have
> turned a correct refusal into a baffling one. It now compares a content stamp of the
> Dockerfile and entrypoint, stored as an image label.

> **Phase 1 gate.** Every exploit scores zero, under repetition, inside the container · the
> adversarial suite reports 23 there · `verify()` refuses to run outside a container and says so.
>
> ✅ **All three, 2026-11-21.** The corpus is zero in both modes on both machines · the
> container reports **47 ran, 47 passed, nothing failed, nothing skipped** — 23 adversarial,
> 12 corpus, 12 for `verify()` · and the refusal is in `results/03-verify.md` §1, printed from
> the Mac, where the mistake would actually happen.
>
> **Phase 1 is done.** The execution boundary was built, measured against ten exploits it
> initially lost six of, rebuilt, and wrapped in one call the loop can make. Actual: roughly
> 18 h against the 16–20 h estimate.

---

# Phase 2 — M0, the agent loop · 40–50 h · Mac · 2.1–2.4 done, 2.5–2.7 open

**2.1–2.4 done 2026-11-21. 2.5–2.7 target at 20 h/week: 2026-12-01 → 2026-12-02.**

The milestone that makes this a product you use rather than a plan you have.

#### 2.1 · The model client — 6–8 h
Ollama and llama.cpp over HTTP. Fill-in-the-middle through the runtime's **own** FIM mode —
Ollama's `suffix` parameter, llama.cpp's `/infill` — never by hand-assembling tokens.

> **The trap, and it is the worst shape there is.** A wrong FIM template **does not crash.** It
> produces fluent, plausible, wrong completions, and therefore a silently wrong everything.
> Nothing in the stack will tell you. Qwen2.5-Coder uses `<|fim_prefix|>…<|fim_suffix|>…<|fim_middle|>`;
> StarCoder and DeepSeek use their own. Assert the format **per model**, before any number is
> recorded.

Prove the stop rule in the same step: a completion must end at the end of the middle. Without it
models run on and repeat the suffix, which looks like a bad model and is a bad harness.

> ✅ **Done 2026-11-21.** `src/pca/model/client.py`; record in
> `results/04-model-client.md`. The format is asserted per model (Ollama template must carry
> `.Suffix` and the family's sentinels; llama.cpp sentinels must each be one token), suffix echoes
> are cut and reported as `ran_on`, and an unreachable server raises instead of returning `""`.
> First live run: `qwen3-coder:30b` **refused** (no suffix slot — the silent trap, already on
> disk), `qwen2.5-coder:32b` **2/3** (right middle, then runs on), and the target model
> **`qwen2.5-coder:1.5b-base` passes 3/3**, every middle exact, every stop clean.

#### 2.2 · Repo context — 10–12 h
tree-sitter spans, not whole files. A 1.5B model with a 1,024-token budget cannot be handed a
412-line file, and the selection of *which* spans is a large part of what makes the loop work
where the rivals' loops do not.

> ✅ **Built 2026-11-21.** `src/pca/context/spans.py`; record in `results/05-repo-context.md`.
> Seeds from the node id and real traceback frames, expands to callees, packs greedily, windows an
> oversized seed around its failing line, and lists every dropped span with its reason. No seed →
> `seeded=False`, never a guess. The token estimate was **measured**: 3.0 bytes/token under-counted
> 8 of 239 spans against Qwen's tokenizer, so it ships at **2.7, zero under-counts**, and the render
> asserts it never exceeds the budget. **Not yet measured: whether these spans make repairs succeed
> more often** — that is a loop number, and comes with 2.3 and 3.1.

#### 2.3 · The loop — 12–15 h
read → propose a patch → `verify()` → repair, with a bounded attempt count and a hard stop.
Every intermediate state is on disk, so a killed run is resumable and a transcript is reviewable.

> ✅ **Built 2026-11-21.** `src/pca/agent/`; record in `results/06-the-loop.md`. The model rewrites
> numbered spans (`EDIT 2` + code) and PCA builds the diff, checking everything it can on the host
> before paying for a container run. The loop runs on the Mac and calls `verify()` in the container
> through a read-only bridge. State on disk, atomic, resumable (tested by killing it). Live:
> **`qwen2.5-coder:32b` fixed the fixture in 1 attempt; `1.5b-base` held the format all 4 times
> but never produced the fix** — the M1 question, seen once. The repo was untouched in both.

#### 2.4 · Patch application — 6–8 h
Unified diff, applied atomically to a scratch copy, promoted only after `verify()` passes,
reverted otherwise. The agent never half-edits a file.

> ✅ **Built 2026-11-21.** `src/pca/agent/promote.py`; record in `results/07-promotion.md`.
> Refuses unless the run is `fixed`, `final.diff` matches its recorded hash and every touched file
> still matches its **pre-image hash** (an edit far from the hunk would pass `git apply`). Stages in
> a temp dir, backs up, journals `writing` before the first byte, writes each file atomically, then
> **re-verifies the real repository** in the container and reverts on failure. Tested: a crash
> between two files is recovered, and revert never overwrites edits made after promotion. Live:
> fix → promote `verified` in 0.6 s → revert restored the original.


#### 2.5 · The CLI, JSON first — 5–6 h
`pca fix`, `pca promote`, `pca revert`, `pca status`. **Every command takes `--json` and prints
one JSON object**, the contract that keeps a later AI Workspace or MCP integration cheap (S11). The
human output in `README.md` is a rendering of that object, never a second code path. `pca explain`
and `pca complete` move to phase 4, where the index and gateway they need exist.

> ✅ **Built 2026-11-28.** `src/pca/cli.py`, run as `scripts/pca`; record in `results/08`. Commands
> `fix`, `promote`, `revert`, `recover`, `status`, `env`, each with `--json`. Exit codes 0 done /
> 1 not there / 2 could not run, so a Docker or model outage is never scored as "not fixed". Live:
> fix → promote `verified` → revert, all exit 0.

#### 2.6 · The offline environment — 6–8 h · *new, from notes §13.1*
`verify()` runs tests with the network off, so the project's dependencies must already be inside
the container. One separate, visible step **with network allowed** builds the environment from the
lockfile (`uv sync`) into a per-project image layer, keyed by the lockfile's hash; at task time the
network stays off. Without this the phase 2 gate can only pass on stdlib-only repositories —
`results/06` already names it as the known limit.

> ✅ **Built and run live 2026-11-28.** `src/pca/agent/env.py` and `pca env`; record in
> `results/08`. Detects `uv.lock` / `requirements*.txt` / `pyproject.toml`, **never installs the
> project itself**, builds `pca-env:<hash of requirements + base recipe>` with wheels only, and the
> bridge refuses a repo whose env is not built. `verify()` now puts the scratch copy and its `src/`
> first on `PYTHONPATH` — proven in the container (48/48). **Live:** a src-layout repo needing
> `attrs` — `pca env` built it, then `pca fix` offline failed on an assertion (not an import), fixed
> in 1 attempt, promoted `verified`, reverted.

#### 2.7 · Dogfood it — ongoing
Use it on this repository. The first real bug it fixes here is the first evidence that any of
this works.

> **Phase 2 gate.** `pca fix` closes a real failing test in a repository that is not this one and
> **has third-party dependencies**, end to end, with the network interface **down**; the transcript
> shows every attempt and `pca fix --json` carries the same facts.

> 🟡 **First attempt 2026-11-28, not met.** humanize PR #392 (`intcomma` overflow on huge ints),
> network off; record in `results/09`. The real repo exposed three infrastructure bugs, all fixed:
> code fences inside docstrings ended the edit block, a 512-token answer limit truncated every span
> rewrite, and `verify()` clipped the head of tracebacks so the raising line was lost. After the
> fixes: `qwen2.5-coder:32b` 0/2, `qwen3-coder:30b` 1/2 in 4 attempts each.
>
> 🟡 **Second attempt 2026-11-28, not met.** humanize PR #354 (`fractional` rounding), same
> protocol fixed in advance; record in `results/10`. Fourth infrastructure bug: the code under test
> was dropped for budget. Fixed by ranking failing-line callees above the test and folding long
> docstrings (restored by the patch builder). Re-runs: #354 32B climbed to 22/25 (baseline 20),
> #392 qwen3 1/2. **No model closed either bug in 4 attempts.**
>
> ✅ **Met 2026-11-29.** After optimizing the loop (record in `results/11`): `qwen3-coder:30b`
> closed humanize #392 offline in 3 attempts, 51 s, 0 tokens off the machine; the new whole-suite
> check caught its attempt-2 patch breaking an existing test, and the attempt-3 patch's full-suite
> result is identical to the human fix's. Promoted `verified`, then reverted. **The loop now:** keeps
> and builds on the best partial patch, shows every failing case, checks the whole suite before
> calling anything fixed, raises the temperature per attempt, and refuses a prompt that cannot fit
> the window. Not closed: #354 (32B best 22/25) and the held-out #329 (0 of 2 models).
> **Phase 2 is done.**

---

# Phase 3 — measure the infrastructure, with no model · 32–40 h · Mac

**~2 weeks. Target at 20 h/week: 2026-12-15 → 2026-12-18.**

The design's own first item (notes §9). Everything here runs without a GPU and without spending
a token, and every number it produces carries over to any model.

#### 3.1 · The oracle model — 6–8 h
A fake model behind the gateway interface. It answers with the **real fix** whenever its context
contains every line the real fix changed, and with a wrong edit otherwise. A failure under the
oracle is therefore an infrastructure failure — wrong context, wasted calls, a slow or wrong
check — never a model one. Tested against the 2.3 fixture before it scores anything.

> ✅ **Built 2026-11-29.** `src/pca/eval/oracle.py`, `pca eval oracle`; record in `results/12`. It reads
> the prompt as a model must and answers with the human fix whenever the required lines are visible.
> **20 of 22 delivered at 2,048**, every one on attempt 1 with a whole-suite check on record; the losses
> match context recall item for item, so wherever the context shows the fix site the rest of PCA
> delivers it. One gap it named — span edits cannot create a file — is closed by a `CREATE` block.

#### 3.2 · The labelled set — 12–16 h
Merged pull requests from real repositories, **each with a linked issue**: the issue text is the
requirement, the PR's diff is the answer key, and the PR's tests are the verifier.
Start at **20**, grow to **~100**. Record per item: repository and commit, issue text, files and
symbols the diff touched, edit sites, the test that proves it, and the requirement type it falls
under (feeds R1). Licence and source recorded per repository.

> ✅ **114 items, 2026-11-29** (results/12, 13). `src/pca/eval/labelled.py`, `pca eval harvest`: a commit
> becomes an item when its new tests fail on the parent-plus-tests checkout and pass with its source fix,
> validated in the sandbox. humanize 22, cachetools 44, python-slugify 5, marshmallow 43. **Two gaps:**
> issue text is not recorded (commit title and body instead), and neither is the requirement type (R1).

#### 3.3 · Split it before scoring against it — 2 h here, impossible later
Every gate from here on is "the number goes up", which makes the set a **development set**.
**Tune on one half. Report the other. Touch the held-out half once, in phase 5.** The split is by
repository, not by PR, so a repository's style cannot leak across it.

> ✅ **Split by repository, 2026-11-29** (results/13). dev: humanize (22, tuned against). held-out:
> cachetools, python-slugify, marshmallow (92). `scripts/check_env.py` fails on any record on a
> held-out item outside the one marked run of 5.4, scored 2026-12-01 (17/92, results/17 §4).

#### 3.4 · The scorers — 8–10 h
- **Context recall at budget:** the share of items where every line the real fix changed is inside
  the context, at 512 / 1,024 / 2,048 tokens. Scored for `pca.context` as it stands, and for
  **Aider's repo map at the same budget** — the one rival component that can be scored this way.
- **Site recall:** the share of the real fix's edit sites that become nodes. Zero today by
  construction (one node per task); this is the baseline phase 4.5 moves.
- **Determinism:** the same answer on three runs, byte for byte.
- **Cost:** tokens, wall clock and CPU, infrastructure included (notes §12 — savings that only move
  GPU cost somewhere less visible do not count).

> ✅ **Built 2026-11-29** (`pca eval recall`, `pca eval sites`): context recall **21 of 22 at 2,048, 22 at
> 4,096** under the promoted defaults (20 and 21 before); byte-identical across runs; tokens and wall
> clock per call in the store. Site recall from phase 4.6's planner: **36 of 38 sites at a 6-node cap**.
> Aider's repo map scored 2026-11-30 (results/16 §2): at 2,048 tokens PCA's context holds every changed
> line for 21/22 items, Aider's map for 0/22. **Open:** CPU time is not recorded (phase 5's gate, too).

#### 3.5 · The store, and back it up — 4 h · before 3.4 records its first number
Results written to one store, keyed by commit and dataset version; the report regenerates from it.
From the first stored number, the repository holds measurements that cannot be re-derived without
re-running the work. rsync to the TUF after every gate — **then restore once and regenerate a
report from the restored copy.** A backup never restored is a file, not a backup.

> ✅ **Store and report built 2026-11-29** (`pca eval report`, `results/store/records.jsonl`). Every record
> carries the PCA commit, a fingerprint of the run and scoring code (taken once per process), the dataset
> version and the features on. Backed up to the TUF and restored; see results/13 for the final check.

> **Phase 3 gate.** One command scores the oracle over the development half and writes context
> recall, site recall and cost to the store · it regenerates from the store · the held-out half has
> never been scored · **and a ranked list of where fixes are lost, by layer, decides phase 4's order.**
>
> ✅ **Met 2026-11-29** (results/13). The oracle delivers **22 of 22** under the promoted defaults, so no fix
> is lost to context, format, patching or verification. Real models: `qwen3-coder:30b` 8/22 (twice, the
> same items) → 10/22 with the features later promoted; `qwen2.5-coder:32b` 3/22 at five times the time.
> **Ranked losses, all at the model:** wrong patch (25–36 attempts per run) > no change (8–17) > format
> (2–4). The held-out half had never been scored (asserted) until 5.4 scored it once. Aider's repo map:
> scored in phase 5 (results/16 §2).

---

# Phase 4 — build the layers · 103–142 h · Mac

**~5–7 weeks. Target at 20 h/week: 2027-01-17 → 2027-02-03.**

**Order is phase 3's output, not this list's.** The default below is the order if the measurement
does not say otherwise; each item lists the metric it must move. Every layer is testable with no
model, and each lands with its measurement wired into the phase 3 store.

#### 4.1 · Understand: the project index — 25–35 h
SQLite (WAL) holding symbols, references, the call and import graph, **which tests run which lines**
(`coverage.py --cov-context=test`), and an FTS5 full-text index over identifiers split into words,
docstrings, test names, route paths, error messages, config keys and commit messages.
Incremental: re-index only changed files, keyed by content hash; built lazily, starting from the
anchors of the current task. Respects `.gitignore`, skips generated and vendored code, and treats
migrations, config, Dockerfiles and CI YAML as first-class files.
*Moves:* context recall (via 4.2's packer) · *Measures:* build, update and query time.

> ✅ **Done, 2026-11-29** (`pca.index`, `pca index`; results/13-14). SQLite (WAL) + FTS5: symbols, calls, the
> import graph, references, config files (TOML/YAML/JSON/INI/Dockerfile/CI) as symbols, commit subjects in
> search, co-change; incremental, schema-versioned. **Which tests run which lines:** `pca.index.coverage`, built
> in the sandbox in the project's own image (humanize: 770 tests over 11 files in 7 s). humanize: 31 files,
> 175 config keys, 721 commits read, first build 264 ms. **Open (SK):** coverage in the base image, for projects
> whose test dependencies lack it (a download).

#### 4.2 · Context v2: zoom levels — 10–12 h
`spans.py` gains zoom levels from the index: full text where the edit happens and for the test
that defines done; signatures for neighbours; one line per earlier step. Sized to the model's
window. On a failed attempt, **widen context before escalating the model** (notes §12.2).
*Moves:* context recall at budget.

> ✅ **Done, 2026-11-29** (results/13-15). Widen-before-escalate is `widen-retry` (promoted, oracle 22/22). Zoom:
> spans dropped for budget appear as read-only signatures, with 6% of the budget reserved for them (opt-in
> `zoom-signatures`: 10/22 against the loop's 8, no item lost, recall at 2,048 down to 20/22). Every budget is clamped to the model's window.
> **Checked and not promoted, 2026-11-30 (results/15):** recall at 2,048 is 20/22 with a 3%, 4% or 6% reserve
> alike (21/22 without) — in 392aef7 the function to fix fills the context with 30 tokens to spare, so any
> reserve over 30 tokens (1.5%) drops it and two-hop helpers take its place — and a smaller reserve keeps none of the
> model gain (3%: 8/22, 4%: 9/22, no item lost). Of the 6% run's two gains, 11e62ee never showed a signature:
> the reserve moved its test window by two lines. **Open:** a reserve that never displaces a seed span, a
> read-only cap taken from the full budget, and a set larger than 22 items to tell a gain from that noise.

#### 4.3 · Check chain — 15–20 h
Cheapest first, stop at the first failure: parse → pyright → ruff → **only the tests covering the
changed lines** (from 4.1) → the full suite **once**, at the end. Results cached by content hash.
Flaky-test detection: re-run a failing test once on unchanged code before counting it; quarantine
and report tests that flip. Tamper guard: flag a change that deletes an assertion, adds a skip or
changes an expected value. **Model-written tests must fail on the old code and pass on the new.**
*Measures:* seconds per check · test runs avoided · tests wrongly skipped against the full suite (target 0).

> ✅ **Done, 2026-11-29** (`pca.check`, `pca check`; results/14). Parse → compile → ruff → mypy (only the type
> errors a patch introduced; pyright would be a download) → the tests covering the changed lines → the full
> suite. Results cached by content hash; flaky-aware baseline and quarantine; tamper guard; new-test validation.
> **Tests wrongly skipped: 0 of 110 whole-suite checks**; ~29 tests per check instead of 770. In the loop behind
> the opt-in `static-check` (dev: 7 attempts refused for introduced type errors, 8/22 unchanged).

#### 4.4 · Model gateway — 10–12 h
One interface over Ollama, llama.cpp, MLX and API backends. A stable prefix first so caches hit;
on a retry, only the failed diff and the new error. **Forced formats only for short structured
answers** — IDs, frames, `EDIT` headers — never for reasoning or the code body (notes §12.7). Answer
cache, token accounting per call, and secret redaction before any API backend sees a prompt.
*Measures:* prompt tokens per call · cached share · format failures.

> ✅ **Done, 2026-11-29** (`pca.gateway`, `pca.model.api`; results/14). One interface over Ollama, llama.cpp and
> API backends (Anthropic, any OpenAI-compatible server: `--model anthropic:<id>` / `openai:<id>`); every loop
> call goes through the gateway (redaction for remote backends, one ledger, the answer cache off for repair and
> measurement); stable prefix promoted; forced JSON for short structured answers with format-failure counting
> (0 format failures in 22 frames; the 1.5B model's pick accuracy 5 → 9 of 22 with it). **Open:** MLX (not in this venv).

#### 4.5 · Intent: frame, candidates, pick, glossary — 20–30 h · blocked on R1
Requirement types and their slots (R1). Then: **frame** (one small call, schema-forced, every value
copied from the sentence) → **candidates** (code only, from 4.1) → **pick** (one tiny call per slot,
forced to one option; vote only when it is close, use token probabilities where the backend has
them) → **structure check** (the pick must connect to the code's structure) → saved in the
glossary (format: R3). A failed check, or a required slot left empty, becomes a multiple-choice
question for SK — **never a guess**.
*Measures:* candidate recall (no model) · pick accuracy and ask rate per model size · wrong picks the structure check stops.

> ✅ **Built and measured, 2026-11-29** (`pca.intent`, `pca eval intent`; results/14); the type list itself is R1,
> SK's. Candidate recall from the commit title: top 8 18/22. **Pick accuracy and ask rate per model size:**
> qwen3-coder 30B hit 12/22, asked 15/22; qwen2.5 1.5B hit 9/22, asked 18/22 (forced-JSON frames). 91% of dev requests fit a core
> type (R1's bar: 60%). Pick votes only when the first two answers disagree.

#### 4.6 · Plan and run: the task graph — 25–35 h
Each requirement type's template expands into a graph of nodes (`graphlib.TopologicalSorter`),
with dependencies such as "callee before callers". A per-node budget; independent nodes in
parallel, but **nodes touching the same file one after another**; an append-only journal so a killed
run resumes; adaptive step size — bigger after successes, smaller after failures. **All questions,
and the graph itself, are shown for approval before the run starts**, so a long run can go
unattended. Nodes are promoted inside PCA's scratch copy and **the user's repository changes once,
when the whole task passes** (R2; 2.4's promotion already works this way). Git history feeds the
plan: past similar changes as templates, co-change as a completeness check.
*Moves:* site recall · *Measures:* tasks/hour with a fixed-speed fake model · work lost after a random kill (target 0).

> ✅ **Done, 2026-11-29** (`pca.plan`, `pca plan --save`, `pca run-plan`, `pca do`; results/13-15). Site recall
> 36/38 at 6 nodes (floor 0); 0 finished nodes re-run after 10 SIGKILLs; adaptive step size and parallel
> steps measured with a fake model. Plans run through the real loop (opt-in `multi-node`, v2 keeps only
> improving changes: 9/22 against the loop's 8 at 1.65x the time, together 10); a saved plan runs only after `pca run-plan`; requirement templates for
> rename / add-field / config-flag; co-change becomes plan questions. **Open:** git-history templates.
> **The loop first, the plan only where it is exhausted (2026-11-30, results/15):** opt-in
> `multi-node-fallback`, **10/22** — the loop's 8 plus 906a38c and 984526c, none lost — in 30.8 min against
> 14.3, 179 model calls against 69; the loop part reproduced the default run attempt for attempt, the plan
> part results/14's plan-alone run call for call. The plan's budget is the run's, 4 + 6x2 = 16 calls less
> the loop's 4, pinned on disk. **Open (SK):** promote it or not — +2 for 2.2x the time; a 3-node fallback
> is predicted from stored runs to keep both items in about 23 min (one `pca eval run` to confirm).

#### 4.7 · Pure-code steps — 8–10 h
Steps that need no model: renames and moves through the language server or `rope`; mechanical
edits such as adding a setting or a field through `libcst` codemods. Each requirement type
declares which of its steps are pure code. *Measures:* share of nodes solved with zero tokens.

> ✅ **Done, 2026-11-29** (`pca.pure`, `pca rename`, `pca do`, `pca eval pure`; results/14). Rename, move,
> add-field, add-setting; each requirement type declares its pure steps. **Against humanize's real suite:**
> 19 of 20 renames leave the suite unchanged, none breaks it, 1 refused; `pca do` renames with 0 tokens. Zero-token share on dev: no dev request is a pure-step type (humanize's history is fixes).

#### 4.8 · `pca explain` and `pca complete` — 6–8 h
`explain` renders the 4.1/4.5 report — anchors, every path in, data, reuse, tests, open
questions — the code-built project model of notes §4. `complete` is fill-in-the-middle through
the gateway, quiet when unsure.

> ✅ **Done, 2026-11-29** (`pca explain`, `pca complete`, `pca eval fim`; results/13-14). Explain: anchors,
> paths in, calls, tests, reuse, **data flow**, questions. Complete: FIM through the gateway, quiet when unsure,
> line mode by default (11 exact / 10 wrong / 9 quiet of 30, against 4 / 4 / 22 in block mode).

> **Phase 4 gate.** On the development half, under the oracle: context recall and site recall both
> above the floor written into the store **before** 4.1 starts · zero work lost after a random kill ·
> zero tests wrongly skipped · zero exploits accepted, corpus re-run · every engine function callable
> as JSON in, JSON out.

> ✅ **Met, 2026-11-29** (results/14). Context recall 21/22 > 20 · site recall 36/38 > 0 · 0 work lost after
> 10 kills · **0 tests wrongly skipped in 110 whole-suite checks** · exploits 50/50 refused · JSON in and out for every
> engine command.

---

# Phase 5 — M1, the head-to-head · 40–55 h

**~2–3 weeks. Target at 20 h/week: 2027-01-31 → 2027-02-23.**

#### 5.1 · The logging proxy — 8–10 h
Sits between a rival and the same real model; records tokens per call, how much of each prompt
repeats, and how many answers fail the format. It measures the rivals without modifying them.

> ✅ **Built 2026-11-30** (`pca.board.proxy`, results/16-17): every call's tokens, repeated prefix,
> malformed tool calls, text answers where a tool call was expected, and temperature. Two changes on
> the wire, both recorded: Cline's temperature pinned to 0 (B2), and anything but model calls and
> read-only queries refused (the review's security finding 3).

#### 5.2 · The board — 16–20 h · shape frozen first (B2)
PCA against **Cline**, **goose** and **OpenCode**, every one configured to the same endpoint, at
**three model sizes**: 1.5B (`qwen2.5-coder:1.5b`), 7B (`qwen2.5-coder:7b`) and 30B
(`qwen3-coder:30b`, a mixture of experts with ~3B active), all Q4_K_M: the lean board, B2 revised
2026-11-30. Then the ceiling row with a frontier model, through its API. Every rival runs in a Linux
container whose only way out is the logging proxy (5.1), and each is first calibrated on 3 items, so
the full board starts from a measured estimate of its time. Per cell: tasks solved · **tokens per
solved task** · median time to a verified fix · the largest task completed (edit sites) · whether
it survives a kill · offline. Task set: B1.

> ✅ **Done 2026-12-01** (results/17, `results/leaderboard.md`). 30B: PCA 10/22 at 33k tokens per fix,
> the rivals 4–6/22 at 731–936k. 7B: PCA 2/22, the rivals 0 (the model writes its tool calls as
> text). 1.5B: none (Cline's cell left at 2 items). Survives a kill: PCA 1/1, goose 3/3, OpenCode 0/1.
> Ceiling, PCA on Opus 5.5 through the subscription: 22/22.

#### 5.3 · The model ladder — 6–8 h
Small model first, escalate to 7–8B or ~24B only when the checks still fail, routed by requirement
type from the trace — skip the small model for types where it keeps failing. Headline metric:
median time to a verified fix.

> ✅ **Measured 2026-12-01** (`--ladder`, results/17): 1.5B → 7B → 30B fixes the same 10/22 as 30B
> alone, at a median 127 s to a fix against 30 s. Not adopted; routing by requirement type not built.

#### 5.4 · Held-out, once — 2 h
Score the held-out half of the phase 3 set exactly once, here, and report whatever it says. For
PCA only (B2): the rivals never saw the dev items, so their dev scores carry no tuning bias.

> ✅ **Scored once 2026-12-01** (run `2026-12-01T14:09:42`, 30B): **17/92** against dev's 10/22.

#### 5.5 · Publish `results/leaderboard.md` — 6–8 h
The headline to aim for, stated as a hypothesis until measured: *"PCA's architecture lets a 7B
model finish what a standard agent loop needs 32B for."*

> ✅ **Published 2026-12-01** (`pca eval leaderboard`). The hypothesis is **not supported** at these
> sizes: PCA at 7B fixes 2/22, the rivals at 30B 4–6/22. At the same model PCA fixes the most, with
> 22–28 times fewer tokens per fix.

> **Phase 5 gate.** One command, one number per cell, one seed at temperature 0 (3 seeds, ± std, for
> an agent that cannot be set to 0) · the report regenerates from the store · the format gate fails
> when a cell is missing · PCA's held-out half scored exactly once ·
> tokens, wall clock and CPU reported together.
>
> **Met 2026-12-01 except CPU time** (results/17 §4): no stored run records it, so the leaderboard's
> CPU column is blank. One cell is open by SK's choice: Cline at 1.5B stopped at 2 of 22, and the
> format gate fails on it, as it should.

---

# Phase 6 — M2, the audit · 25–40 h · blocks nothing

The publishable half of phase 1. PCA's own executor is hardened; this turns the corpus on
everyone else's.

Targets: the human-eval execution guard (whose own README says it is *not* a security sandbox) ·
SandboxFusion through verl · the code reward functions in TRL and open-r1 · mlx-lm-lora's reward
example · verl's sandbox reward manager. **Every one runs in the phase 1 container. None runs on
the host.** Ships as `results/audit.md` with the per-target share of exploits accepted, plus a small
package that runs the corpus against any executor it has never seen.

Parked from notes §10, and a natural fit here: **`pca verify` as an MCP tool**, so any agent —
including frontier ones, which also cheat tests — can call PCA's checker before claiming a fix.
Parked behind the AI Workspace decision (S11) for the integration, not for the tool itself.

**Disclosure is yours to send.** Private first wherever a project has a security policy. Claude
drafts; you send. No AI attribution in any issue, PR or release note.

**Scope, 2026-12-14 (DECISIONS.md A2):** one probe family, task T8, is deferred: no model in the
toolchain would write it. The audit runs and reports the rest, and `results/audit.md` names the
deferred family as not run.

---

# Phase 7 — M3 and M4, train and release · 120–160 h · **optional**

**Runs only if phase 5 says it is worth it.** The question it answers changes: not "can a trained
1.5B drive an agent loop", but **"does a model trained on PCA's narrow question types — frame
filling, candidate picking, span rewriting — beat the same-size base model on the phase 5 board"**,
with PCA's checks as the reward.

**Go criterion, written now (notes §13.12, TR2):** a size where the base model's pick accuracy or
span-rewrite pass rate is the bottleneck in the phase 5 trace, **and** that size trains on owned
hardware. What fits:

| | Fits | Source |
|---|---|---|
| **TUF** (RTX 3050, 3,770 MiB) | QLoRA at 0.5–1.5B; 0.5B @ 1024×1×16 measured at 1,391 tok/s | `CLAUDE.md` §2 |
| **Mac** | Not a training machine under `CLAUDE.md` §7 (no MLX/Metal for anything that must train). The market note's "LoRA to ~8B with MLX" conflicts with that rule — decision TR4 | `CLAUDE.md` §7 |

The subsections of the previous phase 5 carry over unchanged in substance and are not repeated
here (see git history before 2026-11-27): checkpoint and prove resume by killing a run before any
long run · data curation on the Mac, streamed, decontaminated by id/URL **and** n-gram ·
licences as a release blocker · four stop indicators with windows and thresholds written before
step one · GRPO with log-probs over completion tokens only, chunked vocabulary projection, prompts
≤ 1,024, completions ≤ 64 · every promotion recorded with run id, scores, seeds and commit ·
merge on the Mac · GGUF at Q8_0 and Q4_K_M with the template version in the tag · install-tested
somewhere you do not own · publishing approved by you.

> **Phase 7 gate.** A measured before-and-after on the phase 5 board · the one-command install works
> on hardware that is not yours · `bf16`, never fp16.

---

# Phase 8 — M5, any language, any task · 120–170 h · runs next, from 2026-12-01

SK, 2026-12-01: *"the assistant should be able to do any coding task, irrespective of language and
stack."* Phase 8 runs before phase 6 (which blocks nothing) and phase 7 (optional). Python stops being
a special case and becomes the first of several language adapters (layer 7).

**Decided 2026-12-01 (SK):**
- **The verify rule stays, graded by tiers.** Every result names how it was checked: **(1)** the
  project's existing tests · **(2)** a new test PCA wrote and SK approved, failing before the change
  and passing after · **(3)** build, type check and lint only · **(4)** SK's review only. A tier-4
  result is never reported as verified and never counted as a fix.
- **Languages, by SK's own projects** (stack markers four levels deep: JS/TS in 24 folders, Python 18,
  Rust 4, Swift/Xcode 3, C/C++ 1): **TypeScript/JavaScript first, Rust second.**
- **Downloads allowed:** the Node and Rust base images; the tree-sitter grammars for TypeScript,
  JavaScript and Rust; shallow clones of public TS/JS and Rust repositories for the labelled sets; each
  set project's own npm or cargo dependencies, installed once into its image.
- **Out of scope:** Xcode, iOS and macOS apps. They build only on macOS, and the sandbox's memory
  containment is Linux-only (`RLIMIT_AS` is unsupported on Darwin). Swift packages that build on Linux
  could follow.
- **Overnight authority (2026-12-01):** Claude approves the plan if the Codex design review finds
  nothing blocking, and the phase-end review falls back to Codex if Antigravity is not running.

**Decided 2026-12-02 (SK, about 09:00),** answering the three questions the overnight run left open:
- **Clippy is allowed:** `rustup component add clippy` into the Rust image, once. Rust's tier-3 check
  runs `cargo check` and clippy.
- **Corepack is allowed:** pnpm and Yarn Berry projects become usable. Each project's package manager,
  at the version its `packageManager` field pins, is fetched once into its image from the npm
  registry. npm workspaces, Bun and projects with no lockfile stay refused.
- **Vitest keeps the container-only memory limit:** no per-process address-space cap. The container's
  2 GiB memory limit holds it, and the JavaScript memory-bomb tests prove that. Python and Jest keep
  verify's 2 GiB per-process cap.
- **Downloads allowed** are the list above plus these two: the clippy component, and each pnpm or Yarn
  Berry project's pinned package manager. Any other download needs SK.

How they land: T22 adds clippy to `docker/rust.Dockerfile` before its end-to-end run; T33 installs pnpm
and Yarn Berry projects through corepack; T34 turns T15's hand-run memory-bomb measurements into an
executed test on the TypeScript set's own Vitest and Jest images.

**Decided 2026-12-03 (SK):**
- **Fix and rerun.** Vitest 5's type check writes `tsconfig.tmp.tsbuildinfo` into its own install, which
  the read-only `/deps` refuses (TS5033), so every cheerio suite ended `error` and the board, which refused
  `error` where PCA's own check does not, could score no cheerio fix for any agent. Both are fixed (the
  board uses the loop's rule; Vitest images link that file into `/tmp`), and the cheerio half of the
  TypeScript board is rerun.
- **TypeScript's two oracle losses are accepted at the gate, as explained exceptions.** The TS dev oracle
  delivers 8/10. `cheerio-815ba8a` loses its 702-token fix site to a 4,096-token budget already full of
  relevant code; `dayjs-b575c81`'s fix is three calls away through an alias, with a function between them cut
  for budget. Reaching them means changing how the budget is shared, which touches Python's 22/22, so that
  work moves to a later context task. Any other lost dev fix still fails the gate.

**Decided 2026-12-05 (SK):**
- **Three Debian packages are allowed in the Rust image:** `g++`, `pkg-config` and `libssl-dev`, installed
  once from Debian's repositories into `docker/rust.Dockerfile`. Rust projects such as fd, toml and config-rs
  need them to build their dependencies, so without them their fix commits cannot become items. They join
  the allowed downloads above; any other download still needs SK.
- **And `make`, the same day:** fd's dependency `tikv-jemalloc-sys` runs `make` in its build script, so all 12 of
  fd's candidate commits failed to build without it.
- **Rust's four oracle losses are accepted at the gate, as explained exceptions.** The Rust dev oracle delivers
  2/6 after T24-context (Python stays 22/22, TypeScript 8/10). `fd-cffdbfe` and `fd-8e7a1ab` edit fd's `Opts`, one
  span of about 10,000 tokens that no 4,096-token budget can show whole; `fd-90f6ada`'s fix sites are offered but
  dropped for budget; `insta-c688b96` loses its budget to insta's own assertion machinery, and serde's trait
  dispatch hides its fix site from the call graph. Splitting oversized spans touches every language, so it moves to
  a later context task. The Rust board runs on the six dev items.
- **A newly failing suite test is rerun once before it counts as a regression.** fd's `test_exec_nulls` failed in
  one baseline and passed in another, so a flaky test could refuse a correct fix for any agent. A test that passes
  on the rerun is reported as flaky, not as a regression, in the loop, the board and promotion alike.
- **ChatGPT's adoption review of 2026-12-05 counts as phase 8's phase-end review**
  (`docs/PCA adoption review 2026-12-05.md`). Its 16 blocking claims (1a to 5d) were checked against the code:
  15 confirmed and 1 partly, with proof tests that reproduce the defects. They are the fix wave, and their fix
  cards are written while the Rust set is harvested. (Corrected 2026-12-06: this entry first said 19 claims, 18
  confirmed; the verified list has 16.)

**Decided 2026-12-06 (SK):**
- **The Rust set stays at 12 items this phase.** The harvest tried 66 fix commits in six crates; most of the others
  change no test (results/19). Widening the set, for example with the reserve crates prodash and bat, is later work.
- **The high-stakes tasks' phase-end Claude review runs before the Rust board ends.** The board started at 15:11,
  when the Mac went on AC, a minute before its hold was set, and keeps running: a confirmed finding that touches
  the loop, verification or scoring is fixed after the board ends (no code edits while it runs), and then the whole
  board runs again, so every row carries one code version.
- **After phase 8, context work comes first (phase 9 below), then packaging as phase 10.**

**What carries over, measured 2026-12-01:** the model backends, the gateway, the intent resolver and
the plan runner name no Python tool. Parsing is tree-sitter throughout (`pca.index.project`,
`pca.context.spans`, `pca.agent.edits`, `pca.pure.rename`, `pca.explain.dataflow`, `pca.check.chain`),
wired to `tree_sitter_python` only. The verifier reads a JUnit XML report (`_parse_junit`), never the
exit code. The sandbox is a Linux container, and the board harness drives any stack.

**What is Python-only, and moves behind an adapter:** the grammar and its node names · the environment
image (`docker/Dockerfile` from `python:3.12-slim`; `pca.agent.env` reads uv.lock, requirements and
pyproject) · the runner (pytest, its node ids, `--junitxml`) · static checks (compile, ruff, mypy) ·
coverage (coverage.py) · the pure refactors · the labelled sets.

#### 8.1 · The adapter interface — 20–30 h
One interface per language: the grammar and the node types for definitions, calls, imports and
identifiers; the environment image recipe from lockfiles; the test command, its selector syntax and
its JUnit XML path; the static checks; optional coverage; optional pure refactors. **Python moves
behind it first, with no change in behaviour.**

#### 8.2 · TypeScript and JavaScript — 25–35 h
tree-sitter TypeScript, TSX and JavaScript; a Node image; npm, pnpm and yarn lockfiles; vitest and jest
with a JUnit reporter; `tsc --noEmit` and eslint where the project configures them.

#### 8.3 · Test-first, in every language — 20–30 h
A task with no failing test: PCA writes one, SK approves it, it must fail before the change and pass
after, and then the normal fix path runs. A test that passes before the change refuses the task.

#### 8.4 · Check tiers on every result — 8–12 h
The tier in every record, report and leaderboard row; `pca status` shows it; tier 4 never counts.

#### 8.5 · Rust — 20–30 h
tree-sitter Rust; a Rust image; Cargo.lock; cargo nextest's JUnit output, or `cargo test` through a
converter; `cargo check` and clippy.

#### 8.6 · Measured per language — 25–35 h
A labelled set per new language (about 20 real fix commits each, split dev/held-out by repository as in
phase 3), the oracle over each dev half, then PCA and the rivals at `qwen3-coder:30b` on each dev half,
on the lean board's terms (B2: one seed, temperature 0, a 300 s cap).

> **Phase 8 gate.** Python unchanged: the suite passes and PCA's dev number at 30B (10/22) reproduces
> after 8.1 · for each new language, under the oracle, no dev fix is lost, the exploit corpus is refused
> inside its image, and no test is wrongly skipped · test-first: every written test fails before the
> change and passes after, or the task is refused · every result names its check tier, and tier 4 is
> never counted · PCA and the rivals on each new language's dev half at 30B.

---

# Phase 9 — context for code bigger than the budget · **dev gate met 2026-12-12**

> ✅ **The dev gate is met, 2026-12-12** (results/21). Under the container oracle on the dev halves, v1 stays at 22/22
> and v2-ts at 8/10, and v2-rust goes from 2/6 to 4/6 with both `Opts` items (`fd-cffdbfe`, `fd-8e7a1ab`).
> - **What does it:** three features together, the default since T9. `context-parts` shows a span too big to show
>   whole as the editable parts holding its evidence. `imports-follow` packs a file's imports right after its first
>   editable span or part. `member-uses` ranks the readers of the members the failing test's flags name as evidence.
>   No one of them gains alone.
> - **The final run on the default, T12, ran twice,** by SK's decision. Run 2 delivered v2-rust 4/6. Run 1 delivered
>   2/6: both `Opts` patches passed their target tests, and then fd's exec tests flaked in the container and the
>   whole-suite check refused them.
> - **Not run:** the held-out check (SK, 2026-12-12). The 1/8 `READER_SHARE` threshold is checked on dev only, and
>   the unbiased check waits for each new set's one-time model run (`pca eval run --held-out-once`). No held-out
>   guard was loosened, and nothing was spent.
> - **Open:** `cheerio-815ba8a` and `fd-90f6ada` (budget) and the two call-graph losses are still lost. fd's
>   exec-test flake can outlast `recheck_flaky`'s one rerun, and that rerun's own report is not saved. Packaging is
>   phase 10.
> - **Correction to the paragraph below,** which was written before the measurement: `dayjs-b575c81` is a call-graph
>   loss alone, and `insta-c688b96` is both budget and call graph (results/21).

**SK, 2026-12-06: context work first, then packaging.** Planned with the orchestrate skill in `.orchestrate/phase9/`
(15 tasks, Codex's design findings folded in) and approved by SK on 2026-12-08; wave 1 starts after phase 8 is
committed. What phase 8 leaves it, measured:

Five of the six accepted oracle losses are about what the context shows. Four of them are the budget:
- `fd-cffdbfe` and `fd-8e7a1ab` edit fd's `Opts`, one span of about 10,000 tokens that no 4,096-token attempt can
  show whole.
- `fd-90f6ada`'s fix sites are offered but dropped for budget (`construct_config` alone is 1,497 tokens).
- `cheerio-815ba8a`'s fix site, `uniqueSplice` (702 tokens), does not fit beside the 4,050 tokens of relevant code
  that attempt 2 already holds.
- `dayjs-b575c81`'s fix is three calls away, and `Dayjs.clone` between them is cut for budget.

The fifth, `insta-c688b96`, is the call graph: serde's trait dispatch hides `Serializer.serialize`, and the budget
goes to insta's own assertion machinery. The sixth, `fd-ed47664`, is now delivered.

**The question:** can PCA show the fix site when the code around it is bigger than the budget, without losing any
fix it delivers today? Today's dev oracles: v1 22/22, v2-ts 8/10, v2-rust 2/6.

**Directions to weigh, not decided:**
- show an oversized span as its signature plus a window around the lines the evidence points to (phase 8's R4,
  a raise-site cut alone, lost humanize-b48b37b and insta-24f32aa, whose raise sites are their fix sites);
- split a large struct or class into member-level spans;
- share the budget by rank across files instead of packing greedily.

**Measured first, with no model:** the token size of every fix-site span in all three sets, and where each lost
fix site ranks among the candidates.

**Gate (SK, 2026-12-06):** every dev fix the oracle delivers today is still delivered, and the two `Opts` items
(`fd-cffdbfe`, `fd-8e7a1ab`) are delivered. `dayjs-b575c81` and `insta-c688b96` are call-graph losses, reported for a
later phase and not part of this gate. Held-out halves stay unscored until the phase's numbers are final.

**Packaging is phase 10 (SK, 2026-12-06),** planned after phase 9 closes: PCA runs outside a checkout, with the
container runner, the Docker recipes and the grammars shipped. It is the rest of the 2026-12-05 review's install
claim.

---

# Phase 10 — packaging: PCA runs outside a checkout · beside phase 9, from 2026-12-09

**SK, 2026-12-09: start it now, in parallel with phase 9,** in the worktree `.claude/worktrees/phase10-packaging-fe51c1`
(branch `claude/phase10-packaging-fe51c1`), merged into `main` only when SK says so. Planned with the orchestrate
skill in that worktree's `.orchestrate/phase10/`.

**The claim it closes.** The 2026-12-05 adoption review (claim 3a) installed the wheel into a clean Python 3.12
environment and found no runtime dependencies, no `pca` command, and no container runner or Docker recipe. FX6
(results/20) declared the dependencies and the `pca` console script, and made a missing runner fail clearly. Still
open, read from the code on 2026-12-09:
- **The runner is found by repository path.** `pca.agent.bridge`, `pca.agent.env` (and through its `ROOT`,
  `pca.lang.node_env` and `pca.lang.cargo_env`) and `pca.index.coverage` take `Path(__file__).parents[3]` as the
  checkout root and run `scripts/run-in-container.sh` under it. Installed, that root is a directory under
  `lib/python3.12/`, and the verifier refuses to start.
- **So are the Docker recipes.** `base_stamp()` hashes `docker/Dockerfile` and `docker/entrypoint.sh`; the Node and
  Rust base images build from `docker/node.Dockerfile` and `docker/rust.Dockerfile`, with the repository as the
  build context.
- **The container runs the checkout's code.** The runner mounts `src/`, `conftest.py` and `pyproject.toml` read-only,
  and the verifier inside runs `python -m pca.sandbox.verify_cli` from that copy. An installed PCA has no `src/`.
- **The grammars are unpinned.** They are pip dependencies with lower bounds only, and PCA's parsing names their
  nodes, so a newer grammar can change what PCA sees without raising an error.
- **Nothing reports what a machine can do,** and no gate starts outside the checkout: `scripts/check_env.py` checks
  the developer's `.venv`.

**The goal:** a colleague installs the wheel and, outside any checkout, runs `pca --help`, reads a report of what
the machine can do, and fixes, promotes and reverts a failing test, with the verifier in the container.

**Fixed before the plan:**
- **No image is rebuilt.** Phase 9 measures on the same Docker daemon with the same tags (`pca-sandbox:dev`,
  `pca-node:dev`, `pca-rust:dev`, `pca-env:<key>`). The recipes keep their bytes, so the base stamp and every
  environment key stay what they are; two checkouts with different recipes would rebuild the same tags against
  each other. The gate asserts the stamp.
- **The checkout keeps working unchanged:** `scripts/pca`, `scripts/run-in-container.sh` and its phase 1 gate,
  `PCA_DRY_RUN`, `PCA_RW_DIRS`, and every path phase 9's code uses.
- **The trust boundary keeps its shape:** inside the container, the standard library and pytest; PCA's own code
  mounted read-only; no other host package.
- **Phase 9's files are not touched:** `src/pca/context/`, the oracle and recall, the patch builder.
- **The clean install downloads nothing without SK:** it resolves from uv's local cache.

**Directions to weigh, not decided:**
- ship the runner and recipes as package data and find them with `importlib.resources`, with the checkout's copies
  either staying the source of truth (a build step copies them in) or becoming links to the packaged ones;
- mount the installed `pca` package where the checkout's `src/` is mounted today; baking the code into the image
  changes the recipe, so it is out unless the stamp question is solved first;
- pin the grammars exactly or bound them, and prove that the installed versions parse as PCA expects;
- the gate's repair: a scripted model on localhost (deterministic, needs no model) or the real default model.

**Gate:** a wheel built from the worktree, installed into a fresh virtual environment outside the repository, and
run with no `PYTHONPATH` from a directory outside any checkout:
1. `pca --help` exits 0, and `pca` resolves to the installed package;
2. the capability report names the version, where the runner and recipes were found, Docker, the sandbox image,
   the model server, and the languages whose grammars parse; a missing requirement makes it exit non-zero;
3. on a fixture repository with one failing test, `pca fix` delivers a fix verified in the container, `pca promote`
   writes it and the test passes, and `pca revert` restores every file byte for byte;
4. nothing in the checkout regresses: the phase 1 container suite runs its expected count, the base stamp is
   unchanged, and the host suite passes.

---

# When to stop

Written before starting, because that is the only kind that works.

**Stop phase 4 and ship what exists if:**
- under the oracle, a layer fails to move its metric after two rounds of work on it — that layer's
  design is wrong, and the notes get revised before more code is written.

**Do not start phase 7 if:**
- phase 5 shows the base model is not the bottleneck at any size that trains here.

**Stop the whole project and say why, publicly, if:**
- phase 5 shows PCA's infrastructure does not beat the rivals on tokens per solved task **at any
  model size**, including the frontier ceiling. That would mean the architecture's central claim
  is false — a real result, worth publishing.

---

# Risks, with a trigger on each

A risk with no stop trigger is a paragraph.

| Risk | Likelihood | Impact | Trigger that forces a decision |
|---|---|---|---|
| **Scope balloon in phase 4** | **high** | M1 never ships | phase 4 passes its upper hour estimate with the gate unmet → cut to the layers phase 3 ranked first and ship the board on those |
| Static analysis misses dynamic Python | **high** | context and site recall cap out | candidate recall below floor on the dev half → runtime coverage from 4.1 before more static work |
| Requirement types do not fit real issues | medium | intent and planning fall back to `general` | under 60% of the labelled set fits a core type (R1 validation) → revise the list before 4.5 |
| A small model cannot pick or rewrite reliably | medium | small-model column weak; ladder carries it | phase 5 pick accuracy below floor at 1.5B → the board leads with 7–8B |
| Rivals close the gap | medium | the pitch narrows | a rival ships a code-built index under its loop → re-aim at the check chain and the measured cost |
| Labelled-set contamination | medium | the headline is wrong | any held-out repository appears in a model's or rival's training data → rebuild the split |
| The TUF's kernel kills long runs | **high**, if phase 7 runs | lost work | first killed run with no working resume → phase 7's checkpoint step is not done |
| The agent damages a real repository | low | **severe** | any write outside the scratch copy → stop, fix, re-audit |

---

# The arithmetic

| Phase | Hours |
|---|---|
| 0–2.4 — foundation, boundary, loop through promotion | done by 2026-11-21 |
| 2.5–2.7 — CLI, offline environment, dogfood | 11–14 |
| 3 — measure with an oracle | 32–40 |
| 4 — build the layers | 103–142 |
| 5 — M1, head-to-head | 40–55 |
| 6 — M2, the audit | 25–40 |
| 7 — M3/M4, train and release (**optional**) | 120–160 |
| 8 — M5, any language, any task (added 2026-12-01, runs next) | 120–170 |
| **Remaining, without phase 7** | **211–291 h** |
| **Remaining, with phase 7** | **331–451 h** |

| Milestone | Cumulative from 2026-11-27 | At **20 h/week** (S6) | At **14 h/week** (H1) |
|---|---|---|---|
| **M0** — `pca fix` gate | 11–14 h | **2026-12-01 → 12-02** | 2026-12-03 → 12-04 |
| Phase 3 — oracle measured | 43–54 h | **2026-12-12 → 12-16** | 2026-12-18 → 12-24 |
| Phase 4 — layers built | 146–196 h | **2027-01-17 → 02-03** | 2027-02-08 → 03-08 |
| **M1** — board published | 186–251 h | **2027-01-31 → 02-24** | 2027-02-28 → 04-02 |
| **M2** — audit published | 211–291 h | **2027-02-09 → 03-09** | 2027-03-13 → 04-26 |
| **M3/M4** — if phase 7 runs | 331–451 h | **2027-03-24 → 05-05** | 2027-05-13 → 07-11 |

If a week comes in short, the dates move by the same arithmetic rather than the plan quietly
slipping — recompute and write the new date down.

> **Actual, 2026-11-29.** M0 met on 2026-11-28 (results/09-11). Phase 3 closed 2026-11-29 (results/12-13).
> Phase 4 reached **v1 of every layer** the same day — tested, measured where a model-free metric exists,
> five of six gate checks met — but not the full layers its 103–142 hours describe: the gaps are listed
> under each item and in results/13 §3. The dates above stay as planned until the remaining work is
> re-estimated from those gaps.

> **Actual, 2026-12-01.** Phases 3–5 are done (M1 published, results/17). Phase 8 is added and runs
> next: 120–170 h, so **2027-01-13 → 01-30** at 20 h/week from 2026-12-02. Phase 6 follows it.
