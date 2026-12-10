# Contributing

## Setup

```sh
uv venv .venv --python 3.12
uv pip install --python .venv/bin/python -c requirements-dev.txt -e '.[dev,mcp]'
pre-commit install
```

`requirements-dev.txt` pins the dev and mcp tooling that CI installs. The regenerate command is at the top of the file. Renovate keeps it current.

Pre-commit hooks call `.venv/bin/ruff` and `.venv/bin/python`, so the virtualenv must live at `.venv`.

## Checks

```sh
.venv/bin/pytest
.venv/bin/ruff check . && .venv/bin/ruff format --check .
.venv/bin/mypy --strict src
.venv/bin/python scripts/check_pii.py
```

End-to-end tests run real act containers and need Docker:

```sh
LCI_E2E=1 .venv/bin/pytest -m e2e
```

Unit tests must not need Docker. Use fakes. Tests isolate `HOME` and XDG directories.

## Code rules

- Core imports the standard library only. `mcp` is imported lazily inside `mcp_server.py`.
- `mypy --strict` clean, no implicit `Any`. Validate external input (config, HTTP, MCP) explicitly.
- No personal paths, emails or machine values in files or fixtures. Use placeholders such as `/work/demo-repo`.
- No em dashes in code, docs or UI copy.
- Never load `.env`. Never print `.env`, `.secrets` or `.vars` contents.

## Commits and pull requests

Use [Conventional Commits](https://www.conventionalcommits.org/) (`feat:`, `fix:`, `docs:`, `test:`, `chore:`). Update `CHANGELOG.md` under `## [Unreleased]`. Fill in the pull request template.

## Version pins

Pins live in `src/local_ci_act/image/versions.toml`: act version, per-architecture act SHA-256, the Alpine digest and the default runner image digest.

Renovate updates `act_version` but cannot update `act_sha256`. In the same pull request, replace both `amd64` and `arm64` checksums with the values for the new release from its `checksums.txt` (`https://github.com/nektos/act/releases/download/v<version>/checksums.txt`). The `docker` workflow compares the pins with the published file and fails on a mismatch.

## Releasing

See [docs/releasing.md](docs/releasing.md).
