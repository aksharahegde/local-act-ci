import json
import shlex
import subprocess
import sys
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, get_args

AgentName = Literal["claude", "codex", "cursor", "gemini", "generic"]
AGENT_NAMES: tuple[AgentName, ...] = get_args(AgentName)
FileKind = Literal["file", "json-merge", "toml-block", "md-block", "command"]

MCP_COMMAND = "uvx"
MCP_ARGS = ["--from", "local-ci-act[mcp]", "lci", "mcp"]
CLAUDE_MCP_COMMAND = "claude mcp add lci -- uvx --from 'local-ci-act[mcp]' lci mcp"
OVERWRITE_PROMPT = "Overwrite existing lci entry in {path}? [y/N] "
TOML_MARKERS = ("# lci:start", "# lci:end")
MD_MARKERS = ("<!-- lci:start -->", "<!-- lci:end -->")
ASSET_DIR = Path(__file__).parent / "agents"


@dataclass(frozen=True)
class AgentFile:
    target: Path
    content: str
    kind: FileKind
    confined_to: Path | None = None


def _mcp_entry() -> dict[str, object]:
    return {"command": MCP_COMMAND, "args": list(MCP_ARGS)}


def _json_entry() -> str:
    return json.dumps(_mcp_entry(), indent=2)


def _toml_entry() -> str:
    args = ", ".join(json.dumps(arg) for arg in MCP_ARGS)
    return f'[mcp_servers.lci]\ncommand = "{MCP_COMMAND}"\nargs = [{args}]'


def render(agent: AgentName, home: Path, cwd: Path) -> list[AgentFile]:
    if agent == "claude":
        skill = (ASSET_DIR / "claude" / "SKILL.md").read_text(encoding="utf-8")
        return [
            AgentFile(home / ".claude" / "skills" / "lci" / "SKILL.md", skill, "file"),
            AgentFile(home / ".claude.json", CLAUDE_MCP_COMMAND, "command"),
        ]
    if agent == "codex":
        return [AgentFile(home / ".codex" / "config.toml", _toml_entry(), "toml-block")]
    if agent == "cursor":
        return [AgentFile(cwd / ".cursor" / "mcp.json", _json_entry(), "json-merge", cwd)]
    if agent == "gemini":
        return [AgentFile(home / ".gemini" / "settings.json", _json_entry(), "json-merge")]
    block = (ASSET_DIR / "agents_md.md").read_text(encoding="utf-8").strip("\n")
    return [AgentFile(cwd / "AGENTS.md", block, "md-block", cwd)]


def _read(path: Path) -> str | None:
    return path.read_text(encoding="utf-8") if path.exists() else None


def _write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _apply_file(item: AgentFile, confirm: Callable[[str], bool]) -> Path | None:
    existing = _read(item.target)
    if existing == item.content:
        return None
    if existing is not None and not confirm(OVERWRITE_PROMPT.format(path=item.target)):
        return None
    return _write(item.target, item.content)


def _load_servers(item: AgentFile) -> tuple[dict[str, object], dict[str, object]] | None:
    raw = _read(item.target)
    servers: object = None
    root: object = None
    try:
        root = json.loads(raw) if raw is not None and raw.strip() else {}
        servers = root.get("mcpServers", {}) if isinstance(root, dict) else None
    except json.JSONDecodeError:
        pass
    if not isinstance(root, dict) or not isinstance(servers, dict):
        print(f"lci: cannot parse {item.target}, left unchanged", file=sys.stderr)
        return None
    return root, servers


def _apply_json(item: AgentFile, confirm: Callable[[str], bool]) -> Path | None:
    loaded = _load_servers(item)
    if loaded is None:
        return None
    root, servers = loaded
    entry = _mcp_entry()
    current = servers.get("lci")
    if current == entry:
        return None
    if current is not None and not confirm(OVERWRITE_PROMPT.format(path=item.target)):
        return None
    servers["lci"] = entry
    root["mcpServers"] = servers
    return _write(item.target, json.dumps(root, indent=2) + "\n")


def _apply_block(item: AgentFile, markers: tuple[str, str], confirm: Callable[[str], bool]) -> Path | None:
    start, end = markers
    block = f"{start}\n{item.content}\n{end}"
    existing = _read(item.target) or ""
    lines = existing.split("\n")
    starts = [i for i, line in enumerate(lines) if line.strip() == start]
    ends = [i for i, line in enumerate(lines) if line.strip() == end]
    if starts and ends and starts[0] < ends[0]:
        first, last = starts[0], ends[0]
        if "\n".join(lines[first : last + 1]) == block:
            return None
        if not confirm(OVERWRITE_PROMPT.format(path=item.target)):
            return None
        return _write(item.target, "\n".join([*lines[:first], block, *lines[last + 1 :]]))
    if starts or ends:
        print(f"lci: cannot parse {item.target}, left unchanged", file=sys.stderr)
        return None
    prefix = existing.rstrip("\n")
    return _write(item.target, (prefix + "\n\n" if prefix else "") + block + "\n")


def _apply_command(item: AgentFile, confirm: Callable[[str], bool]) -> None:
    if not confirm(f"Run {item.content}? [y/N] "):
        return
    try:
        subprocess.run(shlex.split(item.content), check=False)
    except FileNotFoundError:
        print(f"claude CLI not found; run manually: {item.content}")


def apply(files: list[AgentFile], confirm: Callable[[str], bool]) -> list[Path]:
    written: list[Path] = []
    for item in files:
        if item.confined_to is not None and not item.target.resolve().is_relative_to(item.confined_to.resolve()):
            print(f"lci: {item.target} points outside {item.confined_to}, left unchanged", file=sys.stderr)
            continue
        path: Path | None = None
        if item.kind == "file":
            path = _apply_file(item, confirm)
        elif item.kind == "json-merge":
            path = _apply_json(item, confirm)
        elif item.kind == "toml-block":
            path = _apply_block(item, TOML_MARKERS, confirm)
        elif item.kind == "md-block":
            path = _apply_block(item, MD_MARKERS, confirm)
        else:
            _apply_command(item, confirm)
        if path is not None:
            written.append(path)
    return written
