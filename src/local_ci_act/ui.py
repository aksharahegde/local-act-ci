import html
import os
import signal
import subprocess
import sys
import time
import webbrowser
from collections.abc import Callable
from pathlib import Path

from local_ci_act.config import Paths, ensure_data_dir

START_TIMEOUT_SECONDS = 5.0
STOP_TIMEOUT_SECONDS = 3.0
POLL_SECONDS = 0.1
SERVER_MARKERS = ("local_ci_act", "_serve")
PROC = Path("/proc")

Spawner = Callable[[Paths, int], None]
Opener = Callable[[str], object]


class UiStartError(Exception):
    def __init__(self, server_log: Path) -> None:
        super().__init__(f"dashboard failed to start, see {server_log}")
        self.server_log = server_log


def _read_int(path: Path) -> int | None:
    try:
        return int(path.read_text().strip())
    except (OSError, ValueError):
        return None


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _command_line(pid: int) -> str | None:
    try:
        return (PROC / str(pid) / "cmdline").read_bytes().replace(b"\0", b" ").decode(errors="replace")
    except OSError:
        pass
    try:
        result = subprocess.run(
            ["ps", "-p", str(pid), "-o", "command="], capture_output=True, text=True, timeout=2, check=False
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return result.stdout if result.returncode == 0 else ""


def _is_server(pid: int) -> bool:
    command = _command_line(pid)
    if command is None:
        # ps is unavailable: fall back to trusting the pid file rather than breaking --stop.
        return True
    return all(marker in command for marker in SERVER_MARKERS)


def _live_pid(paths: Paths) -> int | None:
    # A crashed server's pid can be reused by an unrelated process: never signal that one.
    pid = _read_int(paths.pid_file)
    if pid is not None and pid > 0 and _alive(pid) and _is_server(pid):
        return pid
    return None


def _remove_state(paths: Paths) -> None:
    paths.pid_file.unlink(missing_ok=True)
    paths.port_file.unlink(missing_ok=True)
    paths.token_file.unlink(missing_ok=True)
    _launch_file(paths).unlink(missing_ok=True)


def _launch_file(paths: Paths) -> Path:
    return paths.data / "dashboard.html"


def _launch_uri(paths: Paths, url: str) -> str:
    # Browsers are opened on a private local file that redirects to the tokenized URL,
    # because on Linux webbrowser passes the URL in argv, readable by other users via ps.
    target = html.escape(url, quote=True)
    page = (
        '<!doctype html><meta charset="utf-8">'
        f'<meta http-equiv="refresh" content="0;url={target}">'
        f'<a href="{target}">Open the local-ci-act dashboard</a>\n'
    )
    launch = _launch_file(paths)
    fd = os.open(launch, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
    os.chmod(launch, 0o600)
    with os.fdopen(fd, "w") as handle:
        handle.write(page)
    return launch.as_uri()


def spawn_server(paths: Paths, port: int) -> None:
    ensure_data_dir(paths)
    fd = os.open(paths.server_log, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    os.chmod(paths.server_log, 0o600)
    with os.fdopen(fd, "ab", buffering=0) as log:
        subprocess.Popen(
            [sys.executable, "-m", "local_ci_act", "_serve", "--port", str(port)],
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=log,
            start_new_session=True,
        )


def _url(port: int, token: str) -> str:
    base = f"http://127.0.0.1:{port}"
    # The fragment never reaches the server, its logs or a Referer header.
    return f"{base}/#token={token}" if token else base


def _read_token(paths: Paths) -> str:
    try:
        return paths.token_file.read_text().strip()
    except OSError:
        return ""


def _wait_for_port(paths: Paths, timeout: float) -> int | None:
    deadline = time.monotonic() + timeout
    while True:
        port = _read_int(paths.port_file)
        if port is not None:
            return port
        if time.monotonic() >= deadline:
            return None
        time.sleep(POLL_SECONDS)


def start_ui(
    paths: Paths,
    port: int,
    open_browser: bool,
    spawner: Spawner = spawn_server,
    opener: Opener = webbrowser.open,
    timeout: float = START_TIMEOUT_SECONDS,
) -> str:
    running_port = _read_int(paths.port_file) if _live_pid(paths) is not None else None
    if running_port is not None and not _read_token(paths):
        # A server from a version without the token has no API authentication: replace it.
        stop_ui(paths)
        running_port = None
    if running_port is None:
        _remove_state(paths)
        spawner(paths, port)
        running_port = _wait_for_port(paths, timeout)
        if running_port is None:
            raise UiStartError(paths.server_log)
    url = _url(running_port, _read_token(paths))
    if open_browser:
        opener(_launch_uri(paths, url))
    return url


def stop_ui(paths: Paths, timeout: float = STOP_TIMEOUT_SECONDS) -> bool:
    pid = _live_pid(paths)
    if pid is None:
        _remove_state(paths)
        return False
    try:
        os.kill(pid, signal.SIGTERM)
    except ProcessLookupError:
        pass
    deadline = time.monotonic() + timeout
    while _alive(pid) and time.monotonic() < deadline:
        time.sleep(POLL_SECONDS)
    _remove_state(paths)
    return True
