# 04 — The model client (phase 2.1)

**2026-11-21 · Mac · Ollama 0.40.13.** `src/pca/model/client.py`, `scripts/probe-fim.py`.

## What it is

One small synchronous client per runtime, same surface on both:

| | FIM | Chat | How the format is proven |
|---|---|---|---|
| `OllamaClient(model)` | `/api/generate` with `suffix` | `/api/chat` | `/api/show` template must contain `.Suffix` **and** the family's three sentinels |
| `LlamaCppClient(family)` | `/infill` | `/v1/chat/completions` | each sentinel must tokenize to **exactly one** token via `/tokenize` |

Neither ever writes a sentinel into a prompt. The runtime builds the FIM prompt from the model's
own template; this code only refuses when that template is not the one the family needs.

## The live probe, against what is installed today

```
REFUSED      qwen2.5:1.5b             not a known FIM family
FAIL         qwen2.5-coder:32b        family=qwen-coder  2/3
    ok  want='a + b'          got='a + b'
    ok  want='n % 2 == 0'     got='n % 2 == 0'
    BAD want='sorted(names)'  got="sorted(names)  # returns a new list ...\nassert names == ..."  stop=length
REFUSED      qwen3-coder:30b          template has no .Suffix slot
UNAVAILABLE  qwen2.5-coder:1.5b-base  404 model not found
exit=1
```

All four verdicts show up on the first run, and each one is a real finding:

- **`qwen3-coder:30b` is refused.** Its Ollama template has no suffix slot. Without the check, a
  FIM request would have come back as plain generation from the prefix alone — fluent, never an
  error, and wrong. This is the trap 2.1 exists to close, and it is in a model already on the disk.
- **`qwen2.5-coder:32b` (the instruct tag) writes the right middle and then keeps going.** Its
  continuation is a *different* assert from the suffix, so the suffix-echo cut does not fire; it
  stops only at the 32-token limit. The probe reports it rather than hiding it because it asks for
  the middle *exactly*. This is the over-generation shape the plan warned about, measured.
- **The model the plan is built around is not installed.** `qwen2.5-coder:1.5b-base` (~1 GB) has
  to be pulled before any FIM number is recorded. Until it passes this probe, 2.2 onwards has
  nothing trustworthy to stand on.

## The gate, after pulling the target model

```
PASS         qwen2.5-coder:1.5b-base  family=qwen-coder  3/3
    ok  want='a + b'            got='a + b'          stop=stop
    ok  want='n % 2 == 0'       got='n % 2 == 0'     stop=stop
    ok  want='sorted(names)'    got='sorted(names)'  stop=stop
exit=0
```

The base 1.5B model stops cleanly where the 32B instruct tag ran on: a base model trained on FIM
emits end-of-text at the end of the middle, while an instruct tag has learned to keep explaining.
That is evidence for the plan's choice of base over instruct for the tab model. **2.1 is done.**

## Open, and deliberately not decided here

**Single-line holes.** When the cursor is mid-line and the suffix starts with a newline, the
middle almost always belongs on one line. Cutting at the first newline in that case would have
turned the 32B row into a pass. That is a policy about what the *editor* wants, and it would also
hide over-generation from the measurement — so it waits for the `pca complete` design in 2.5, and
when it lands the raw text stays on the `Completion` as it does for `ran_on` now.

## Gates

| | |
|---|---|
| Host | **52 passed, 10 skipped** (`pytest`), `check_env.py` minimum raised 47 → **62** collected |
| Container | **47 ran, 47 passed**, unchanged — now with its two suite paths named, so host-only code (this) cannot move the boundary's count or pull `httpx` into the image |
| Unit | 15 tests in `src/pca/model/tests/`, fake servers via `httpx.MockTransport`, no network |
