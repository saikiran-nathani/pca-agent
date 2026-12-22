# PCA plugins

Hooks that cut a native coding agent's tokens per accepted change and verify the result.

## Claude Code (`pca-claude`)

Install from this local marketplace:

```bash
claude plugin marketplace add ./plugins
claude plugin install pca@pca-local
```

Or load it for one session without installing: `claude --plugin-dir plugins/pca-claude`.

The hooks run `${PCA_PYTHON:-python3} -m pca.hooks`. Set `PCA_PYTHON` to an interpreter with `pca`
installed; if `pca` is not importable, the hooks do nothing (fail-open).

`PCA_HOOKS` picks the switches, comma-separated (default all; `none` turns them off):

| Switch | Event | Effect |
|---|---|---|
| `inject` | UserPromptSubmit | On the first prompt naming test ids, adds a budgeted context packet |
| `dedup` | PreToolUse / PostToolUse Read, Edit, PreCompact | Denies a repeat read of an unchanged file; edits and compaction clear it |
| `mask` | PostToolUse Bash | Replaces a test run's output with a compact failure record |
| `verify` | Stop | Runs the selected tests and writes a receipt (`producer: pca-hooks-claude`) |

Other variables: `PCA_HOOK_STATE` (state root, default `~/.cache/pca/hooks`), `PCA_HOOK_BUDGET`
(inject budget), `PCA_HOOK_FAILURE` (a failure log to seed the packet).

## Codex (`pca-codex`)

Fixture-tested only; not verified against a live Codex. Inject and verify map directly; read dedup
uses an assumed `read_file` tool; masking is reported unsupported, since Codex cannot replace tool output.
