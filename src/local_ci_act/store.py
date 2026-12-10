import json
import os
import re
import secrets
import sqlite3
import subprocess
import time
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import TypedDict

from local_ci_act.config import Paths, ensure_data_dir
from local_ci_act.parser import JobFinished, JobStarted, ParserEvent, StepFinished, StepStarted
from local_ci_act.redact import mask_secret_args

SCHEMA_VERSION = 2
RUN_ID_RE = re.compile(r"^[0-9]{8}-[0-9]{6}-[0-9a-f]{6}$")
GIT_TIMEOUT_SECONDS = 3
MAX_LIMIT = 1000
DB_TIMEOUT_SECONDS = 15

_SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (
    id TEXT PRIMARY KEY,
    repo_name TEXT,
    repo_path TEXT NOT NULL,
    git_branch TEXT,
    git_commit TEXT,
    command_args TEXT NOT NULL,
    started_at TEXT NOT NULL,
    finished_at TEXT,
    duration_ms INTEGER,
    status TEXT NOT NULL,
    exit_code INTEGER,
    pid INTEGER
);
CREATE TABLE IF NOT EXISTS jobs (
    run_id TEXT NOT NULL,
    idx INTEGER NOT NULL,
    workflow TEXT,
    name TEXT,
    status TEXT NOT NULL,
    started_at TEXT,
    finished_at TEXT,
    duration_ms INTEGER,
    PRIMARY KEY (run_id, idx)
);
CREATE TABLE IF NOT EXISTS steps (
    run_id TEXT NOT NULL,
    job_idx INTEGER NOT NULL,
    idx INTEGER NOT NULL,
    name TEXT,
    status TEXT NOT NULL,
    duration_ms INTEGER,
    log_start INTEGER,
    log_end INTEGER,
    PRIMARY KEY (run_id, job_idx, idx)
);
CREATE TABLE IF NOT EXISTS schema_version (version INTEGER NOT NULL);
CREATE INDEX IF NOT EXISTS idx_runs_started ON runs (started_at DESC);
"""

_RUN_COLUMNS = (
    "id, repo_name, repo_path, git_branch, git_commit, command_args, started_at, "
    "finished_at, duration_ms, status, exit_code, pid"
)


class RunRow(TypedDict):
    id: str
    repo_name: str | None
    repo_path: str
    git_branch: str | None
    git_commit: str | None
    command_args: list[str]
    started_at: str
    finished_at: str | None
    duration_ms: int | None
    status: str
    exit_code: int | None
    pid: int | None


class StepRow(TypedDict):
    run_id: str
    job_idx: int
    idx: int
    name: str | None
    status: str
    duration_ms: int | None
    log_start: int | None
    log_end: int | None


class JobRow(TypedDict):
    run_id: str
    idx: int
    workflow: str | None
    name: str | None
    status: str
    started_at: str | None
    finished_at: str | None
    duration_ms: int | None


class JobDetail(JobRow):
    steps: list[StepRow]


class RunDetail(RunRow):
    jobs: list[JobDetail]


def _iso(ts: float) -> str:
    return (
        datetime.fromtimestamp(round(ts * 1000) / 1000, UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")
    )


def _epoch(iso: str) -> float:
    return datetime.fromisoformat(iso).timestamp()


def _duration_ms(start: float, end: float) -> int:
    return max(0, round(end * 1000) - round(start * 1000))


def _pid_alive(pid: int | None) -> bool:
    if pid is None or pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def _mask_stored_args(conn: sqlite3.Connection) -> None:
    for run_id, raw in conn.execute("SELECT id, command_args FROM runs").fetchall():
        try:
            args = json.loads(raw)
        except json.JSONDecodeError:
            continue
        if not isinstance(args, list) or not all(isinstance(a, str) for a in args):
            continue
        masked = mask_secret_args(args)
        if masked != args:
            conn.execute("UPDATE runs SET command_args = ? WHERE id = ?", (json.dumps(masked), run_id))


def _migrate(conn: sqlite3.Connection) -> None:
    conn.executescript(_SCHEMA)
    columns = {str(row[1]) for row in conn.execute("PRAGMA table_info(steps)")}
    for column in ("log_start", "log_end"):
        if column not in columns:
            try:
                conn.execute(f"ALTER TABLE steps ADD COLUMN {column} INTEGER")
            except sqlite3.OperationalError as exc:
                if "duplicate column" not in str(exc):
                    raise
    row = conn.execute("SELECT version FROM schema_version").fetchone()
    if row is None or int(row[0]) < SCHEMA_VERSION:
        _mask_stored_args(conn)
        if row is None:
            conn.execute("INSERT INTO schema_version (version) VALUES (?)", (SCHEMA_VERSION,))
        else:
            conn.execute("UPDATE schema_version SET version = ?", (SCHEMA_VERSION,))
    conn.commit()


def _enable_wal(conn: sqlite3.Connection) -> None:
    # Switching a new database to WAL needs an exclusive lock and SQLite does not
    # call the busy handler for it, so concurrent first connections must retry.
    deadline = time.monotonic() + DB_TIMEOUT_SECONDS
    while True:
        try:
            conn.execute("PRAGMA journal_mode=WAL")
            return
        except sqlite3.OperationalError as exc:
            if "locked" not in str(exc) or time.monotonic() >= deadline:
                raise
            time.sleep(0.05)


def connect(paths: Paths) -> sqlite3.Connection:
    ensure_data_dir(paths)
    conn = sqlite3.connect(paths.db, timeout=DB_TIMEOUT_SECONDS)
    conn.row_factory = sqlite3.Row
    conn.execute(f"PRAGMA busy_timeout={DB_TIMEOUT_SECONDS * 1000}")
    _enable_wal(conn)
    for suffix in ("", "-wal", "-shm"):
        try:
            os.chmod(f"{paths.db}{suffix}", 0o600)
        except FileNotFoundError:
            pass
    _migrate(conn)
    return conn


def new_run_id(preset: str | None = None) -> str:
    if preset is not None and RUN_ID_RE.fullmatch(preset):
        return preset
    stamp = datetime.now(UTC).strftime("%Y%m%d-%H%M%S")
    return f"{stamp}-{secrets.token_hex(3)}"


def _git(repo_path: Path, *args: str) -> str | None:
    try:
        result = subprocess.run(
            ["git", "-C", str(repo_path), *args],
            capture_output=True,
            text=True,
            timeout=GIT_TIMEOUT_SECONDS,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    output = result.stdout.strip()
    if result.returncode != 0 or not output:
        return None
    return output


def register_run(
    conn: sqlite3.Connection, run_id: str, repo_path: Path, args: list[str], started: float, pid: int
) -> None:
    toplevel = _git(repo_path, "rev-parse", "--show-toplevel")
    repo_name = Path(toplevel).name if toplevel else repo_path.name
    branch = _git(repo_path, "rev-parse", "--abbrev-ref", "HEAD")
    commit = _git(repo_path, "rev-parse", "--short", "HEAD")
    with conn:
        conn.execute(
            "INSERT INTO runs (id, repo_name, repo_path, git_branch, git_commit, command_args, "
            "started_at, status, pid) VALUES (?, ?, ?, ?, ?, ?, ?, 'running', ?)",
            (run_id, repo_name, str(repo_path), branch, commit, json.dumps(mask_secret_args(args)), _iso(started), pid),
        )


def _close_open_rows(conn: sqlite3.Connection, run_id: str, status: str, finished_at: str) -> None:
    conn.execute(
        "UPDATE steps SET status = ? WHERE run_id = ? AND status = 'running'",
        (status, run_id),
    )
    conn.execute(
        "UPDATE jobs SET status = ?, finished_at = ? WHERE run_id = ? AND status = 'running'",
        (status, finished_at, run_id),
    )


def finish_run(conn: sqlite3.Connection, run_id: str, started: float, exit_code: int) -> None:
    now = time.time()
    status = "success" if exit_code == 0 else "failure"
    finished_at = _iso(now)
    with conn:
        conn.execute(
            "UPDATE runs SET status = ?, exit_code = ?, finished_at = ?, duration_ms = ? WHERE id = ?",
            (status, exit_code, finished_at, _duration_ms(started, now), run_id),
        )
        _close_open_rows(conn, run_id, status, finished_at)


def apply_events(conn: sqlite3.Connection, run_id: str, events: Sequence[ParserEvent]) -> None:
    with conn:
        for event in events:
            if isinstance(event, JobStarted):
                conn.execute(
                    "INSERT INTO jobs (run_id, idx, workflow, name, status, started_at) "
                    "VALUES (?, ?, ?, ?, 'running', ?) "
                    "ON CONFLICT (run_id, idx) DO UPDATE SET workflow = excluded.workflow, "
                    "name = excluded.name, started_at = excluded.started_at",
                    (run_id, event.job_idx, event.workflow, event.name, _iso(event.ts)),
                )
            elif isinstance(event, StepStarted):
                conn.execute(
                    "INSERT INTO steps (run_id, job_idx, idx, name, status, log_start) "
                    "VALUES (?, ?, ?, ?, 'running', ?) "
                    "ON CONFLICT (run_id, job_idx, idx) DO UPDATE SET name = excluded.name, "
                    "log_start = excluded.log_start",
                    (run_id, event.job_idx, event.step_idx, event.name, event.offset),
                )
            elif isinstance(event, StepFinished):
                conn.execute(
                    "UPDATE steps SET status = ?, duration_ms = ?, log_end = ? "
                    "WHERE run_id = ? AND job_idx = ? AND idx = ?",
                    (event.status, event.duration_ms, event.offset, run_id, event.job_idx, event.step_idx),
                )
            elif isinstance(event, JobFinished):
                row = conn.execute(
                    "SELECT started_at FROM jobs WHERE run_id = ? AND idx = ?", (run_id, event.job_idx)
                ).fetchone()
                duration = _duration_ms(_epoch(row["started_at"]), event.ts) if row and row["started_at"] else None
                conn.execute(
                    "UPDATE jobs SET status = ?, finished_at = ?, duration_ms = ? WHERE run_id = ? AND idx = ?",
                    (event.status, _iso(event.ts), duration, run_id, event.job_idx),
                )


def reconcile(conn: sqlite3.Connection) -> int:
    rows = conn.execute("SELECT id, started_at, pid FROM runs WHERE status = 'running'").fetchall()
    stale = [row for row in rows if not _pid_alive(row["pid"])]
    if not stale:
        return 0
    now = time.time()
    finished_at = _iso(now)
    with conn:
        for row in stale:
            conn.execute(
                "UPDATE runs SET status = 'failure', finished_at = ?, duration_ms = ? "
                "WHERE id = ? AND status = 'running'",
                (finished_at, _duration_ms(_epoch(row["started_at"]), now), row["id"]),
            )
            _close_open_rows(conn, row["id"], "failure", finished_at)
    return len(stale)


def _run_row(row: sqlite3.Row) -> RunRow:
    try:
        decoded = json.loads(row["command_args"])
    except (TypeError, ValueError):
        decoded = []
    args = [str(item) for item in decoded] if isinstance(decoded, list) else []
    return RunRow(
        id=row["id"],
        repo_name=row["repo_name"],
        repo_path=row["repo_path"],
        git_branch=row["git_branch"],
        git_commit=row["git_commit"],
        command_args=args,
        started_at=row["started_at"],
        finished_at=row["finished_at"],
        duration_ms=row["duration_ms"],
        status=row["status"],
        exit_code=row["exit_code"],
        pid=row["pid"],
    )


def _escape_like(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _root_clause(root: Path) -> tuple[str, list[str]]:
    text = str(root).rstrip("/") or "/"
    prefix = _escape_like(text.rstrip("/")) + "/%"
    return "(repo_path = ? OR repo_path LIKE ? ESCAPE '\\')", [text, prefix]


def list_runs(
    conn: sqlite3.Connection,
    *,
    repo: str | None = None,
    status: str | None = None,
    query: str | None = None,
    root: Path | None = None,
    limit: int = 300,
) -> list[RunRow]:
    clauses: list[str] = []
    params: list[str | int] = []
    if repo:
        clauses.append("repo_name = ?")
        params.append(repo)
    if status:
        clauses.append("status = ?")
        params.append(status)
    if query:
        needle = query.replace("%", "").replace("_", "").strip()
        if needle:
            like = f"%{needle}%"
            clauses.append(
                "(id LIKE ? OR repo_name LIKE ? OR repo_path LIKE ? OR git_branch LIKE ? "
                "OR git_commit LIKE ? OR command_args LIKE ?)"
            )
            params.extend([like] * 6)
    if root is not None:
        clause, root_params = _root_clause(root)
        clauses.append(clause)
        params.extend(root_params)
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    params.append(max(1, min(MAX_LIMIT, limit)))
    rows = conn.execute(
        f"SELECT {_RUN_COLUMNS} FROM runs {where} ORDER BY started_at DESC, id DESC LIMIT ?", params
    ).fetchall()
    return [_run_row(row) for row in rows]


def get_run(conn: sqlite3.Connection, run_id: str) -> RunDetail | None:
    row = conn.execute(f"SELECT {_RUN_COLUMNS} FROM runs WHERE id = ?", (run_id,)).fetchone()
    if row is None:
        return None
    steps_by_job: dict[int, list[StepRow]] = {}
    for step in conn.execute(
        "SELECT run_id, job_idx, idx, name, status, duration_ms, log_start, log_end "
        "FROM steps WHERE run_id = ? ORDER BY job_idx, idx",
        (run_id,),
    ):
        steps_by_job.setdefault(step["job_idx"], []).append(
            StepRow(
                run_id=step["run_id"],
                job_idx=step["job_idx"],
                idx=step["idx"],
                name=step["name"],
                status=step["status"],
                duration_ms=step["duration_ms"],
                log_start=step["log_start"],
                log_end=step["log_end"],
            )
        )
    jobs: list[JobDetail] = []
    for job in conn.execute(
        "SELECT run_id, idx, workflow, name, status, started_at, finished_at, duration_ms "
        "FROM jobs WHERE run_id = ? ORDER BY idx",
        (run_id,),
    ):
        jobs.append(
            JobDetail(
                run_id=job["run_id"],
                idx=job["idx"],
                workflow=job["workflow"],
                name=job["name"],
                status=job["status"],
                started_at=job["started_at"],
                finished_at=job["finished_at"],
                duration_ms=job["duration_ms"],
                steps=steps_by_job.get(job["idx"], []),
            )
        )
    return RunDetail(**_run_row(row), jobs=jobs)


def list_repos(conn: sqlite3.Connection) -> list[str]:
    rows = conn.execute("SELECT DISTINCT repo_name FROM runs WHERE repo_name IS NOT NULL ORDER BY repo_name")
    return [str(row[0]) for row in rows]


def resolve_run_id(conn: sqlite3.Connection, ref: str, root: Path | None = None) -> str | None:
    if ref == "latest":
        runs = list_runs(conn, root=root, limit=1)
        return runs[0]["id"] if runs else None
    if not RUN_ID_RE.fullmatch(ref):
        return None
    row = conn.execute("SELECT id FROM runs WHERE id = ?", (ref,)).fetchone()
    return str(row["id"]) if row else None


def active_run(conn: sqlite3.Connection, root: Path) -> str | None:
    rows = conn.execute(
        "SELECT id, pid FROM runs WHERE status = 'running' AND repo_path = ? ORDER BY started_at DESC",
        (str(root),),
    ).fetchall()
    for row in rows:
        if _pid_alive(row["pid"]):
            return str(row["id"])
    return None


def count_clearable(conn: sqlite3.Connection, days: int) -> int:
    cutoff = _iso(time.time() - max(0, days) * 86400)
    row = conn.execute("SELECT COUNT(*) FROM runs WHERE status != 'running' AND started_at <= ?", (cutoff,)).fetchone()
    return int(row[0])


def clear_runs(conn: sqlite3.Connection, paths: Paths, days: int) -> int:
    cutoff = _iso(time.time() - max(0, days) * 86400)
    ids = [
        str(row["id"])
        for row in conn.execute("SELECT id FROM runs WHERE status != 'running' AND started_at <= ?", (cutoff,))
    ]
    with conn:
        for run_id in ids:
            conn.execute("DELETE FROM steps WHERE run_id = ?", (run_id,))
            conn.execute("DELETE FROM jobs WHERE run_id = ?", (run_id,))
            conn.execute("DELETE FROM runs WHERE id = ?", (run_id,))
    for run_id in ids:
        if RUN_ID_RE.fullmatch(run_id):
            (paths.logs / f"{run_id}.log").unlink(missing_ok=True)
    return len(ids)
