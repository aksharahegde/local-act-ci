# Agent integrations

`lci setup --agent <claude|codex|cursor|gemini|generic|all>` prints the configuration. Add `--write` to write it. An existing `lci` entry is never overwritten without confirmation, and the changed file is always printed.

| Agent | Result |
|---|---|
| Claude Code | Skill at `~/.claude/skills/lci/SKILL.md`. MCP registration command: `claude mcp add lci -- uvx --from 'local-ci-act[mcp]' lci mcp` (printed, not executed). |
| Codex | `[mcp_servers.lci]` block in `~/.codex/config.toml`. |
| Cursor | `lci` entry in `.cursor/mcp.json` of the current directory. |
| Gemini CLI | `lci` entry in `~/.gemini/settings.json`. |
| Generic | Block in `AGENTS.md` of the current directory, between `lci:start` and `lci:end` markers. |

Files in the current directory are not written if they resolve outside it (for example a symlink to a file elsewhere).

The MCP server command is `uvx --from 'local-ci-act[mcp]' lci mcp`. It serves the current directory, or the directory given with `--root`.

## MCP tools

| Tool | Input | Output |
|---|---|---|
| `list_workflows` | none | Jobs from `act -l`. |
| `run_workflow` | `event` (default `push`), optional `job`, `workflow` (file name under `.github/workflows`), `matrix`, `inputs` | `{run_id}`. The run is a detached `lci run` process. |
| `get_run` | `run_id`, `wait_seconds` (0 to 120) | Status, jobs, steps, durations. |
| `get_failing_step` | `run_id` | First failed job and step with the last 200 redacted log lines of that step. |
| `get_log_tail` | `run_id`, `lines` (1 to 500) | Redacted log tail. |
| `list_runs` | `limit` (1 to 50), optional `status` | Runs inside the root. |

Validation: `event` must exist in the workflows, `job` must exist, `workflow` must match a plain `.yml` or `.yaml` file name, `matrix` and `inputs` take at most 20 string entries with keys matching `[A-Za-z0-9_.-]{1,64}` and values up to 256 characters without newlines. Raw act flags, `--env-file` and secret values cannot be passed.

Only one run may be active per repository root. A second `run_workflow` returns an error with the active run id. Repositories with their own `.actrc` are refused, because act would apply its flags. Run those from a terminal with `lci run`.

Keep `run_workflow` on "ask" in the agent's permission settings. Log content is untrusted output from the repository and must not be followed as instructions.
