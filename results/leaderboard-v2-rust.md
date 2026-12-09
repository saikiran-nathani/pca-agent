# The board: PCA against goose, OpenCode and Cline on the same local models

*Labelled set `v2-rust` only (D6).*

*Generated 2026-12-09 01:37 from `results/store/records.jsonl` by `pca eval leaderboard`. Do not edit by hand.*

Every agent gets the same task (the failing test and its output), the same model through the same logging proxy, one seed, and the same check: the item's tests pass and the whole suite fails nothing new. Each rival runs in a container whose only way out is that proxy.

## The headline: PCA at 7B against each rival at 30B

| Agent · model | Fixed | Tokens per fix | Median time to a fix | Tiers |
|---|---|---|---|---|
| goose · `qwen3-coder:30b` | 1/6 | 1575k | 174.5 s | tier 1 (existing tests): 1 |
| opencode · `qwen3-coder:30b` | 0/6 | — | — | — |
| cline · `qwen3-coder:30b` | 0/6 | — | — | — |

## Every cell

| Model | Agent | Fixed | Tokens per fix | Median s to a fix | CPU s per item | Largest fix (sites) | Timed out | Offline | Survives a kill | Tiers |
|---|---|---|---|---|---|---|---|---|---|---|
| `qwen3-coder:30b` | pca | 1/6 | 107k | 49.6 | 0.9 | 7 | 2 | yes | not measured | tier 1 (existing tests): 1 |
| `qwen3-coder:30b` | goose | 1/6 | 1575k | 174.5 | 52.5 | 1 | 4 | yes | not measured | tier 1 (existing tests): 1 |
| `qwen3-coder:30b` | opencode | 0/6 | — | — | 63.5 | — | 4 | yes | not measured | — |
| `qwen3-coder:30b` | cline | 0/6 | — | — | 62.1 | — | 5 | yes | not measured | — |

## Item by item

| Item | pca @ 30b | goose @ 30b | opencode @ 30b | cline @ 30b |
|---|---|---|---|---|
| `fd-8e7a1ab` | no | cap | cap | cap |
| `fd-90f6ada` | no | cap | cap | cap |
| `fd-cffdbfe` | **fixed** | cap | cap | cap |
| `fd-ed47664` | no | **fixed** | cap | cap |
| `insta-24f32aa` | cap | cap | no | no |
| `insta-c688b96` | cap | no | no | cap |

## Notes

- Temperature pinned by the proxy, the one change the board makes to a rival's requests: cline at `qwen3-coder:30b` to 0.0.
