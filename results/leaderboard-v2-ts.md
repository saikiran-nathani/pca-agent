# The board: PCA against goose, OpenCode and Cline on the same local models

*Labelled set `v2-ts` only (D6).*

*Generated 2026-12-07 08:21 from `results/store/records.jsonl` by `pca eval leaderboard`. Do not edit by hand.*

Every agent gets the same task (the failing test and its output), the same model through the same logging proxy, one seed, and the same check: the item's tests pass and the whole suite fails nothing new. Each rival runs in a container whose only way out is that proxy.

## The headline: PCA at 7B against each rival at 30B

| Agent · model | Fixed | Tokens per fix | Median time to a fix | Tiers |
|---|---|---|---|---|
| goose · `qwen3-coder:30b` | 1/10 | 1738k | 299.8 s | tier 1 (existing tests): 1 |
| opencode · `qwen3-coder:30b` | 2/10 | 1338k | 152.9 s | tier 1 (existing tests): 2 |
| cline · `qwen3-coder:30b` | 1/10 | 3736k | 213.0 s | tier 1 (existing tests): 1 |

## Every cell

| Model | Agent | Fixed | Tokens per fix | Median s to a fix | CPU s per item | Largest fix (sites) | Timed out | Offline | Survives a kill | Tiers |
|---|---|---|---|---|---|---|---|---|---|---|
| `qwen3-coder:30b` | pca | 4/10 | 48k | 26.5 | 1.9 | 1 | 0 | yes | not measured | tier 1 (existing tests): 4 |
| `qwen3-coder:30b` | goose | 1/10 | 1738k | 299.8 | 1.4 | 1 | 8 | yes | not measured | tier 1 (existing tests): 1 |
| `qwen3-coder:30b` | opencode | 2/10 | 1338k | 152.9 | 5.9 | 2 | 6 | yes | not measured | tier 1 (existing tests): 2 |
| `qwen3-coder:30b` | cline | 1/10 | 3736k | 213.0 | 6.4 | 1 | 8 | yes | not measured | tier 1 (existing tests): 1 |

## Item by item

| Item | pca @ 30b | goose @ 30b | opencode @ 30b | cline @ 30b |
|---|---|---|---|---|
| `cheerio-0aecc7c` | no | cap | cap | cap |
| `cheerio-0f10a16` | **fixed** | cap | no | cap |
| `cheerio-815ba8a` | no | cap | cap | cap |
| `cheerio-87ae2f3` | **fixed** | **fixed** | cap | cap |
| `cheerio-d44af0f` | **fixed** | cap | cap | cap |
| `dayjs-361be5c` | no | cap | **fixed** | no |
| `dayjs-4f45012` | no | cap | cap | cap |
| `dayjs-5470a15` | no | cap | no | cap |
| `dayjs-a9d7d03` | **fixed** | cap | **fixed** | **fixed** |
| `dayjs-b575c81` | no | no | cap | cap |

## Notes

- Calls with no token count (a stream cut off mid-answer), so tokens per fix undercount: cline at `qwen3-coder:30b` 2.
- Temperature pinned by the proxy, the one change the board makes to a rival's requests: cline at `qwen3-coder:30b` to 0.0.
- Cells whose rows mix code versions or images (each item's newest row counts; none is dropped): pca at `qwen3-coder:30b`: code a938b50a5568 (5), b7ca87cdc83f (5); goose at `qwen3-coder:30b`: code a938b50a5568 (5), b7ca87cdc83f (5); opencode at `qwen3-coder:30b`: code a938b50a5568 (5), b7ca87cdc83f (5).
