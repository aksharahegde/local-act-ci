# Changelog

All notable changes are documented here. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the project uses [Semantic Versioning](https://semver.org/).

## [Unreleased]

## [0.2.0] - 2026-12-23

### Changed

- act no longer contacts the registry for images that are already present (`--pull=false`). Use `lci run --pull` to refresh images on mutable tags.
- The dashboard loads large logs without waiting for the poll interval between chunks, and appends new lines instead of rebuilding the log view. The log toolbar shows loading, empty and failed states.

### Fixed

- `actions/cache` entries now persist between runs in the `act-cache-server` Docker volume. They were discarded with the act container.
- `lci setup` no longer fails when one of GitHub's download addresses is unreachable. The image build now downloads act with `curl`, which tries the remaining addresses.

## [0.1.2] - 2026-12-14

### Fixed

- Corrected MCP annotations for run-inspection tools that reconcile stale running records in SQLite, so they no longer claim to be read-only.
- Kept those tools explicitly non-destructive, idempotent and closed-world while preserving the fully read-only annotation for `list_workflows`.

## [0.1.1] - 2026-12-14

### Changed

- Added complete MCP tool annotations for all six tools, including explicit read-only, destructive, idempotent and open-world hints.
- Marked `run_workflow` as destructive, non-idempotent and open-world so MCP hosts can warn before executing repository-defined workflows.

## [0.1.0] - 2026-12-10

### Added

- `lci` CLI: `version`, `doctor`, `setup`, `run`, `list`, `runs`, `show`, `logs`, `clear`, `ui`, `mcp`.
- Pinned, checksum-verified act image (act 0.2.99) built locally by `lci setup`.
- Run recorder and act log parser storing runs, jobs, steps and per-step log offsets in SQLite.
- Local dashboard on 127.0.0.1 with run list, run detail, log tail, rerun and clear.
- Secret redaction of `.secrets` values in dashboard, `lci logs` and MCP output.
- MCP server with `list_workflows`, `run_workflow`, `get_run`, `get_failing_step`, `get_log_tail`, `list_runs`, scoped to one repository root.
- Agent integrations for Claude Code, Codex, Cursor and Gemini CLI, plus a generic `AGENTS.md` block, via `lci setup --agent`.
- TOML configuration with validation and unknown-key warnings.
- CI, Docker image, and end-to-end workflows; privacy check script.
- Documentation: README, configuration, agents, troubleshooting, architecture, security and releasing guides.

### Fixed

- The log parser takes the last job result line, so step output cannot fake a passing job, and very long lines no longer stall recording.
- Concurrent `lci run` processes no longer fail with "database is locked" when they create the run database at the same time.

### Security

- Second review pass: a recorded job failure can no longer be flipped to success by other output; the dashboard caps concurrent connections; `.secrets` redaction covers multi-line quoted values, escapes and comment variants.
- lci refuses to use a data directory owned by another user instead of warning. Token and launch files are never written through symlinks.
- Repository-controlled inputs are hardened: `.secrets` is read only when it is a regular file (capped at 1 MB) and parsed with inline comments and `KEY: value`; MCP event and job names must be plain identifiers; a dangling `.actrc` symlink counts as present; dashboard rerun refuses repositories with their own `.actrc`; idle dashboard connections time out.
- `lci ui --stop` only signals the pid in the pid file when it is a local-ci-act dashboard process.
- MCP `run_workflow` refuses repositories that ship their own `.actrc`. `lci run` warns about it.
- The `mcp` extra requires `mcp>=1.23.0`. CI installs dev tooling from the pinned `requirements-dev.txt`.
- The dashboard API requires a random per-start bearer token, so other local processes and users cannot read logs, re-run commands or delete history.
- Inline secret values in act arguments are masked before they are stored. Existing history is masked on first start.
