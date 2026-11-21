# 06 — The loop (phase 2.3)

**2026-11-21 · Mac + the phase 1 container.** `src/pca/agent/{loop,edits,bridge}.py`,
`src/pca/sandbox/verify_cli.py`, 18 tests in `src/pca/agent/tests/`.

## The shape

```
                 Mac (host)                                  container (--network none, read-only)
  ┌────────────────────────────────────────┐
  │ baseline ── verify(None) ──────────────┼──►  verify_cli → verify(): copy repo, run pytest
  │   pass → already_passing · none → stop │◄──  Report (one JSON line after a marker)
  │                                        │
  │ attempt k:                             │
  │   context (2.2) from the LATEST failure│
  │   prompt = instructions + failure      │
  │            + last 2 attempts + spans   │
  │   model (2.1) → "EDIT n + code"        │
  │   edits → diff, checked ON THE HOST ───┼─ refused? feed the reason back, no container run
  │   repeat of a failed diff? ────────────┼─ caught on the host; twice → no_progress
  │   verify(diff) ────────────────────────┼──►  apply to a copy, run the test
  │   pass → final.diff · fail → k+1       │◄──
  └────────────────────────────────────────┘
  Nothing is written to the repository. 2.4 promotes final.diff.
```

## Three decisions

**1. The model rewrites numbered spans; PCA writes the diff.** A unified diff needs exact hunk
headers and context lines, which a 1.5B model gets wrong and which cost a container run to
discover. `EDIT 2` + the complete new code for span `[02]` is a contract a small model can hold.
The host then checks everything it can before paying for the container — unknown span, windowed
span, overlapping edits, a file changed since reading, a test file, a syntax error, a no-op — and
builds the diff with `difflib`. Indentation is repaired (models dedent methods); logic is not.

**2. The loop runs on the Mac and calls into the container, never the reverse.**
`ContainerVerifier` mounts the target repository and a patch inbox **read-only** through
`run-in-container.sh`, so the hardening flags still live in exactly one file. A missing report
line, a timeout or unreadable JSON raises `VerifierUnavailable` instead of returning a `Report`:
a harness failure scored as a bad patch would blame the model for Docker.

**3. Every state is on disk before the next step, written atomically.** `state.json` holds one
line per completed attempt; `attempt-NN/` holds the prompt, the answer, the context selection,
the diff and the report. A killed run resumes after the last completed attempt, without
re-running the baseline. Tested by raising `KeyboardInterrupt` mid-run.

## Live, against the real model and the real container

Fixture: `total()` returns `sum(prices) - 1`; the test expects the sum.

| Model | Result | Attempts | Container runs | Wall |
|---|---|---|---|---|
| `qwen2.5-coder:32b` (ceiling) | **fixed** — removed the `- 1` | 1 | 2 (baseline + 1) | 10.5 s |
| `qwen2.5-coder:1.5b-base` | **exhausted** | 4, all refused on the host | 1 (baseline only) | 4.8 s |

The real repository was byte-identical afterwards in both runs.

**What the 1.5B model actually did** is more useful than its verdict:

| Attempt | Answer | Refused because |
|---|---|---|
| 1 | `EDIT 2` — the **right span** — with the code copied unchanged | no-op |
| 2 | the right function, **labelled span 3**, with `- 2` instead of `- 1` | span 3 is a test file |
| 3 | echoed the previous refusal back as text | no EDIT block |
| 4 | span 3 again | test file |

**It held the format every time** — `EDIT n` and a fenced block, from one example in the prompt.
What it lacks is the repair itself. That is the M1 question ("can a small local model drive a
useful loop") answered for one task and one model, as an anecdote rather than a number, and it is
exactly the gap phase 5 trains for. **Four host refusals cost zero container runs**, which is the
point of checking on the host.

## Seen, not acted on

- **Span-id mismatch.** Attempt 2's code begins `def total(` but was labelled span 3. Retargeting
  an edit to the span whose name matches its first `def` would rescue that class of slip. Not
  done: it would have rescued a *wrong* fix here, and it is a guess about intent — it belongs in
  the edit format's design once M1 says how often it happens.
- **Feedback echo.** Attempt 3 quoted the refusal instead of acting on it. Phrasing of the
  feedback is a prompt question, and prompts get tuned against the harness in 3.1, not here.

## Two defects found on the way

- **`python -m pca...` did not resolve inside the container.** Only pytest's `pythonpath` setting
  made `pca` importable there. The bridge raised `VerifierUnavailable` — correctly, not a fake
  fail. `PYTHONPATH=/repo/src` added to the image; `verify()` scrubs the environment before the
  target's tests, so they never see it.
- **Ollama's context window was left at its default**, which truncates an over-long prompt from
  the front with no error. The client now always sends `num_ctx` (4096), asserted in a test.

## Limits, stated

- **The target repository's dependencies are not installed in the container** — pytest only. A
  stdlib-plus-pytest project works; one that imports numpy fails at import, which `verify()`
  reports as `error`, and the loop would try to "fix" it. Per-project images are 2.6/3.x work.
- The edit format can only rewrite spans the context chose. A fix in a function nobody called on
  the failing path is out of reach by construction.

## Gates

| | |
|---|---|
| Host | **90 passed, 10 skipped**; `check_env.py` minimum 82 → **100** collected |
| Container | **47 ran, 47 passed** after the image rebuild |
