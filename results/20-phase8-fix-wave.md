# 20 · Phase 8: the phase-end review and its fix wave

SK decided on 2026-12-05 (PLAN.md, phase 8, "Decided 2026-12-05") that the external adoption review of that day,
`docs/PCA adoption review 2026-12-05.md`, counts as phase 8's phase-end review. This file records how its claims
were checked, what was fixed, and the evidence that the fixes hold. The working notes are in
`.orchestrate/phase8/HANDOFF.md` (eleventh session); the cards are `.orchestrate/phase8/cards/FX1.md` to `FX9.md`.

## The review's claims, checked against the code

Two read-only reviewers checked the review's 19 blocking claims against main at `71d76c2`, citing file:line
evidence for each and writing tests that reproduce the defects. The tests assert the DEFECT, so a passing test
means the bug is real. Verdicts, evidence and tests: `.orchestrate/phase8/proofs/chatgpt-review-2026-12-05/`
(`VERDICTS.md`, `test_claims.py`, `test_claims_b.py`).

| Measurement | Command | Result |
|---|---|---|
| claims confirmed | the two reviews | **18 of 19 confirmed, 1 partly** (4a: the files were indexed, but only as Python modules) |
| proof tests before any fix | `PYTHONPATH=src .venv/bin/python -m pytest -p no:cacheprovider -o addopts='' -q .orchestrate/phase8/proofs/chatgpt-review-2026-12-05` | **8 passed**: every reproduced defect was real |

The study deck's 17 possible defects (`.orchestrate/phase8/deck-possible-defects.md`, unconfirmed) went into the
same wave, each to be proven by a failing test or rejected.

## The fix wave: nine cards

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

**Rejected, nothing changed:** the deck's "`recall.py` ignores `--set`" (the model-free scorers have no `--set`
option; the command line refuses it), and "the test-config filter drops all of pyproject.toml and setup.py" (the
verifier never installs the patched tree, so no score can differ, and TOML or setup.py is not separable by line).

## After the fixes

| Measurement | Command | Result |
|---|---|---|
| the proof tests | as above | the defects of **1a, 1b, 2c and 2d no longer happen** (their tests now fail); 2a's and 2b's tests take the marked count fallback by design (their Reports carry no outcomes; real runs now do); 2e's test checks `protect` itself, which still strips in-file test edits by design |
| the full host suite (after FX1-FX7) | `env -u PCA_FEATURES PYTHONPATH=src .venv/bin/python -m pytest -p no:cacheprovider -o addopts='' -q src` | **1,580 passed, 36 skipped** (wave 8's close: 1,461 passed, 34 skipped) |
| ruff | `.venv/bin/ruff check src scripts` | clean |
| the container gate | `scripts/run-in-container.sh python -m pytest -p no:cacheprovider -o addopts= -q src/pca/sandbox src/pca/audit` | **74 passed** |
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
