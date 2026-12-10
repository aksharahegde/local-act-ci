import json
import os
import re
import sqlite3
import threading
import time
from pathlib import Path

import pytest

from local_ci_act.config import Paths
from local_ci_act.parser import JobFinished, JobStarted, StepFinished, StepStarted
from local_ci_act.store import (
    RUN_ID_RE,
    SCHEMA_VERSION,
    active_run,
    apply_events,
    clear_runs,
    connect,
    finish_run,
    get_run,
    list_runs,
    new_run_id,
    reconcile,
    register_run,
    resolve_run_id,
)

ISO_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z$")


def make_paths(base: Path) -> Paths:
    return Paths(
        data=base,
        logs=base / "logs",
        db=base / "runs.db",
        pid_file=base / "server.pid",
        port_file=base / "server.port",
        token_file=base / "server.token",
        server_log=base / "server.log",
        config_file=base / "config.toml",
    )


@pytest.fixture
def paths(tmp_path: Path) -> Paths:
    return make_paths(tmp_path / "data")


@pytest.fixture
def conn(paths: Paths) -> sqlite3.Connection:
    return connect(paths)


def add_run(
    conn: sqlite3.Connection,
    run_id: str,
    repo: Path,
    started: float | None = None,
    pid: int | None = None,
    args: list[str] | None = None,
) -> float:
    started = time.time() if started is None else started
    register_run(conn, run_id, repo, args or ["push"], started, os.getpid() if pid is None else pid)
    return started


def test_connect_sets_wal_and_version(conn: sqlite3.Connection, paths: Paths) -> None:
    assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    assert conn.execute("PRAGMA busy_timeout").fetchone()[0] == 15000
    assert conn.execute("SELECT version FROM schema_version").fetchone()[0] == SCHEMA_VERSION
    assert paths.logs.is_dir()


def test_register_and_finish_sets_status_and_duration(conn: sqlite3.Connection, tmp_path: Path) -> None:
    repo = tmp_path / "demo-repo"
    repo.mkdir()
    ok_started = add_run(conn, "20261209-100000-aaaaaa", repo, time.time() - 1)
    bad_started = add_run(conn, "20261209-100001-bbbbbb", repo, time.time() - 1)
    finish_run(conn, "20261209-100000-aaaaaa", ok_started, 0)
    finish_run(conn, "20261209-100001-bbbbbb", bad_started, 2)
    ok = get_run(conn, "20261209-100000-aaaaaa")
    bad = get_run(conn, "20261209-100001-bbbbbb")
    assert ok is not None and bad is not None
    assert ok["status"] == "success" and ok["exit_code"] == 0
    assert bad["status"] == "failure" and bad["exit_code"] == 2
    assert ok["duration_ms"] is not None and ok["duration_ms"] >= 0
    assert ok["command_args"] == ["push"]
    assert ok["repo_name"] == "demo-repo"
    assert ok["git_branch"] is None and ok["git_commit"] is None
    assert ISO_RE.match(ok["started_at"])


def test_finish_run_closes_open_jobs_and_steps(conn: sqlite3.Connection, tmp_path: Path) -> None:
    started = add_run(conn, "20261209-100000-aaaaaa", tmp_path)
    apply_events(
        conn, "20261209-100000-aaaaaa", [JobStarted(0, "ci", "build", started), StepStarted(0, 0, "Run x", started, 5)]
    )
    finish_run(conn, "20261209-100000-aaaaaa", started, 1)
    run = get_run(conn, "20261209-100000-aaaaaa")
    assert run is not None
    assert run["jobs"][0]["status"] == "failure"
    assert run["jobs"][0]["steps"][0]["status"] == "failure"


def test_apply_events_builds_nested_detail(conn: sqlite3.Connection, tmp_path: Path) -> None:
    started = add_run(conn, "20261209-100000-aaaaaa", tmp_path)
    apply_events(
        conn,
        "20261209-100000-aaaaaa",
        [
            JobStarted(0, "ci", "build", started),
            StepStarted(0, 0, "Run tests", started, 10),
            StepFinished(0, 0, "success", 1500, 90),
            JobFinished(0, "success", started + 2),
        ],
    )
    run = get_run(conn, "20261209-100000-aaaaaa")
    assert run is not None
    job = run["jobs"][0]
    assert job["status"] == "success" and job["duration_ms"] == 2000
    assert job["workflow"] == "ci" and job["name"] == "build"
    step = job["steps"][0]
    assert (step["log_start"], step["log_end"], step["duration_ms"], step["status"]) == (10, 90, 1500, "success")


def test_reconcile_marks_dead_pid_failure(conn: sqlite3.Connection, tmp_path: Path) -> None:
    started = add_run(conn, "20261209-100000-aaaaaa", tmp_path, pid=999999)
    apply_events(
        conn, "20261209-100000-aaaaaa", [JobStarted(0, "ci", "build", started), StepStarted(0, 0, "Run x", started, 0)]
    )
    assert reconcile(conn) == 1
    run = get_run(conn, "20261209-100000-aaaaaa")
    assert run is not None
    assert run["status"] == "failure"
    assert run["jobs"][0]["status"] == "failure"
    assert run["jobs"][0]["steps"][0]["status"] == "failure"
    assert reconcile(conn) == 0


def test_reconcile_keeps_live_pid(conn: sqlite3.Connection, tmp_path: Path) -> None:
    add_run(conn, "20261209-100000-aaaaaa", tmp_path)
    assert reconcile(conn) == 0


def test_list_runs_filters(conn: sqlite3.Connection, tmp_path: Path) -> None:
    alpha = tmp_path / "alpha"
    alpha_sub = alpha / "sub"
    alpha_like = tmp_path / "alpha2"
    beta = tmp_path / "beta"
    for path in (alpha_sub, alpha_like, beta):
        path.mkdir(parents=True)
    now = time.time()
    add_run(conn, "20261209-100000-aaaaaa", alpha, now - 40, args=["push"])
    add_run(conn, "20261209-100001-bbbbbb", alpha_sub, now - 30, args=["pull_request"])
    add_run(conn, "20261209-100002-cccccc", alpha_like, now - 20)
    add_run(conn, "20261209-100003-dddddd", beta, now - 10, args=["-j", "build_all"])
    finish_run(conn, "20261209-100003-dddddd", now - 10, 1)

    assert [r["id"] for r in list_runs(conn, repo="beta")] == ["20261209-100003-dddddd"]
    assert [r["id"] for r in list_runs(conn, status="failure")] == ["20261209-100003-dddddd"]
    assert len(list_runs(conn, status="running")) == 3
    assert [r["id"] for r in list_runs(conn, query="pull")] == ["20261209-100001-bbbbbb"]
    assert [r["id"] for r in list_runs(conn, query="%build%")] == ["20261209-100003-dddddd"]
    assert len(list_runs(conn, query="%_%")) == 4
    assert [r["id"] for r in list_runs(conn, root=alpha)] == ["20261209-100001-bbbbbb", "20261209-100000-aaaaaa"]
    assert len(list_runs(conn, limit=0)) == 1
    assert len(list_runs(conn, limit=-5)) == 1
    assert len(list_runs(conn, limit=100000)) == 4
    assert list_runs(conn)[0]["id"] == "20261209-100003-dddddd"


def test_root_filter_escapes_wildcards(conn: sqlite3.Connection, tmp_path: Path) -> None:
    odd = tmp_path / "a_b"
    other = tmp_path / "axb"
    odd.mkdir()
    other.mkdir()
    (odd / "x").mkdir()
    add_run(conn, "20261209-100000-aaaaaa", odd / "x")
    add_run(conn, "20261209-100001-bbbbbb", other)
    assert [r["id"] for r in list_runs(conn, root=odd)] == ["20261209-100000-aaaaaa"]


def test_resolve_latest_scoped_to_root(conn: sqlite3.Connection, tmp_path: Path) -> None:
    alpha = tmp_path / "alpha"
    beta = tmp_path / "beta"
    alpha.mkdir()
    beta.mkdir()
    now = time.time()
    add_run(conn, "20261209-100000-aaaaaa", alpha, now - 20)
    add_run(conn, "20261209-100001-bbbbbb", beta, now - 10)
    assert resolve_run_id(conn, "latest") == "20261209-100001-bbbbbb"
    assert resolve_run_id(conn, "latest", root=alpha) == "20261209-100000-aaaaaa"
    assert resolve_run_id(conn, "20261209-100000-aaaaaa") == "20261209-100000-aaaaaa"
    assert resolve_run_id(conn, "20261209-999999-ffffff") is None
    assert resolve_run_id(conn, "../etc/passwd") is None
    assert resolve_run_id(conn, "latest", root=tmp_path / "none") is None


def test_active_run_ignores_dead_pid(conn: sqlite3.Connection, tmp_path: Path) -> None:
    add_run(conn, "20261209-100000-aaaaaa", tmp_path, pid=999999)
    assert active_run(conn, tmp_path) is None
    add_run(conn, "20261209-100001-bbbbbb", tmp_path)
    assert active_run(conn, tmp_path) == "20261209-100001-bbbbbb"
    assert active_run(conn, tmp_path / "other") is None


def test_clear_keeps_running_and_deletes_logs(conn: sqlite3.Connection, paths: Paths, tmp_path: Path) -> None:
    now = time.time()
    done = add_run(conn, "20261209-100000-aaaaaa", tmp_path, now - 10)
    add_run(conn, "20261209-100001-bbbbbb", tmp_path, now - 5)
    apply_events(conn, "20261209-100000-aaaaaa", [JobStarted(0, "ci", "b", done), StepStarted(0, 0, "s", done, 0)])
    finish_run(conn, "20261209-100000-aaaaaa", done, 0)
    done_log = paths.logs / "20261209-100000-aaaaaa.log"
    live_log = paths.logs / "20261209-100001-bbbbbb.log"
    done_log.write_bytes(b"x")
    live_log.write_bytes(b"y")
    assert clear_runs(conn, paths, 7) == 0
    assert clear_runs(conn, paths, 0) == 1
    assert not done_log.exists() and live_log.exists()
    assert get_run(conn, "20261209-100000-aaaaaa") is None
    assert get_run(conn, "20261209-100001-bbbbbb") is not None
    assert conn.execute("SELECT COUNT(*) FROM jobs").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM steps").fetchone()[0] == 0


def test_migration_from_unversioned_db(paths: Paths) -> None:
    paths.data.mkdir(parents=True)
    old = sqlite3.connect(paths.db)
    old.executescript(
        """
        CREATE TABLE runs (id TEXT PRIMARY KEY, repo_name TEXT, repo_path TEXT NOT NULL, git_branch TEXT,
            git_commit TEXT, command_args TEXT NOT NULL, started_at TEXT NOT NULL, finished_at TEXT,
            duration_ms INTEGER, status TEXT NOT NULL, exit_code INTEGER, pid INTEGER);
        CREATE TABLE jobs (run_id TEXT NOT NULL, idx INTEGER NOT NULL, workflow TEXT, name TEXT,
            status TEXT NOT NULL, started_at TEXT, finished_at TEXT, duration_ms INTEGER,
            PRIMARY KEY (run_id, idx));
        CREATE TABLE steps (run_id TEXT NOT NULL, job_idx INTEGER NOT NULL, idx INTEGER NOT NULL, name TEXT,
            status TEXT NOT NULL, duration_ms INTEGER, PRIMARY KEY (run_id, job_idx, idx));
        INSERT INTO runs VALUES ('20261209-100000-aaaaaa', 'demo-repo', '/work/demo-repo', NULL, NULL,
            '["push"]', '2026-12-09T10:00:00.000Z', '2026-12-09T10:00:05.000Z', 5000, 'success', 0, 1);
        INSERT INTO steps VALUES ('20261209-100000-aaaaaa', 0, 0, 'Run x', 'success', 10);
        """
    )
    old.commit()
    old.close()
    conn = connect(paths)
    columns = {row[1] for row in conn.execute("PRAGMA table_info(steps)")}
    assert {"log_start", "log_end"} <= columns
    assert conn.execute("SELECT version FROM schema_version").fetchall()[0][0] == SCHEMA_VERSION
    assert conn.execute("SELECT COUNT(*) FROM schema_version").fetchone()[0] == 1
    run = get_run(conn, "20261209-100000-aaaaaa")
    assert run is not None and run["status"] == "success"
    conn.close()
    again = connect(paths)
    assert again.execute("SELECT COUNT(*) FROM schema_version").fetchone()[0] == 1


def test_register_run_masks_secret_args(conn: sqlite3.Connection, tmp_path: Path) -> None:
    register_run(conn, "20261209-000000-abcdef", tmp_path, ["push", "-s", "TOKEN=ghp_abc123"], time.time(), 1)
    raw = conn.execute("SELECT command_args FROM runs").fetchone()[0]
    assert "ghp_abc123" not in raw
    assert json.loads(raw) == ["push", "-s", "TOKEN=***"]


def test_migration_v2_masks_existing_rows(paths: Paths) -> None:
    paths.data.mkdir(parents=True)
    old = sqlite3.connect(paths.db)
    old.executescript(
        """
        CREATE TABLE runs (id TEXT PRIMARY KEY, repo_name TEXT, repo_path TEXT NOT NULL, git_branch TEXT,
            git_commit TEXT, command_args TEXT NOT NULL, started_at TEXT NOT NULL, finished_at TEXT,
            duration_ms INTEGER, status TEXT NOT NULL, exit_code INTEGER, pid INTEGER);
        CREATE TABLE jobs (run_id TEXT NOT NULL, idx INTEGER NOT NULL, workflow TEXT, name TEXT,
            status TEXT NOT NULL, started_at TEXT, finished_at TEXT, duration_ms INTEGER,
            PRIMARY KEY (run_id, idx));
        CREATE TABLE steps (run_id TEXT NOT NULL, job_idx INTEGER NOT NULL, idx INTEGER NOT NULL, name TEXT,
            status TEXT NOT NULL, duration_ms INTEGER, log_start INTEGER, log_end INTEGER,
            PRIMARY KEY (run_id, job_idx, idx));
        CREATE TABLE schema_version (version INTEGER NOT NULL);
        INSERT INTO schema_version VALUES (1);
        INSERT INTO runs VALUES ('20261209-100000-aaaaaa', 'demo-repo', '/work/demo-repo', NULL, NULL,
            '["-s", "TOKEN=ghp_abc123"]', '2026-12-09T10:00:00.000Z', '2026-12-09T10:00:05.000Z', 5000,
            'success', 0, 1);
        INSERT INTO runs VALUES ('20261209-100001-bbbbbb', 'demo-repo', '/work/demo-repo', NULL, NULL,
            '["push"]', '2026-12-09T10:01:00.000Z', '2026-12-09T10:01:05.000Z', 5000, 'success', 0, 1);
        """
    )
    old.commit()
    old.close()
    conn = connect(paths)
    rows = {row[0]: row[1] for row in conn.execute("SELECT id, command_args FROM runs ORDER BY id")}
    assert json.loads(rows["20261209-100000-aaaaaa"]) == ["-s", "TOKEN=***"]
    assert rows["20261209-100001-bbbbbb"] == '["push"]'
    assert "ghp_abc123" not in "".join(rows.values())
    assert conn.execute("SELECT version FROM schema_version").fetchone()[0] == 2
    conn.close()


def test_new_run_id_honors_valid_preset_only() -> None:
    assert new_run_id("20261209-100000-abcdef") == "20261209-100000-abcdef"
    for bad in ("../x", "20261209-100000-ABCDEF", "20261209-100000-abcdef\n", ""):
        generated = new_run_id(bad)
        assert generated != bad and RUN_ID_RE.fullmatch(generated)
    assert RUN_ID_RE.fullmatch(new_run_id())


def test_concurrent_first_connections_all_succeed(tmp_path: Path) -> None:
    errors: list[BaseException] = []

    def open_db(paths: Paths) -> None:
        try:
            connect(paths).close()
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    for i in range(10):
        paths = make_paths(tmp_path / str(i))
        threads = [threading.Thread(target=open_db, args=(paths,)) for _ in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(30)
    assert not errors
