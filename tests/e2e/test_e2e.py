import asyncio
import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.skipif(os.environ.get("LCI_E2E") != "1", reason="set LCI_E2E=1 to run real act in Docker"),
]

DEMO = Path(__file__).resolve().parents[1] / "fixtures" / "demo-repo"
RUN_TIMEOUT = 900


def lci(repo: Path, *args: str, timeout: int = RUN_TIMEOUT) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["lci", *args], cwd=repo, env=os.environ.copy(), capture_output=True, text=True, timeout=timeout, check=False
    )


def git(repo: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True, text=True)


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    target = tmp_path / "demo-repo"
    shutil.copytree(DEMO, target)
    git(target, "init", "-q")
    git(target, "add", "-A")
    git(target, "-c", "user.name=demo", "-c", "user.email=user@example.com", "commit", "-q", "-m", "init")
    setup = lci(target, "setup")
    assert setup.returncode == 0, setup.stderr
    return target


def latest(repo: Path) -> dict[str, object]:
    shown = lci(repo, "show", "latest", "--json")
    assert shown.returncode == 0, shown.stderr
    data = json.loads(shown.stdout)
    assert isinstance(data, dict)
    return data


def test_successful_job_is_recorded(repo: Path) -> None:
    result = lci(repo, "run", "push", "-j", "ok")
    assert result.returncode == 0, result.stderr
    run = latest(repo)
    assert run["status"] == "success"
    jobs = run["jobs"]
    assert isinstance(jobs, list) and jobs
    assert all(job["steps"] for job in jobs)


def test_failing_job_records_failed_step(repo: Path) -> None:
    result = lci(repo, "run", "push", "-j", "bad")
    assert result.returncode != 0
    run = latest(repo)
    assert run["status"] == "failure"
    statuses = [step["status"] for job in run["jobs"] for step in job["steps"]]  # type: ignore[attr-defined]
    assert "failure" in statuses


def payload(result: object) -> object:
    structured = getattr(result, "structuredContent", None)
    if isinstance(structured, dict):
        return structured.get("result", structured)
    content = getattr(result, "content", [])
    return json.loads(content[0].text)


async def mcp_round_trip(repo: Path) -> None:
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    params = StdioServerParameters(command="lci", args=["mcp", "--root", str(repo)], env=os.environ.copy())
    async with stdio_client(params) as (read, write), ClientSession(read, write) as session:
        await session.initialize()
        jobs = payload(await session.call_tool("list_workflows", {}))
        assert isinstance(jobs, list)
        assert {"ok", "bad"} <= {job["job_id"] for job in jobs}
        started = payload(await session.call_tool("run_workflow", {"job": "bad"}))
        assert isinstance(started, dict)
        run_id = started["run_id"]
        run = payload(await session.call_tool("get_run", {"run_id": run_id, "wait_seconds": 120}))
        assert isinstance(run, dict)
        assert run["status"] == "failure"
        step = payload(await session.call_tool("get_failing_step", {"run_id": run_id}))
        assert isinstance(step, dict)
        assert "exit 1" in step["log"]


def test_mcp_round_trip_reports_failing_step(repo: Path) -> None:
    pytest.importorskip("mcp")
    asyncio.run(mcp_round_trip(repo))
