import fcntl
import os
import re
import subprocess
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import TypedDict

from local_ci_act import store
from local_ci_act.actlist import WorkflowJob, parse_act_list
from local_ci_act.config import ConfigError, Paths, ensure_data_dir, load_config
from local_ci_act.docker import build_act_argv, daemon_ok, has_repo_actrc
from local_ci_act.logs import step_section, tail_lines
from local_ci_act.redact import load_secret_values, redact
from local_ci_act.store import RUN_ID_RE, RunDetail, RunRow

WORKFLOW_NAME_RE = re.compile(r"^[A-Za-z0-9._-]+\.ya?ml$")
# Event and job names come from repository workflows; never let one reach act as a flag.
EVENT_RE = re.compile(r"^[a-z_]{1,64}\Z")
JOB_ID_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_-]{0,99}\Z")
KEY_RE = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")
MAX_VALUE_LENGTH = 256
MAX_ENTRIES = 20
START_WAIT_SECONDS = 4.0
START_POLL_SECONDS = 0.1
WAIT_POLL_SECONDS = 1.0
FAILING_STEP_LINES = 200
LIST_TIMEOUT_SECONDS = 120
RUN_LOCK_NAME = "mcp-run.lock"

_run_lock = threading.Lock()
_children: list[subprocess.Popen[bytes]] = []


class ToolError(Exception):
    pass


class FailingStep(TypedDict):
    job: str
    step: str
    status: str
    log: str


def _default_lister(ws: "Workspace") -> str:
    try:
        cfg, _warnings = load_config(ws.paths.config_file)
    except ConfigError as exc:
        raise ToolError(f"config error: {exc}") from exc
    argv = build_act_argv(cfg, ws.root, ["-l"], tty=False, home=Path.home())
    try:
        result = subprocess.run(
            argv, capture_output=True, text=True, check=False, timeout=LIST_TIMEOUT_SECONDS, cwd=ws.root
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise ToolError(f"could not list workflows: {exc}") from exc
    if result.returncode != 0:
        detail = (result.stderr or result.stdout).strip().splitlines()
        raise ToolError(f"act -l failed: {detail[-1] if detail else 'exit ' + str(result.returncode)}")
    return result.stdout


@dataclass(frozen=True)
class Workspace:
    root: Path
    paths: Paths
    lci_argv: list[str]
    lister: Callable[["Workspace"], str] = field(default=_default_lister)
    daemon_check: Callable[[], tuple[bool, str]] = field(default=daemon_ok)


def _bounded(name: str, value: int, low: int, high: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise ToolError(f"{name} must be an integer between {low} and {high}")
    return value


def _clean_pairs(name: str, pairs: dict[str, str] | None) -> dict[str, str]:
    if pairs is None:
        return {}
    if not isinstance(pairs, dict) or len(pairs) > MAX_ENTRIES:
        raise ToolError(f"{name} must be an object with at most {MAX_ENTRIES} entries")
    for key, value in pairs.items():
        if not isinstance(key, str) or not KEY_RE.fullmatch(key):
            raise ToolError(f"invalid {name} key: {key!r}")
        if not isinstance(value, str) or len(value) > MAX_VALUE_LENGTH or "\n" in value or "\r" in value:
            raise ToolError(f"invalid {name} value for {key}")
    return dict(pairs)


def _in_root(root: Path, repo_path: str) -> bool:
    resolved = Path(repo_path).resolve()
    return resolved == root or root in resolved.parents


def _fetch_run(ws: Workspace, run_id: str) -> RunDetail:
    if not isinstance(run_id, str) or not RUN_ID_RE.fullmatch(run_id):
        raise ToolError("run not found")
    conn = store.connect(ws.paths)
    try:
        store.reconcile(conn)
        run = store.get_run(conn, run_id)
    finally:
        conn.close()
    if run is None or not _in_root(ws.root, run["repo_path"]):
        raise ToolError("run not found")
    return run


def list_workflows(ws: Workspace) -> list[WorkflowJob]:
    if not (ws.root / ".github" / "workflows").is_dir():
        raise ToolError(f"no .github/workflows directory in {ws.root}")
    ok, detail = ws.daemon_check()
    if not ok:
        raise ToolError(f"Docker daemon not reachable ({detail}). Start Docker and retry.")
    return parse_act_list(ws.lister(ws))


def _validate_target(jobs: list[WorkflowJob], ws: Workspace, event: str, job: str | None, workflow: str | None) -> None:
    if event not in {name for item in jobs for name in item.events}:
        raise ToolError(f"unknown event: {event}")
    if job is not None and job not in {item.job_id for item in jobs}:
        raise ToolError(f"unknown job: {job}")
    if workflow is not None and not (ws.root / ".github" / "workflows" / workflow).is_file():
        raise ToolError(f"workflow not found: {workflow}")


def _run_argv(
    event: str, job: str | None, workflow: str | None, matrix: dict[str, str], inputs: dict[str, str]
) -> list[str]:
    args = [event]
    if job is not None:
        args += ["-j", job]
    if workflow is not None:
        args += ["-W", f".github/workflows/{workflow}"]
    for key, value in matrix.items():
        args += ["--matrix", f"{key}:{value}"]
    for key, value in inputs.items():
        args += ["--input", f"{key}={value}"]
    return ["run", "--", *args]


@contextmanager
def _exclusive_start(ws: Workspace) -> Iterator[None]:
    ensure_data_dir(ws.paths)
    with _run_lock, open(ws.paths.data / RUN_LOCK_NAME, "a") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


def _spawn(argv: list[str], cwd: Path, run_id: str) -> None:
    _children[:] = [child for child in _children if child.poll() is None]
    _children.append(
        subprocess.Popen(
            argv,
            cwd=cwd,
            env={**os.environ, "LCI_RUN_ID": run_id},
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
    )


def run_workflow(
    ws: Workspace,
    event: str = "push",
    job: str | None = None,
    workflow: str | None = None,
    matrix: dict[str, str] | None = None,
    inputs: dict[str, str] | None = None,
) -> dict[str, str]:
    if not isinstance(event, str) or not EVENT_RE.match(event):
        raise ToolError("event must be a GitHub event name (lowercase letters and underscores)")
    if job is not None and (not isinstance(job, str) or not JOB_ID_RE.match(job)):
        raise ToolError("invalid job id")
    if workflow is not None and (not isinstance(workflow, str) or not WORKFLOW_NAME_RE.fullmatch(workflow)):
        raise ToolError("invalid workflow file name")
    clean_matrix = _clean_pairs("matrix", matrix)
    clean_inputs = _clean_pairs("inputs", inputs)
    if has_repo_actrc(ws.root):
        raise ToolError(
            "this repository has its own .actrc, which can add any act flag and bypass these checks; "
            "review it and run from a terminal with lci run"
        )
    _validate_target(list_workflows(ws), ws, event, job, workflow)
    with _exclusive_start(ws):
        conn = store.connect(ws.paths)
        try:
            store.reconcile(conn)
            active = store.active_run(conn, ws.root)
            if active is not None:
                raise ToolError(f"a run is already active in this repository: {active}")
            run_id = store.new_run_id()
            _spawn([*ws.lci_argv, *_run_argv(event, job, workflow, clean_matrix, clean_inputs)], ws.root, run_id)
            deadline = time.monotonic() + START_WAIT_SECONDS
            while time.monotonic() < deadline:
                if conn.execute("SELECT 1 FROM runs WHERE id = ?", (run_id,)).fetchone() is not None:
                    return {"run_id": run_id}
                time.sleep(START_POLL_SECONDS)
        finally:
            conn.close()
    raise ToolError("run did not start")


def _public_run(ws: Workspace, run: RunDetail | RunRow) -> dict[str, object]:
    view: dict[str, object] = {key: value for key, value in run.items() if key != "pid"}
    resolved = Path(run["repo_path"]).resolve()
    view["repo_path"] = str(resolved.relative_to(ws.root)) if resolved != ws.root else "."
    return view


def get_run(ws: Workspace, run_id: str, wait_seconds: int = 0) -> dict[str, object]:
    wait = _bounded("wait_seconds", wait_seconds, 0, 120)
    run = _fetch_run(ws, run_id)
    deadline = time.monotonic() + wait
    while run["status"] == "running" and time.monotonic() < deadline:
        time.sleep(WAIT_POLL_SECONDS)
        run = _fetch_run(ws, run_id)
    return _public_run(ws, run)


def get_failing_step(ws: Workspace, run_id: str) -> FailingStep:
    run = _fetch_run(ws, run_id)
    for job in run["jobs"]:
        if job["status"] != "failure":
            continue
        for step in job["steps"]:
            if step["status"] != "failure":
                continue
            log = ""
            if step["log_start"] is not None:
                log = step_section(ws.paths, run["id"], step["log_start"], step["log_end"], FAILING_STEP_LINES)
            secrets = load_secret_values(Path(run["repo_path"]))
            return FailingStep(
                job=job["name"] or "",
                step=step["name"] or "",
                status=step["status"],
                log=redact(log, secrets),
            )
        break
    raise ToolError(f"no failed step in run {run_id}")


def get_log_tail(ws: Workspace, run_id: str, lines: int = 100) -> str:
    count = _bounded("lines", lines, 1, 500)
    run = _fetch_run(ws, run_id)
    return redact(tail_lines(ws.paths, run["id"], count), load_secret_values(Path(run["repo_path"])))


def list_runs(ws: Workspace, limit: int = 10, status: str | None = None) -> list[dict[str, object]]:
    count = _bounded("limit", limit, 1, 50)
    if status is not None and not isinstance(status, str):
        raise ToolError("status must be a string")
    conn = store.connect(ws.paths)
    try:
        store.reconcile(conn)
        rows = store.list_runs(conn, status=status, root=ws.root, limit=count)
    finally:
        conn.close()
    return [_public_run(ws, row) for row in rows]
