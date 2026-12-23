# Configuration

## Locations

| Item | Path |
|---|---|
| Data directory | `$LCI_HOME`, else `$XDG_DATA_HOME/local-ci-act`, else `~/.local/share/local-ci-act` |
| Config file | `$XDG_CONFIG_HOME/local-ci-act/config.toml`, else `~/.config/local-ci-act/config.toml` |

The data directory holds `runs.db`, `logs/<run_id>.log`, `server.pid`, `server.port` and `server.log`. The layout is the same on macOS and Linux.

`lci setup` writes a config file with every key commented out. Uncomment a key to override its default. Unknown keys produce a warning. Wrong types are errors.

## Keys

| Key | Type | Default | Meaning |
|---|---|---|---|
| `image` | string | `local-ci-act:<act-version>` | Image used to run act. Built by `lci setup`. |
| `platforms` | table of strings | `{ "ubuntu-latest" = "catthehacker/ubuntu:act-latest@sha256:..." }` | Runner label to image map. Default is digest pinned. |
| `reuse` | boolean | `true` | Pass `--reuse` to act. |
| `container_architecture` | string | `""` | For example `linux/amd64`. Empty uses act's default. |
| `mount_actrc` | boolean | `true` | Mount `~/.actrc` read-only when present. |
| `record` | boolean | `true` | `false` is the same as `LCI_NO_RECORD=1`. |
| `ui_port` | integer | `4173` | Dashboard port, 1024 to 65535. |
| `log_retention_days` | integer | `0` | `0` keeps logs forever. Must be 0 or more. |

Config values become act flags placed before the arguments given to `lci run`, so command-line arguments win. `~/.actrc` is never written.

`--pull=false` is always passed, so act pulls only images that are missing locally. Images on mutable tags (for example a `postgres:16` service) are not refreshed; use `lci run --pull` to refresh them. This also overrides `--pull` in `~/.actrc`.

## Environment variables

| Variable | Effect |
|---|---|
| `LCI_HOME` | Overrides the data directory. |
| `LCI_NO_RECORD=1` | Runs act without recording. |
| `LCI_RUN_ID` | Internal. Set by rerun and MCP to preassign a run id. |

## Secrets and variables

`lci run` adds `--secret-file .secrets` and `--var-file .vars` when those files exist in the repository. `--env-file /dev/null` is passed unless `--env-file` is given. `.env` is never loaded.
