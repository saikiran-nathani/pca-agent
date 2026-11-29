# 08 — The CLI and per-project environments (phases 2.5, 2.6)

**2026-11-28 · Mac + container.** `src/pca/cli.py`, `src/pca/agent/env.py`, `scripts/pca`;
14 + 14 tests in `src/pca/agent/tests/test_{cli,env}.py`; one new container case in
`src/pca/sandbox/tests/test_verify.py`.

## 2.5 · The CLI, JSON first

```
pca fix TEST_ID... [--repo] [--model] [--max-attempts] [--budget] [--resume RUN]
pca promote RUN [--no-verify] · pca revert RUN · pca recover RUN · pca status [RUN]
pca env [--repo] [--check]
```

**One result dict per command.** `--json` prints it as exactly one JSON object; the human view is
rendered from the same dict, so the two cannot disagree (DECISIONS S11). Run it with
`scripts/pca` — no install, it sets `PYTHONPATH` and uses the repo's venv.

**Exit codes are part of the contract, and harness failures are never "not fixed":**

| Code | Meaning | Examples |
|---|---|---|
| 0 | done | fixed · already passing · verified · nothing to do · status read |
| 1 | ran, did not get there | exhausted · no_progress · promotion refused · env not built (`--check`) |
| 2 | could not run | bad arguments · Docker down · model server down · not a run folder |

A model server that dies mid-run returns 2 **with a `resume` command**; tested: the resumed run
continues from the saved baseline and finishes `fixed`. `tokens_sent_off_machine` is 0 for a
loopback model URL and the full count for anything else — computed, not asserted.

**Live, 2026-11-28** (`qwen2.5-coder:32b`, the fixture repo):

```
fix       fixed · 1 attempt · 12 s · 0 tokens sent off this machine    exit 0
promote   verified · 1 passed in the real repository                    exit 0
revert    reverted · restored 1 file(s)                                 exit 0
status    fixed  reverted  calc-20261128-195301
```

`pca explain` and `pca complete` moved to phase 4.8, where the index and gateway they need exist.

## 2.6 · Per-project environments

`verify()` runs with `--network none`, so a suite importing anything outside the standard library
died at import — the known limit in `results/06`. Now:

```
pca env --repo R      detect deps → docker build FROM pca-sandbox:dev → pca-env:<key>   ← network, once
pca fix ...           the bridge finds pca-env:<key> and runs the tests in it           ← network off
```

| Rule | Why |
|---|---|
| **Never install the project, only its dependencies** | An installed copy of the package would be imported instead of the patched scratch copy. Every verify would score unpatched code, with no error. `-e .`, `.`, repo paths and the project's own name are dropped and reported |
| **The scratch copy, and its `src/`, go first on `PYTHONPATH`** (`verify._env`) | The other half of the rule above. **Proven in the container:** a src-layout package fails unpatched and passes patched — without the change it would be `error` (ModuleNotFoundError) |
| **The key hashes the requirements and the base image's recipe** | A changed `docker/Dockerfile` makes every env image stale; the lookup misses instead of running on an old stack |
| **No env image → the bridge refuses with the command** | Falling back to the bare image would make the suite die at import, and the loop would spend its attempts "fixing" an ImportError |
| **Wheels only** (`--only-binary=:all:`) | The image has no compiler. A dependency without a wheel fails at `pca env`, visibly, instead of half-installing |
| **The sandbox keeps its own pytest** | A project pinning an old pytest could break `verify()`'s JUnit parsing; the pin is ignored and reported |

**Sources, first found wins:** `uv.lock` (exported `--frozen --no-emit-project --all-groups`) ·
`requirements*.txt` (following `-r` includes, dropping index and constraint lines) ·
`pyproject.toml` (dependencies, the `test`/`tests`/`testing`/`dev` extras, PEP 735 groups).
A `requires-python` above the image's 3.12 is warned.

**On this repository itself:** `pca env --check` found `requirements/dev.txt`, kept ruff and mypy,
ignored the project's pytest pins with a warning, and reported `not built`, exit 1.

## 2.6 live, 2026-11-28 (approved by SK)

A test repository written for this: `src/` layout, `attrs==23.2.0` in `requirements.txt`, a
project name in `pyproject.toml`, and a bug — `stock_value()` ignores quantity.

```
pca fix  (before env)   error: needs its dependencies (requirements.txt) … Run: pca env --repo …   exit 2
pca env --check         not built  pca-env:65b518875b2b3f78                                          exit 1
pca env                 built      pca-env:65b518875b2b3f78 · 1 requirement · 1.7 s                  exit 0
  inside, network none: attrs 23.2.0 · pytest 9.2.0 (the sandbox's) · project installed? False
pca fix                 baseline fail "assert 3 == 25" → span [2] → verify pass → fixed · 1 attempt · 11 s   exit 0
pca promote             verified · 1 passed in the real repository                                   exit 0
pca revert              reverted · restored 1 file                                                   exit 0
```

**The baseline is the proof.** It failed on an *assertion*, not at import: with the network off,
`attrs` came from the env image and the `src/` package came from the scratch copy. The model's fix
was `sum(i.price * i.quantity for i in items)`.

The 1.7 s build reflects one small pure-Python wheel on top of a cached base image; a real
project's first build will take longer.

## Not yet done

- **The phase 2 gate**: `pca fix` closing a real failing test in a repository that is not this one
  and has third-party dependencies, with the network down. Needs a repository you choose.

## Gates

| | |
|---|---|
| Host | **131 passed, 11 skipped**; `check_env.py` minimum 113 → **142** collected |
| Container | **48 ran, 48 passed** (was 47): the src-layout case |
