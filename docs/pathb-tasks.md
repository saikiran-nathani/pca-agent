# Path B pilot tasks

Six fresh tasks from real upstream fix commits (fixes dated 2026-06-15 or later), two from each of three
pure-Python repositories. Each task's tree is the fix's parent plus the fix's test files; the fix itself
(the answer) is never written here. Every target test failed before the fix and passed with it in the PCA
container (2026-12-18), and no other test in the fix's test files regressed.

Reproduce: full-clone each upstream into `~/.cache/pca/pathb/repos/`, write the specs (the manifest lives in
`~/.cache/pca/pathb/tasks/*.json`, outside the repo, with baselines and prompt inputs), then
`uv run python scripts/pathb_ab.py validate --tasks ~/.cache/pca/pathb/tasks`. Each materialised task's
environment is built once with `pca env --repo <dir>`.

| Task | Upstream | Fix commit | Test file(s) | Target tests |
|---|---|---|---|---|
| `click-name-clash` | https://github.com/pallets/click | `7e2545f4d99bf0233020e6e1c04d2f4e2f46b259` | `tests/test_options.py` | 3 |
| `click-show-envvar` | https://github.com/pallets/click | `c53d3732b98c764932e146c007146ad402acb229` | `tests/test_options.py` | 9 |
| `marshmallow-pluck-data-key` | https://github.com/marshmallow-code/marshmallow | `5761beab3985d654d712f9326e08bfb2e2ec9c4c` | `tests/test_fields.py` | 2 |
| `marshmallow-url-fragment` | https://github.com/marshmallow-code/marshmallow | `902f99c4151d1f0c4c3b8e8dfbafc7b6a76aeaa6` | `tests/test_validate.py` | 4 |
| `packaging-freethreaded-tags` | https://github.com/pypa/packaging | `cf2cdf099375f7e208168cd2d8880699aeef0583` | `tests/test_tags.py` | 2 |
| `packaging-ipados` | https://github.com/pypa/packaging | `17517100c95af0ffb8ad304c1cca77258c35c29b` | `tests/test_tags.py` | 1 |

## Target test ids

### `click-name-clash`

- `tests/test_options.py::test_option_names_collide_after_normalization[secondary]`
- `tests/test_options.py::test_option_names_collide_after_normalization[separate options reversed]`
- `tests/test_options.py::test_option_names_collide_after_normalization[separate options]`

### `click-show-envvar`

- `tests/test_options.py::test_missing_envvar_sequence[-'--units']`
- `tests/test_options.py::test_missing_envvar_sequence[envvar1-'--units' (env var: 'UNITS')]`
- `tests/test_options.py::test_missing_envvar_sequence[envvar2-'--units' (env var: 'WEATHER_UNITS', 'UNITS')]`
- `tests/test_options.py::test_missing_envvar_sequence[envvar3-'--units' (env var: 'WEATHER_UNITS', 'UNITS')]`
- `tests/test_options.py::test_missing_envvar_sequence[envvar4-'--units']`
- `tests/test_options.py::test_show_envvar_empty[None-  --units TEXT\n-]`
- `tests/test_options.py::test_show_envvar_empty[None-  --units TEXT\n-envvar1]`
- `tests/test_options.py::test_show_envvar_empty[WEATHER-  --units TEXT  [env var: WEATHER_UNITS]\n-]`
- `tests/test_options.py::test_show_envvar_empty[WEATHER-  --units TEXT  [env var: WEATHER_UNITS]\n-envvar1]`

### `marshmallow-pluck-data-key`

- `tests/test_fields.py::TestPluckFiekd::test_pluck_empty_data_key[False]`
- `tests/test_fields.py::TestPluckFiekd::test_pluck_empty_data_key[True]`

### `marshmallow-url-fragment`

- `tests/test_validate.py::test_url_absolute_valid[http://example.org#fragment]`
- `tests/test_validate.py::test_url_absolute_valid[http://user@example.com#fragment]`
- `tests/test_validate.py::test_url_relative_only_valid[#frag]`
- `tests/test_validate.py::test_url_relative_valid[#frag]`

### `packaging-freethreaded-tags`

- `tests/test_tags.py::TestCPythonTags::test_no_abi3_in_threaded_interpreter[abis1]`
- `tests/test_tags.py::TestCPythonTags::test_no_abi3_in_threaded_interpreter[abis2]`

### `packaging-ipados`

- `tests/test_tags.py::test_platform_tags[iPadOS-ios_platforms]`

## Curation findings

- `pca env` used to install every dependency group. packaging's `benchmark` group has a package with no
  wheel, so its image never built; click's `docs-auto` group pulled in anyio, whose pytest plugin imports a
  name pytest 9.2 deprecates, and click's `filterwarnings = ["error"]` turned that into a crash at plugin
  load. `pca env` now installs the test groups only (`test`/`tests`/`testing`, else `dev`, else all).
