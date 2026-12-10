# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

`local-ci-act` (CLI: `lci`) runs GitHub Actions workflows locally with nektos/act inside a pinned Docker image, records each run to SQLite, and exposes history via CLI, a local dashboard, and an MCP server.

## Commands

The virtualenv must live at `.venv` (pre-commit hooks call `.venv/bin/*` directly).

```sh
uv venv .venv --python 3.12
uv pip install --python .venv/bin/python -c requirements-dev.txt -e '.[dev,mcp]'
pre-commit install
```

Checks (all must pass; CI runs the same):

```sh
.venv/bin/pytest                                   # CI adds --cov=local_ci_act --cov-fail-under=85
.venv/bin/ruff check . && .venv/bin/ruff format --check .
.venv/bin/mypy --strict src
.venv/bin/python scripts/check_pii.py
```

Single test: `.venv/bin/pytest tests/test_parser.py::test_matrix_jobs_distinct`

End-to-end (real act containers, needs Docker): `LCI_E2E=1 .venv/bin/pytest -m e2e`

Releases are manual (see `docs/releasing.md`); there is no publish workflow.

## Architecture

Flow of `lci run`: `docker.py` builds the `docker run` argv for the act image -> `recorder.py` spawns it, tees output to the terminal and `logs/<run_id>.log`, and feeds lines to `parser.py` -> parser emits job/step events -> `store.py` applies them to SQLite (WAL, `runs`/`jobs`/`steps`, `schema_version` migrations). **Recording errors must never change act's exit code or output.**

- `parser.py` is pure (no DB). It parses `[workflow/job] message` lines; steps store log byte offsets so `lci logs --step` and MCP `get_failing_step` slice the log without reparsing.
- Runs whose recorded pid is dead are reconciled to failure on read.
- The container mounts the repo at its own host path (`-v $PWD:$PWD -w $PWD`) because act's sibling containers mount the workspace by host path.
- `redact.py` masks `.secrets` values in everything served (CLI logs, dashboard, MCP). Log files on disk stay raw.
- `server.py` + `static/`: `ThreadingHTTPServer` on 127.0.0.1, per-start access token required on every API request; `ui.py` launches/reuses/stops it. Rerun shells out to `python -m local_ci_act run` with the recorded args.
- `mcp_tools.py` holds validated tool functions (testable without `mcp`); `mcp_server.py` is the only place `mcp` is imported, lazily.
- `agents.py` + `agents/` render agent configs (Claude skill, AGENTS.md block, etc.) for `lci setup --agent`.
- `image/versions.toml` pins act version, per-arch act SHA-256, Alpine digest, and runner image digest. When bumping `act_version`, update both `amd64` and `arm64` checksums from the release's `checksums.txt` in the same change; the `docker` workflow fails on mismatch.

## Code rules (from CONTRIBUTING.md)

- Core (`src/`) imports the standard library only; `dependencies = []` in `pyproject.toml`. Only `mcp` is optional.
- `mypy --strict` clean, no implicit `Any`. Validate external input (config, HTTP, MCP) explicitly.
- Unit tests must not need Docker: use `tests/fake_act.py` (replays `tests/fixtures/logs/*.log` with a given exit code) in place of act. `tests/conftest.py` autouse-isolates `HOME`, XDG dirs and `LCI_HOME`.
- `scripts/check_pii.py` fails on personal home paths, emails or denylisted strings in tracked files. Use placeholders like `/work/demo-repo`.
- No em dashes in code, docs or UI copy.
- Never load `.env`; never print `.env`, `.secrets` or `.vars` contents. Security-sensitive behaviors (repo `.actrc` refusal in MCP/rerun, `0700`/`0600` data dir perms, inline `-s NAME=value` secrets never stored) are documented in `docs/security.md`.
- Conventional Commits; add entries to `CHANGELOG.md` under `## [Unreleased]`.
