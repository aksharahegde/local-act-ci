import stat
import subprocess
import sys
import threading
from collections.abc import Iterator
from pathlib import Path

import pytest

from local_ci_act import cli
from local_ci_act.config import Paths
from local_ci_act.ui import UiStartError, start_ui, stop_ui


@pytest.fixture
def paths(tmp_path: Path) -> Paths:
    return Paths(
        data=tmp_path,
        logs=tmp_path / "logs",
        db=tmp_path / "runs.db",
        pid_file=tmp_path / "server.pid",
        port_file=tmp_path / "server.port",
        token_file=tmp_path / "server.token",
        server_log=tmp_path / "server.log",
        config_file=tmp_path / "config.toml",
    )


SERVER_LIKE = [sys.executable, "-c", "import time; time.sleep(60)", "local_ci_act", "_serve"]


@pytest.fixture
def server_pid() -> Iterator[int]:
    proc = subprocess.Popen(SERVER_LIKE)
    yield proc.pid
    proc.kill()
    proc.wait()


class FakeSpawner:
    def __init__(self, pid: int) -> None:
        self.pid = pid
        self.calls: list[int] = []

    def __call__(self, paths: Paths, port: int) -> None:
        self.calls.append(port)
        paths.token_file.write_text("tok")
        paths.pid_file.write_text(str(self.pid))
        paths.port_file.write_text(str(port))


def test_start_then_reuse_returns_same_url(paths: Paths, server_pid: int) -> None:
    spawner = FakeSpawner(server_pid)
    opened: list[str] = []
    first = start_ui(paths, 4173, True, spawner=spawner, opener=opened.append)
    second = start_ui(paths, 4173, False, spawner=spawner, opener=opened.append)
    assert first == second == "http://127.0.0.1:4173/#token=tok"
    assert spawner.calls == [4173]
    launch = paths.data / "dashboard.html"
    assert opened == [launch.as_uri()] and "tok" not in opened[0]
    assert 'content="0;url=http://127.0.0.1:4173/#token=tok"' in launch.read_text()
    assert stat.S_IMODE(launch.stat().st_mode) == 0o600


def test_tokenless_live_server_is_replaced(paths: Paths, server_pid: int) -> None:
    old = subprocess.Popen(SERVER_LIKE)
    try:
        paths.pid_file.write_text(str(old.pid))
        paths.port_file.write_text("4173")
        reaper = threading.Thread(target=old.wait)
        reaper.start()
        spawner = FakeSpawner(server_pid)
        url = start_ui(paths, 4173, False, spawner=spawner, opener=lambda _u: None)
        reaper.join(5)
        assert old.returncode is not None
        assert spawner.calls == [4173] and url == "http://127.0.0.1:4173/#token=tok"
    finally:
        old.kill()
        old.wait()


def test_no_open_skips_browser(paths: Paths, server_pid: int) -> None:
    opened: list[str] = []
    start_ui(paths, 4173, False, spawner=FakeSpawner(server_pid), opener=opened.append)
    assert opened == []


def test_stop_removes_files(paths: Paths) -> None:
    child = subprocess.Popen(SERVER_LIKE)
    try:
        paths.pid_file.write_text(str(child.pid))
        paths.port_file.write_text("4173")
        paths.token_file.write_text("tok")
        thread = threading.Thread(target=child.wait)
        thread.start()
        assert stop_ui(paths) is True
        thread.join(5)
        assert not paths.pid_file.exists()
        assert not paths.port_file.exists()
        assert not paths.token_file.exists()
        assert child.returncode is not None
    finally:
        child.kill()
        child.wait()


def test_stop_ignores_reused_pid(paths: Paths) -> None:
    other = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    try:
        paths.pid_file.write_text(str(other.pid))
        paths.port_file.write_text("4173")
        assert stop_ui(paths) is False
        assert other.poll() is None
        assert not paths.pid_file.exists()
    finally:
        other.kill()
        other.wait()


def test_stop_when_not_running(paths: Paths) -> None:
    assert stop_ui(paths) is False


def test_stale_pid_file_is_replaced(paths: Paths, server_pid: int) -> None:
    done = subprocess.Popen([sys.executable, "-c", "pass"])
    done.wait()
    paths.pid_file.write_text(str(done.pid))
    paths.port_file.write_text("1111")
    spawner = FakeSpawner(server_pid)
    url = start_ui(paths, 4999, False, spawner=spawner, opener=lambda _u: None)
    assert url == "http://127.0.0.1:4999/#token=tok"
    assert spawner.calls == [4999]
    assert paths.pid_file.read_text() == str(server_pid)


def test_start_timeout_raises(paths: Paths) -> None:
    with pytest.raises(UiStartError) as info:
        start_ui(paths, 4173, False, spawner=lambda _p, _n: None, opener=lambda _u: None, timeout=0.3)
    assert info.value.server_log == paths.server_log


def test_start_timeout_message(
    paths: Paths, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(cli, "resolve_paths", lambda: paths)

    def failing(*_a: object, **_k: object) -> str:
        raise UiStartError(paths.server_log)

    monkeypatch.setattr(cli, "start_ui", failing)
    assert cli.main(["ui", "--no-open"]) == 1
    assert capsys.readouterr().err == f"lci: dashboard failed to start, see {paths.server_log}\n"


def test_cli_ui_prints_url_and_defaults_port(
    paths: Paths, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    seen: list[tuple[int, bool]] = []

    def fake_start(_p: Paths, port: int, open_browser: bool) -> str:
        seen.append((port, open_browser))
        return f"http://127.0.0.1:{port}"

    monkeypatch.setattr(cli, "resolve_paths", lambda: paths)
    monkeypatch.setattr(cli, "start_ui", fake_start)
    assert cli.main(["ui", "--no-open"]) == 0
    assert cli.main(["ui", "--port", "5000"]) == 0
    assert seen == [(4173, False), (5000, True)]
    assert capsys.readouterr().out.splitlines() == [
        "lci ui running at http://127.0.0.1:4173",
        "lci ui running at http://127.0.0.1:5000",
    ]


def test_cli_ui_stop_messages(
    paths: Paths, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(cli, "resolve_paths", lambda: paths)
    monkeypatch.setattr(cli, "stop_ui", lambda _p: True)
    assert cli.main(["ui", "--stop"]) == 0
    monkeypatch.setattr(cli, "stop_ui", lambda _p: False)
    assert cli.main(["ui", "--stop"]) == 0
    assert capsys.readouterr().out.splitlines() == ["lci ui stopped", "lci ui not running"]


def test_serve_subcommand_calls_server(paths: Paths, monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[int] = []
    monkeypatch.setattr(cli, "resolve_paths", lambda: paths)

    def fake_serve(_p: Paths, port: int) -> int:
        calls.append(port)
        return 0

    monkeypatch.setattr(cli, "serve", fake_serve)
    assert cli.main(["_serve", "--port", "4321"]) == 0
    assert calls == [4321]


def test_is_server_reads_proc_cmdline(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from local_ci_act import ui

    monkeypatch.setattr(ui, "PROC", tmp_path)
    (tmp_path / "41").mkdir()
    (tmp_path / "41" / "cmdline").write_bytes(b"/usr/bin/python3\0-m\0local_ci_act\0_serve\0--port\04173\0")
    (tmp_path / "42").mkdir()
    (tmp_path / "42" / "cmdline").write_bytes(b"/usr/bin/vim\0notes.txt\0")
    assert ui._is_server(41) is True
    assert ui._is_server(42) is False
