# 12 — Phase 3: the labelled set, context recall, and the oracle

**2026-11-29 · Mac + container · no model for any number below.** Built to do model-free what
results/09-11 did by hand, one model run per bug: find the infrastructure faults that lose a fix,
and say which layer lost it.

> **Closed later the same day — results/13.** The split is done (92 held-out items from three
> repositories, never scored, asserted by `scripts/check_env.py`), the real-model baselines and the
> feature A/B are in, four features were promoted to the default, and under them the oracle delivers
> 22 of 22 and context recall is 21 of 22 at 2,048 tokens. Sections below are the record as it was
> measured; where a later number supersedes one here, results/13 says so.

## The labelled set — `pca eval harvest`

`src/pca/eval/labelled.py`. Every commit is turned into a checkout at its **parent plus only its
test changes**, and kept only if, in the sandbox, its new tests **fail** there and **pass** with the
commit's source fix (the fail-to-pass rule SWE-bench uses). The developer's one-time `_version.py`
(hatch-vcs, setuptools-scm) is written automatically — the step done by hand in results/09.

| | |
|---|---|
| Repository | [python-humanize/humanize](https://github.com/python-humanize/humanize), MIT, commits since 2024-01-01 touching both source and tests |
| Tried | 33 commits |
| **Items** | **22**, in `data/labelled/v1/`, including the three gate PRs (#392 `984526c`, #354 `08cf2c3`, #329 `823ad60`) |
| Skipped | 9 × new tests already pass before the fix (features, translations, config) · 2 × no test goes from failing to passing |
| Split | **all 22 are `dev`**: two of them were tuned against in results/09-11, and a split by repository needs a second repository |

One extra env image was built during the harvest, for an older commit's dependency set (humanize's
own test packages from PyPI).

## Context recall at budget — `pca eval recall`

`src/pca/eval/recall.py`. For each item, the context the loop's first attempt builds, and the
question: is every **required** line the human fix changes visible and editable? (Required: not a
blank line, a comment or docstring text — see below.) Each miss names the layer that lost it.

### Six rounds, each measured before the next change

| Budget | 1 · first definition | 2 · required lines + module spans | 3 · test windowing | 4 · focus fix | 5 · blank-gap anchors | **6 · total read-only cap** |
|---|---|---|---|---|---|---|
| 512 | 2 / 22 | 3 | 8 | 8 | 8 | **9** |
| 1,024 | 5 | 7 | 15 | 14 | 14 | **16** |
| **2,048** (default) | 14 | 17 | 18 | 19 | 20 | **20** |
| 4,096 | 15 | 19 | 19 | 19 | 20 | **21** |

**Round 1 → 2: the definition was wrong, and so was the index.**
- Five "docstring folded" misses were all **prose documentation** edited in passing (`"1200000
  becomes"` → `"1_200_000 becomes"`, `Exception:` → `FileNotFoundError:`), none needed to pass a
  test. Blank lines, comments and docstring text are now *optional*; documentation-only hunks (4)
  are counted separately, not hidden. The oracle applies the same rule.
- Module-level code — an `if TYPE_CHECKING:` import block, `__all__`, constants — was **outside any
  span**, so no fix touching it could be made at all. It is now indexed as `<module>` spans,
  offered for seed files just after their imports.

**Round 2 → 3: the failing test ate the budget.** In `392aef7`, `test_naturaldelta` — a large
parametrize table — took **942 of 2,048 tokens**, and `naturaldelta`, the 163-line function to fix,
was dropped while smaller callees filled the room. A test is read-only and its failing cases are
already listed with expected and actual values, so a large failing test is now **windowed around
its failing line, capped at a quarter of the budget**. Recall at 1,024 went 7 → 15.

**Round 3 → 4: a bug the measurement exposed.** Round 3 made `906a38c` *worse* and made recall
**non-monotonic** — more budget showed fewer fix lines (`0f5d294`: 7 hunks at 2,048, 5 at 4,096).
Cause: the failing test is offered first by node id with no line, and its traceback frame — which
carries the line — second, at a lower score; the lower offer was ignored entirely, line included,
so the main failing test was never windowable (974–1,559 tokens in full). Lines from lower-scored
offers are now kept. Recall is monotonic in budget again, and no item regressed.

**Round 4 → 5: the scorer's insertion rule was too strict.** `9627694` inserts at a blank line
between two functions that were both shown; only the two immediate neighbours counted, and both
were blank. A model can append to the function above or prepend to the one below, so an insertion
is now anchored to the nearest non-blank line on either side — in the scorer and the oracle alike.
The same round fixed a mislabel: a line inside `__init__.py`'s imports was reported "outside any
span" (the lookup skipped import blocks); the truth was "never selected".

**Round 5 → 6: the cap was per test.** `0f5d294` has three failing tests; at a quarter each they
took three quarters of 4,096 tokens and pushed out the helpers the fix edits. The share is now for
all read-only spans together; the first test always gets in. Monotonic, no item regressed.

**Deterministic:** two consecutive runs of `pca eval recall` are byte-identical.

### What is still lost at 2,048

| Item | Visible | Why |
|---|---|---|
| `0f5d294` (precisedelta rounding) | 5 of 8 hunks | an 8-hunk change across `time.py`; complete at 4,096 |
| `d7f5dc5` (add `natural_list`) | 0 of 3 | a feature: creates `lists.py` and edits `__init__.py`, which is never selected |

## The oracle — `pca eval oracle`

`src/pca/eval/oracle.py`. A drop-in `propose` for the real loop that reads the prompt as a model
must — it parses the numbered spans out of the CODE section — and answers with the human fix,
applied to the shown text (folded docstrings kept folded), whenever every required line is visible
and editable; otherwise it says it cannot see the code. Run through the real loop, the real sandbox
and the whole-suite check, so anything but `fixed` is an infrastructure fault, and `layer()` names it.

| Run | Delivered | Lost |
|---|---|---|
| first batch | — | **crashed**: a bug in the oracle itself (a shown span from a file the fix does not touch). Fixed, and one item's crash is now a row in the report, never the end of a batch |
| after round 4 | **19 / 22** | 2 × context: fix site not shown · 1 × edit: the fix creates a file |
| after round 5 | **20 / 22** | 1 × context (`0f5d294`) · 1 × edit: creates a file (`d7f5dc5`) |

**The oracle and recall agree item for item.** Every delivered item was fixed on attempt 1, with a
whole-suite check on record. **Wherever the context showed the fix lines, the rest of PCA — the
edit format, the patch builder, docstring restore, cumulative diffs, the sandbox, the whole-suite
check — delivered the real fix every time.** The losses are all in what the context shows.

### The one `edit` loss, now closed: CREATE

Span edits could not create a file, so `d7f5dc5` was unfixable by construction. The edit format now
has a `CREATE path` block, wired end to end: the patch builder writes a `/dev/null` diff (a `.py`
path inside the repository, not existing, not a test, and parsing); promotion records the pre-image
as **absent**, refuses if the file has appeared since, and `revert` deletes what promotion created;
a created file in the overlay is indexed for the next attempt; and **`verify()` applies it in the
sandbox — a new container case, 49 → 50.** Models are **not yet told** about CREATE: that is a
prompt change, measured separately against the model baseline. `d7f5dc5` now remains a context
miss for its `__init__.py` edits.

Found on the way: `revert` checked each backup as it restored it, so a corrupt backup late in the
list left earlier files already restored. Every backup is now verified before any file is touched.

## Opt-in features: measured against a baseline before they become the default

`src/pca/agent/features.py`. Every change that alters what the loop or the model sees is built
**off by default**, turned on with `--feature NAME` (or `PCA_FEATURES`), and **recorded on every
store record** — so the model baselines stay comparable while development continues, and no number
is attributed to the wrong code. An unknown name is an error: a typo that silently measured nothing
would read as "no difference".

| Feature | What it changes | Model-free evidence so far |
|---|---|---|
| `import-seeds` | missing-name errors (`cannot import name X from Y`, `No module named`, `module Y has no attribute X`) seed the module they name — its imports and module code | recall **21/22 at 2,048** (20 without), **22/22 at 4,096** — every required line of every item visible |
| `widen-retry` | attempts after the first get twice the budget, up to 4,096 | `0f5d294` is complete at 4,096 |
| `lenient-docstring` | a rewrite that drops the folded-docstring marker gets the original docstring back instead of being refused | 3 of qwen3's refusals on #354 were exactly this |
| `advertise-create` | the instructions mention CREATE | needs a model to measure |
| `stable-prefix` | code before failure and history, so a retry's prompt starts with the same tokens and the model server can reuse its cache | needs a model; judged on prompt time **and** pass rate |

The client now records Ollama's own prompt-processing and generation times per call, so
`stable-prefix` can be judged on time, not only on tokens.

## The store, the report, the backup — `pca eval report`

`src/pca/eval/store.py`. One append-only JSON-lines file, every record stamped with the PCA commit
(and `-dirty` when uncommitted code produced it) and the dataset version; `results/phase3-report.md`
regenerates from it alone. Backed up to the TUF (`/data/pca-backup/PCA`, rsync over Tailscale), then
**restored into a scratch directory and the report regenerated from the restored copy**: the 22
labelled items came back identical; the reports differed by one record because a background oracle
batch appended to the store during the copy — the plan's rule, back up *after* a run, is the
procedure, and the restore is re-checked after the runs below finish.

## Real models on the labelled set — `pca eval run`

`pca eval run --model M`: the real loop, the real sandbox, the whole-suite check, every item; one
record per item in the store. All features off, so the two models are compared on the same code.

### `qwen3-coder:30b` — **8 of 22 fixed** (36%), 15 minutes for the whole set

Fixed: `0a06a3d` `318888d` `38c9968` `392aef7` `a79fb3a` `b48b37b` `c2c410c` `ffdf407`.

Of 67 attempts: **29 refused on the host (43%)**, 23 failed tests, 7 repeats, 8 passed. The refusals,
by reason — the part of the loop's failure PCA can act on:

| Refusals | Reason | Whose |
|---|---|---|
| 13 | the code came back unchanged (checked: 0 changed lines, sometimes after prose claiming a fix) | the model's |
| **7** | the folded-docstring marker was dropped | **PCA's strictness**: exactly what `lenient-docstring` fixes — 10% of all attempts |
| 3 | the answer was cut off at 2,048 tokens | partly PCA's: the answer limit |
| 3 | an edit to a windowed (partial) span | a signal: the model wanted that function whole |
| 3 | an edit to a test file | the model's |

### `qwen2.5-coder:32b` — *running*

## The held-out half

Three repositories never touched by PCA before, cloned 2026-11-29 with SK's approval: `tkem/cachetools`,
`un33k/python-slugify`, `marshmallow-code/marshmallow` (all MIT, Python ≥ 3.10/3.11). 146 candidate
commits (64 · 7 · 75). Harvested with the same fail-to-pass rule, every item marked `held-out`;
every measurement command defaults to `--split dev`, so no tuning run can read them.

**Rule, written before any result:** the held-out half is scored **once**, after the A/B below picks
the default features — recall, oracle and both models — and reported whatever it says.

## The oracle with features, and four more faults it found

With `import-seeds` and `widen-retry` on, the oracle was predicted to deliver 22 of 22. It delivered
21: `d7f5dc5` was fixed for the first time (CREATE plus the `__init__.py` edits `import-seeds` now
shows), but `0f5d294` was not — and chasing why found four faults, two in PCA:

1. **The oracle applied documentation deletions it could not see.** The human fix rewrites a folded
   docstring; deleting every line of it left nothing to fold back into the marker, and the patch
   builder refused the oracle's own answer. Deletions are now applied only where the model can see.
2. **"Docstring = optional documentation" was wrong for a deleted function.** The fix deletes
   `_carry` outright; its docstring going with it is *code removal*. A docstring line is now optional
   only while its own `def`/`class` survives — in recall and the oracle alike — and a folded docstring
   is deletable when its `def` line is visible and deleted.
3. **PCA could not delete a function whose docstring is folded.** Dropping the marker was refused even
   when the point was to remove the function. A rewrite that no longer defines the span's function
   is now a deletion, accepted without the marker. *(PCA — affects real models.)*
4. **PCA's syntax check passed a `return` at module level.** tree-sitter checks grammar, and a stray
   `return` is grammatical; CPython's compiler rejects it. The patch builder now also runs Python's
   `compile()` — it executes nothing — and refuses with the exact line, before a container run.
   *(PCA — affects real models; found because git placed the fixed function's new tail after the
   deleted function, and the oracle re-anchors such insertions to the code before them.)*

The oracle also now **checks its own answer**: applied to the original files, its rewrites must give
the real fix's code (blank lines, comments and docstrings aside), or it reports "not expressible as
span rewrites" instead of sending a broken answer. `0f5d294` is then delivered on attempt 2 (62/62,
whole suite 650 passed, 0 newly failing).

The self-check earned its place at once: it refused two broken answers (`ffdf407`, `9627694`) that
exposed a wrong rule just added — a deleted `def` LINE had been treated as a deleted FUNCTION, but a
signature change deletes and re-inserts the def line while the function survives. Survival is now
decided **by name**, in the fixed file.

### The oracle, final numbers on the current code

| Configuration | Delivered | Lost |
|---|---|---|
| default (no features) | **20 / 22** | 2 × context: `0f5d294` (needs 4,096), `d7f5dc5` (`__init__.py` never selected) |
| `import-seeds` + `widen-retry` | **22 / 22** | none |

**On humanize, whenever the context shows the fix site, PCA's pipeline delivers the fix — every
time — and the two features close the remaining context gaps.** What is left between PCA and a fixed
bug is the model.

One test-isolation bug: a CLI test that turned on a feature (by setting `PCA_FEATURES`, as the real
CLI does) leaked it into later tests, whose store records came out tagged with it. Fixed in the
fixture; caught because the report test saw a label it did not expect.
