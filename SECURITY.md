# Security Policy

## Reporting a vulnerability

Use GitHub private vulnerability reporting: https://github.com/aksharahegde/local-ci-act/security/advisories/new

Do not open a public issue for a vulnerability. If private reporting is unavailable, open an issue asking for a private channel and omit details.

## Supported versions

Only the latest release receives fixes.

## Docker socket risk

`lci run` starts act in a container with the host Docker socket mounted. Access to the socket is root-equivalent on the host: a workflow can start privileged containers and mount host paths. Run only workflows and actions you trust, as with any local act setup.

## Scope

In scope: the dashboard server (Host and CSRF checks), MCP tool validation and root scoping, secret redaction, config and path handling, and the image supply chain pins.

Out of scope: behavior of act itself, third-party actions, and risks that follow from running an untrusted workflow with the Docker socket mounted.

See [docs/security.md](docs/security.md) for the full model.
