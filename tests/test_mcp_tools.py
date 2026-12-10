import json
import os
import sys
import threading
import time
from pathlib import Path

import pytest

from local_ci_act import mcp_tools
from local_ci_act.cli import main
from local_ci_act.config import resolve_paths
from local_ci_act.mcp_tools import ToolError, Workspace
from local_ci_act.recorder import run_recorded
from local_ci_act.store import connect, finish_run, register_run

TESTS = Path(__file__).parent
FAKE = str(TESTS / "fake_act.py")
ACT_LIST = (TESTS / "fixtures" / "act_list.txt").read_text()
MISSING_RUN = "20250101-000000-abcdef"

FAKE_LCI = """
import json, os, sys, time
from pathlib import Path
from local_ci_act import store
from local_ci_act.config import resolve_paths

run_id = os.environ["LCI_RUN_ID"]
Path(os.environ["FAKE_OUT"]).write_text(json.dumps({"argv": sys.argv[1:], "run_id": run_id, "cwd": os.getcwd()}))
conn = store.connect(resolve_paths())
store.register_run(conn, run_id, Path(os.getcwd()), [], time.time(), os.getpid())
"""


def make_ws(tmp_path: Path, *, daemon: tuple[bool, str] = (True, "27.0"), workflows: bool = True) -> Workspace:
    root = (tmp_path / "demo-repo").resolve()
    (root / ".github" / "workflows").mkdir(parents=True)
    if not workflows:
        (root / ".github" / "workflows").rmdir()
        (root / ".github").rmdir()
    (root / ".github" / "workflows" / "ci.yml").write_text("name: CI\n") if workflows else None
    paths = resolve_paths({"LCI_HOME": str(tmp_path / "data")}, tmp_path)
    return Workspace(
        root=root,
        paths=paths,
        lci_argv=[sys.executable, "-c", "pass"],
        lister=lambda _ws: ACT_LIST,
        daemon_check=lambda: daemon,
    )


def record(ws: Workspace, log: str = "failure.log", code: int = 1) -> str:
    result = run_recorded(
        [sys.executable, FAKE, log, str(code), "0"], cwd=ws.root, user_args=["push"], paths=ws.paths, echo=False
    )
    assert result.run_id is not None
    return result.run_id


@pytest.fixture
def ws(tmp_path: Path) -> Workspace:
    return make_ws(tmp_path)


def test_list_workflows_parses_act_output(ws: Workspace) -> None:
    jobs = mcp_tools.list_workflows(ws)
    assert [job.job_id for job in jobs] == ["lint", "test", "deploy"]


def test_no_workflows_dir_is_tool_error(tmp_path: Path) -> None:
    ws = make_ws(tmp_path, workflows=False)
    with pytest.raises(ToolError, match="no .github/workflows directory in"):
        mcp_tools.list_workflows(ws)


def test_docker_down_is_tool_error(tmp_path: Path) -> None:
    ws = make_ws(tmp_path, daemon=(False, "cannot connect"))
    with pytest.raises(ToolError, match=r"Docker daemon not reachable \(cannot connect\)\. Start Docker and retry\."):
        mcp_tools.list_workflows(ws)


def test_run_workflow_builds_args_and_detaches(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ws = make_ws(tmp_path)
    script = tmp_path / "fake_lci.py"
    script.write_text(FAKE_LCI)
    out = tmp_path / "out.json"
    monkeypatch.setenv("LCI_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("FAKE_OUT", str(out))
    ws = Workspace(ws.root, ws.paths, [sys.executable, str(script)], ws.lister, ws.daemon_check)
    spawned: list[dict[str, object]] = []
    real_popen = mcp_tools.subprocess.Popen

    def spy(*args: object, **kwargs: object) -> object:
        spawned.append(dict(kwargs))
        return real_popen(*args, **kwargs)  # type: ignore[call-overload]

    monkeypatch.setattr(mcp_tools.subprocess, "Popen", spy)
    result = mcp_tools.run_workflow(
        ws, "push", job="test", workflow="ci.yml", matrix={"os": "ubuntu"}, inputs={"k": "v"}
    )
    deadline = time.monotonic() + 5
    while not out.exists() and time.monotonic() < deadline:
        time.sleep(0.05)
    seen = json.loads(out.read_text())
    assert seen["argv"] == [
        "run", "--", "push", "-j", "test", "-W", ".github/workflows/ci.yml",
        "--matrix", "os:ubuntu", "--input", "k=v",
    ]  # fmt: skip
    assert seen["run_id"] == result["run_id"]
    assert seen["cwd"] == str(ws.root)
    assert spawned[0]["start_new_session"] is True
    assert spawned[0]["cwd"] == ws.root


def test_run_did_not_start(ws: Workspace, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(mcp_tools, "START_WAIT_SECONDS", 0.2)
    with pytest.raises(ToolError, match="run did not start"):
        mcp_tools.run_workflow(ws, "push")


@pytest.mark.parametrize(
    ("kwargs", "message"),
    [
        ({"event": "nope"}, "unknown event"),
        ({"job": "ghost"}, "unknown job"),
        ({"workflow": "../x.yml"}, "invalid workflow file name"),
        ({"workflow": "missing.yml"}, "workflow not found"),
        ({"matrix": {"bad key": "v"}}, "invalid matrix key"),
        ({"inputs": {"k": "a\nb"}}, "invalid inputs value"),
        ({"inputs": {"k": "x" * 257}}, "invalid inputs value"),
        ({"matrix": {f"k{i}": "v" for i in range(21)}}, "at most 20 entries"),
    ],
)
def test_rejects_unknown_job_event_and_bad_workflow_name(
    ws: Workspace, kwargs: dict[str, object], message: str
) -> None:
    with pytest.raises(ToolError, match=message):
        mcp_tools.run_workflow(ws, **kwargs)  # type: ignore[arg-type]


def test_single_active_run_per_root(ws: Workspace) -> None:
    conn = connect(ws.paths)
    register_run(conn, "20250101-000000-abcdef", ws.root, ["push"], time.time(), os.getpid())
    conn.close()
    with pytest.raises(ToolError, match="20250101-000000-abcdef"):
        mcp_tools.run_workflow(ws, "push")


SLOW_LCI = FAKE_LCI + "\ntime.sleep(3)\n"


def test_concurrent_run_workflow_starts_exactly_one(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    base = make_ws(tmp_path)
    script = tmp_path / "slow_lci.py"
    script.write_text(SLOW_LCI)
    monkeypatch.setenv("LCI_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("FAKE_OUT", str(tmp_path / "out.json"))
    ws = Workspace(base.root, base.paths, [sys.executable, str(script)], base.lister, base.daemon_check)
    outcomes: list[object] = []
    barrier = threading.Barrier(2)

    def attempt() -> None:
        barrier.wait()
        try:
            outcomes.append(mcp_tools.run_workflow(ws, "push"))
        except ToolError as exc:
            outcomes.append(exc)

    threads = [threading.Thread(target=attempt) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=20)
    errors = [item for item in outcomes if isinstance(item, ToolError)]
    successes = [item for item in outcomes if isinstance(item, dict)]
    assert len(successes) == 1
    assert len(errors) == 1
    assert "already active" in str(errors[0])
    for child in mcp_tools._children:
        child.kill()
        child.wait()


def test_spawn_reaps_finished_children(tmp_path: Path) -> None:
    mcp_tools._children.clear()
    mcp_tools._spawn([sys.executable, "-c", "pass"], tmp_path, "20250101-000000-abcdef")
    first = mcp_tools._children[0]
    first.wait(timeout=10)
    mcp_tools._spawn([sys.executable, "-c", "import time; time.sleep(5)"], tmp_path, "20250101-000000-abcdef")
    assert first not in mcp_tools._children
    assert len(mcp_tools._children) == 1
    mcp_tools._children[0].kill()
    mcp_tools._children[0].wait()
    mcp_tools._children.clear()


def test_run_id_outside_root_not_found(ws: Workspace, tmp_path: Path) -> None:
    other = tmp_path / "elsewhere"
    other.mkdir()
    conn = connect(ws.paths)
    register_run(conn, "20250101-000000-abcdef", other, ["push"], time.time(), os.getpid())
    conn.close()
    for call in (
        lambda: mcp_tools.get_run(ws, "20250101-000000-abcdef"),
        lambda: mcp_tools.get_failing_step(ws, "20250101-000000-abcdef"),
        lambda: mcp_tools.get_log_tail(ws, "20250101-000000-abcdef"),
        lambda: mcp_tools.get_run(ws, "../etc/passwd"),
        lambda: mcp_tools.get_run(ws, MISSING_RUN),
    ):
        with pytest.raises(ToolError, match="^run not found$"):
            call()


def test_list_runs_scoped_to_root(ws: Workspace, tmp_path: Path) -> None:
    inside = record(ws)
    other = tmp_path / "elsewhere"
    other.mkdir()
    conn = connect(ws.paths)
    register_run(conn, "20250101-000000-abcdef", other, ["push"], 1.0, 0)
    conn.close()
    rows = mcp_tools.list_runs(ws)
    assert [row["id"] for row in rows] == [inside]
    assert "pid" not in rows[0]
    assert rows[0]["repo_path"] == "."
    assert mcp_tools.list_runs(ws, status="success") == []


def test_failing_step_slices_and_redacts(ws: Workspace) -> None:
    (ws.root / ".secrets").write_text("TOKEN=app.test\n")
    run_id = record(ws)
    step = mcp_tools.get_failing_step(ws, run_id)
    assert step["job"] == "test"
    assert step["step"] == "Main npm test"
    assert step["status"] == "failure"
    assert "Tests: 1 failed" in step["log"]
    assert "app.test" not in step["log"]
    assert "***" in step["log"]
    assert "checkout" not in step["log"]


def test_no_failed_step_is_tool_error(ws: Workspace) -> None:
    run_id = record(ws, "success.log", 0)
    with pytest.raises(ToolError, match=f"no failed step in run {run_id}"):
        mcp_tools.get_failing_step(ws, run_id)


def test_get_run_hides_pid_and_relativizes_path(ws: Workspace) -> None:
    run = mcp_tools.get_run(ws, record(ws))
    assert "pid" not in run
    assert run["repo_path"] == "."
    assert run["status"] == "failure"


def test_get_log_tail_redacts(ws: Workspace) -> None:
    (ws.root / ".secrets").write_text("TOKEN=app.test\n")
    text = mcp_tools.get_log_tail(ws, record(ws), 2)
    assert text.count("\n") == 2
    assert "Job failed" in text


def test_wait_seconds_returns_when_finished(ws: Workspace, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(mcp_tools, "WAIT_POLL_SECONDS", 0.05)
    started = time.time()
    conn = connect(ws.paths)
    register_run(conn, "20250101-000000-abcdef", ws.root, ["push"], started, os.getpid())
    conn.close()

    def finish() -> None:
        time.sleep(0.3)
        other = connect(ws.paths)
        finish_run(other, "20250101-000000-abcdef", started, 0)
        other.close()

    thread = threading.Thread(target=finish)
    thread.start()
    begin = time.monotonic()
    run = mcp_tools.get_run(ws, "20250101-000000-abcdef", wait_seconds=10)
    thread.join()
    assert run["status"] == "success"
    assert time.monotonic() - begin < 5


def test_wait_seconds_times_out_while_running(ws: Workspace, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(mcp_tools, "WAIT_POLL_SECONDS", 0.05)
    conn = connect(ws.paths)
    register_run(conn, "20250101-000000-abcdef", ws.root, ["push"], time.time(), os.getpid())
    conn.close()
    assert mcp_tools.get_run(ws, "20250101-000000-abcdef", wait_seconds=0)["status"] == "running"


def test_bounds(ws: Workspace) -> None:
    run_id = record(ws)
    with pytest.raises(ToolError):
        mcp_tools.get_log_tail(ws, run_id, 0)
    with pytest.raises(ToolError):
        mcp_tools.get_log_tail(ws, run_id, 501)
    with pytest.raises(ToolError):
        mcp_tools.list_runs(ws, limit=51)
    with pytest.raises(ToolError):
        mcp_tools.list_runs(ws, limit=0)
    with pytest.raises(ToolError):
        mcp_tools.get_run(ws, run_id, wait_seconds=121)
    with pytest.raises(ToolError):
        mcp_tools.get_run(ws, run_id, wait_seconds=-1)


def test_cli_mcp_root_not_found(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    missing = tmp_path / "nope"
    assert main(["mcp", "--root", str(missing)]) == 2
    assert f"lci: root not found: {missing}" in capsys.readouterr().err


def test_run_workflow_refuses_repo_actrc(ws: Workspace, monkeypatch: pytest.MonkeyPatch) -> None:
    (ws.root / ".actrc").write_text("--container-options --privileged\n")
    spawned: list[object] = []
    monkeypatch.setattr(mcp_tools.subprocess, "Popen", lambda *a, **k: spawned.append(a))
    with pytest.raises(ToolError, match="has its own .actrc"):
        mcp_tools.run_workflow(ws, "push")
    assert spawned == []


@pytest.mark.parametrize("event", ["--bind", "--env-file=.env", "Push", "", "push now"])
def test_run_workflow_rejects_flag_like_events(ws: Workspace, event: str) -> None:
    with pytest.raises(ToolError, match="GitHub event name"):
        mcp_tools.run_workflow(ws, event)


@pytest.mark.parametrize("job", ["-j", "--bind", "a b", ""])
def test_run_workflow_rejects_flag_like_jobs(ws: Workspace, job: str) -> None:
    with pytest.raises(ToolError, match="invalid job id"):
        mcp_tools.run_workflow(ws, "push", job=job)


def test_run_workflow_refuses_dangling_actrc_symlink(ws: Workspace) -> None:
    (ws.root / ".actrc").symlink_to("/root/.cache/act/does-not-exist")
    with pytest.raises(ToolError, match="has its own .actrc"):
        mcp_tools.run_workflow(ws, "push")
