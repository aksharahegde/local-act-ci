---
name: lci
description: Use when the user invokes /lci or asks to run GitHub Actions workflows locally. Runs workflows with lci (act in Docker), never passes env files unless asked, and reports job and step results from the run history.
---

# lci

Run `.github/workflows/` locally with `lci` (act in a Docker image). Arguments after `/lci` are the act arguments.

## Rules

- Call `lci` directly via Bash. No per-repo Docker or Compose files.
- Never pass `--env-file` unless the user explicitly asks. `lci` already skips `.env` (GitHub does not load it).
- Never read or print `.env`, `.secrets` or `.vars`. `.secrets` and `.vars` are picked up automatically when present.
- Do not push, edit workflows or change the lci configuration unless asked.
- Docker must be running. If `docker info` fails, stop and say so.

## Steps

1. Confirm `.github/workflows/` exists in the current repo. If not, stop and say so.
2. No arguments given: run `lci list`, then ask which job or workflow to run. Prefer the lightest job when the user says "any".
3. Run with a timeout (long jobs): `lci run <event> -j <job>` or `lci run <event> -W .github/workflows/<file>`. Default event is `push`. Pass through any user arguments unchanged.
4. If several jobs share a name, use `-W` to target the workflow file.
5. Get the run id and per-job and per-step status with `lci show latest --json`.
6. On failure, read the end of the log with `lci logs latest --tail 200`. Use `lci logs latest --step "<job>/<step>"` for one step.
7. Report: command run, per-job status, failing step with the relevant error lines, run id. Mention `lci ui` opens the dashboard.

## Notes

- Apple Silicon: if images fail on architecture, retry with `--container-architecture linux/amd64` and tell the user.
- `--reuse` keeps job containers between runs. Add `--rm` to act arguments only if the user wants a clean state.
- `lci list`, `--version` and `--help` are fast and not recorded.
- `lci runs --json` lists recent runs. `lci doctor` checks the environment.
- Secrets or vars needed but missing: ask the user. Do not invent values.
