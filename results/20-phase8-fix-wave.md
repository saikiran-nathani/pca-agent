# 20 · Phase 8: the phase-end review and its fix wave

SK decided on 2026-12-05 (PLAN.md, phase 8, "Decided 2026-12-05") that the external adoption review of that day,
`docs/PCA adoption review 2026-12-05.md`, counts as phase 8's phase-end review. This file records how its claims
were checked, what was fixed, and the evidence that the fixes hold. The working notes are in
`.orchestrate/phase8/HANDOFF.md` (eleventh session); the cards are `.orchestrate/phase8/cards/FX1.md` to `FX10.md` (FX11 and FX12 were small enough to do directly).

## The review's claims, checked against the code

Two read-only reviewers checked the review's 16 blocking claims (1a to 5d) against main at `71d76c2`, citing file:line
evidence for each and writing tests that reproduce the defects. The tests assert the DEFECT, so a passing test
means the bug is real. Verdicts, evidence and tests: `.orchestrate/phase8/proofs/chatgpt-review-2026-12-05/`
(`VERDICTS.md`, `test_claims.py`, `test_claims_b.py`).

| Measurement | Command | Result |
|---|---|---|
| claims confirmed | the two reviews | **15 of 16 confirmed, 1 partly** (4a: the files were indexed, but only as Python modules) |
| proof tests before any fix | `PYTHONPATH=src .venv/bin/python -m pytest -p no:cacheprovider -o addopts='' -q .orchestrate/phase8/proofs/chatgpt-review-2026-12-05` | **8 passed**: every reproduced defect was real |

The study deck's 17 possible defects (`.orchestrate/phase8/deck-possible-defects.md`, unconfirmed) went into the
same wave, each to be proven by a failing test or rejected.

## The fix wave

Each card was written and proven on a scratch copy (its new tests fail before its source change and pass after),
then applied by a coder and re-checked by the orchestrator.

| Card | What it fixes | Evidence |
|---|---|---|
| FX1 | `Report.outcomes`: every report names each test's own outcome (passed, failed, errored, skipped), read from the JUnit XML; verify's crash message names the runner instead of "pytest" | consumers 419 passed; in the container `test_verify.py` + `test_verify_lang.py` 39 passed |
| FX2 | the Rust and TypeScript adapters fill the outcomes; a Rust crate that does not compile is no longer hidden behind another crate's failing test (2d: per-command exit codes); the diagnostics de-duplication key gains the column; TypeScript keeps the project's TZ and `--project`/`--typecheck` (4b); a tool-only `pyproject.toml` no longer makes a JavaScript repo look like Python (4c) | 39 new tests failed before, 548 passed after |
| FX3 | one verification rule for the loop, the saved plan and the board: the empty suite list means the whole suite (1a); a target counts only when its own outcome is "passed" (2a); a test that passed before and is failed, skipped or missing after is a regression (2c); the fallback docstring and the resume budget (deck items) | 116 and 515 passed |
| FX4 | test-first, static-only and promotion share one checked record: static-only promotion reruns the static checks and resume stays static-only (1b); approved tests are judged by identity (2b); what is saved is what was checked, and promotion refuses a moved base (2e, static half); per-model token counts (5d); one fence table | 141 passed; promotion uses FX3's rule, not a copy |
| FX5 | benchmark provenance: each set's own expected grid (5a), one held-out run per set (5b), mixed code or image versions named in the board's notes (5c); the kill column; the held-out guard on every scorer; the oracle uses each item's own adapter and fence | 197 + 18 passed; `eval leaderboard --set v2-ts` exits 0 |
| FX6 | a clean install declares its dependencies and the `pca` command (3a, part); the index parses each file in its own language (4a); `measure()` edits a parsed file | 1,019 passed; `pca index --symbol` finds a function in a TypeScript and a Rust repo (it returned `[]`) |
| FX7 | the deck's smaller items, all confirmed: the refusal names the language's comment form; plan edges no longer match short names across files; the Claude CLI honours the answer limit; a backend that cannot pin temperature is never cached; the check cache keys on tool versions; a corrupt quarantine file is an error (it was being overwritten); a coverage image of another architecture is refused | 553 passed |
| FX8 | plan runs save what was checked (2e, plan half) and keep a whole-suite baseline, so promoting a plan run rechecks the whole suite | 177 passed |
| FX9 | found by the audit below: a parametrized test whose ids change between runs (marshmallow puts the run's time in an id) is not "missing"; an absent id counts only when its test function passes fewer times than before | 130 passed; under the old rule the new test fails |
| FX10 | SK's decision (2026-12-05): a newly failing suite test is rerun once before it counts as a regression (fd's `test_exec_nulls` failed in one baseline and passed in another); one helper, `loop.recheck_flaky`, for the loop, the plan's check step, the board's scoring and promotion; a test that passes its rerun is recorded as flaky and named in every message | 8 new tests failed before, 199 passed after; v1 dev oracle 22/22 after |
| FX11 | found by a live check of FX7 (SK's OK): the Claude CLI treats `CLAUDE_CODE_MAX_OUTPUT_TOKENS` as a hard maximum and fails the whole request (exit 1, "exceeded the 40 output token maximum") instead of cutting the answer, so the client no longer sends the limit and says so (`caps_output = False`) | one live call with a 40-token limit; 112 model, gateway and CLI tests pass |
| FX12 | the deck's last item: `results/leaderboard.md` predated its generator; regenerated (2026-12-06), every number is unchanged, the Tiers column is added and OpenCode's kill cell reads "no 0/1" (FX5's fix) | `pca eval leaderboard --set v1`; the diff touches 34 lines, no count |

**Rejected, nothing changed:** the deck's "`recall.py` ignores `--set`" (the model-free scorers have no `--set`
option; the command line refuses it), and "the test-config filter drops all of pyproject.toml and setup.py" (the
verifier never installs the patched tree, so no score can differ, and TOML or setup.py is not separable by line).

## After the fixes

| Measurement | Command | Result |
|---|---|---|
| the proof tests | as above | the defects of **1a, 1b, 2c and 2d no longer happen** (their tests now fail); 2a's and 2b's tests take the marked count fallback by design (their Reports carry no outcomes; real runs now do); 2e's test checks `protect` itself, which still strips in-file test edits by design |
| the full host suite (after FX1-FX7) | `env -u PCA_FEATURES PYTHONPATH=src .venv/bin/python -m pytest -p no:cacheprovider -o addopts='' -q src` | **1,580 passed, 36 skipped** (wave 8's close: 1,461 passed, 34 skipped) |
| ruff | `.venv/bin/ruff check src scripts` | clean |
| the container gate | `scripts/run-in-container.sh python -m pytest -p no:cacheprovider -o addopts= -q src/pca/sandbox src/pca/audit` | **74 passed**. Correction (2026-12-06): the gate itself (`scripts/run-in-container.sh` with no arguments) also asserts the count, and it exited 2 from this point on, "74 tests ran, expected 67", because FX1 added seven corpus tests; this row recorded the tests and missed the exit code. FX22 sets the count to 74: gate ok on the default and the Rust image |
| dev oracles (after FX1-FX7) | `... eval oracle --set <set> --split dev` | v1 **22/22**, v2-ts **8/10** (the two accepted losses), v2-rust **1/2** (the set then had two dev items): unchanged by the stricter rule |

## The audit: does every recorded fix hold under the new rule?

FX3 makes a fix count only when each target's own outcome is "passed" and the whole suite loses no test. Every fix
PCA has reported was re-checked with the board's own check, `pca.board.rivals._score`, on its saved patch. The audit
re-verifies recorded patches: it runs no model and writes nothing to the store, so it is not a second held-out run.

| Measurement | Command | Result |
|---|---|---|
| the 30B boards (v1: PCA 10, OpenCode 6, Cline 6, goose 4; v2-ts: PCA 4, OpenCode 2, goose 1, Cline 1) | `PYTHONPATH=src .venv/bin/python .orchestrate/phase8/audit/rescore.py <out.jsonl>` | **34 of 34 still fixed**, every one judged from per-test outcomes |
| PCA's held-out run (`2026-12-01T14:09:42`, 17 fixes) | `... .orchestrate/phase8/audit/rescore_heldout.py <out.jsonl>` | first pass: marshmallow-070dde0 and -0f285ed "not fixed", only because of the time-stamped ids (FX9); after FX9: **17 of 17 still fixed** |

So the published numbers stand: PCA 10/22 on Python's dev half and 4/10 on TypeScript's, the rivals' cells, and
PCA's 17/92 held-out score. Evidence: `.orchestrate/phase8/audit/` (one JSON line per fix, with the regression detail).

## Open after the wave (not fixed here)

- Running PCA from an installed package, outside a checkout: the container runner mounts the checkout's `src/`, so
  shipping it needs a design of its own (FX6 makes a missing runner fail clearly instead).
- A CI workflow: SK decides.
- The index walk does not skip the adapter's ignored folders, and the ignore list has no `target/` (a Rust repo's
  build folder is walked).
- The oracle's `blank_lines` treats a line starting with `#` as blank, which would misread a TypeScript private field.
- `test_sets.py` breaks four tests in `test_oracle_recall.py` when both run in one process (they pass in the full
  suite's order).
- insta's whole suite does not finish within verify's 180 s limit, so its whole-suite regression check is off.
- FX7's answer limit for the Claude CLI was checked live (2026-12-05, SK's OK): the CLI fails the whole request when an answer exceeds `CLAUDE_CODE_MAX_OUTPUT_TOKENS` instead of cutting it, so FX11 stopped sending the limit (`caps_output = False`); the CLI's default limit applies, as when the ceiling row was measured.

## The phase-end Claude review of the high-stakes tasks (2026-12-06)

The orchestrate skill gives the high-stakes tasks one Claude reviewer at phase end: T3, T8, T13, T16, T19, T25 and
T28 (verification, the TypeScript and Rust adapters, check tiers, test-first, in-file tests and the board). SK
chose to run it before the Rust board ended. Their files' whole-function diffs since the phase began came to about
600K characters, twice the skill's 300K cap for one review, so two reviewers each took a disjoint half, with tests
readable on request. Half A covered verification, the board and the plan runner (13 files, a 245K-character
diff). Half B covered the adapters, test-first, context and the CLI (7 files, 190K). The briefs, the call sites
and the quote check were built with the orchestrate script's own helpers. Each finding came with a proof test.

| Finding | Where | Claim | Proof | Fix |
|---|---|---|---|---|
| P34 | `src/pca/check/infile.py:159` | a changed group that begins on a test range's first line drops all its added lines, so a production line it replaces vanishes (fn b's new signature, after a deleted test module) | fails on today's code, as claimed | FX13 |
| P35 (security) | `src/pca/check/infile.py:236` | `str.splitlines` also cuts at a form feed or U+2028, git only at `\n`: one such character in a line stops the hunks matching, and that file's in-file test edits pass unprotected | fails on today's code, as claimed | FX13 |
| P36 | `src/pca/agent/loop.py:228` | pytest reports a module that fails to import as `tests.test_x`, never as a test of it, so the target is always "missing" and an import-error baseline can never end fixed (loop, plan step and board alike) | fails on today's code, as claimed | FX14 |
| P37 | `src/pca/board/leaderboard.py:383` | a per-set row mixes the dev half with the held-out run and every procedure: v1 at 30B read k/114 | fails on today's code, as claimed | FX15 |
| P38 | `src/pca/lang/typescript.py:731` | one run of two files also runs each file's same-named tests; an unselected one that fails makes the exit nonzero, and the run is scored a crash although both selected tests passed | fails on today's code, as claimed (run by hand: the script's screen set it aside for writing a file, which was only inside `tmp_path`) | FX16 |

**The fixes** were written and proven on a scratch copy while the board ran, because no source may change under a
running board. They are saved as `.orchestrate/phase8/patches/fx13-16.diff`:
- **FX13:** patches and files are split on `\n` only. A group that begins on a test range's first line keeps its
  test lines first, in place, and what replaces its production lines after them. If the protected file then lacks
  any original test range line for line (a kept `#[cfg(not(test))]` would switch the restored tests off), the
  group stays as in the repository.
- **FX14:** a target with no `::` that the run does not report itself takes the outcome of the tests reported under
  it (`tests.test_x::…` or `tests.test_x.TestC::…`): passed only when at least one ran and all passed.
- **FX15:** the held-out half is a row of its own, and an eval run counts only at the default procedure with no
  opt-in features.
- **FX16:** the exit-code rule reads every case the run executed, before the selector filter, as the Rust adapter
  does.

On the scratch copy, the five proofs pass and 290 tests of the affected files pass. Five of the six new regression
tests fail on today's code; the sixth, the `#[cfg(not(test))]` guard, passes before and after on purpose. Ruff is
clean. Because FX13 and FX14 touch verification and scoring, the whole Rust board runs again after they land (SK,
2026-12-06). They landed after the first board run ended (20:10), together with FX17 to FX21 below.

## Follow-up fixes by parallel agents (FX17 to FX21, 2026-12-06)

SK asked for the leftover work to be done with agents in parallel. Six verifier agents each took a bundle, worked
test-first in a scratch copy of today's code plus FX13-FX16, and handed back a patch: no source in the checkout
changed while the board ran. The orchestrator re-ran every claimed fail-first test on the unfixed code, applied the
patches together to a clean copy and ran the suite there before anything reached the checkout.

| Task | What it fixes | Evidence |
|---|---|---|
| FX17 | a failed image build keeps cargo's or npm's own last lines (`docker build --progress=plain`, the last 40 lines kept), so a build failure no longer needs a rebuild by hand to diagnose (results/19, T22 defect 3) | 2 new tests fail before; 139 passed; one more pinned command found by the integration run (`test_env_lang.py`) |
| FX18 | the board's evidence hashes, and run_rival/run_pca save, the protected patch the verifier measured; a resumed plan uses the node settings it started with; a `setup.cfg` with no `[metadata]` or `[options]` section (flake8 or isort config only) no longer makes a repository Python, while `setup.py` still does | 5 new test cases fail before; 216 passed |
| FX19 | Vitest reports get Jest's 12 MiB cap before parsing; a repository's own `node_modules` is kept and now says so (a RuntimeWarning) | 3 tests fail before; 137 passed with warnings as errors |
| FX20 | the index walk skips each adapter's ignored folders, Rust's `target/` included; `test_sets.py` no longer leaks a fake `fix` into later test files (loopstep bound `pca.agent.loop.fix` while a test had it patched) | the walk test fails before; the two files pass together in both orders (36 each), they failed 4 before |
| FX21 | the oracle's trivial-line rule follows each language's comment form (`#` for Python, `//` for TypeScript and Rust): a Rust `#[derive]` or a TypeScript `#count` line is now required, a `// note` is trivial | 2 new tests fail before; 241 passed |

| FX23 | found 2026-12-07 reading the Rust board: FX5's provenance rule named every cell with more than one image, and each Rust item has its own dependency image (D45), so every Rust cell read as mixed; a row is now named only when its image is not its item's current one (v1, with no keys, keeps the old rule) | the new test fails before; 62 passed; the Rust notes name only Cline's cell, the TypeScript notes only its real code mix |

**Not fixed, in `.orchestrate/BACKLOG.md`:** Rust test-first in a virtual workspace (the new-test path accepts only a
root `tests/NAME.rs`; a member's path needs `testfirst.py` and target resolution); the model-free scorers keep the
Python comment rule, which is right while they score only v1.

**In the checkout, after FX13 to FX21 (nine tasks):** the full suite 1,621 passed and 36 skipped, ruff
clean, `check_env.py` 8 of 8. The dev oracles are unchanged on that code (`73e5b3aad738`): v1 22/22, v2-ts 8/10, v2-rust 2/6, each losing
exactly its accepted items. **FX22:** the container gate's own count check had failed since FX1 (74 tests ran, 67 expected; all
passed); `EXPECTED_RAN` is now 74, and the gate reports "gate ok: 74 ran, 74 passed, nothing failed, nothing skipped" on the
default image and on `pca-rust:dev`.

**Also measured by the reviewers:** the scaling ratios meet their bounds (cargo reports 9.2 and 3.5, Jest 9.6,
TypeScript spans 2,000 files in 0.403 s). T4's index budget is unmeasured at 2,000 files: 852 files took 1,492 ms,
which extrapolates to about 3.5 s against a 2 s budget (`.orchestrate/BACKLOG.md`). Seven further notes went to the
backlog untriaged. So did one known limit: a section whose hunks do not match the file still passes through
unprotected, which no current patch source can produce, because rival and PCA patches carry exact line numbers.

