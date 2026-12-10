import json
import subprocess
from pathlib import Path

import pytest

from local_ci_act import agents
from local_ci_act.agents import AGENT_NAMES, AgentFile, apply, render
from local_ci_act.cli import main

SERVER_ENTRY = {"command": "uvx", "args": ["--from", "local-ci-act[mcp]", "lci", "mcp"]}


def test_render_all_targets_paths(tmp_path: Path) -> None:
    home, cwd = tmp_path / "home", tmp_path / "cwd"
    targets = {name: [(f.target, f.kind) for f in render(name, home, cwd)] for name in AGENT_NAMES}
    assert targets["claude"] == [
        (home / ".claude/skills/lci/SKILL.md", "file"),
        (home / ".claude.json", "command"),
    ]
    assert targets["codex"] == [(home / ".codex/config.toml", "toml-block")]
    assert targets["cursor"] == [(cwd / ".cursor/mcp.json", "json-merge")]
    assert targets["gemini"] == [(home / ".gemini/settings.json", "json-merge")]
    assert targets["generic"] == [(cwd / "AGENTS.md", "md-block")]
    command = render("claude", home, cwd)[1].content
    assert command == "claude mcp add lci -- uvx --from 'local-ci-act[mcp]' lci mcp"


def test_json_merge_preserves_other_servers(tmp_path: Path) -> None:
    target = tmp_path / "settings.json"
    target.write_text(json.dumps({"theme": "dark", "mcpServers": {"other": {"command": "x"}}}), encoding="utf-8")
    written = apply([AgentFile(target, "", "json-merge")], lambda _p: False)
    assert written == [target]
    data = json.loads(target.read_text(encoding="utf-8"))
    assert data["theme"] == "dark"
    assert data["mcpServers"]["other"] == {"command": "x"}
    assert data["mcpServers"]["lci"] == SERVER_ENTRY
    assert target.read_text(encoding="utf-8").endswith("}\n")


def test_json_merge_creates_missing_file(tmp_path: Path) -> None:
    item = render("cursor", tmp_path, tmp_path / "proj")[0]
    apply([item], lambda _p: False)
    assert json.loads(item.target.read_text(encoding="utf-8")) == {"mcpServers": {"lci": SERVER_ENTRY}}


def test_existing_entry_needs_confirmation(tmp_path: Path) -> None:
    target = tmp_path / "mcp.json"
    original = json.dumps({"mcpServers": {"lci": {"command": "old"}}}, indent=2) + "\n"
    target.write_bytes(original.encode())
    prompts: list[str] = []

    def deny(prompt: str) -> bool:
        prompts.append(prompt)
        return False

    assert apply([AgentFile(target, "", "json-merge")], deny) == []
    assert target.read_bytes() == original.encode()
    assert prompts == [f"Overwrite existing lci entry in {target}? [y/N] "]
    assert apply([AgentFile(target, "", "json-merge")], lambda _p: True) == [target]
    assert json.loads(target.read_text(encoding="utf-8"))["mcpServers"]["lci"] == SERVER_ENTRY


def test_invalid_json_left_unchanged(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    target = tmp_path / "mcp.json"
    target.write_text("{not json", encoding="utf-8")
    assert apply([AgentFile(target, "", "json-merge")], lambda _p: True) == []
    assert target.read_text(encoding="utf-8") == "{not json"
    assert f"lci: cannot parse {target}, left unchanged" in capsys.readouterr().err


def test_md_block_replaced_in_place(tmp_path: Path) -> None:
    target = tmp_path / "AGENTS.md"
    target.write_text("# Notes\n\nkeep me\n", encoding="utf-8")
    generic = render("generic", tmp_path, tmp_path)[0]
    item = AgentFile(target, generic.content, generic.kind)
    assert apply([item], lambda _p: True) == [target]
    first = target.read_text(encoding="utf-8")
    assert first.startswith("# Notes\n\nkeep me\n\n<!-- lci:start -->\n")
    assert apply([item], lambda _p: True) == []
    target.write_text(first.replace("lci doctor", "lci doctor-old") + "tail\n", encoding="utf-8")
    assert apply([item], lambda _p: True) == [target]
    final = target.read_text(encoding="utf-8")
    assert final.count("<!-- lci:start -->") == 1
    assert final.count("<!-- lci:end -->") == 1
    assert final.endswith("<!-- lci:end -->\ntail\n")
    assert "doctor-old" not in final


def test_toml_block_replaced_in_place(tmp_path: Path) -> None:
    target = tmp_path / "config.toml"
    target.write_text('model = "x"\n', encoding="utf-8")
    item = AgentFile(target, render("codex", tmp_path, tmp_path)[0].content, "toml-block")
    apply([item], lambda _p: True)
    text = target.read_text(encoding="utf-8")
    assert text.startswith('model = "x"\n\n# lci:start\n[mcp_servers.lci]\ncommand = "uvx"\n')
    assert 'args = ["--from", "local-ci-act[mcp]", "lci", "mcp"]' in text
    target.write_text(text.replace('"uvx"', '"old"'), encoding="utf-8")
    apply([item], lambda _p: True)
    again = target.read_text(encoding="utf-8")
    assert again == text
    assert again.count("[mcp_servers.lci]") == 1


def test_file_kind_confirms_before_overwrite(tmp_path: Path) -> None:
    target = tmp_path / "SKILL.md"
    item = AgentFile(target, "new", "file")
    assert apply([item], lambda _p: False) == [target]
    target.write_text("edited", encoding="utf-8")
    assert apply([item], lambda _p: False) == []
    assert target.read_text(encoding="utf-8") == "edited"
    assert apply([item], lambda _p: True) == [target]
    assert target.read_text(encoding="utf-8") == "new"


def test_command_runs_after_confirmation(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[list[str]] = []

    def fake_run(argv: list[str], **_kwargs: object) -> None:
        calls.append(argv)

    monkeypatch.setattr(agents.subprocess, "run", fake_run)
    item = AgentFile(Path("x"), agents.CLAUDE_MCP_COMMAND, "command")
    apply([item], lambda _p: False)
    assert calls == []
    apply([item], lambda _p: True)
    assert calls == [["claude", "mcp", "add", "lci", "--", "uvx", "--from", "local-ci-act[mcp]", "lci", "mcp"]]


def test_command_missing_binary_prints_hint(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def missing(*_a: object, **_k: object) -> subprocess.CompletedProcess[str]:
        raise FileNotFoundError("claude")

    monkeypatch.setattr(agents.subprocess, "run", missing)
    apply([AgentFile(Path("x"), agents.CLAUDE_MCP_COMMAND, "command")], lambda _p: True)
    assert f"claude CLI not found; run manually: {agents.CLAUDE_MCP_COMMAND}" in capsys.readouterr().out


def test_symlinked_agents_md_outside_cwd_is_skipped(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    cwd, outside = tmp_path / "cwd", tmp_path / "outside" / "bashrc"
    cwd.mkdir()
    outside.parent.mkdir()
    outside.write_text("orig", encoding="utf-8")
    (cwd / "AGENTS.md").symlink_to(outside)
    assert apply(render("generic", tmp_path, cwd), lambda _p: True) == []
    assert outside.read_text(encoding="utf-8") == "orig"
    assert f"lci: {cwd / 'AGENTS.md'} points outside {cwd}, left unchanged" in capsys.readouterr().err
    cursor = render("cursor", tmp_path, cwd)[0]
    assert apply([cursor], lambda _p: True) == [cursor.target]


def test_symlinked_cursor_dir_outside_cwd_is_skipped(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    cwd, outside = tmp_path / "cwd", tmp_path / "outside"
    cwd.mkdir()
    outside.mkdir()
    (cwd / ".cursor").symlink_to(outside, target_is_directory=True)
    assert apply(render("cursor", tmp_path, cwd), lambda _p: True) == []
    assert not (outside / "mcp.json").exists()
    assert "points outside" in capsys.readouterr().err


def test_symlink_inside_cwd_is_allowed(tmp_path: Path) -> None:
    cwd = tmp_path / "cwd"
    (cwd / "docs").mkdir(parents=True)
    (cwd / "AGENTS.md").symlink_to(cwd / "docs" / "AGENTS.md")
    assert len(apply(render("generic", tmp_path, cwd), lambda _p: True)) == 1
    assert "<!-- lci:start -->" in (cwd / "docs" / "AGENTS.md").read_text(encoding="utf-8")


def _sandbox(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path]:
    home, cwd = tmp_path / "home", tmp_path / "cwd"
    home.mkdir()
    cwd.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.chdir(cwd)
    return home, cwd


def test_print_mode_writes_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    home, cwd = _sandbox(tmp_path, monkeypatch)
    assert main(["setup", "--agent", "all"]) == 0
    out = capsys.readouterr().out
    assert str(home / ".codex" / "config.toml") in out
    assert str(cwd / "AGENTS.md") in out
    assert "claude mcp add lci" in out
    assert list(home.iterdir()) == []
    assert list(cwd.iterdir()) == []


def test_cli_write_prints_wrote_and_skips_without_tty(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    home, _cwd = _sandbox(tmp_path, monkeypatch)
    assert main(["setup", "--agent", "gemini", "--write"]) == 0
    target = home / ".gemini" / "settings.json"
    assert f"wrote {target}" in capsys.readouterr().out
    data = json.loads(target.read_text(encoding="utf-8"))
    data["mcpServers"]["lci"] = {"command": "old"}
    target.write_text(json.dumps(data), encoding="utf-8")
    assert main(["setup", "--agent", "gemini", "--write"]) == 0
    assert f"skipped {target} (exists; rerun in a terminal to confirm)" in capsys.readouterr().out
    assert json.loads(target.read_text(encoding="utf-8"))["mcpServers"]["lci"] == {"command": "old"}


def test_unknown_agent_is_usage_error(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["setup", "--agent", "nope"]) == 2
    assert "unknown agent" in capsys.readouterr().err


def test_skill_has_no_sqlite_and_states_env_file_rule() -> None:
    skill = (Path(agents.__file__).parent / "agents" / "claude" / "SKILL.md").read_text(encoding="utf-8")
    assert "sqlite" not in skill.lower()
    assert "Never pass `--env-file` unless the user explicitly asks" in skill
    assert skill.startswith("---\nname: lci\n")
    for command in ("lci list", "lci show latest --json", "lci logs latest --tail 200", "lci ui"):
        assert command in skill
    assert chr(0x2014) not in skill
