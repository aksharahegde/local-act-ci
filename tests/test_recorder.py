import json
import os
import signal
import sqlite3
import subprocess
import sys
import threading
from pathlib import Path

import pytest

from local_ci_act import cli
from local_ci_act.config import Paths, resolve_paths
from local_ci_act.recorder import RecordResult, run_recorded
from local_ci_act.store import connect, get_run

TESTS = Path(__file__).parent
FAKE = str(TESTS / "fake_act.py")
FIXTURES = TESTS / "fixtures"
SRC = str(TESTS.parent / "src")


@pytest.fixture
def tmp_paths(tmp_path: Path) -> Paths:
    return resolve_paths(env={"LCI_HOME": str(tmp_path / "data")}, home=tmp_path)


def _fake(log: str = "failure.log", code: int = 1, delay: float = 0.0) -> list[str]:
    return [sys.executable, FAKE, log, str(code), str(delay)]


def _all_statuses(paths: Paths) -> list[str]:
    conn = sqlite3.connect(paths.db)
    try:
        return [row[0] for row in conn.execute("SELECT status FROM runs")]
    finally:
        conn.close()


def test_exit_code_and_run_recorded(tmp_paths: Paths, tmp_path: Path) -> None:
    r = run_recorded(_fake(), cwd=tmp_path, user_args=["push"], paths=tmp_paths)
    assert r.exit_code == 1 and r.run_id is not None
    d = get_run(connect(tmp_paths), r.run_id)
    assert d is not None
    assert d["status"] == "failure" and d["jobs"][0]["steps"]


def test_log_file_holds_raw_output(tmp_paths: Paths, tmp_path: Path) -> None:
    r = run_recorded(_fake("success.log", 0), cwd=tmp_path, user_args=[], paths=tmp_paths, echo=False)
    assert r.run_id is not None
    assert (tmp_paths.logs / f"{r.run_id}.log").read_bytes() == (FIXTURES / "logs" / "success.log").read_bytes()


def test_sigint_records_failure_130(tmp_paths: Paths, tmp_path: Path) -> None:
    code = (
        "import sys\n"
        "from pathlib import Path\n"
        "from local_ci_act.config import resolve_paths\n"
        "from local_ci_act.recorder import run_recorded\n"
        f"r = run_recorded({_fake('failure.log', 0, 0.5)!r}, cwd=Path({str(tmp_path)!r}),"
        " user_args=['push'], paths=resolve_paths())\n"
        "sys.exit(r.exit_code)\n"
    )
    env = {**os.environ, "LCI_HOME": str(tmp_paths.data), "PYTHONPATH": SRC}
    proc = subprocess.Popen(
        [sys.executable, "-c", code],
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        start_new_session=True,
    )
    assert proc.stdout is not None
    assert proc.stdout.readline()
    os.killpg(proc.pid, signal.SIGINT)
    proc.communicate(timeout=30)
    assert proc.returncode == 130
    statuses = _all_statuses(tmp_paths)
    assert statuses == ["failure"]


def test_db_unavailable_falls_back_to_unrecorded_exec(tmp_path: Path) -> None:
    blocker = tmp_path / "blocker"
    blocker.write_text("x", encoding="utf-8")
    paths = resolve_paths(env={"LCI_HOME": str(blocker)}, home=tmp_path)
    r = run_recorded(_fake("success.log", 3), cwd=tmp_path, user_args=[], paths=paths, echo=False)
    assert r == RecordResult(exit_code=3, run_id=None)


def test_two_concurrent_runs_both_recorded(tmp_paths: Paths, tmp_path: Path) -> None:
    results: dict[str, RecordResult] = {}
    errors: list[BaseException] = []

    def work(name: str) -> None:
        cwd = tmp_path / name
        cwd.mkdir()
        try:
            results[name] = run_recorded(
                _fake("failure.log", 1, 0.02), cwd=cwd, user_args=[name], paths=tmp_paths, echo=False
            )
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=work, args=(n,)) for n in ("a", "b")]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert not errors and len(results) == 2
    conn = connect(tmp_paths)
    for r in results.values():
        assert r.run_id is not None
        d = get_run(conn, r.run_id)
        assert d is not None and d["status"] == "failure" and d["jobs"][0]["steps"]
    assert results["a"].run_id != results["b"].run_id


def test_stderr_echoed_to_stderr(
    tmp_paths: Paths, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capfd: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("FAKE_ACT_STDERR", "1")
    r = run_recorded(_fake("success.log", 0), cwd=tmp_path, user_args=[], paths=tmp_paths)
    assert r.run_id is not None
    captured = capfd.readouterr()
    assert "fake-act-stderr-line" in captured.err
    assert "fake-act-stderr-line" not in captured.out
    assert b"fake-act-stderr-line\n" in (tmp_paths.logs / f"{r.run_id}.log").read_bytes()


class _BrokenBuffer:
    def write(self, _data: bytes) -> int:
        raise BrokenPipeError

    def flush(self) -> None:
        raise BrokenPipeError


class _BrokenStdout:
    buffer = _BrokenBuffer()


def test_broken_stdout_does_not_kill_run(tmp_paths: Paths, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "stdout", _BrokenStdout())
    r = run_recorded(_fake("success.log", 0), cwd=tmp_path, user_args=[], paths=tmp_paths)
    assert r.exit_code == 0 and r.run_id is not None
    assert (tmp_paths.logs / f"{r.run_id}.log").read_bytes() == (FIXTURES / "logs" / "success.log").read_bytes()


@pytest.fixture
def cli_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Paths:
    monkeypatch.setenv("LCI_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.delenv("LCI_NO_RECORD", raising=False)
    monkeypatch.delenv("LCI_RUN_ID", raising=False)
    (tmp_path / ".github" / "workflows").mkdir(parents=True)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(cli, "daemon_ok", lambda: (True, "test"))
    monkeypatch.setattr(cli, "build_act_argv", lambda *_a, **_k: _fake("success.log", 0))
    return resolve_paths()


def test_cli_run_records_tracked(cli_env: Paths) -> None:
    assert cli.main(["run", "push"]) == 0
    assert _all_statuses(cli_env) == ["success"]


def test_lci_no_record_and_untracked_skip_recording(cli_env: Paths, monkeypatch: pytest.MonkeyPatch) -> None:
    assert cli.main(["run", "-l"]) == 0
    assert not cli_env.db.exists()
    monkeypatch.setenv("LCI_NO_RECORD", "1")
    assert cli.main(["run", "push"]) == 0
    assert not cli_env.db.exists()


def test_run_prints_run_id_on_stderr(cli_env: Paths, capfd: pytest.CaptureFixture[str]) -> None:
    cli.main(["run", "push"])
    rid = _all_run_ids(cli_env)[0]
    assert f"lci: run {rid}" in capfd.readouterr().err


def _all_run_ids(paths: Paths) -> list[str]:
    conn = sqlite3.connect(paths.db)
    try:
        return [row[0] for row in conn.execute("SELECT id FROM runs")]
    finally:
        conn.close()


def test_preset_run_id_from_env(cli_env: Paths, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LCI_RUN_ID", "20260101-000000-abcdef")
    cli.main(["run", "push"])
    assert _all_run_ids(cli_env) == ["20260101-000000-abcdef"]


def test_signal_handlers_restored(tmp_paths: Paths, tmp_path: Path) -> None:
    before = [signal.getsignal(s) for s in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)]
    run_recorded(_fake("success.log", 0), cwd=tmp_path, user_args=[], paths=tmp_paths, echo=False)
    assert [signal.getsignal(s) for s in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)] == before


def test_negative_returncode_maps_to_128_plus_signal(tmp_paths: Paths, tmp_path: Path) -> None:
    argv = [sys.executable, "-c", "import os, signal; os.kill(os.getpid(), signal.SIGKILL)"]
    r = run_recorded(argv, cwd=tmp_path, user_args=[], paths=tmp_paths, echo=False)
    assert r.exit_code == 137


def test_list_json_and_plain(
    cli_env: Paths, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    listing = FIXTURES / "act_list.txt"
    argv = [sys.executable, "-c", f"import sys; sys.stdout.write(open({str(listing)!r}).read())"]
    monkeypatch.setattr(cli, "build_act_argv", lambda *_a, **_k: argv)
    assert cli.main(["list"]) == 0
    assert capsys.readouterr().out == listing.read_text(encoding="utf-8")
    assert cli.main(["list", "--json"]) == 0
    jobs = json.loads(capsys.readouterr().out)
    assert jobs[0]["job_id"] == "lint" and jobs[0]["events"] == ["push", "pull_request"]
    assert not cli_env.db.exists()
