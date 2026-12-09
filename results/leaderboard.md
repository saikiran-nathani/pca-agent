# The board: PCA against goose, OpenCode and Cline on the same local models

*Generated 2026-12-06 15:16 from `results/store/records.jsonl` by `pca eval leaderboard`. Do not edit by hand.*

Every agent gets the same task (the failing test and its output), the same model through the same logging proxy, one seed, and the same check: the item's tests pass and the whole suite fails nothing new. Each rival runs in a container whose only way out is that proxy.

## The headline: PCA at 7B against each rival at 30B

| Agent · model | Fixed | Tokens per fix | Median time to a fix | Tiers |
|---|---|---|---|---|
| pca · `qwen2.5-coder:7b` | 2/22 | 214k | 46.8 s | tier 1 (existing tests): 2 |
| goose · `qwen3-coder:30b` | 4/22 | 936k | 118.4 s | tier 1 (existing tests): 4 |
| opencode · `qwen3-coder:30b` | 6/22 | 781k | 89.1 s | tier 1 (existing tests): 6 |
| cline · `qwen3-coder:30b` | 6/22 | 731k | 124.6 s | tier 1 (existing tests): 6 |

## Every cell

| Model | Agent | Fixed | Tokens per fix | Median s to a fix | CPU s per item | Largest fix (sites) | Timed out | Offline | Survives a kill | Tiers |
|---|---|---|---|---|---|---|---|---|---|---|
| `qwen2.5-coder:1.5b` | pca | 0/22 | — | — | — | — | 0 | yes | not measured | — |
| `qwen2.5-coder:1.5b` | goose | 0/22 | — | — | — | — | 0 | yes | not measured | — |
| `qwen2.5-coder:1.5b` | opencode | 0/22 | — | — | — | — | 1 | yes | not measured | — |
| `qwen2.5-coder:1.5b` | cline | 0/2 (incomplete) | — | — | — | — | 2 | yes | not measured | — |
| `qwen2.5-coder:7b` | pca | 2/22 | 214k | 46.8 | — | 1 | 0 | yes | not measured | tier 1 (existing tests): 2 |
| `qwen2.5-coder:7b` | goose | 0/22 | — | — | — | — | 0 | yes | not measured | — |
| `qwen2.5-coder:7b` | opencode | 0/22 | — | — | — | — | 0 | yes | not measured | — |
| `qwen2.5-coder:7b` | cline | 0/22 | — | — | — | — | 22 | yes | not measured | — |
| `qwen3-coder:30b` | pca | 10/22 | 33k | 29.9 | — | 3 | 0 | yes | yes 1/1 | tier 1 (existing tests): 10 |
| `qwen3-coder:30b` | goose | 4/22 | 936k | 118.4 | — | 3 | 16 | yes | yes 3/3 | tier 1 (existing tests): 4 |
| `qwen3-coder:30b` | opencode | 6/22 | 781k | 89.1 | — | 3 | 15 | yes | no 0/1 | tier 1 (existing tests): 6 |
| `qwen3-coder:30b` | cline | 6/22 | 731k | 124.6 | — | 3 | 15 | yes | not measured | tier 1 (existing tests): 6 |

## Item by item

| Item | pca @ 1.5b | goose @ 1.5b | opencode @ 1.5b | cline @ 1.5b | pca @ 7b | goose @ 7b | opencode @ 7b | cline @ 7b | pca @ 30b | goose @ 30b | opencode @ 30b | cline @ 30b |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| `humanize-08cf2c3` | no | no | no | cap | no | no | no | cap | **fixed** | cap | cap | cap |
| `humanize-0a06a3d` | no | no | no | cap | **fixed** | no | no | cap | **fixed** | **fixed** | **fixed** | **fixed** |
| `humanize-0f5d294` | no | no | no | — | no | no | no | cap | no | cap | cap | cap |
| `humanize-11e62ee` | no | no | no | — | no | no | no | cap | no | cap | cap | cap |
| `humanize-318888d` | no | no | no | — | no | no | no | cap | no | cap | cap | cap |
| `humanize-38c9968` | no | no | no | — | no | no | no | cap | **fixed** | no | cap | cap |
| `humanize-392aef7` | no | no | no | — | no | no | no | cap | **fixed** | cap | cap | cap |
| `humanize-6d89dfa` | no | no | no | — | no | no | no | cap | no | cap | cap | cap |
| `humanize-7574e0c` | no | no | no | — | no | no | no | cap | no | cap | cap | no |
| `humanize-823ad60` | no | no | no | — | no | no | no | cap | no | cap | cap | cap |
| `humanize-906a38c` | no | no | no | — | no | no | no | cap | **fixed** | cap | cap | cap |
| `humanize-9627694` | no | no | no | — | no | no | no | cap | no | cap | cap | **fixed** |
| `humanize-984526c` | no | no | no | — | no | no | no | cap | **fixed** | cap | no | cap |
| `humanize-a47a89e` | no | no | no | — | no | no | no | cap | no | cap | cap | cap |
| `humanize-a79fb3a` | no | no | no | — | no | no | no | cap | **fixed** | cap | **fixed** | **fixed** |
| `humanize-b48b37b` | no | no | no | — | no | no | no | cap | **fixed** | cap | **fixed** | cap |
| `humanize-ba532d9` | no | no | no | — | no | no | no | cap | no | **fixed** | **fixed** | **fixed** |
| `humanize-c2c410c` | no | no | no | — | **fixed** | no | no | cap | **fixed** | cap | cap | cap |
| `humanize-ca892b3` | no | no | cap | — | no | no | no | cap | no | no | cap | cap |
| `humanize-d7f5dc5` | no | no | no | — | no | no | no | cap | no | **fixed** | **fixed** | **fixed** |
| `humanize-e46732e` | no | no | no | — | no | no | no | cap | no | cap | cap | cap |
| `humanize-ffdf407` | no | no | no | — | no | no | no | cap | **fixed** | **fixed** | **fixed** | **fixed** |

## The model ladder (PLAN 5.3)

| Procedure | Fixed | Median time to a fix | Mean time per item | Fixed by | Tiers |
|---|---|---|---|---|---|
| `ladder[qwen2.5-coder:7b,qwen3-coder:30b] loop+plan-3` from `qwen2.5-coder:1.5b` | 10/22 | 127.0 s | 184.2 s | qwen3-coder:30b 8, qwen2.5-coder:7b 2 | tier 1 (existing tests): 10 |
| `qwen3-coder:30b` alone | 10/22 | 30.3 s | 63.3 s | — | tier 1 (existing tests): 10 |

## The frontier ceiling: PCA on a frontier model

Through the user's Claude subscription (`claude -p`, no tools). PCA only; the service chooses its own sampling.

| Model | Fixed | Tokens per fix | Median time to a fix | Mean time per item | Tiers |
|---|---|---|---|---|---|
| `claude-cli:claude-opus-5-5` | 22/22 | 11k | 20.6 s | 26.9 s | tier 1 (existing tests): 22 |

## PCA on the held-out half, scored once (PLAN 5.4)

Run `2026-12-01T14:09:42`, `qwen3-coder:30b`, the default procedure; repositories PCA was never developed on.

| Repository | Fixed | Median time to a fix | Tiers |
|---|---|---|---|
| cachetools | 7/44 | 21.6 s | tier 1 (existing tests): 7 |
| marshmallow | 10/43 | 48.0 s | tier 1 (existing tests): 10 |
| python-slugify | 0/5 | — | — |
| **all** | **17/92** | 23.0 s | tier 1 (existing tests): 17 |

## Notes

- Calls with no token count (a stream cut off mid-answer), so tokens per fix undercount: opencode at `qwen2.5-coder:1.5b` 1; pca at `qwen2.5-coder:7b` 1; cline at `qwen2.5-coder:7b` 15; goose at `qwen3-coder:30b` 4; opencode at `qwen3-coder:30b` 3; cline at `qwen3-coder:30b` 6.
- Temperature pinned by the proxy, the one change the board makes to a rival's requests: cline at `qwen2.5-coder:1.5b` to 0.0; cline at `qwen2.5-coder:7b` to 0.0; cline at `qwen3-coder:30b` to 0.0.
- Patches that touched a test file (those files were dropped before scoring): goose at `qwen3-coder:30b` 1.
- Cells with no CPU time recorded, so their CPU column is blank, not zero: all 12.
- Incomplete cells (fewer than 22 items): cline at `qwen2.5-coder:1.5b` 2.
