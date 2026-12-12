# 22 · Phase 10: PCA runs outside a checkout

Phase 10 closes claim 3a of `docs/PCA adoption review 2026-12-05.md`: the review installed the wheel into a clean
Python 3.12 environment and could not run PCA outside its checkout. FX6 (results/20) declared the dependencies and
the `pca` command; the container runner, the Docker recipes and PCA's own code were still found by checkout path.
Phase 10 ships the runner and the four recipes inside the wheel, mounts the installed package where the checkout's
`src/` was mounted, pins the grammars, and adds `pca doctor`. This file records the release gate's run, the proof
that a wheel built from the worktree works installed. The working notes are in `.orchestrate/phase10/`.

## The gate

`scripts/release_gate.py` copies the tracked and untracked-unignored files to a temp dir, builds an sdist and a
wheel, checks the wheel, then for each Python installs the wheel into a fresh venv and as a uv tool, and drives the
installed `pca` by absolute path from outside the checkout: `--help`, `doctor --build`, `doctor`, then `fix`,
`promote` and `revert` on a fixture repository with one failing test. The fix is answered by a scripted model server
inside the gate (model `pca-scripted`), so no real model was asked and the run is the same every time.

| Measurement | Command | Result |
|---|---|---|
| the gate, Python 3.12.13 and 3.14.4 (uv-managed, uv 0.11.8, Docker 29.8.2) | `python scripts/release_gate.py --json --keep` | **exit 0**, every step ok (`"ok": true`, `"failed": null`); 2026-12-11 14:05, 12 s wall clock, on AC power, fully offline (no `--online`) |
| the build | the gate's build steps | 1.2 s: `pca-0.0.0.tar.gz` and `pca-0.0.0-py3-none-any.whl` |
| the wheel | the gate's `wheel` step | **695,117 bytes, 201 files**; the runner is mode 0755; its Requires-Dist matches `pyproject.toml` |
| the wheel before phase 10 (2026-12-09, `.orchestrate/phase10/facts.md`) | `uv build --wheel --offline` of a `git archive HEAD` copy | 664,574 bytes, 189 files, no runner and no Dockerfile |
| the base stamp, before | the checkout's `docker/Dockerfile` and `docker/entrypoint.sh` | `7f31e439f6ee6558` |
| the base stamp, after | the installed `pca doctor` after `doctor --build`, on each Python | `7f31e439f6ee6558`: equal, so **no image was rebuilt** and phase 9's `pca-sandbox:dev` is untouched |

The five assets in the wheel:

- `pca/_assets/docker/Dockerfile`
- `pca/_assets/docker/entrypoint.sh`
- `pca/_assets/docker/node.Dockerfile`
- `pca/_assets/docker/rust.Dockerfile`
- `pca/_assets/scripts/run-in-container.sh`

## Every step, on each Python

One row per step, generated from the gate's `--json` report (`.orchestrate/phase10/logs/T4-gate.json`); the gate's
temp dir is shortened to `…`. The build steps ran once, before either Python.

| Python | step | result | seconds | evidence |
|---|---|---|---|---|
| build | copy | ok | 0.1 | `460 files` |
| build | build | ok | 1.1 | `pca-0.0.0.tar.gz, pca-0.0.0-py3-none-any.whl` |
| build | wheel | ok | 0.0 | `5 assets, runner 0755, Requires-Dist matches` |
| 3.12.13 | venv | ok | 0.0 | `exit 0` |
| 3.12.13 | install | ok | 0.1 | `exit 0` |
| 3.12.13 | tool-install | ok | 0.0 | `exit 0` |
| 3.12.13 | tool-help | ok | 0.2 | `exit 0` |
| 3.12.13 | help | ok | 0.2 | `exit 0` |
| 3.12.13 | import | ok | 0.0 | `3.12.13 …/venv-3.12/lib/python3.12/site-packages/pca/__init__.py` |
| 3.12.13 | doctor-build | ok | 1.6 | `ok, mode installed, stamp 7f31e439f6ee6558` |
| 3.12.13 | doctor | ok | 0.6 | `ok, mode installed, stamp 7f31e439f6ee6558` |
| 3.12.13 | fix | ok | 1.9 | `fixed in …/runs/fixture-3.12-20261211-140550` |
| 3.12.13 | promote | ok | 0.9 | `1 passed in the real repository; the whole suite does not regress (1 passed)` |
| 3.12.13 | revert | ok | 0.1 | `fixture restored` |
| 3.14.4 | venv | ok | 0.0 | `exit 0` |
| 3.14.4 | install | ok | 0.0 | `exit 0` |
| 3.14.4 | tool-install | ok | 0.0 | `exit 0` |
| 3.14.4 | tool-help | ok | 0.2 | `exit 0` |
| 3.14.4 | help | ok | 0.2 | `exit 0` |
| 3.14.4 | import | ok | 0.0 | `3.14.4 …/venv-3.14/lib/python3.14/site-packages/pca/__init__.py` |
| 3.14.4 | doctor-build | ok | 1.3 | `ok, mode installed, stamp 7f31e439f6ee6558` |
| 3.14.4 | doctor | ok | 0.6 | `ok, mode installed, stamp 7f31e439f6ee6558` |
| 3.14.4 | fix | ok | 1.8 | `fixed in …/runs/fixture-3.14-20261211-140556` |
| 3.14.4 | promote | ok | 1.0 | `1 passed in the real repository; the whole suite does not regress (1 passed)` |
| 3.14.4 | revert | ok | 0.1 | `fixture restored` |

## `pca doctor`, installed

One run of the installed `pca` from the gate's kept 3.12.13 venv, from a directory outside the checkout,
2026-12-11 14:09, against the real Ollama (not the gate's scripted server); exit 0. Paths shortened to
`…/venv-3.12`:

```text
  ok    pca       pca 0.0.0 · Python 3.12.13 · installed · …/venv-3.12/lib/python3.12/site-packages/pca
  ok    assets    runner and 4 recipes under …/venv-3.12/lib/python3.12/site-packages/pca/_assets · recipe stamp 7f31e439f6ee6558
  ok    docker    server 29.8.2
  ok    sandbox   contained · pca-sandbox:dev stamp 7f31e439f6ee6558 · pca from /repo/src/pca/__init__.py
  ok    model     qwen3-coder:30b on http://127.0.0.1:11434 · server 0.20.0
  ok    languages python, typescript, tsx, javascript, rust parse · tree-sitter 0.26.1
  ok    images    pca-node:dev (stamp cd1fed42861509cb) · pca-rust:dev (stamp bb6c97de193f50d6) · 15 pca-env image(s)
```

## What stays open

- The CI workflow `.github/workflows/release-gate.yml` (T6) runs the same gate online on `ubuntu-latest`, on Python
  3.12 and 3.14. It has not run yet: it runs once SK pushes it.
- `--live-model` was not run: no real model has repaired the fixture through the installed `pca`.
- The 3.14 install needed one approved metadata-only fetch on 2026-12-11: uv's cache held tree-sitter 0.26.1's cp314
  wheel but not its metadata, so the first offline 3.14 install failed. After the fetch (the index page and the
  `.whl.metadata`, no wheel, no install) the wheel resolves offline on 3.14 (`.orchestrate/phase10/facts.md`,
  "Correction: 3.14 offline resolution needed the cp314 wheel's metadata").
- `pca eval`, the board and the phase 1 suite remain checkout tools: an installed `pca eval` refuses and says so.
- The phase 1 container suite's count and the host suite (PLAN's gate, item 4, apart from the stamp) are not part of
  the gate's report, so they are not recorded here.
- The file number 22 assumes phase 9 keeps only results/21; if phase 9 adds more, renumber this file at the merge.
