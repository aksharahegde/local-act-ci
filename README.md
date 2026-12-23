# local-ci-act

Run GitHub Actions workflows locally with nektos/act in Docker, record every run to SQLite, and inspect runs from a local dashboard, the CLI, or an AI agent over MCP.

[![M8ven Score](https://m8ven.ai/badge/mcp/aksharahegde-local-act-ci-f6ew22?v=f8a6b341d389af28fd5003e7f86e2bd7)](https://m8ven.ai/mcp/aksharahegde-local-act-ci-f6ew22?s=readme)

## Why

act is the standard way to run workflows locally, but a bare `act` install leaves gaps. `lci` wraps it with:

- A pinned, checksum-verified act image built locally. No `curl | bash`.
- Run history: jobs, steps, durations and logs stored per run, queryable with `lci runs` and `lci show`.
- A local dashboard with live log tail and rerun, protected by a per-start access token.
- A scoped MCP server and agent skills so coding agents can run a workflow and read the failing step.
- Safe defaults: `.env` is never loaded, `.secrets` values are redacted in everything `lci` serves, inline `-s NAME=value` secrets are never stored, and data files are private to your user.

## Quick start

Requires Python 3.11+ and a running Docker daemon.

```sh
uv tool install local-ci-act
lci setup     # checks the environment, builds the act image, writes a default config
lci run       # run workflows in the current repository (arguments pass through to act)
lci ui        # open the dashboard
```

For the MCP server used by coding agents, install the extra: `uv tool install 'local-ci-act[mcp]'`.

`lci run push -j test` and `lci run -W .github/workflows/ci.yml` forward their arguments to act. The recorder prints `lci: run <id>` on stderr when the run starts.

## Dashboard

`lci ui` lists recorded runs with status, branch, commit and command, and filters them by repository, status or search text.

![Run history in the lci dashboard](https://raw.githubusercontent.com/aksharahegde/local-act-ci/main/docs/images/dashboard-runs.png)

A run page shows each job and step with its duration, marks the failing step, and tails the log with search and per-job filtering. Re-run repeats the recorded command.

![A failed run with the failing step and its log](https://raw.githubusercontent.com/aksharahegde/local-act-ci/main/docs/images/dashboard-run-failure.png)

The page follows the system color scheme.

![A passing run in dark mode](https://raw.githubusercontent.com/aksharahegde/local-act-ci/main/docs/images/dashboard-run-dark.png)

## Agent setup

```sh
lci setup --agent all          # print the configuration for every supported agent
lci setup --agent claude --write
```

Supported targets: Claude Code, Codex, Cursor, Gemini CLI, and a generic `AGENTS.md` block. `--write` asks before overwriting an existing entry and skips repository files that are symlinks pointing outside the working directory. The MCP server runs as `uvx --from 'local-ci-act[mcp]' lci mcp`. Keep `run_workflow` on "ask" in the agent's permissions. See [docs/agents.md](https://github.com/aksharahegde/local-act-ci/blob/main/docs/agents.md).

## Commands

| Command | Purpose |
|---|---|
| `lci setup [--agent NAME] [--write] [--rebuild]` | Run doctor, build the image, write a default config; print or write agent configuration. |
| `lci doctor [--json]` | Check Python, Docker, daemon, socket, image and architecture. |
| `lci run [act args...]` | Run act in Docker and record the run. Exit code is act's. |
| `lci list [--json] [act args...]` | List workflow jobs (not recorded). |
| `lci runs [--repo R] [--status S] [--limit N] [--json]` | Run history. |
| `lci show <run_id\|latest> [--json]` | One run with jobs and steps. |
| `lci logs <run_id\|latest> [--tail N] [--follow] [--step job/step]` | Run log, ANSI stripped, secrets redacted. |
| `lci ui [--port N] [--no-open] [--stop]` | Start or reuse the dashboard. The printed link carries an access token; open new tabs from it. |
| `lci mcp [--root DIR]` | MCP server over stdio. Needs the `mcp` extra. |
| `lci clear [--days N] [--yes]` | Delete finished runs and logs. |
| `lci version` | Package, act and image versions. |

Environment: `LCI_HOME` (data directory), `LCI_NO_RECORD=1` (run without recording). Configuration keys are in [docs/configuration.md](https://github.com/aksharahegde/local-act-ci/blob/main/docs/configuration.md).

## Supported platforms

- macOS and Linux with Docker Desktop, OrbStack or Colima.
- Python 3.11 to 3.14.
- Podman and WSL2: best effort, untested. Set `DOCKER_HOST` for Podman.

## Limitations

act does not reproduce every GitHub behavior:

- No macOS or Windows runners. Jobs targeting them are not supported.
- Some service container setups and some actions do not work under act.
- `GITHUB_TOKEN` is not the GitHub-issued token and has no repository scope unless provided.

## Security notes

- The act container mounts the Docker socket, which is root-equivalent on the host. Run only workflows you trust.
- The dashboard listens on 127.0.0.1 only and every API request needs the token from the link `lci ui` prints. A new browser tab needs that link; restarting the dashboard issues a new token.
- A repository's own `.actrc` can add any act flag. `lci run` warns about it, and the MCP `run_workflow` tool and dashboard rerun refuse such repositories.
- Log files on disk are raw. They may contain secrets that act did not mask. Redaction applies when logs are served. The data directory is `0700` and its files `0600`; lci refuses a data directory owned by another user.
- `.env` is never loaded. `--env-file /dev/null` is passed unless `--env-file` is given.

Details: [docs/security.md](https://github.com/aksharahegde/local-act-ci/blob/main/docs/security.md) and [SECURITY.md](https://github.com/aksharahegde/local-act-ci/blob/main/SECURITY.md).

## Uninstall

```sh
lci ui --stop
uv tool uninstall local-ci-act
docker rmi local-ci-act:<version>
docker volume rm act-cache act-cache-server
rm -rf "${LCI_HOME:-${XDG_DATA_HOME:-$HOME/.local/share}/local-ci-act}"
rm -rf "${XDG_CONFIG_HOME:-$HOME/.config}/local-ci-act"
```

## More

[Configuration](https://github.com/aksharahegde/local-act-ci/blob/main/docs/configuration.md), [agents](https://github.com/aksharahegde/local-act-ci/blob/main/docs/agents.md), [troubleshooting](https://github.com/aksharahegde/local-act-ci/blob/main/docs/troubleshooting.md), [architecture](https://github.com/aksharahegde/local-act-ci/blob/main/docs/architecture.md), [security](https://github.com/aksharahegde/local-act-ci/blob/main/docs/security.md), [releasing](https://github.com/aksharahegde/local-act-ci/blob/main/docs/releasing.md), [contributing](https://github.com/aksharahegde/local-act-ci/blob/main/CONTRIBUTING.md), [changelog](https://github.com/aksharahegde/local-act-ci/blob/main/CHANGELOG.md).

## License

MIT. See [LICENSE](https://github.com/aksharahegde/local-act-ci/blob/main/LICENSE).
