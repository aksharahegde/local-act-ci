import asyncio
import sys
from pathlib import Path

import pytest

pytest.importorskip("mcp")

from local_ci_act import mcp_server  # noqa: E402
from local_ci_act.config import resolve_paths  # noqa: E402
from local_ci_act.mcp_tools import Workspace  # noqa: E402

TOOLS = {"list_workflows", "run_workflow", "get_run", "get_failing_step", "get_log_tail", "list_runs"}


def make_server(tmp_path: Path) -> object:
    root = (tmp_path / "demo-repo").resolve()
    root.mkdir()
    ws = Workspace(root, resolve_paths({"LCI_HOME": str(tmp_path / "data")}, tmp_path), [sys.executable, "-c", "pass"])
    return mcp_server.build_server(ws)


def test_server_registers_six_tools(tmp_path: Path) -> None:
    server = make_server(tmp_path)
    tools = asyncio.run(server.list_tools())  # type: ignore[attr-defined]
    assert {tool.name for tool in tools} == TOOLS


def test_tools_have_complete_annotations(tmp_path: Path) -> None:
    server = make_server(tmp_path)
    tools = {tool.name: tool for tool in asyncio.run(server.list_tools())}  # type: ignore[attr-defined]

    for tool in tools.values():
        annotations = tool.annotations
        assert annotations is not None
        assert all(
            isinstance(getattr(annotations, field), bool)
            for field in ("readOnlyHint", "destructiveHint", "idempotentHint", "openWorldHint")
        )

    assert tools["run_workflow"].annotations.model_dump(exclude={"title"}) == {
        "readOnlyHint": False,
        "destructiveHint": True,
        "idempotentHint": False,
        "openWorldHint": True,
    }
    assert tools["list_workflows"].annotations.model_dump(exclude={"title"}) == {
        "readOnlyHint": True,
        "destructiveHint": False,
        "idempotentHint": True,
        "openWorldHint": False,
    }
    for name in TOOLS - {"run_workflow", "list_workflows"}:
        assert tools[name].annotations.model_dump(exclude={"title"}) == {
            "readOnlyHint": False,
            "destructiveHint": False,
            "idempotentHint": True,
            "openWorldHint": False,
        }


def test_descriptions_include_untrusted_notice(tmp_path: Path) -> None:
    server = make_server(tmp_path)
    tools = {tool.name: tool for tool in asyncio.run(server.list_tools())}  # type: ignore[attr-defined]
    for name in ("get_failing_step", "get_log_tail"):
        assert mcp_server.UNTRUSTED_NOTICE in (tools[name].description or "")


def test_tool_error_message_reaches_agent(tmp_path: Path) -> None:
    server = make_server(tmp_path)
    with pytest.raises(Exception, match="run not found"):
        asyncio.run(server.call_tool("get_run", {"run_id": "20250101-000000-abcdef"}))  # type: ignore[attr-defined]


def test_main_without_extra_exits_2(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    monkeypatch.setitem(sys.modules, "mcp", None)
    assert mcp_server.main(tmp_path) == 2
    assert "needs the extra" in capsys.readouterr().err
