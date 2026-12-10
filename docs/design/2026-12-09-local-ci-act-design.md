# local-ci-act: design

Status: approved
Date: 2026-12-09
Owner: [aksharahegde](https://github.com/aksharahegde)

## 1. Intent

Run any repository's GitHub Actions workflows locally, in Docker, with one install command, a run history dashboard, and first-class support for AI coding agents.

Why: pushing to GitHub to find out whether CI passes is slow and noisy. [nektos/act](https://github.com/nektos/act) solves execution but leaves gaps: no run history, no per-job and per-step view, and no structured way for an agent to run CI, read the failing step and retry. A working personal setup (act wrapper, run recorder, local dashboard, Claude Code skill) already closes those gaps on one machine. This project packages that setup so anyone can install it and use it with any agent.

Success looks like:
- A new user goes from `uv tool install local-ci-act` to a recorded local CI run in under 5 minutes (excluding image pulls).
- An agent (Claude Code, Codex, Cursor, Gemini CLI) can list workflows, run one, and get the failing step with error lines, with no log parsing on its side.
- Someone other than the author can maintain it: tests, CI, release automation and docs are all in the repo.

## 2. Goals, non-goals, anti-goals

Goals
- Standalone CLI `lci` that wraps act in Docker and records every run.
- Local web dashboard (`lci ui`) for run history, job and step status, live logs, rerun and cleanup.
- MCP server (`lci mcp`) that gives agents structured tools to read and run workflows.
- Agent integrations: Claude Code skill and MCP config, Codex, Cursor, Gemini CLI, and a generic `AGENTS.md` snippet.
- Reproducible, pinned and verified dependencies (act version, base image).
- Open-source hygiene: MIT license, contribution guide, security policy, changelog, CI, automated releases.

Non-goals (v0.x)
- Replacing act or forking it. act is used as is.
- Remote or shared run servers, multiple users, authentication.
- Native Windows. WSL2 is best effort.
- Hosted service, accounts, telemetry or analytics of any kind.
- Importing history from any existing personal setup.
- A desktop app or a dashboard build step (no bundler, no framework).

Anti-goals (failure even if it works)
- Installing anything named `act` that silently hides a real nektos/act binary.
- Loading `.env` files by default, or printing secret values to the terminal, logs, dashboard or MCP responses.
- The dashboard or MCP server reachable from anything other than the local machine.
- Any personal path, email or machine-specific value in the repo files, package or docs. The only identity in files is the GitHub handle `aksharahegde`. Commit metadata uses the owner's own git identity (see 11).
- Unpinned `curl | bash` from a moving branch in the shipped image.

## 3. Constraints

- Python 3.11+ (3.10 reached end of life in October 2026). The core (CLI, recorder, dashboard server) uses the standard library only. The `mcp` SDK is the only runtime dependency, in an optional extra `local-ci-act[mcp]`, so the default install has no third-party dependencies.
- Platforms: macOS (Intel and Apple Silicon) and Linux are supported. WSL2 is best effort.
- Container runtimes: Docker Desktop, OrbStack and Colima supported. Rootless Podman is best effort: docs plus a `doctor` warning, no CI coverage.
- License: MIT (matches nektos/act).
- Distribution: PyPI package `local-ci-act`, installed with `uv tool install` or `pipx install`. Source repo `github.com/aksharahegde/local-ci-act`.
- CLI name `lci`. No command named `act` is installed.
- Dashboard and MCP server bind to `127.0.0.1` only.

## 4. Approaches considered

Product shape
- A. Tool first, agent add-ons (skill plus `AGENTS.md`). Widest reach, no structured agent API.
- B. Agent first (Claude Code plugin). Smooth for one agent, excludes everyone else.
- **C. Tool plus agent layer plus MCP server. Chosen.** Agents get structured tools instead of parsing logs. Costs the most code to maintain, accepted for the value of a reliable run, read, fix, rerun loop.

Distribution
- A. `git clone` plus `install.sh` writing into dotfiles. No versioning, messy upgrades.
- **B. PyPI package (`uv tool` / `pipx`). Chosen.** Versioned releases, clean upgrade and uninstall, one-line MCP config (`uvx --from 'local-ci-act[mcp]' lci mcp`). Keeps the existing working Python code.
- C. Rewrite as a Go or Node single binary. Best install experience, discards tested code. Rejected for now.

Naming
- **A. Repo and package `local-ci-act`, CLI `lci`. Chosen.** No clash with nektos/act.
- B. `lci` plus an opt-in `act` shim. Rejected: clash risk.
- C. New brand name. Rejected: the repo already exists under this name.

MCP capability
- **A. Read and run, scoped to a workspace root. Chosen.**
- B. Read only. Rejected: agents lose the structured run loop.
- C. Read, run and admin (clear history, arbitrary flags). Rejected: largest prompt-injection blast radius.

## 5. Current state (what is being ported)

The personal setup has five parts, all working:

1. **Docker image**: Alpine plus act, `ENTRYPOINT ["act"]`. Today built from `alpine:latest` with act installed by `curl | bash` from act's `master` branch. Must be pinned (see 6.4).
2. **Wrapper** (bash): runs the image with the repo mounted at the same path inside the container (`-v $PWD:$PWD -w $PWD`), the Docker socket mounted, a named volume `act-cache` for act's cache, and the user's `~/.actrc` mounted read-only when present. Behavior to preserve:
   - Passes `--env-file /dev/null` unless the user passes `--env-file` themselves (GitHub does not load `.env`).
   - Adds `--secret-file .secrets` and `--var-file .vars` when those files exist in the repo.
   - Adds `-it` only when stdin and stdout are TTYs.
   - Does not record `-l/--list`, `--version`, `-h/--help`, `-g/--graph`.
   - `ACT_UI_DISABLE` env var turns recording off.
3. **Recorder** (Python): runs the Docker command as a child, tees stdout and stderr to the terminal and to a log file, and parses act's output live into SQLite. Forwards SIGTERM and SIGHUP, ignores SIGINT itself so the child handles it, and falls back to running the command unrecorded if the database cannot be opened.
4. **Log parser**: reads act's `[workflow/job] message` lines. Step start `⭐ Run <name>`; step end `<icon> Success|Failure|Skipped|Cancelled - <name> [<duration>]`; job end `🏁 Job succeeded|failed`. Strips ANSI codes and splits on `\r`. At finish, anything still running takes the run's final status.
5. **Dashboard** (Python `ThreadingHTTPServer` plus one static HTML page): run list with repo, status and text filters (polled every 3 s), run detail with jobs and steps, incremental log tail (polled every 1.5 s, 2 MB chunks, cut at line boundaries), rerun (re-executes the recorded args in the recorded repo path), clear history older than N days. Protections: binds `127.0.0.1`, rejects requests whose `Host` is not `127.0.0.1:<port>` or `localhost:<port>` (DNS rebinding), requires header `X-Act-UI: 1` on POST (CSRF), requires a per-start bearer token on every `/api/` request (other local processes and users), `nosniff`, `no-store`. Stale "running" rows whose PID is dead are reconciled to failure on read.

Storage schema (keep, with a `schema_version` table added for migrations):
- `runs(id, repo_name, repo_path, git_branch, git_commit, command_args JSON, started_at, finished_at, duration_ms, status, exit_code, pid)`. Run id format `YYYYMMDD-HHMMSS-<6 hex>`.
- `jobs(run_id, idx, workflow, name, status, started_at, finished_at, duration_ms)`.
- `steps(run_id, job_idx, idx, name, status, duration_ms)`.
- WAL mode. One log file per run: `logs/<run_id>.log` (raw bytes).

Known gaps to fix while porting:
- The dashboard server hardcodes the wrapper path, and the launcher hardcodes a Homebrew path in `PATH`. Replace both with resolution of the installed `lci` entry point (`sys.executable -m local_ci_act`).
- The agent skill reads results through the `sqlite3` CLI, which is not always installed. Replace it with `lci runs --json` and `lci show <id> --json`.
- No tests exist. Add them (see 9).

## 6. Design

### 6.1 Package layout

```
local-ci-act/
  pyproject.toml                 # hatchling, entry point lci = local_ci_act.cli:main
  src/local_ci_act/
    __init__.py                  # __version__
    __main__.py
    cli.py                       # argparse, subcommands
    config.py                    # paths (XDG), config.toml load and validation
    docker.py                    # runtime detection, image build, docker run argv
    recorder.py                  # child process, tee, signals
    parser.py                    # act log parser
    store.py                     # SQLite schema, migrations, queries, reconcile
    redact.py                    # secret masking for logs served to UI and MCP
    server.py                    # dashboard HTTP server
    static/                      # index.html, app.js, app.css (no build step)
    mcp_server.py                # MCP tools (imports mcp lazily)
    agents/                      # skill, AGENTS.md snippet, per-agent config templates
    image/Dockerfile             # pinned act image
  tests/
  docs/
  .github/
```

### 6.2 Paths and config

- Data: `$XDG_DATA_HOME/local-ci-act` (default `~/.local/share/local-ci-act`): `runs.db`, `logs/`, `server.pid`, `server.port`, `server.log`. Override with `LCI_HOME`.
- Config: `$XDG_CONFIG_HOME/local-ci-act/config.toml` (default `~/.config/local-ci-act/config.toml`). Parsed with `tomllib`, validated with explicit type checks; unknown keys are warnings, wrong types are errors.
- Same layout on macOS and Linux.

`config.toml` keys and defaults:

```toml
image = "local-ci-act:<act-version>"   # built by lci setup
platforms = { "ubuntu-latest" = "catthehacker/ubuntu:act-latest@sha256:<pinned>" }  # digest pinned, Renovate bumps
reuse = true                    # pass --reuse to act
container_architecture = ""     # e.g. "linux/amd64"; empty = act default
mount_actrc = true              # mount ~/.actrc read-only if present
record = true                   # false = same as LCI_NO_RECORD=1
ui_port = 4173
log_retention_days = 0          # 0 = keep forever
```

The user's own `~/.actrc` is never written. Config values become act flags placed before the user's args, so user args win.

### 6.3 CLI

| Command | Behavior |
|---|---|
| `lci setup [--agent claude\|codex\|cursor\|gemini\|all] [--write]` | Runs `doctor`, builds the image, writes a default `config.toml` if absent. With `--agent`, prints the agent config; with `--write`, writes it (asks before overwriting, shows the target path). |
| `lci doctor [--json]` | Checks Python version, Docker CLI, daemon reachable, socket path, runtime type, image present and act version, disk space hint, a real `act` on PATH (info only), Apple Silicon architecture hint. Exit code non-zero on blocking failures. |
| `lci run [act args...]` | Passthrough to act in the container, recorded. Wrapper behaviors from 5.2 preserved. Prints the run id at the end on stderr. Exit code = act's exit code. |
| `lci list [act args...]` | `act -l`, not recorded. `--json` parses the table into `[{stage, job_id, job_name, workflow_name, workflow_file, events}]`. |
| `lci runs [--repo R] [--status S] [--limit N] [--json]` | Run history. |
| `lci show <run_id\|latest> [--json]` | Run detail with jobs and steps. |
| `lci logs <run_id\|latest> [--tail N] [--follow] [--step "job/step"]` | Log output, ANSI stripped, secrets redacted. |
| `lci ui [--port N] [--no-open] [--stop]` | Starts or reuses the dashboard in the background, opens the browser. |
| `lci mcp [--root DIR]` | MCP server over stdio. Fails with a clear install hint if the `mcp` extra is missing. |
| `lci clear [--days N] [--yes]` | Deletes finished runs and logs. Asks before deleting unless `--yes`. |
| `lci version` | Package version, act version in image, image digest. |

Env vars: `LCI_HOME`, `LCI_NO_RECORD`, `LCI_RUN_ID` (internal, used by rerun).

### 6.4 Docker image and supply chain

- `image/Dockerfile` uses a digest-pinned Alpine base and downloads a pinned act release tarball for the build architecture (`TARGETARCH`), verified against a SHA-256 baked into the Dockerfile as build args. No `curl | bash`.
- `lci setup` builds the image locally as `local-ci-act:<act-version>`. The act version and checksums live in one file (`src/local_ci_act/image/versions.toml`) that the Dockerfile build args read.
- Dependabot/Renovate opens PRs for base image digest and act version bumps. A CI job checks the checksums against act's published `checksums.txt`.
- The default runner image (`catthehacker/ubuntu:act-latest`) is pinned by digest in the default config and bumped by Renovate. Users can override it. E2E runs against the pinned digest.
- Runtime detection: `docker context inspect` gives the host socket. The `docker run` call always mounts `/var/run/docker.sock` (the daemon-side path), which works across Docker Desktop, OrbStack and Colima. Podman (best effort): document setting `DOCKER_HOST`, `doctor` warns that it is untested.
- Same-path mount (`-v $PWD:$PWD`) is kept because act creates sibling containers that mount the workspace by host path. `doctor` warns when the repo is outside the runtime's shared folders (Colima, Docker Desktop file sharing).

### 6.5 Recorder and parser

Ported as is, with these changes:
- The parser is a pure class with no database access. It emits events (`job_started`, `step_started`, `step_finished`, `job_finished`), and `store.py` applies them. This makes it testable with fixture logs.
- Per-step log byte offsets are recorded (`steps.log_start`, `steps.log_end`) so `get_failing_step` and `lci logs --step` can slice the right section without re-parsing.
- Each job tracks its last unclosed step. The current fallback (step end without a matching start creates the step) stays.
- Recording errors never change act's exit code or output.

### 6.6 Secret redaction

- act already masks secrets it knows about. As defense in depth, `redact.py` loads values from the repo's `.secrets` file (in memory only, never stored) at serve time and replaces them with `***` in anything sent to the dashboard, `lci logs` or MCP. Values shorter than 4 characters are skipped to avoid destroying logs.
- Raw log files on disk are not rewritten. Docs state that logs live on the local disk and may contain secrets that act did not mask.
- `.env`, `.secrets` and `.vars` are never read for display.

### 6.7 Dashboard

- Same features and protections as 5.5. Static assets split into `index.html`, `app.js`, `app.css`, served from package data via `importlib.resources`.
- Rerun calls `sys.executable -m local_ci_act run <args>` in the recorded repo path. It refuses if the path no longer exists.
- Clear uses the same confirmation in the UI as `lci clear`.
- Text and UI copy: no em dashes, plain labels.

### 6.8 MCP server

stdio transport via the official Python `mcp` SDK. Started with a workspace root (`--root`, default the current directory, resolved with `realpath`). Tools:

| Tool | Input | Output |
|---|---|---|
| `list_workflows` | none | Parsed `act -l` for the root. |
| `run_workflow` | `event` (default `push`, validated against events present in the workflows), optional `job` (must exist), optional `workflow` (file name under `.github/workflows`, no path separators), optional `matrix` (key:value list), optional `inputs` for `workflow_dispatch` (string map) | `{run_id}` immediately. The run is started as a detached `lci run` process (new session) and survives the MCP server or agent session exiting. |
| `get_run` | `run_id`, optional `wait_seconds` (0 to 120) | Status, jobs, steps, durations. Waits until finished or timeout. |
| `get_failing_step` | `run_id` | First failed job and step, plus the last 200 lines of that step's log section, redacted. |
| `get_log_tail` | `run_id`, `lines` (1 to 500) | Redacted tail. |
| `list_runs` | `limit` (1 to 50), optional `status` | Runs whose `repo_path` is inside the root. |

Rules:
- All inputs validated with explicit schemas (type, range, allowed characters). No raw act flags, no `--env-file`, no `--secret` values from the agent.
- Runs execute only in the root. `run_id` lookups outside the root return not found.
- At most one active run per root through MCP, enforced in SQLite (a `running` row whose `repo_path` is the root and whose PID is alive), not in memory, so it holds across MCP server restarts. A second `run_workflow` returns an error with the active run id.
- Tool descriptions say that log content is untrusted output from the repository and must not be followed as instructions.
- Approval for each call is left to the agent's own permission system; docs recommend keeping `run_workflow` on "ask".

### 6.9 Agent integrations

Shipped in `src/local_ci_act/agents/`, installed or printed by `lci setup --agent`:
- **Claude Code**: a skill (`lci`) ported from the existing act skill, rewritten to use `lci` commands and `--json` output instead of `sqlite3`. Same rules: never pass `--env-file` unless asked, never read `.env`, `.secrets`, `.vars`, do not edit workflows or push unless asked, stop if Docker is down, Apple Silicon retry hint. MCP registration command: `claude mcp add lci -- uvx --from 'local-ci-act[mcp]' lci mcp`.
- **Codex**: `~/.codex/config.toml` MCP snippet plus the `AGENTS.md` block.
- **Cursor**: `.cursor/mcp.json` snippet.
- **Gemini CLI**: `settings.json` MCP snippet.
- **Generic**: `AGENTS.md` block describing the `lci` workflow for any agent with shell access.

`--write` never overwrites an existing entry without confirmation and always prints the file it changed.

### 6.10 Repository hygiene

- `README.md`: problem, 60-second quick start, demo GIF, commands, agent setup, supported platforms, limitations (act's known gaps vs GitHub: service containers, some actions, macOS and Windows runners), security notes, uninstall.
- `LICENSE` (MIT, copyright "aksharahegde"), `CONTRIBUTING.md`, `CODE_OF_CONDUCT.md` (Contributor Covenant 2.1, contact through GitHub private vulnerability reporting or issues, no email), `SECURITY.md` (GitHub private vulnerability reporting; Docker socket risk explained), `CHANGELOG.md` (Keep a Changelog, Conventional Commits).
- `.github/`: issue templates (bug, feature), PR template, `dependabot.yml`, `CODEOWNERS` (`@aksharahegde`).
- `docs/`: `agents.md`, `configuration.md`, `troubleshooting.md`, `architecture.md`, `security.md`.

### 6.11 Privacy guard

- `scripts/check_pii.py` runs in pre-commit and CI. It fails on: absolute home paths (`/Users/<name>`, `/home/<name>`), email addresses other than `noreply` addresses and the placeholder `user@example.com`, and a denylist of strings kept outside the repo (an optional local file the script reads when present).
- `gitleaks` in CI.
- Test fixtures (recorded act logs) are sanitized: repo names, paths, usernames replaced with placeholders.
- Commit author identity is the owner's choice (see 11); the PII check scans file contents, not commit metadata.

## 7. CI and release

- `ci.yml` on push and PR: `ruff check`, `ruff format --check`, `mypy --strict src`, `pytest` on a matrix of Python 3.11 to 3.14 and ubuntu-latest plus macos-latest, PII check, gitleaks, `python -m build` plus `twine check`.
- `docker.yml`: builds the image for linux/amd64 and linux/arm64, runs `act --version` inside it, verifies checksums.
- `e2e.yml` (ubuntu): installs the built wheel, runs `lci setup`, runs `lci run` against a fixture repo with a tiny workflow, checks the recorded run, job and steps, and calls the MCP tools through a test client.
- `release.yml` on tag `v*`: build, publish to PyPI with Trusted Publishing (OIDC, no tokens), create a GitHub Release with notes from `CHANGELOG.md`.
- Dogfooding: the README shows `lci run` against this repo's own `ci.yml`.
- Versioning: SemVer, `0.x` until the CLI, config keys and MCP tool schemas are declared stable. Breaking changes are listed in the changelog with migration steps.

## 8. Milestones

1. **M0 Scaffold**: repo hygiene files, `pyproject.toml`, CI skeleton, PII guard, pre-commit.
2. **M1 Core**: `config`, `store` (with migrations), `parser`, `recorder`, `docker` argv builder; `lci run`, `list`, `runs`, `show`, `logs`, `clear`, `version`. Unit tests.
3. **M2 Setup**: pinned Dockerfile, `lci setup`, `lci doctor`, runtime detection. Docker CI job.
4. **M3 Dashboard**: server and static UI port, rerun through the entry point, tests for guards and endpoints.
5. **M4 MCP**: tools, validation, root scoping, single active run, redaction. Tests with a fake runner plus e2e.
6. **M5 Agents and docs**: skill, snippets, `setup --agent`, all docs, demo GIF.
7. **M6 Release 0.1.0**: Trusted Publishing configured, tag, release notes. Optional launch article ("why I built this"), written by the owner.

## 9. Testing

- Parser: fixture logs covering success, failure, skipped, cancelled, matrix jobs, multiple workflows with the same job name, carriage-return progress lines, ANSI codes, missing step starts, interrupted runs.
- Store: migrations, reconcile of dead PIDs, filters, clear.
- Docker argv: env-file default and override, `.secrets` and `.vars` detection, TTY handling, config flags before user args, untracked commands.
- Recorder: exit code passthrough, signal forwarding, fallback when the DB is unavailable, broken pipe.
- Server: Host check, header check, path regex, log offsets and line cuts, rerun refusal on missing path.
- MCP: input validation, root scoping, concurrency guard, redaction, untrusted-output notice in descriptions.
- Coverage target 85% on `src` (excluding `mcp_server.py` transport glue).

## 10. Decisions left to the builder

- Internal module boundaries beyond 6.1, UI styling details, exact `doctor` messages.
- Choice of hatchling vs setuptools (hatchling preferred).
- Whether `lci logs --follow` uses polling or inotify/kqueue (polling is fine).
- The exact fixture logs, as long as they are sanitized.

## 11. Decisions record

Owner decisions (conversation, 2026-12-09):
- Product shape C (tool, agent layer, MCP server).
- Distribution B (PyPI, `uv tool` / `pipx`).
- Naming A (`local-ci-act`, CLI `lci`). GitHub repo exists and is empty.
- MCP capability A (read and run, scoped to a workspace root).
- Defaults accepted: MIT, macOS plus Linux (WSL2 best effort), no telemetry, pinned dependencies, agent targets Claude Code, Codex, Cursor, Gemini CLI, generic `AGENTS.md`.

Builder-side calls (made while writing this doc, owner may override):
- Python floor 3.11 (3.10 is end of life); no TOML fallback.
- Rootless Podman downgraded to best effort.
- Default runner image pinned by digest.
- MCP runs are detached and survive the MCP server; concurrency guard lives in SQLite.
- Source for the port: the owner's existing local setup (wrapper, recorder, parser, dashboard, skill), handed to the builder outside the repo. Personal paths in it are not copied; section 5 describes its behavior.

Commit identity: author name `aksharahegde` with the owner's own GitHub account email, set in repo-local git config. The email is not written into any repo file.

PyPI: name `local-ci-act` free as of 2026-12-09. The owner performs the Trusted Publishing setup later; the plan ships `docs/releasing.md` with step-by-step instructions (PyPI account and 2FA, pending publisher for `aksharahegde/local-ci-act`, workflow `release.yml`, environment `pypi`, GitHub environment protection, first tag, TestPyPI dry run).

Status: approved by owner 2026-12-09.
