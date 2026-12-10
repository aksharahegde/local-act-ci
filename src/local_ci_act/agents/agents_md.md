## Running GitHub Actions locally with lci

Use `lci` to run `.github/workflows/` locally (act in Docker, runs are recorded).

- Never pass `--env-file` unless the user asks. Never read or print `.env`, `.secrets` or `.vars`.
- Do not push or edit workflows unless asked. If Docker is not running, stop and say so.
- `lci list` shows jobs. `lci run <event> -j <job>` or `lci run <event> -W .github/workflows/<file>` runs one.
- `lci show latest --json` gives per-job and per-step status. `lci logs latest --tail 200` gives the log end.
- `lci runs --json` lists recent runs. `lci ui` opens the dashboard. `lci doctor` checks the environment.
- Report the command, per-job status, the failing step with its error lines, and the run id.
