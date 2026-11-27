# 07 — Promotion (phase 2.4)

**2026-11-21 · Mac + container.** `src/pca/agent/promote.py`, 13 tests in
`src/pca/agent/tests/test_promote.py`. **The only code in PCA that writes to your repository.**

## The sequence

```
promote(run_dir, verifier)
  1  refuse unless   status == fixed · final.diff matches final.json's sha256
                     every touched file == its PRE-IMAGE hash · no symlink, nothing outside the repo
  2  stage           git apply to copies in a temp dir — a diff that does not apply fails here
  3  back up         originals → run_dir/backup/
  4  journal         promote.json = "writing"          ← before the first byte changes
  5  write           per file: sibling temp → fsync → os.replace (atomic per file)
  6  journal         "promoted"
  7  re-verify       the REAL repository, in the container, the run's own selector
                     pass → "verified" · anything else → revert, and say why
```

`revert()` restores only files whose bytes are still the promoted ones; if you edited one since,
it refuses for **every** file. `recover()` undoes a promotion whose journal still says `writing`.

## Why each guard exists

| Guard | The failure it prevents |
|---|---|
| **Pre-image hashes**, recorded by `build_patch` | You edit the file far from the hunk. `git apply` still accepts the diff — tested — and what lands is not what `verify()` measured |
| **Diff sha256** in `final.json` | `final.diff` edited on disk between the run and promotion. Tested with an injected `os.system` |
| **Staging** before writing | A diff that does not apply fails in a temp dir with the repository untouched, instead of halfway through it |
| **Journal before the first write** | Killed between file 1 and file 2. Tested: `a.py` new, `b.py` old, journal `writing` → `promote()` refuses to stack on it → `recover()` restores both |
| **Re-verify the real repo** | The scratch copy passed but the repository differs somewhere the diff did not touch. Tested: a failing re-verify reverts and the file is byte-identical to before |
| **Revert refuses over your edits** | Undoing a promotion must never cost you work done after it |
| **Symlink / outside-repo refusal** | A link in the repository pointing at a file elsewhere on disk. Tested: the target is untouched |

## Live

The `qwen2.5-coder:32b` run on the fixture, end to end with the real container:

```
fix       fixed in 1 attempt (14.1 s)          final.json pre-image a6b7a9ce…
promote   verified · 1 passed in the real repository · pkg/calc.py   0.6 s
revert    reverted · restored 1 file(s)        "- 1" is back
```

## Decisions made here

- **Re-verify is on whenever a verifier is given, and a failure reverts automatically.** The plan
  says "promoted only after verify passes, reverted otherwise"; the scratch-copy pass is the
  first half, and the real repository passing is the second. A promotion with no verifier says
  `promoted … not re-verified` rather than `verified`.
- **Restore, not refuse, is the recovery default.** A half-promotion is rolled back, never rolled
  forward: rolling forward would land a change whose re-verify never ran.
- **Git is not used for undo.** Backups live in the run folder, so promotion works in a repository
  with uncommitted work and never touches the index, a branch or a stash.

## Gates

| | |
|---|---|
| Host | **103 passed, 10 skipped**; `check_env.py` minimum 100 → **113** collected |
| Container | **47 ran, 47 passed**, unchanged |
