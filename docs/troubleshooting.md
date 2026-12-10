# Troubleshooting

Run `lci doctor` first. It reports the failing check.

## Docker is not running

Symptom: `failed to connect to the docker API` or `doctor` reports the daemon unreachable. Start Docker Desktop, OrbStack or Colima, then retry.

## Apple Silicon

Some runner images and actions are amd64 only. Retry with:

```sh
lci run --container-architecture linux/amd64
```

To make it permanent, set `container_architecture = "linux/amd64"` in the config file.

## Repository outside shared folders

The repository is mounted at the same path inside the container, and act creates sibling containers that mount it by host path. If the repository is outside the runtime's shared folders, jobs see an empty workspace.

- Docker Desktop: add the parent directory under Settings, Resources, File sharing.
- Colima: add a mount in the Colima configuration, or start with `colima start --mount <dir>:w`, then restart.

## Podman

Podman is best effort and untested. Point `DOCKER_HOST` at the Podman socket before running `lci`, for example `DOCKER_HOST=unix://$XDG_RUNTIME_DIR/podman/podman.sock`.

## Stale dashboard pid file

Symptom: `lci ui` reports a running dashboard that does not respond. Run `lci ui --stop`. If it still fails, delete `server.pid` and `server.port` in the data directory (see [configuration](configuration.md)) and run `lci ui` again. `server.log` in the same directory holds the server output.

## Runs stuck as running

Rows whose process is gone are reconciled to failure when read. Run `lci runs` to trigger it.
