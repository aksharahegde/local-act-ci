# Architecture

## Flow

`lci run` builds a `docker run` command for the act image and starts it as a child process. The recorder copies the child's output to the terminal and to `logs/<run_id>.log`, and feeds each line to a parser. The parser emits job and step events that the store applies to SQLite. Recording errors never change act's exit code or output.

The container mounts:

- the repository at its own host path (`-v $PWD:$PWD -w $PWD`), because act creates sibling containers that mount the workspace by host path;
- `/var/run/docker.sock`, the daemon-side socket path, which works across Docker Desktop, OrbStack and Colima;
- the named volume `act-cache` for downloaded actions;
- the named volume `act-cache-server` for `actions/cache` entries, so they survive between runs;
- `~/.actrc` read-only, when present and `mount_actrc` is true.

## Modules

| Module | Role |
|---|---|
| `cli.py` | argparse subcommands. |
| `config.py` | Paths and `config.toml` loading with explicit validation. |
| `docker.py` | Runtime detection, image build, `docker run` argv. |
| `recorder.py` | Child process, output tee, signal forwarding (SIGTERM, SIGHUP; SIGINT left to the child). |
| `parser.py` | Pure parser for `[workflow/job] message` lines. No database access. |
| `store.py` | SQLite schema, migrations, queries, reconcile. |
| `redact.py` | Masks `.secrets` values in served output. |
| `server.py`, `static/` | Dashboard HTTP server and static page. |
| `mcp_tools.py`, `mcp_server.py` | Validated tool functions and the MCP wiring. `mcp` is imported only in `mcp_server.py`. |
| `agents.py`, `agents/` | Agent configuration rendering and shipped assets. |
| `image/` | Dockerfile and `versions.toml` pins. |

## Storage

SQLite in WAL mode at `runs.db`, with a `schema_version` table.

- `runs`: id, repo name and path, git branch and commit, command args (JSON), timestamps, duration, status, exit code, pid.
- `jobs`: run id, index, workflow, name, status, timing.
- `steps`: run id, job index, index, name, status, duration, log start and end byte offsets.

Run ids look like `YYYYMMDD-HHMMSS-<6 hex>`. Step offsets let `lci logs --step` and `get_failing_step` slice a log section without reparsing. Runs whose pid is dead are reconciled to failure on read.

## Image supply chain

The Dockerfile uses a digest-pinned Alpine base and an act release tarball for the build architecture, verified against SHA-256 values in `versions.toml`. `lci setup` builds `local-ci-act:<act-version>`. The `docker` workflow rebuilds for amd64 and arm64 and compares the pins with the release's `checksums.txt`.

## Dashboard

`ThreadingHTTPServer` bound to 127.0.0.1 serving one static page. The page polls the run list and the log tail. Rerun executes `python -m local_ci_act run` with the recorded arguments in the recorded repository path.
