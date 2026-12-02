# Measurement report: phases 3 to 5

Regenerated from `results/store/records.jsonl` (4029 records). Do not edit by hand.

## Context recall at budget

Share of items whose context shows every line the human fix changes, visible and editable.

| Budget | Items | Full recall | Hunks covered | Mean context tokens |
|---|---|---|---|---|
| 512 | 22 | 9 | 17/40 | 466 |
| 1024 | 22 | 17 | 28/40 | 911 |
| 2048 | 22 | 21 | 37/40 | 1547 |
| 4096 | 22 | 22 | 40/40 | 2282 |

## The oracle, end to end

A model that answers with the real fix whenever its context shows the lines the fix changes. Anything but `fixed` is an infrastructure fault.

| Item | Status | Attempts | Layer | Detail |
|---|---|---|---|---|
| `humanize-08cf2c3` | fixed | 1 | delivered |  |
| `humanize-0a06a3d` | fixed | 1 | delivered |  |
| `humanize-0f5d294` | fixed | 2 | delivered |  |
| `humanize-11e62ee` | fixed | 1 | delivered |  |
| `humanize-318888d` | fixed | 1 | delivered |  |
| `humanize-38c9968` | fixed | 1 | delivered |  |
| `humanize-392aef7` | fixed | 1 | delivered |  |
| `humanize-6d89dfa` | fixed | 1 | delivered |  |
| `humanize-7574e0c` | fixed | 1 | delivered |  |
| `humanize-823ad60` | fixed | 1 | delivered |  |
| `humanize-906a38c` | fixed | 1 | delivered |  |
| `humanize-9627694` | fixed | 1 | delivered |  |
| `humanize-984526c` | fixed | 1 | delivered |  |
| `humanize-a47a89e` | fixed | 1 | delivered |  |
| `humanize-a79fb3a` | fixed | 1 | delivered |  |
| `humanize-b48b37b` | fixed | 1 | delivered |  |
| `humanize-ba532d9` | fixed | 1 | delivered |  |
| `humanize-c2c410c` | fixed | 1 | delivered |  |
| `humanize-ca892b3` | fixed | 1 | delivered |  |
| `humanize-d7f5dc5` | fixed | 1 | delivered |  |
| `humanize-e46732e` | fixed | 1 | delivered |  |
| `humanize-ffdf407` | fixed | 1 | delivered |  |

Where fixes are lost, by layer:

- **delivered**: 22

## Real models, the real loop

Each item: the loop with the model below, whole-suite check on. One run per item per model.

| Model | Items | Fixed | Mean attempts | Mean seconds |
|---|---|---|---|---|
| `claude-cli:claude-opus-5-5 [loop+plan-3] @042625` | 22 | **22** | 1.1 | 27 |
| `qwen2.5-coder:1.5b [ladder[qwen2.5-coder:7b,qwen3-coder:30b] loop+plan-3] @ebdb50` | 22 | **10** | 6.3 | 184 |
| `qwen2.5-coder:32b @?` | 22 | **3** | 3.7 | 207 |
| `qwen3-coder:30b + advertise-create,import-seeds,lenient-docstring,stable-prefix,widen-retry @20434e` | 22 | **10** | 3.0 | 38 |
| `qwen3-coder:30b + advertise-create,import-seeds,lenient-docstring,widen-retry @20434e` | 22 | **9** | 3.0 | 48 |
| `qwen3-coder:30b + multi-node @313e15` | 22 | **7** | 6.8 | 62 |
| `qwen3-coder:30b + multi-node @471852` | 22 | **7** | 4.7 | 37 |
| `qwen3-coder:30b + multi-node @c7b867` | 22 | **9** | 6.9 | 71 |
| `qwen3-coder:30b + multi-node-fallback @7e8a90` | 22 | **10** | 6.2 | 61 |
| `qwen3-coder:30b + static-check @471852` | 22 | **8** | 3.2 | 44 |
| `qwen3-coder:30b + static-check @8ac11b` | 22 | **8** | 3.1 | 46 |
| `qwen3-coder:30b + zoom-signatures @0f0b4e` | 22 | **8** | 3.1 | 42 |
| `qwen3-coder:30b + zoom-signatures @29a76c` | 22 | **9** | 3.0 | 40 |
| `qwen3-coder:30b + zoom-signatures @471852` | 22 | **10** | 2.9 | 43 |
| `qwen3-coder:30b + zoom-signatures @51d221` | 22 | **8** | 3.1 | 45 |
| `qwen3-coder:30b @20434e` | 22 | **8** | 3.0 | 40 |
| `qwen3-coder:30b @313e15` | 22 | **8** | 3.1 | 43 |
| `qwen3-coder:30b @471852` | 22 | **8** | 3.1 | 39 |
| `qwen3-coder:30b @?` | 22 | **8** | 3.0 | 41 |
| `qwen3-coder:30b @d08bd6` | 22 | **8** | 3.1 | 44 |
| `qwen3-coder:30b [loop+plan-3] @5c6470` | 114 | **27** | 6.8 | 141 |
| `qwen3-coder:30b [loop+plan-3] @ebdb50` | 22 | **0** | 0.0 | 0 |

| Item | `claude-cli:claude-opus-5-5 [loop+plan-3] @042625` | `qwen2.5-coder:1.5b [ladder[qwen2.5-coder:7b,qwen3-coder:30b] loop+plan-3] @ebdb50` | `qwen2.5-coder:32b @?` | `qwen3-coder:30b + advertise-create,import-seeds,lenient-docstring,stable-prefix,widen-retry @20434e` | `qwen3-coder:30b + advertise-create,import-seeds,lenient-docstring,widen-retry @20434e` | `qwen3-coder:30b + multi-node @313e15` | `qwen3-coder:30b + multi-node @471852` | `qwen3-coder:30b + multi-node @c7b867` | `qwen3-coder:30b + multi-node-fallback @7e8a90` | `qwen3-coder:30b + static-check @471852` | `qwen3-coder:30b + static-check @8ac11b` | `qwen3-coder:30b + zoom-signatures @0f0b4e` | `qwen3-coder:30b + zoom-signatures @29a76c` | `qwen3-coder:30b + zoom-signatures @471852` | `qwen3-coder:30b + zoom-signatures @51d221` | `qwen3-coder:30b @20434e` | `qwen3-coder:30b @313e15` | `qwen3-coder:30b @471852` | `qwen3-coder:30b @?` | `qwen3-coder:30b @d08bd6` | `qwen3-coder:30b [loop+plan-3] @5c6470` | `qwen3-coder:30b [loop+plan-3] @ebdb50` |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| `cachetools-01eba78` | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | unseeded | — |
| `cachetools-163d67d` | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | exhausted | — |
| `cachetools-18e5930` | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | exhausted | — |
| `cachetools-1a015dc` | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | exhausted | — |
| `cachetools-2609f06` | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | exhausted | — |
| `cachetools-36d4e87` | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | exhausted | — |
| `cachetools-41e4b16` | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | exhausted | — |
| `cachetools-43596b2` | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | exhausted | — |
| `cachetools-4eb0ad9` | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | unseeded | — |
| `cachetools-4ec4a67` | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | unseeded | — |
| `cachetools-56e0fd5` | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | **fixed** | — |
| `cachetools-57d2e48` | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | **fixed** | — |
| `cachetools-5af4208` | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | **fixed** | — |
| `cachetools-5cf074f` | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | exhausted | — |
| `cachetools-6ddbca1` | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | unseeded | — |
| `cachetools-7388397` | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | unseeded | — |
| `cachetools-77ae12c` | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | exhausted | — |
| `cachetools-7cfc812` | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | exhausted | — |
| `cachetools-814c057` | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | exhausted | — |
| `cachetools-86352ae` | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | unseeded | — |
| `cachetools-8a85ef7` | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | **fixed** | — |
| `cachetools-902dce4` | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | exhausted | — |
| `cachetools-95e6add` | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | exhausted | — |
| `cachetools-9b7fe6c` | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | **fixed** | — |
| `cachetools-a6f073a` | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | **fixed** | — |
| `cachetools-aa73a19` | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | exhausted | — |
| `cachetools-b34643f` | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | exhausted | — |
| `cachetools-bb4b37c` | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | exhausted | — |
| `cachetools-bcf9e81` | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | exhausted | — |
| `cachetools-c0fdf6a` | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | exhausted | — |
| `cachetools-c17b0e3` | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | unseeded | — |
| `cachetools-c8b4ee2` | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | unseeded | — |
| `cachetools-d0efb77` | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | unseeded | — |
| `cachetools-d359866` | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | unseeded | — |
| `cachetools-d7b2423` | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | exhausted | — |
| `cachetools-da5819a` | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | exhausted | — |
| `cachetools-e0b98aa` | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | exhausted | — |
| `cachetools-e142483` | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | unseeded | — |
| `cachetools-e963102` | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | unseeded | — |
| `cachetools-eb672f8` | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | exhausted | — |
| `cachetools-ec0b97b` | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | exhausted | — |
| `cachetools-f6066eb` | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | unseeded | — |
| `cachetools-fa81485` | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | **fixed** | — |
| `cachetools-fd503ad` | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | exhausted | — |
| `humanize-08cf2c3` | **fixed** | **fixed** | exhausted | **fixed** | exhausted | exhausted | exhausted | **fixed** | **fixed** | **fixed** | **fixed** | **fixed** | **fixed** | **fixed** | **fixed** | exhausted | **fixed** | **fixed** | exhausted | **fixed** | **fixed** | crash |
| `humanize-0a06a3d` | **fixed** | **fixed** | **fixed** | **fixed** | **fixed** | **fixed** | **fixed** | **fixed** | **fixed** | **fixed** | **fixed** | **fixed** | **fixed** | **fixed** | **fixed** | **fixed** | **fixed** | **fixed** | **fixed** | **fixed** | **fixed** | crash |
| `humanize-0f5d294` | **fixed** | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | crash |
| `humanize-11e62ee` | **fixed** | exhausted | exhausted | **fixed** | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | **fixed** | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | crash |
| `humanize-318888d` | **fixed** | exhausted | exhausted | exhausted | **fixed** | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | **fixed** | exhausted | exhausted | **fixed** | exhausted | exhausted | crash |
| `humanize-38c9968` | **fixed** | **fixed** | exhausted | **fixed** | **fixed** | **fixed** | **fixed** | **fixed** | **fixed** | **fixed** | **fixed** | **fixed** | **fixed** | **fixed** | **fixed** | **fixed** | **fixed** | **fixed** | **fixed** | **fixed** | **fixed** | crash |
| `humanize-392aef7` | **fixed** | **fixed** | exhausted | **fixed** | exhausted | **fixed** | **fixed** | **fixed** | **fixed** | **fixed** | **fixed** | **fixed** | **fixed** | **fixed** | **fixed** | **fixed** | **fixed** | **fixed** | **fixed** | **fixed** | **fixed** | crash |
| `humanize-6d89dfa` | **fixed** | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | crash |
| `humanize-7574e0c` | **fixed** | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | crash |
| `humanize-823ad60` | **fixed** | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | crash |
| `humanize-906a38c` | **fixed** | **fixed** | exhausted | **fixed** | **fixed** | exhausted | **fixed** | **fixed** | **fixed** | exhausted | exhausted | exhausted | **fixed** | **fixed** | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | **fixed** | crash |
| `humanize-9627694` | **fixed** | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | crash |
| `humanize-984526c` | **fixed** | **fixed** | exhausted | exhausted | **fixed** | **fixed** | **fixed** | **fixed** | **fixed** | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | **fixed** | crash |
| `humanize-a47a89e` | **fixed** | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | crash |
| `humanize-a79fb3a` | **fixed** | **fixed** | exhausted | **fixed** | **fixed** | **fixed** | **fixed** | **fixed** | **fixed** | **fixed** | **fixed** | **fixed** | **fixed** | **fixed** | **fixed** | **fixed** | **fixed** | **fixed** | **fixed** | **fixed** | **fixed** | crash |
| `humanize-b48b37b` | **fixed** | **fixed** | **fixed** | **fixed** | **fixed** | **fixed** | exhausted | **fixed** | **fixed** | **fixed** | **fixed** | **fixed** | **fixed** | **fixed** | **fixed** | **fixed** | **fixed** | **fixed** | **fixed** | **fixed** | **fixed** | crash |
| `humanize-ba532d9` | **fixed** | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | crash |
| `humanize-c2c410c` | **fixed** | **fixed** | exhausted | **fixed** | **fixed** | **fixed** | **fixed** | **fixed** | **fixed** | **fixed** | **fixed** | **fixed** | **fixed** | **fixed** | **fixed** | **fixed** | **fixed** | **fixed** | **fixed** | **fixed** | **fixed** | crash |
| `humanize-ca892b3` | **fixed** | exhausted | **fixed** | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | crash |
| `humanize-d7f5dc5` | **fixed** | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | crash |
| `humanize-e46732e` | **fixed** | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | exhausted | crash |
| `humanize-ffdf407` | **fixed** | **fixed** | exhausted | **fixed** | **fixed** | exhausted | exhausted | exhausted | **fixed** | **fixed** | **fixed** | **fixed** | **fixed** | **fixed** | **fixed** | **fixed** | **fixed** | **fixed** | **fixed** | **fixed** | **fixed** | crash |
| `marshmallow-024b5d0` | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | exhausted | — |
| `marshmallow-070dde0` | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | **fixed** | — |
| `marshmallow-07c9c18` | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | exhausted | — |
| `marshmallow-0c90110` | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | exhausted | — |
| `marshmallow-0f285ed` | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | **fixed** | — |
| `marshmallow-17bd038` | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | exhausted | — |
| `marshmallow-19ca8dc` | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | exhausted | — |
| `marshmallow-252090c` | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | exhausted | — |
| `marshmallow-256f0aa` | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | exhausted | — |
| `marshmallow-2b84b56` | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | **fixed** | — |
| `marshmallow-2bf3ae6` | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | exhausted | — |
| `marshmallow-2fc8207` | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | exhausted | — |
| `marshmallow-3273a5b` | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | exhausted | — |
| `marshmallow-356e21b` | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | exhausted | — |
| `marshmallow-4113c8a` | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | unseeded | — |
| `marshmallow-4f4e048` | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | exhausted | — |
| `marshmallow-5761bea` | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | exhausted | — |
| `marshmallow-65374df` | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | exhausted | — |
| `marshmallow-68c68e3` | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | exhausted | — |
| `marshmallow-6fac57d` | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | **fixed** | — |
| `marshmallow-71ab95a` | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | **fixed** | — |
| `marshmallow-72ac4a0` | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | **fixed** | — |
| `marshmallow-743db0b` | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | **fixed** | — |
| `marshmallow-76bc28a` | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | exhausted | — |
| `marshmallow-7bb901f` | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | exhausted | — |
| `marshmallow-7dff08f` | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | **fixed** | — |
| `marshmallow-853b144` | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | exhausted | — |
| `marshmallow-8ca596d` | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | unseeded | — |
| `marshmallow-8f493e6` | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | exhausted | — |
| `marshmallow-902f99c` | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | **fixed** | — |
| `marshmallow-94234ac` | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | exhausted | — |
| `marshmallow-9f751e1` | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | exhausted | — |
| `marshmallow-a45329d` | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | **fixed** | — |
| `marshmallow-a454a88` | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | crash | — |
| `marshmallow-b047565` | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | exhausted | — |
| `marshmallow-b4bdecd` | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | exhausted | — |
| `marshmallow-c1e727e` | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | exhausted | — |
| `marshmallow-c8ce7e8` | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | exhausted | — |
| `marshmallow-cf9c3a8` | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | exhausted | — |
| `marshmallow-de5e842` | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | unseeded | — |
| `marshmallow-ec2178c` | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | exhausted | — |
| `marshmallow-f07eadc` | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | exhausted | — |
| `marshmallow-fea5428` | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | exhausted | — |
| `python-slugify-3f9e9b7` | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | exhausted | — |
| `python-slugify-8f9a550` | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | exhausted | — |
| `python-slugify-c9e9698` | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | exhausted | — |
| `python-slugify-cb0539e` | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | exhausted | — |
| `python-slugify-cf6cd3d` | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | exhausted | — |

## The phase 4 floor

Written 2026-11-29T13:59:15 (code `20434e9cfa4d`), before the project index joined the loop. The gate: context recall and site recall above it.

| Budget | Context recall |
|---|---|
| 512 | 9/22 |
| 1024 | 16/22 |
| 2048 | 20/22 |
| 4096 | 21/22 |

Site recall: 0.0 (phase 4 gate floor, written before the project index (4.1) joins the loop. Site recall is 0 by construction: one node per task, so no edit site becomes a node (PLAN 3.4).)

## Site recall: the plan's nodes against the real fix's edit sites

| Node cap | Items | Sites covered | Items complete | Mean nodes |
|---|---|---|---|---|
| 3 | 22 | 31/38 | 18 | 3.0 |
| 6 | 22 | 36/38 | 20 | 5.3 |
| 10 | 22 | 37/38 | 21 | 6.3 |

Missed at a cap of 10:

- `humanize-d7f5dc5` src/humanize/lists.py:0 <new file> — a new file: no plan names one yet

## Candidate recall: the fix's code among the index's top hits for the requirement

| Query | Items | Top 1 | Top 3 | Top 8 |
|---|---|---|---|---|
| title | 22 | 9 | 15 | 17 |
| title+body | 22 | 10 | 14 | 16 |

## Test selection by coverage, against the whole suite

110 whole-suite checks in the stored runs; 9 broke a test. Had only the tests covering the changed lines run: **0 tests wrongly skipped** (target 0), 29.1 tests per check instead of 770.3.

## Intent: the requirement text resolved to code

| Model | Items | Core type | Picked a real edit site | Asked | Calls per item |
|---|---|---|---|---|---|
| `qwen2.5:1.5b` | 22 | 22 | 9 | 18 | 3.00 |
| `qwen3-coder:30b` | 22 | 20 | 12 | 15 | 2.27 |

## Pure-code steps against the project's real suite

`humanize-08cf2c3`: 20 renames — **19 left the suite's results unchanged**, 0 broke it, 1 refused ({"'ordinal' is also a local name in src/humanize/number.py:249": 1}).

## Completion (fill in the middle) on blanked return expressions

| Model | Mode | Holes | Exact | Wrong | Quiet |
|---|---|---|---|---|---|
| `qwen2.5-coder:1.5b-base` | block | 30 | 4 | 4 | 22 |
| `qwen2.5-coder:1.5b-base` | line | 30 | 11 | 10 | 9 |

## The plan runner (fixed-speed fake model)

fake: 20 ms per call + 10 ms per node, 8 edit nodes + 1 check per task. Work lost after 10 random SIGKILLs: **0 finished nodes run again** (target 0); files identical to a run never killed: True; in-flight steps re-run: 7.

| Mode | Tasks/hour |
|---|---|
| serial_size_1 | 11606 |
| serial_adaptive | 16289 |
| parallel_4_size_1 | 19850 |
| parallel_4_adaptive | 17113 |

## Aider's repo map against PCA's context at the same budget (PLAN 3.4)

Hunks of the human fix whose required lines are all shown (PCA: also editable); the def or class line around each hunk; the files the fix changes. The same failure text and the same token counter on both sides. Aider ran with the network denied.

| Budget | Items | Lines PCA | Lines Aider | Defs PCA | Defs Aider | Files PCA | Files Aider | Tokens PCA | Tokens Aider |
|---|---|---|---|---|---|---|---|---|---|
| 512 | 22 | 17/40 | 3/40 | 13/35 | 30/35 | 22/22 | 21/22 | 466 | 509 |
| 1024 | 22 | 28/40 | 3/40 | 24/35 | 33/35 | 22/22 | 21/22 | 911 | 960 |
| 2048 | 22 | 37/40 | 4/40 | 32/35 | 34/35 | 22/22 | 21/22 | 1547 | 2044 |
| 4096 | 22 | 40/40 | 4/40 | 35/35 | 34/35 | 22/22 | 21/22 | 2282 | 4086 |

## The board's agents (PLAN 5.2)

Each rival in a container with no network but the logging proxy to the model; PCA on the host through the same proxy; every patch scored by the same check (the item's tests pass, the whole suite fails nothing new). Tokens, calls and temperatures are what the proxy recorded.

| Model | Agent | Items | Fixed | Mean s | Mean tokens | Mean calls | Timed out | Temperatures |
|---|---|---|---|---|---|---|---|---|
| `qwen2.5-coder:1.5b` | cline | 2 | **0** | 315 | 4475254 | 246.0 | 2 | 0.0 |
| `qwen2.5-coder:1.5b` | goose | 22 | **0** | 2 | 2866 | 2.0 | 0 | 0.0 |
| `qwen2.5-coder:1.5b` | opencode | 22 | **0** | 17 | 7740 | 2.0 | 1 | 0 |
| `qwen2.5-coder:1.5b` | pca | 22 | **0** | 23 | 17917 | 7.9 | 0 | 0.0, 0.4, 0.7, 0.9 |
| `qwen2.5-coder:7b` | cline | 22 | **0** | 301 | 2205550 | 162.5 | 22 | 0.0 |
| `qwen2.5-coder:7b` | goose | 22 | **0** | 10 | 3190 | 2.0 | 0 | 0.0 |
| `qwen2.5-coder:7b` | opencode | 22 | **0** | 8 | 8096 | 2.0 | 0 | 0 |
| `qwen2.5-coder:7b` | pca | 22 | **2** | 95 | 19461 | 7.8 | 0 | 0.0, 0.4, 0.7, 0.9 |
| `qwen3-coder:30b` | cline | 22 | **6** | 257 | 199417 | 11.8 | 15 | 0.0 |
| `qwen3-coder:30b` | goose | 22 | **4** | 269 | 170110 | 16.5 | 16 | 0.0 |
| `qwen3-coder:30b` | opencode | 22 | **6** | 264 | 213100 | 13.6 | 15 | 0 |
| `qwen3-coder:30b` | pca | 22 | **10** | 61 | 14924 | 6.0 | 0 | 0.0, 0.4, 0.7, 0.9 |

Calls with no token count (a stream cut off mid-answer), so the tokens above undercount: opencode on `qwen2.5-coder:1.5b` 1; cline on `qwen2.5-coder:7b` 15; pca on `qwen2.5-coder:7b` 1; cline on `qwen3-coder:30b` 6; goose on `qwen3-coder:30b` 4; opencode on `qwen3-coder:30b` 3.

Recall and oracle runs with opt-in features are in the store too (import-seeds; import-seeds,widen-retry; zoom-signatures); the tables above show the default code.

PCA commit(s) behind these numbers: `142d126-dirty`, `1549eff`, `1549eff-dirty`, `1549eff-dirty+snapshot-5c64703101ec`, `1549eff-dirty+snapshot-e5f607991632`, `1549eff-dirty+snapshot-ebdb508a8e44`, `a0244d9-dirty`, `d077b5a-dirty`.
A `-dirty` commit means uncommitted code produced the number; re-run after committing.
