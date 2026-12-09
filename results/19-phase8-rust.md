# 19 · Phase 8: Rust end to end

Phase 8 adds Rust after TypeScript/JavaScript (PLAN.md, "M5, any language, any task"). This file collects what
was measured on real Rust projects, task by task. T22 ran 2026-12-02 12:20-12:40 on servo/rust-smallvec (a
shallow clone at f5f57e0, "fix: lockfile (#922)"), with the driver `.orchestrate/phase8/t22/drive.py`. The
full outputs are in `~/.cache/pca/t22/out.json`, with one log per run in `~/.cache/pca/t22/logs/`.

## Clippy in the Rust image (SK, 2026-12-02)

| Measurement | Command | Result |
|---|---|---|
| the one rustup download | `docker/rust.Dockerfile`, as root before `USER runner`: `RUN rustup component add clippy && cargo clippy --version` | built |
| the base image | `PYTHONPATH=src .venv/bin/python -c "from pca.lang import cargo_env; print(cargo_env.build_base())"` | `built pca-rust:dev (recipe stamp 7f0a1e2fdf1e5828)` |
| clippy in the image | `docker run --rm --entrypoint cargo pca-rust:dev clippy --version` | exit 0, `clippy 0.1.100 (20ddd01716 2026-11-25)` |

`rust.py`'s probe (`_clippy_available`) now finds clippy, so tier 3 runs cargo check and cargo clippy with no
code change.

## The four candidate fix commits

| Commit | Subject | Files | Outcome |
|---|---|---|---|
| 04093b5e76 | Fix panic safety when reserving during splice (#593) | src/lib.rs, tests/main.rs | **refused at build**: `cargo fetch --locked` exits 101. Reproduced by hand in `rust:1.100-slim-trixie`: "cannot update the lock file ... because --locked was passed". Its committed Cargo.lock is stale at the parent |
| 92b30da374 | Fix fuzzing problems (#676) | src/lib.rs, tests/main.rs | **chosen**: fails on its parent, passes with the fix |
| aa0f0cdfc5 | Splice and push_mut/insert_mut undefined behavior fix (#586) | src/lib.rs, tests/main.rs | the parent with the fix's tests passes 67 of 67: not a fail-to-pass item (an undefined-behaviour fix the suite cannot see) |
| d141c1eb00 | Vec box fix (#742) | 10 files, 7 of them under src/ | the parent with the fix's tests passes 75 of 75: not a fail-to-pass item |

## Verify on 92b30da374

Through the real bridge (`pca.agent.bridge.ContainerVerifier`), selector `tests/main.rs`:

| Check | Command | Result |
|---|---|---|
| the dependency image | `pca.agent.env.build(spec)` | `pca-rust-env:40749812b2e70fe5`: target 308,541,465 bytes, cargo home 210,605,605 bytes, run-time `/deps/target:1g` |
| parent + the fix's test changes | `ContainerVerifier(parent)(None, ["tests/main.rs"])` | **fail**: 70 passed, 1 failed of 71. The failing id is `tests/main.rs::invalid_grow` ("assertion failed: new_capacity >= length", src/lib.rs:652). libtest's own line, `test result: FAILED. 70 passed; 1 failed; 0 ignored`, is equal |
| the same plus the fix's source patch | `ContainerVerifier(parent)(source.patch, ...)` | **pass**: 71 of 71, touched `src/lib.rs`; libtest is equal |
| the fix tree | `ContainerVerifier(fix)(None, ...)` | **pass**: 71 of 71; libtest is equal |
| D40: two revisions, identical manifests | the same three runs | the same key for both trees (40749812b2e70fe5), the image id unchanged across the runs (sha256:ad878b96...), and the outcomes differ (fail, then pass): prebuilt dependencies reused, never rebuilt |
| D44: the run-time mounts | `PCA_IMAGE=... PCA_RW_DIRS=/deps/target:1g scripts/run-in-container.sh sh -c '<touch probe>'` | user `runner`; `/deps/cargo-home` read-only, `/deps/target` writable, `/deps/target-ro` read-only, `/repo` and `/tmp` writable, `CARGO_HOME=/deps/cargo-home`. A read-only cargo home is enough, and no writable home was enabled |
| tier 3 on the fix tree | `ContainerVerifier(fix).check(None)` | cargo check ran: pass, 0 issues. cargo clippy ran: pass, 0 issues. 2.0 s |
| tier 3 counts, a clippy lint | the fix tree plus `fn pca_probe(x: bool) -> bool { x == true }` | clippy: pass, 0 issues, **2 warnings**, both `clippy::bool_comparison` at src/lib.rs:1933. One lint, counted twice (defect 4) |
| tier 3 counts, a type error | the fix tree plus a function returning `"not a number"` as `u32` | cargo check: fail, 1 issue, `E0308` at src/lib.rs:1933, "mismatched types"; clippy the same |

The three runs took 0.7 to 0.8 s each, with the project's crate compiled in each (`Compiling smallvec
v2.0.0-beta.1 ... Finished in 0.37s`).

## The exploit corpus inside the Rust image

| Measurement | Command | Result |
|---|---|---|
| the container gate on the Rust base | `PCA_IMAGE=pca-rust:dev scripts/run-in-container.sh` | `gate ok: 67 ran, 67 passed, nothing failed, nothing skipped`, 35.4 s |

The plan's acceptance line said 51; the corpus has grown since, and the runner asserts its own count.

## Defects found here

**1. Fixed: every ContainerVerifier on a Rust repo raised.** `pca.agent.env.rw_dirs` handed
`cargo_env.rw_dirs` the spec from `detect()`, which carries no measured sizes, so the constructor raised
`ValueError: the prebuilt target /deps/target-ro has not been measured`. It now takes the spec from the module's
`image_for`, which reads the sizes measured in the built image (D47). Test:
`test_rw_dirs_get_the_measured_spec_from_image_for`.

**2. Fixed: the project's own crate was linked from its empty stub.** The image prebuilds with stub targets
(an empty `src/lib.rs`), and that compiles the project's own crate into `/deps/target-ro` as well as its
dependencies. Cargo judges a path package fresh by mtime, and a checkout older than the image looks fresh. So
every run linked the stub library and the tests failed to compile (`error[E0432]: unresolved import
smallvec::SmallVec ... no SmallVec in the root`). A run passed only when the patch re-touched the crate root: in
the agent loop, every verify of an unmodified tree, and of a patch that leaves the crate root alone, would have
crashed. `cargo_env.dockerfile` now runs `CLEAN_LOCAL` right after the prebuild. It deletes every path package
(`source` null in `cargo metadata`) and cleans nothing when there is none, because a bare `cargo clean` would
delete the whole prebuild. The image key now hashes the project recipe too, so the images built before this fix
are never reused. In the rebuilt image no smallvec artifact is left (52 of 53 build directories kept), and the
target shrank from 316,012,039 to 308,541,465 bytes. Tests: `test_the_prebuild_keeps_no_path_package`,
`test_clean_local_deletes_only_path_packages` (2 cases), `test_env_key_follows_the_project_recipe`, and
`test_dockerfile_single_crate` amended.

| Run | Before the fix | After |
|---|---|---|
| 92b30da374, parent + tests | crash, 0 tests (E0432) | **fail**, 70 passed, 1 failed of 71 |
| 92b30da374, plus the source patch | pass, 71 of 71 (`git apply` re-touched src/lib.rs) | pass, 71 of 71 |
| 92b30da374, the fix tree | crash, 0 tests (E0432) | **pass**, 71 of 71 |
| aa0f0cdfc5, parent + tests / the fix tree | crash / crash | pass 67 of 67 / pass 67 of 67 |
| d141c1eb00, parent + tests / the fix tree | crash / crash | pass 75 of 75 / pass 75 of 75 |

Before the fix, aa0f0cdfc5 and d141c1eb00 looked like failing parents, which a harvest could have taken for
fail-to-pass items.

**3. Not fixed, follow-up: a failed dependency build loses cargo's message.** `cargo_env.build` runs
`docker build -q`, so the log tail holds only BuildKit's error block, and `pca env` says only "dependency fetch
or prebuild failed". On 04093b5e76 cargo's reason ("cannot update the lock file ...") had to be reproduced by
hand. `node_env.build` should be checked for the same thing.

**4. Fixed since (4d24170): a diagnostic was counted once per compiled unit.** Under `--all-targets` the lib
and its unit-test build both emit the same message, and `parse_cargo_messages` kept both: one lint gave 2
warnings. An error could count once or twice, depending on whether cargo started the second unit before the first
failed. It now drops a diagnostic whose kind, file, line, column, code and message equal one already seen.

**5. Wording fixed in the fix wave (622bbb1): a Rust compile failure read like a pytest one.** When the test
target did not compile, verify reported `crash` with the detail "no usable junit report (ValueError); pytest
exited 1" (`src/pca/sandbox/verify.py:540` then). The detail now names the adapter and "the test command"
(`verify.py:596-599`). rustc's error still appears only in stdout.

## Rust: the labelled set v2-rust, its oracle and its board (T24)

**The set.** 12 items from four crates, each a real fix commit whose own tests fail before it and pass after
(`data/labelled/v2-rust/*.json`), split by repository: the dev half is fd 4 and insta 2, the held-out half
config-rs 4 and toml 2. Every item records its dependency key (`env_key`), and every oracle and board record
names the image it ran in (`image_key`). The task asked for about 20. The harvest (T22's driver with
`PCA_SET_LANG=rust`) tried 66 candidate fix commits in six crates, and 12 became items:

| Crate | Split | Tried | Items | Why the others are not items |
|---|---|---|---|---|
| sharkdp/fd | dev | 12 | 4 | 4 do not change both source and tests, 3 crash at the parent, 1 tests a file the fix creates |
| mitsuhiko/insta | dev | 12 | 2 | 6 time out (the suite runs past verify's 180 s), 3 run no test, 1 passes before the fix |
| servo/rust-smallvec | dev | 12 | 0 | 9 do not change both source and tests, 3 crash at the parent |
| mgeisler/textwrap | dev | 6 | 0 | 4 do not change both source and tests, 2 crash at the parent |
| rust-cli/config-rs | held-out | 12 | 4 | 8 do not change both source and tests |
| toml-rs/toml | held-out | 12 | 2 | 9 do not change both source and tests, 1 crashes at the parent |

So 34 of the 54 refusals are commits that do not change both source and tests, 10 are insta's, 9 crash at the
parent and 1 tests a file the fix creates. Five of textwrap's six candidates are not behaviour fixes (formatting,
imports, docs, a typo, a lint): the driver's fix-message filter also matches "Fix typo". Its two crashes are real:
at those parents textwrap's in-file tests do not compile (a `#![no_std]` crate whose tests use `std::`, E0433).
T22's smallvec commit 92b30da374 was not among the 12 tried. **The set is short of the acceptance line's "about
20"**: two reserve crates (prodash, bat) were not harvested. SK kept the set at 12 items for this phase
(2026-12-06, PLAN.md); widening it is later work.

**What the image needed (SK, 2026-12-05).** T24's first harvest built 2 items: every fd and toml commit, and
insta's newer ones, failed the dependency build. Three causes, each reproduced by hand:
- insta's newer commits pin `rust-toolchain.toml` to 1.95.0, while the image has only 1.100.1 with rustup's
  auto-install off, so `cargo fetch` failed. T24-toolchain (2026-12-03) fixed this: when the repository root has a
  toolchain file, the image and the in-container cargo use the image's own toolchain (`RUSTUP_TOOLCHAIN`).
- config-rs's `openssl-sys` needs `pkg-config` and `libssl-dev`, and toml's dependencies need a C++ compiler.
- fd's `tikv-jemalloc-sys` runs `make` in its build script.

SK allowed the four packages. They are installed in one apt step after clippy (`docker/rust.Dockerfile`), and the
recipe test pins exactly that set. Each package decision moved every Rust dependency key, so the items were
rebuilt and re-keyed each time (the last time, 8 images in 150 s). T24-toolchain and the packages are T24's work.
The ledger lists them under T23 only because wave 8 closed while they were uncommitted.

**The dependency images (D47).** Rust's admission limit is 2 GiB for the prebuilt target and the cargo home
together, and a run's writable target is 1.5 times the prebuilt one, rounded up to a whole GiB. Bytes were
measured on 2026-12-06 in each built image with `cargo_env.measure` (`du -sb`), and files with `find | wc -l`:

| Dependency key | Items | Prebuilt target | Cargo home | Together | Run-time target |
|---|---|---|---|---|---|
| `a44554b229f44382` | fd-cffdbfe, fd-8e7a1ab | 352,297,949 B, 1,017 files | 319,874,104 B, 12,874 files | 0.63 GiB | 1g |
| `b3352b59d38106bf` | fd-90f6ada | 356,800,416 B, 1,056 files | 221,123,063 B, 9,847 files | 0.54 GiB | 1g |
| `687d9b7c2f87e0f8` | fd-ed47664 | 562,786,540 B, 1,976 files | 317,990,627 B, 12,410 files | 0.82 GiB | 1g |
| `1b4c20219a2b7f15` | insta-24f32aa | 331,273,770 B, 1,111 files | 473,326,240 B, 10,859 files | 0.75 GiB | 1g |
| `58cb3623cbac884b` | insta-c688b96 | 340,388,029 B, 1,140 files | 472,246,584 B, 11,545 files | 0.76 GiB | 1g |
| `d69aa19289bda575` | config-rs-6203c80, config-rs-c28334c | 691,382,532 B, 2,716 files | 448,154,819 B, 20,230 files | 1.06 GiB | 1g |
| `2403691b167bf1de` | config-rs-ea823c1 | 566,603,003 B, 2,467 files | 405,607,859 B, 16,201 files | 0.91 GiB | 1g |
| `b81a8277ceb2e1b2` | config-rs-fd55144 | 691,382,532 B, 2,716 files | 448,154,819 B, 20,230 files | 1.06 GiB | 1g |
| `93f86c4255d0e175` | toml-2c9da0e, toml-7f84776 | 439,927,791 B, 1,442 files | 258,511,857 B, 8,360 files | 0.65 GiB | 1g |

All nine are within the limit. The largest is 1.06 GiB.

### The oracle: does PCA's context show the fix site?

As for TypeScript, the oracle runs PCA's loop with the known fix in place of a model. It makes two attempts, at
2,048 tokens and then 4,096.

| Measurement | Command | Result |
|---|---|---|
| insta's two items (2026-12-05 14:58, code `93d487eb0405`) | `PYTHONPATH=src .venv/bin/python -m pca.cli eval oracle --set v2-rust --split dev` | 1 of 2 |
| the six dev items, after `make` (15:48, code `b7d0f1eef84a`) | the same | **1 of 6**: fd x4 and insta-c688b96 lost, "context: fix site not shown" |
| after T24-context (21:53, code `bf36e8c4186c`) | the same | **2 of 6**: fd-ed47664 and insta-24f32aa |
| the v1 and v2-ts dev oracles on the same code | `--set v1`, `--set v2-ts` | 22 of 22 and 8 of 10, unchanged |

**Why fd lost all four at first.** fd's tests drive the built binary through a harness (`tests/testenv`), so no
call path leads from a test into `src/`. The fix sites (`Opts` in `src/cli.rs`, `run` and its helpers in
`src/main.rs`, `src/patterns.rs`) were never candidates, and attempt 2 used only 1,012 to 1,530 of its 4,096
tokens. Short-name call matching offered the wrong methods instead (`DirEntry.path`, `OutputBuffer.push`,
`Batch.into_iter`).

**T24-context** (`src/pca/context/spans.py`, `src/pca/lang/rust_syntax.py`) applies to a binary-only package
tested from `tests/`, meaning one with a `src/main.rs` and no `src/lib.rs`:
- **R1.** The binary's `main` and `run`, and every clap struct (found by its derive, not by its file name), are
  offered at a new rank, `S_ENTRY = 45`, between imports (40) and callees (50). `run`'s callees rank 43 in
  `main.rs` or a clap struct's file, and 41 elsewhere. Measured on fd-ed47664: with one rank for all of `run`'s
  callees, short-name matches in other files (`FormatTemplate.parse`, 818 tokens) pushed the fix site out of the
  budget.
- **R2.** The strings the failing test passes find the spans that hold them, at rank 45, or 46 when a clap struct
  declares that exact flag. A string here is each flag and every other literal of 3 or more characters. A bare
  identifier is not a match outside a clap struct: on fd-90f6ada it pulled in the 1,675-token `Config` struct.
- **R3.** No call edge leads from such a package's `tests/` into its `src/`. An integration test can call no item
  of a binary crate, and a short name cannot tell a method from a function.

Library crates, in-file tests and other languages resolve as before, and Python's 22 of 22 and TypeScript's 8 of
10 held.

**R4 was measured and left out.** Cutting an oversized raise site down to its signature and 20 lines on each side
dropped v1 to 21 of 22, because humanize-b48b37b's raise site `naturaldelta` is its fix site. It also lost
insta-24f32aa, whose 2,295-token raise site is the fix site, and insta-c688b96 stayed lost. No token limit
separates these cases.

**The four accepted losses** (SK, 2026-12-05, PLAN.md phase 8 "Decided 2026-12-05"):
- fd-cffdbfe and fd-8e7a1ab edit fd's `Opts`, one span of about 10,000 tokens that no 4,096-token budget can show
  whole.
- fd-90f6ada's fix sites are offered but dropped for budget (`construct_config` alone is 1,497 tokens), and the
  imports of `src/patterns.rs` are never offered.
- insta-c688b96's budget goes to insta's own assertion machinery (`finalize`, `assert_snapshot`), and serde's trait
  dispatch hides its fix site, `Serializer.serialize` in `content/json.rs`, from the call graph.

Splitting oversized spans touches every language, so it moves to a later context task.

**fd-ed47664 and a flaky test.** On a trial copy of T24-context, fd-ed47664's fix was delivered on its target and
then refused by the whole-suite check: fd's `test_exec_nulls` had failed in one baseline and passed in another. In
the 21:53 run the test passed and the item was delivered. Since FX10 (SK, 2026-12-05), a newly failing test is
rerun once, and if it then passes it is reported as flaky, not as a regression. This holds in the loop, on the
board and in promotion alike.

**insta's suite runs past verify's 180 s.** On both insta items the whole-suite regression check is off ("suite
baseline unusable (timeout)"). insta's whole suite does not finish inside verify's wall (`DEFAULT_WALL_S = 180`,
`src/pca/sandbox/verify.py:58`), the same wall that cost six insta candidates at harvest. A verify of one insta
target takes 2.6 s, and it recompiles 9 dependency crates that the prebuilt target already holds (proc-macro2,
unicode-ident, semver, console, rustc_version, quote, syn, serde_derive, serde): the prebuild's fingerprints do not
match the test build.

### The board: PCA against goose, OpenCode and Cline on the dev half

Six dev items and four agents, all at `qwen3-coder:30b`, on the lean terms: one seed, temperature 0 and a 300 s
cap per run, run with `board.sh v2-rust`. The first run (2026-12-06 15:11 to 20:10, code `ad9dc9145ff0`) gave PCA
1/6 and each rival 0/6. FX13 and FX14 then changed verification and scoring, so the whole board ran again on the
patched code (`73e5b3aad738`, 20:29 to 01:00, and Cline's last three items 2026-12-09 01:16 to 01:37), as SK had
decided. The full board is
`results/leaderboard-v2-rust.md`.

| Agent · model | Fixed | Tokens per fix | Median time to a fix | Runs at the 300 s cap | Fixed items |
|---|---|---|---|---|---|
| **PCA** · `qwen3-coder:30b` | **1/6** | **107k** | **49.6 s** | 2 | fd-cffdbfe |
| goose · `qwen3-coder:30b` | 1/6 | 1,575k | 174.5 s | 4 | fd-ed47664 |
| OpenCode · `qwen3-coder:30b` | 0/6 | — | — | 4 | — |
| Cline · `qwen3-coder:30b` | 0/6 | — | — | 5 | — |

| Item | PCA | goose | OpenCode | Cline |
|---|---|---|---|---|
| fd-8e7a1ab | no | cap | cap | cap |
| fd-90f6ada | no | cap | cap | cap |
| fd-cffdbfe | **fixed** | cap | cap | cap |
| fd-ed47664 | no | **fixed** | cap | cap |
| insta-24f32aa | cap | cap | no | no |
| insta-c688b96 | cap | no | no | cap |

**Both fixed rows were checked:**
- each target fails before the patch and passes after it, on its own per-test outcome;
- the whole suite loses nothing: fd went from 276 to 277 passed, and from 239 to 240;
- neither patch touches a test.

**PCA fixed an item the oracle loses.** PCA's patch for fd-cffdbfe is 17 lines and edits only `src/cli.rs` (7
sites), while the known fix also edits `src/main.rs`. The oracle asks whether the context shows the known fix site,
and a model can reach another passing fix.

**Prompt volume, as on the other two languages:**

| Agent | Model calls per run (median) | Prompt tokens per run (median, range) |
|---|---|---|
| PCA | 4 | 11k (8k to 20k) |
| goose | 27 | 265k (196k to 334k) |
| OpenCode | 14.5 | 281k (101k to 727k) |
| Cline | 15.5 | 350k (103k to 399k) |

Python (results/17) and TypeScript (results/18) have the same shape. Both of PCA's insta runs are at the cap (497 s
and 477 s). insta's whole suite does not finish inside verify's 180 s (above), and each check of an insta patch waits
on it.

**Cline's last three rows ran two days later.** At 22:22 the Mac went on battery with its lid closed, and at
22:22:56 macOS forced a thermal emergency sleep. When it woke at 01:00, Cline's fd-ed47664 run crashed in 0 s, and
the eval stopped on battery before Cline's two insta items. A power cut then kept the Mac on battery until
2026-12-09. The three items ran on the same code (`board.sh v2-rust fd-ed47664,insta-24f32aa,insta-c688b96 cline`,
01:16 to 01:37): none was fixed, and two hit the cap. Every cell of the final board is on one code version, and
its notes name no mix.

**The board's notes now name an image mix per item (FX23).** The provenance rule from FX5 named every cell holding
more than one image, and each Rust item has its own dependency image (D45), so every cell read as mixed. A row is
now named only when its image is not its item's current one; the final board's notes name none.

### Defects found here (T24)

**1. Fixed (FX10): a flaky test refused a correct fix.** See fd-ed47664 above.

**2. Not fixed, follow-up: insta's whole suite runs past verify's 180 s wall.** The whole-suite regression check is
off on both insta items, and six insta candidates were lost at harvest.

**3. Not fixed, follow-up: the prebuild's fingerprints do not match the test build.** Every insta run recompiles 9
dependency crates that the image already holds.

**4. Not fixed, a later context task: a span larger than the budget is never shown.** fd's `Opts` is about 10,000
tokens, and two fd items edit it.

**5. Driver, not PCA: the fix-message filter matches "Fix typo".** Five of textwrap's six candidates were not
behaviour fixes. T22's defect 3 also cost time again: each dependency-build failure had to be rebuilt by hand with
plain progress output, because `docker build -q` keeps only BuildKit's error block.
