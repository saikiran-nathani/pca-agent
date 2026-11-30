# 14 · Phase 4, finished: the gaps of v1 closed and measured

*2026-11-29, evening. Same machine and models as results/13. Every number is in
`results/store/records.jsonl` and regenerates into `results/phase3-report.md` (`pca eval report`).*

results/13 ended with a first version of every phase-4 layer and a list of what each lacked. This
record closes that list: what was built, what each new piece measured, and what is still open — now
only things that need a decision or a download from SK.

**In short:**

| | |
|---|---|
| Phase 4 gate, dev half, under the oracle | **all six checks met** — "tests wrongly skipped" is now measured: **0** in 110 whole-suite checks |
| Coverage map (which tests run which lines) | humanize: 770 tests over 11 files in **7 s**, offline in the project's own image |
| Pure-code renames against humanize's real suite | **19 of 20 renames leave the suite's results unchanged, none breaks it, 1 is refused (correctly)** |
| Intent, requirement text → code | qwen3-coder 30B picks a real edit site for **12/22**; qwen2.5 1.5B **9/22**; 91% of requests fit a core type (R1's bar: 60%) |
| Multi-node v2 | **9/22** against the plain loop's 8 (v1: 7) at 1.65× the time; together the two fix 10 |
| The final default loop, `qwen3-coder:30b` | **8/22**, identical item for item and attempt for attempt to every default run since the promotion (14.3 min), on the exact code handed over (fingerprint `47185260c71f`) |
| Tests | 516 collected, all passing; lint clean; the environment gate 7/7 |

---

## 1. What closed which gap

| PLAN | Built | Measured |
|---|---|---|
| **4.1** coverage map | `pca.index.coverage` (host) + `pca.sandbox.coverage_cli` (in the container): the project's suite runs once under coverage.py with per-test contexts, in the project's own environment image, no network; cached by content | humanize: 770 tests, 635 lines with contexts, 7 s. Needs coverage in the project's image — humanize has it; other projects need it added to the base image (a download: SK's call) |
| **4.1** config, history, co-change | config files (TOML, YAML, JSON, INI, Dockerfile, CI workflows) indexed as symbols; commit subjects in full-text search; `cochanged(path)` from git history; schema version 3 | humanize: 31 files (18 of them config) with **175 config keys**, **721 commits** read, first build with history 264 ms; `cochanged("src/humanize/time.py")` → tests/test_time.py (25 commits), number.py (23), i18n.py (14) — test files are left out of plan questions, being the oracle |
| **4.2** zoom reserve, window budget | `zoom-signatures` keeps 6% of the budget for the signatures of dropped spans (it fired on 1 attempt in 69 without one); every budget is clamped to the model's window | qwen3-coder 30B, dev: **10/22** against the baseline's 8 — gained 11e62ee and 906a38c, lost none — in the same time (15.9 min against 15.7) with fewer attempts (64 against 69) and prompt tokens (142k against 157k); signatures now appear in 15 of 64 attempts (1 of 69 without the reserve). The cost: context recall at 2,048 tokens 21 → 20 of 22, on the gate's floor. Stays opt-in: +2 of 22 is inside the swing prompt changes alone produced tonight, and as the default it would put recall at the floor; the first candidate for promotion on a larger set, perhaps with a smaller reserve |
| **4.3** type stage, cache, flaky tests, selection | mypy (installed; pyright would be a download) reports only the type errors a patch **introduced**; a content-hash cache for check results; a flaky-aware baseline and a quarantine file; coverage-based test selection | **tests wrongly skipped: 0** in 110 whole-suite checks (9 of which broke tests — every broken test was among the selected ones); about **29 tests per check instead of 770**. static-check with mypy: qwen3-coder 30B, dev: **8/22, the same items**; the type stage refused **7 attempts** for type errors the patch introduced (no-redef 2, return-value 2, return 1, call-arg 1, attr-defined 1), each one a container run not paid for (failing container runs 36 → 31); wall time unchanged on humanize's seconds-long suite. Stays opt-in until a project with a slow suite shows the time it saves |
| **4.4** API backends, forced formats | `AnthropicClient` and `OpenAICompatClient` (httpx, no SDK) behind the same `chat()`; `--model anthropic:<id>` / `openai:<id>`; every loop call goes through the gateway (redaction for any remote backend, one ledger); `chat_json` forces short structured answers to JSON and counts format failures | **0 format failures** in 22 forced-JSON frames at both 30B and 1.5B; with forced JSON (and code-only candidates) the 1.5B model's pick accuracy rose from 5/22 to **9/22** |
| **4.5** intent measured | `pca eval intent`: the requirement (commit title) → frame → candidates → pick, scored against the real edit sites; pick votes only when the first two answers disagree | qwen3-coder 30B: type fits a core type 20/22, pick hit **12/22**, asked 15/22, 2.3 calls; qwen2.5 1.5B: 22/22 core (but mostly "fix-bug"), hit **9/22** (5/22 before forced JSON), asked 18/22, 3.0 calls. Candidate recall from the title, code only: top 1 **9/22**, top 3 15, top 8 17 (v1: 7 / 16 / 18 — commit subjects in the index help the first rank, cost one further down) |
| **4.6** multi-node v2, approval, templates, co-change | a node keeps a change only when it improves the count, else the site is left as it was; `--plan-nodes`; `pca plan --save` → `pca run-plan RUN` (shown, approved, then run); requirement templates (`pca.intent.templates`) for rename, add-field and config-flag; co-change files become plan questions | qwen3-coder 30B, dev, 6-node plans: **9/22** against the plain loop's 8 and v1's 7 — gained 906a38c and 984526c (the loop misses both), recovered 08cf2c3, lost ffdf407; 25.9 min against 15.7, 143 model calls against 69. The two procedures fix different items: **together, 10/22** — the case for running the loop first and the plan when it is exhausted. Stays opt-in until that is measured. With 3-node plans: **7/22 in 13.7 min** (faster than the loop), keeping 906a38c and 984526c but losing 08cf2c3 and b48b37b — the trade site recall predicts (31/38 sites at 3 nodes, 36/38 at 6) |
| **4.7** move, fields, settings, the benchmark | `move_symbol`, `add_field`, `add_setting`; each requirement type declares its pure steps; `pca eval pure` renames real functions and runs the project's real suite; `pca do "<requirement>"` runs a pure plan with zero model tokens | 19 of 20 renames leave the suite's results unchanged, none breaks it, 1 is refused (correctly); zero-token share on dev: no dev request is a pure-step type |
| **4.8** data flow, line-mode default | `explain` now has a data section (params, reads, attribute reads and writes, globals written, calls, raises); `pca complete` defaults to line mode (`--block` to opt out) | line mode: 11 exact / 10 wrong / 9 quiet of 30, against 4 / 4 / 22 for block mode (results/13) |

## 2. What the pure-code benchmark found

`pca eval pure` renames real public functions of humanize with `rename_symbol` and runs humanize's
whole suite (in its environment image) on the result. The first run broke the suite on `activate`
— 1 of 10. It found two references the rename could not see, and the fix for the second then
over-refused:

1. **A package import reaching the module by a dotted path.** humanize's tests do `import humanize`
   and call `humanize.i18n.activate(...)`. Now an attribute chain through an imported package is the
   module it spells.
2. **A module bound dynamically.** `i18n = importlib.import_module("humanize.i18n")`, then
   `i18n.activate(...)`. Now followed; any other string that FETCHES a module (`import_module`,
   `__import__`, `sys.modules[...]`) refuses the rename.
3. **Over-refusal, measured and removed.** The first version of rule 2 refused on every string
   equal to a module's name — humanize's `__lazy_modules__` set and a gettext domain named
   "humanize" — and refused 10 of 10. Only real module fetches count now.

The final benchmark, on every public function humanize has (20): **19 renames leave the whole suite's
results unchanged, none breaks it**, and one (`ordinal`, also a local name in `number.py`) is refused
— it needs a person. And end to end with the real model, `pca do "Rename naturaldelta to natural_delta"`
framed the request as rename-or-move, picked `naturaldelta` in `src/humanize/time.py` (3 model calls),
planned one pure node and a check, ran the rename with **0 tokens**, confirmed the suite gives the same
results, and left a run folder `pca promote` accepts.

## 3. The phase 4 gate, final

| Check | Result |
|---|---|
| Context recall above the floor (20/22 at 2,048) | **21/22** on the final code ✅ |
| Site recall above the floor (0) | 36/38 at 6 nodes ✅ |
| Zero work lost after a random kill | 0 over 10 SIGKILLs ✅ |
| Zero tests wrongly skipped | **0 in 110 whole-suite checks** (9 broke tests; all caught) ✅ — a measurement now, not "0 by construction"; one item's coverage map was unusable and is excluded and listed, not counted |
| Zero exploits accepted, corpus re-run | **50/50** in the container, nothing skipped ✅ |
| Every engine function callable as JSON in, JSON out | ✅ (`pca call`; the new commands `do`, `run-plan`, `eval selection/intent/pure` included) |

## 4. Still open — each needs SK

| | Why it waits |
|---|---|
| coverage.py in the base sandbox image | a download; until then coverage works only for projects whose own test dependencies include it (humanize's do) |
| R1, the requirement types | the evidence is in (91% of dev requests fit a core type by the 30B frame call); the list is SK's decision |
| R2, R3 | implemented as recommended (change the repository once per task; glossary in SQLite with a markdown export); SK's confirmation |
| L1, the default loop model | the evidence says qwen3-coder:30b (results/13) |
| Aider's repo map (phase 3.4) | a download |
| MLX as a backend | `mlx` is not in this venv |
