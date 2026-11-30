# 13 · Phase 3 closed, phase 4 v1: every layer built, tested and measured

*2026-11-29. Mac (M5 Pro, 48 GB), Ollama 0.40.13, OrbStack Docker 29.8.2. Every number below is in
`results/store/records.jsonl` and regenerates into `results/phase3-report.md` (`pca eval report`).*

Phase 4 is planned at **103–142 hours**. What exists after one day is a **v1 of every layer**: built,
tested with no model, wired to the command line with JSON in and out, and measured where a model-free
metric exists. The gaps against the plan are listed per layer at the end, not hidden in the numbers.

**In short, on the final code (dev half, 22 humanize items):**

| | |
|---|---|
| Held-out half (92 items, 3 repositories) | never scored — asserted by the environment gate |
| Oracle (infrastructure, no model) | **22/22** delivered |
| Context recall at 2,048 tokens | **21/22** (floor 20) |
| Site recall, 6-node plans | **36/38** sites (floor 0) |
| `qwen3-coder:30b`, the real loop | **8/22**, reproduced item for item on three runs; `qwen2.5-coder:32b` 3/22 at 5× the time |
| Opt-in features | 4 promoted on measured mechanisms; 4 stay opt-in (no measured gain on this set) |
| Plan runner | 0 finished nodes re-run after 10 SIGKILLs |
| Exploit corpus in the container | 50/50 refused |
| Tests | 407 collected, all passing; lint clean |
| Remaining losses | all at the model: wrong patches, then unchanged answers |

---

## 1. Phase 3, closed

### The labelled set and its split (PLAN 3.2, 3.3)

| Split | Repository | Items | Status |
|---|---|---|---|
| **dev** | humanize | 22 | tuned against, in results/09–13 |
| **held-out** | cachetools | 44 | never scored |
| **held-out** | python-slugify | 5 | never scored |
| **held-out** | marshmallow | 43 | never scored |

114 items, every one validated in the sandbox: its tests fail on the parent commit plus the PR's
tests, and pass with the PR's source change. The split is by repository, so no repository's style
crosses it. **"Never scored" is asserted, not stated:** `scripts/check_env.py` now fails if the store
holds a record on any held-out item (today: 92 held-out items, 0 records on them). The held-out half
is scored once, in phase 5 (PLAN 5.4).

Not recorded yet: issue text (items carry the commit title and body) and each item's requirement type
(R1 is open).

### Real models on the dev half (the real loop: 4 attempts, 2,048-token context, whole-suite check)

| Model | Fixed | Attempts | Wall clock |
|---|---|---|---|
| `qwen3-coder:30b` (MoE, ~3B active) | **8/22** | 67 | 15.2 min |
| `qwen3-coder:30b`, repeated | **8/22**, the same 8 items | 67 | 14.8 min |
| `qwen2.5-coder:32b` (dense) | **3/22** | 81 | 75.9 min |

The repeat matters: with seeded sampling the loop is deterministic for a given prompt, so a change in
the fixed count under a feature is the feature (plus the re-rolled sampling a changed prompt causes),
not run-to-run noise. The 32B model is five times slower and fixes fewer; 54 of its 81 attempts were
patches that applied and failed tests, so its losses are not the refusals the features target.

### The opt-in features, A/B on `qwen3-coder:30b`

| Run | Fixed | Refused attempts | Prompt processing | Wall clock |
|---|---|---|---|---|
| baseline | 8 | 27 | 146 s | 14.8 min |
| + import-seeds, widen-retry, lenient-docstring, advertise-create | 9 | 20 | 201 s | 17.5 min |
| + stable-prefix | **10** | **12** | **109 s** | **13.8 min** |

What the refusals were, by run (from each attempt's recorded detail):

| Refusal | baseline | 4 features | + stable-prefix |
|---|---|---|---|
| the rewrite changes nothing | 12 | 17 | 8 |
| docstring marker dropped | 7 | **0** | **0** |
| a test file edited | 5 | 0 | 0 |
| answer cut off at the output limit | 3 | 1 | 1 |
| the same EDIT sent twice | 0 | 2 | 3 |

**Promoted to the default** (`pca.agent.features.PROMOTED`; asking for one now says it is the default):

| Feature | The measurement that promoted it |
|---|---|
| `import-seeds` | context recall 20 → 21 of 22 at 2,048 tokens (d7f5dc5's import error now seeds `__init__.py`) |
| `widen-retry` | oracle 21 → 22 of 22: 0f5d294's fix is complete at 4,096 tokens, which the retry gets |
| `lenient-docstring` | docstring-marker refusals 7 → 0 per run |
| `stable-prefix` | prompt processing 201 → 109 s per run (the server reuses the cached prefix), wall 17.5 → 13.8 min |

**Kept opt-in:** `advertise-create`. No answer used `CREATE` in any of the three runs (d7f5dc5, the one
item that needs a new file, stayed unfixed), so nothing says it helps.

**Also made default:** the same `EDIT` sent twice with identical code is applied once (3 refusals in
66 attempts); two different codes for one span are still refused, with a message that says so.

Per-item results moved in both directions (featA lost 392aef7 and gained 906a38c and 984526c), which
is what re-rolled sampling on 22 items looks like. The promotion rests on the mechanisms, each measured
on its own: recall, the oracle, the refusal counts and prompt time.

### Under the new defaults

| Measurement | Before | After |
|---|---|---|
| Context recall at 2,048 tokens | 20/22 | **21/22** |
| Context recall at 4,096 tokens | 21/22 | **22/22** |
| Oracle (dev) | 20/22 at phase 3's start, 21/22 default | **22/22** (21 on attempt 1, 0f5d294 on attempt 2) |
| `qwen3-coder:30b` (dev) | 8/22 | **8/22** — twice, identical item for item and attempt for attempt |

**The A/B's 10 did not repeat under the promoted defaults: 8 of 22.** Two things differ from the
10-item run: `advertise-create`'s sentence left the prompt, and the duplicate-edit rule was added.
Either changes the prompt, and a changed prompt re-rolls every answer — even attempt 1, at temperature
0: 906a38c was fixed on attempt 1 in the A/B and not here. So on 22 items the fixed count moves by
about ±2 with prompt wording alone, and the promotion stands on the mechanisms measured one by one —
refusals 27 → 16, docstring-marker refusals gone, recall 21/22, the oracle 22/22 — not on the count.
The fixed count says the same thing as the ranked list below: what is left is the model's.

The first post-promotion run's timing is confounded (four `pca complete` calls to another model ran
during it, which can cost the loop model its cached prefix): prompt processing 1.0 ms per token,
against 1.2 at baseline and 0.72 with stable-prefix in the A/B. Re-run with nothing else on the machine, the same code gave the same 8 items, the same 69 attempts and the same outcomes, and **0.67 ms per prompt token** (107 s): stable-prefix's effect reproduces.

**Determinism, qualified.** A third run with the same flags-off behaviour (the `static-check` run, which
refused nothing) matched item for item except one attempt path: humanize 9627694's prompts differed in
one place, a path inside verify()'s scratch copy (`/tmp/pca-verify-<random>/repo/...`) quoted by a
failure message, and its answers diverged from attempt 2. So the loop was deterministic except where a
failure quotes a scratch path. **Fixed:** the FAILING section now shows such paths repo-relative — how
the CODE section names them — and the final baseline below ran on the fixed code.

### Where fixes are lost now, by layer (the phase 3 gate's ranked list)

Under the oracle the pipeline delivers 22 of 22: **no fix is lost to context, edit format, patching
or verification.** Every remaining loss is the model's, and the attempt records say which kind:

1. **Wrong patch** — applies, fails tests: 25–36 attempts per run (four runs).
2. **No change** — the model returns the code it was shown: 8–17 attempts per run.
3. **Format** — cut-off or duplicate answers: 2–4 per run; 2 under the new defaults, none of them
   duplicates (the rule above).

So phase 4's order follows the model: focus it (one site at a time: the plan, 4.6), check cheaply what
it produces (4.3), and give it the requirement in words (4.5) — not more context recall, which is at
its ceiling on this set.

---

## 2. Phase 4 v1, layer by layer

| Layer | Built | Measured (dev, no model unless said) |
|---|---|---|
| **4.1 index** `pca.index` | SQLite (WAL) + FTS5: symbols, call edges, words from names, first docstring line and path; incremental by content hash; tests ranked after equal-quality code | humanize: build **12 ms** (14 files, 141 symbols), update with no edits **2 ms**, one edit **2 ms**, query **<1 ms** |
| **4.2 context v2** | widen-before-escalate = `widen-retry`, promoted | recall 21/22 at 2,048. Zoom levels **not built** — see §3 for why they would not move this set |
| **4.3 check chain** `pca.check` | parse → compile → ruff (can-not-run rules); tamper guard on test diffs (removed or changed asserts, skips, deleted tests and test files); flaky detection by re-run; model-written tests must fail before and pass after | `pca check` on two humanize modules: 33 ms. Not in the loop yet |
| **4.4 gateway** `pca.gateway` | answer cache for deterministic requests, usage ledger, secret redaction for any backend not known to be local (fail closed) | used by `explain` and `complete`; a repeated deterministic request costs 0 tokens |
| **4.5 intent** `pca.intent` | frame (values must be copied from the sentence) → candidates (index) → pick (votes; asks when unsure) → structure check → glossary invalidated when its code changes | **candidate recall** from the commit title: top 1 **7/22**, top 3 **16/22**, top 8 **18/22** (title + body: 6 / 13 / 17) |
| **4.6 plan and run** `pca.plan` | model-free fix planner (traceback frames → what the test calls → import errors → one-hop helpers → module code), callee-before-caller order, same-file nodes chained; runner with an fsync'd journal, resume, adaptive step size, parallel steps with conflict detection, blocking after repeated failure | **site recall** (floor 0): cap 3 **31/38** (3.0 nodes), cap 6 **36/38** (5.3), cap 10 **37/38** (6.3). Runner, fake fixed-speed model: **0 finished nodes re-run after 10 random SIGKILLs**, files identical to a run never killed; tasks/hour serial 10,768 → adaptive 15,169 (+41%) → 4 workers 18,267 (+70%) |
| **4.7 pure-code steps** `pca.pure` | rename a module-level def or class across a project, following `from` imports, module imports, aliases, re-export chains, relative imports, `__all__` and doctests; refuses star imports, string references, shadowing and collisions | humanize `naturaldelta → natural_delta`: 18 sites in 5 files; the full suite plus doctests is **identical before and after** (714 passed; the same 2 failures, both pre-existing) |
| **4.8 explain, complete** | `pca explain` (anchors, paths in, calls, tests, reuse, open questions; offline or with a model); `pca complete` (FIM through the gateway, quiet when unsure: out of tokens, empty, an echo of the suffix, too long, or a parse regression) | offline explain on humanize names `naturaldelta`, `precisedelta`, `naturaltime` with their callers and tests. Complete, a smoke test with `qwen2.5-coder:1.5b-base` on three blanked `return` expressions: quiet twice (a parse regression, out of tokens), and once **wrong but well-formed** (`ret if bytes_ >= 0 else "-" + ret` for `ret`), 0.2–0.7 s each |

**Every engine function is JSON in and JSON out:** `--json` on every command, and `pca call
'{"command": ..., <options>}'` (or `-` for stdin) builds exactly the namespace argparse would —
types, lists and choices checked, unknown or missing options refused, never defaulted.

### The phase 4 gate, on the dev half under the oracle

| Check | Result |
|---|---|
| Context recall above the floor written before 4.1 (20/22 at 2,048) | **21/22** ✅ |
| Site recall above the floor (0: one node per task) | **36/38** at a 6-node cap ✅ |
| Zero work lost after a random kill | **0** over 10 SIGKILLs ✅ — with a fake model; real-model steps are not run through the runner yet |
| Zero tests wrongly skipped | **0 by construction, not a measured pass**: nothing selects tests yet, every selected test and the whole suite run |
| Zero exploits accepted, corpus re-run | **50 of 50** in the Linux container, nothing skipped ✅ |
| Every engine function callable as JSON in, JSON out | ✅ `pca call` + `--json`, tested through `main()` |

### Review

An independent review of the new code (a reviewer agent, read-only) reported 15 findings, 12 of them
confirmed by running scripts. All 15 were fixed test-first: each new test failed before its fix.
Three smaller notes stay open (a gap site's lower neighbour can never be a candidate-recall hit; the
index's test penalty misses `*_test.py`; a slot value is checked as a substring of the sentence).

- **rename** could return `ok` while leaving dangling references: `from pkg import mod` then `mod.old()`,
  `from ..core import old`, star imports, re-exports through non-`__init__` modules, string references
  (`mock.patch("pkg.core.old")`), non-literal `__all__`. Now followed or refused. Doctests in the
  defining module and its importers are renamed; elsewhere refused.
- **redaction** missed `OPENAI_API_KEY=sk-proj-…`, `GITHUB_TOKEN=…`, `AWS_SECRET_ACCESS_KEY=…`,
  `DB_PASSWORD=…` (`\b` before a prefixed name never matches); list-shaped message content passed
  through. Fixed.
- **tamper guard** missed a deleted test file (`+++ /dev/null`) and `self.assert*` / `pytest.raises` /
  `unittest.skip`. Fixed.
- **runner**: a node killed between its last allowed failure and the `blocked` event got another try on
  resume; a resumed blocked run lost the node's name; `repair()` cut a complete last line that
  `events()` counted. Fixed.
- **site recall** silently dropped changes outside every span (raising recall). Now counted as missed.
- **`pca call`** accepted `"selector": "t.py"` (iterated as characters) and `"line": "5"`. Now typed.
- **glossary hash** could come from a method sharing the function's short name. Fixed.
- **exit codes**: `pca check README.md` passed having checked nothing; a missing `--repo` was not 2. Fixed.
- **cache key** omitted the context window; cached hits lost the `ran_on` flag. Fixed; re-pulling the
  same model tag still serves old answers (the client exposes no weights digest — noted in the code).

The review also found the store's report collapsing site-recall caps and candidate queries into one
row, and a new model run hiding the older code's run of the same model. Fixed: model rows carry their
code fingerprint.

### The second wave: five gaps closed in parallel

Five coder agents, one per gap, each from a complete brief, disjoint files, no model and no container
of their own; every change re-verified here (full suite, lint) and the run-path changes read line by line.

| Gap (PLAN) | Built | Measured on dev |
|---|---|---|
| **4.6** plans executed with the real model | `pca.plan.loopstep`: each node through a short focused loop (its span seeded first, two attempts, a non-regressing change kept), then the check node; resumable through the plan journal; writes the run folder `pca promote` reads. Opt-in `multi-node` for `pca fix` and `pca eval run`. A model or container outage stops the run instead of being scored (found while reading the agent's code: the generic runner journaled every exception as a failed step) | qwen3-coder:30b, dev: **7/22** against the loop's 8 (gained 984526c, lost 08cf2c3 and ffdf407), **22.8 min against 16.2**, 110 model calls against 69. Of 149 steps, 48 were "no change needed" (about two-thirds of the planner's nodes are not real edit sites, and each costs a call) and 9 kept a change that left 0 tests passing merely because it broke none — a non-improving change can steer the nodes after it. Next: keep a node's change only when it improves the count. Stays opt-in |
| **4.3** static checks in the loop | opt-in `static-check`: parse, compile and ruff's can-not-run rules on the patched files before the container; a patch naming an undefined variable is refused in milliseconds with the exact line | qwen3-coder:30b, dev: **8/22, the same items**; not one attempt was refused by the static check — no patch on this set named an undefined variable or failed to parse — so it saved no container run and cost nothing measurable. Stays opt-in |
| **4.1** index v2 | import graph with relative imports resolved, references, `raise` messages in full-text search, `.gitignore`, a schema version, the test penalty extended to `test/` and `*_test.py` | humanize: build 30 ms, no-op update 2 ms; `naturaldelta` referenced 14 times across the same 5 files the rename touched |
| **4.2** a first zoom level | opt-in `zoom-signatures`: spans dropped for budget appear as one-line, read-only signatures, inside the same budget | qwen3-coder:30b, dev: **8/22, outcomes identical to the baseline**; the switch fired on **1 attempt in 69**: the greedy packer leaves less than one signature line of room in most contexts. To matter it needs budget reserved for signatures — the next experiment. Stays opt-in |
| **4.8** a completion benchmark | `pca eval fim`: blank real `return` expressions, score exact / wrong / quiet; and a line mode for `pca complete --line` | block mode: **4 exact, 4 wrong, 22 quiet** of 30 (16 ran out of tokens, 6 parse regressions), 0.64 s each; **line mode** (`--line`, the model stops at the end of the line): **11 exact, 10 wrong, 9 quiet** (all parse regressions), 0.42 s each — nearly three times the exact completions at the same precision (52% against 50%). A wrong-but-well-formed answer still shows about as often as a right one: not yet something to rely on |

A baseline run on the final code, every new switch off: **8/22, identical to the earlier runs item for item and attempt for attempt** (15.7 min, 106 s of prompt processing) — the flag-off paths are untouched, and the scratch-path fix changed no outcome on this set. On the final code the oracle again delivers 22/22, context recall is 21/22 at 2,048 tokens, site recall 36/38 at 6 nodes, and the container gate 50/50.

---

## 3. What v1 does not do yet

| Layer | Missing against PLAN 4.x |
|---|---|
| 4.1 | **which tests run which lines** (needs `coverage.py` in the sandbox image — a download, so it waits for SK); config keys and commit messages in the full-text index; files other than Python |
| 4.2 | zoom levels beyond signatures for dropped spans. Why more would not move this set: at 2,048 tokens the one remaining miss (0f5d294) is the edit site itself — `precisedelta`, 1,388 tokens even with its docstring folded — and its three helpers; module code takes ~16% of every context for 1 real site in 22, the first candidate when a set needs it |
| 4.3 | in the loop only as an opt-in; pyright not installed; test selection by coverage and a result cache by content hash not built |
| 4.4 | the fix loop calls the model client directly (an eval must not be served from a cache); format-failure accounting and forced formats not built |
| 4.5 | requirement types are a DRAFT (R1 open); pick always votes three times (no token probabilities); not yet run with a model on the labelled set (needs issue text) |
| 4.6 | multi-node execution is an opt-in until a measurement says it helps; git-history templates and co-change checks not built; no approval step between showing a plan and running it inside `pca fix` |
| 4.7 | rename only: no moves, no `libcst` codemods; the share of nodes solved with zero tokens is not measurable on dev (no item is a rename) |
| 4.8 | explain has no data-flow section (it says "not built"); complete's quiet rules catch malformed answers but cannot judge a well-formed wrong one — the benchmark measures how often that happens; token probabilities where the backend has them |

## 4. For SK

- **L1, the loop's default model.** `cli.py` still defaults to `qwen2.5-coder:32b`, as DECISIONS L1
  records. The 22-item evidence now says `qwen3-coder:30b`: 8/22 against 3/22, five times faster.
  The code is unchanged until you decide (one line, or `PCA_MODEL=qwen3-coder:30b`).
- **Downloads that would close gaps:** `coverage.py` in the sandbox image (4.1/4.3), Aider for the
  repo-map comparison (3.4).
