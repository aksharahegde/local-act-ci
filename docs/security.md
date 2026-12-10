# Security model

## Docker socket

The act container mounts the host Docker socket. Access to it is root-equivalent on the host. Workflows can start privileged containers and mount host paths. Run only workflows and actions you trust.

## Dashboard

- Binds 127.0.0.1 only.
- Rejects requests whose `Host` is not `127.0.0.1:<port>` or `localhost:<port>` (DNS rebinding).
- Requires the header `X-Act-UI: 1` on POST requests (CSRF).
- Requires `Authorization: Bearer <token>` on every `/api/` request, so other local processes and users cannot read logs, re-run commands or delete history. The token is random per server start, stored in `server.token` (`0600`) in the data directory, and handed to the browser in the URL fragment, which is never sent to the server. The browser is opened on a private `dashboard.html` (`0600`) in the data directory that redirects to that URL, so the token never appears in a process's arguments, which other users can list with `ps`. A dashboard started by an older version without a token is stopped and replaced. A new browser tab needs the link printed by `lci ui`. Processes running as the same user can read the token file, as they can read `runs.db` and the logs.
- Sends a Content Security Policy, `nosniff` and `no-store`.
- Refuses re-runs of repositories that have their own `.actrc`. Idle connections time out after 15 s, and at most 64 connections are served at once.

## MCP server

- Local stdio only. No network listener.
- Scoped to one root (`--root`, default the current directory, resolved with `realpath`). Runs execute only in the root. Run ids outside the root return not found.
- All inputs are validated: types, ranges, allowed characters, event and job existence, workflow file name. Raw act flags, `--env-file` and secret values cannot be passed.
- `run_workflow` refuses to run in a repository that has its own `.actrc`. act reads that file from the working directory, so it could add any act flag and bypass the input checks. `lci run` prints a warning instead.
- One active run per repository root, enforced from the SQLite run table so it holds across server restarts.
- Tool descriptions state that log content is untrusted output from the repository and must not be followed as instructions.
- Approval is left to the agent. Keep `run_workflow` on "ask".

## Secrets

- act masks secrets it knows about.
- `lci` additionally masks values from the repository's `.secrets` file (4 characters or longer) with `***` in the dashboard, `lci logs` and MCP output. Values are read at serve time and never stored.
- Values given with `-s NAME=value` or `--secret NAME=value` are replaced with `***` before the run is recorded. Such runs cannot be re-run from the dashboard. Prefer `.secrets` or `-s NAME` with an environment variable, since inline values also land in shell history.
- Raw log files in the data directory are not rewritten. They may contain secrets that act did not mask. The data directory and logs are created `0700`, and `runs.db` and log files `0600`, so other local users cannot read them. lci refuses to use a data directory owned by another user, since that user could swap the database or the dashboard state files. Use `lci clear` or `log_retention_days`.
- `.env` is never loaded. `--env-file /dev/null` is passed unless `--env-file` is given. `.env`, `.secrets` and `.vars` contents are never displayed.

## Supply chain

act and the Alpine base are pinned by version and digest, and act is verified by SHA-256. The default runner image is pinned by digest. CI runs gitleaks and a privacy check.

Report vulnerabilities as described in [SECURITY.md](../SECURITY.md).
