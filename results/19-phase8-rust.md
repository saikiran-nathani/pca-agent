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

**4. Not fixed, follow-up for `src/pca/lang/rust.py` (T31's file): a diagnostic is counted once per compiled
unit.** Under `--all-targets` the lib and its unit-test build both emit the same message, and
`parse_cargo_messages` keeps both: one lint gave 2 warnings. An error can count once or twice, depending on
whether cargo starts the second unit before the first fails. Deduplicating by (level, code, file, line, column,
message) would make the counts exact.

**5. Not fixed, follow-up: a Rust compile failure reads like a pytest one.** When the test target does not
compile, verify reports `crash` with the detail "no usable junit report (ValueError); pytest exited 1"
(`src/pca/sandbox/verify.py:540`), and rustc's error appears only in stdout.
