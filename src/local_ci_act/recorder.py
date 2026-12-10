import os
import selectors
import signal
import sqlite3
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from types import FrameType
from typing import BinaryIO

from local_ci_act.config import Paths
from local_ci_act.parser import LogParser
from local_ci_act.store import apply_events, connect, finish_run, new_run_id, register_run

CHUNK_SIZE = 65536
FORWARDED_SIGNALS = (signal.SIGTERM, signal.SIGHUP)
HANDLED_SIGNALS = (signal.SIGINT, *FORWARDED_SIGNALS)
NOT_FOUND_EXIT = 127

SignalHandler = Callable[[int, FrameType | None], None] | int | signal.Handlers | None


@dataclass(frozen=True)
class RecordResult:
    exit_code: int
    run_id: str | None


def _warn(message: str) -> None:
    try:
        print(f"lci: {message}", file=sys.stderr, flush=True)
    except OSError:
        pass


def _exit_code(returncode: int) -> int:
    return 128 + -returncode if returncode < 0 else returncode


class _Echo:
    def __init__(self, enabled: bool, stream_name: str) -> None:
        self.enabled = enabled
        self.stream_name = stream_name

    def write(self, data: bytes) -> None:
        if not self.enabled:
            return
        try:
            stream = getattr(sys, self.stream_name)
            buffer: BinaryIO | None = getattr(stream, "buffer", None)
            if buffer is None:
                stream.write(data.decode("utf-8", errors="replace"))
                stream.flush()
            else:
                buffer.write(data)
                buffer.flush()
        except (OSError, ValueError):
            self.enabled = False


class _SignalGuard:
    def __init__(self) -> None:
        self.proc: subprocess.Popen[bytes] | None = None
        self._saved: dict[signal.Signals, SignalHandler] = {}
        self._active = threading.current_thread() is threading.main_thread()

    def _forward(self, signum: int, _frame: FrameType | None) -> None:
        proc = self.proc
        if proc is not None and proc.poll() is None:
            try:
                proc.send_signal(signum)
            except OSError:
                pass

    def _swallow(self, _signum: int, _frame: FrameType | None) -> None:
        return None

    def __enter__(self) -> "_SignalGuard":
        if self._active:
            for sig in HANDLED_SIGNALS:
                handler = self._swallow if sig == signal.SIGINT else self._forward
                self._saved[sig] = signal.signal(sig, handler)
        return self

    def __exit__(self, *_exc: object) -> None:
        for sig, previous in self._saved.items():
            signal.signal(sig, previous if previous is not None else signal.SIG_DFL)


def _spawn(argv: list[str], cwd: Path, *, capture: bool) -> subprocess.Popen[bytes] | None:
    try:
        return subprocess.Popen(
            argv,
            cwd=cwd,
            stdout=subprocess.PIPE if capture else None,
            stderr=subprocess.PIPE if capture else None,
        )
    except OSError as exc:
        _warn(f"could not start {argv[0]}: {exc}")
        return None


def run_unrecorded(argv: list[str], *, cwd: Path) -> int:
    with _SignalGuard() as guard:
        proc = _spawn(argv, cwd, capture=False)
        if proc is None:
            return NOT_FOUND_EXIT
        guard.proc = proc
        return _exit_code(proc.wait())


class _Session:
    def __init__(self, conn: sqlite3.Connection, run_id: str, log: BinaryIO, started: float) -> None:
        self.conn = conn
        self.run_id = run_id
        self.log = log
        self.started = started
        self.parser = LogParser()
        self.healthy = True

    def record(self, chunk: bytes) -> None:
        if not self.healthy:
            return
        try:
            self.log.write(chunk)
            events = self.parser.feed(chunk)
            if events:
                apply_events(self.conn, self.run_id, events)
        except (OSError, sqlite3.Error) as exc:
            self.healthy = False
            _warn(f"could not record run: {exc}")

    def close(self, exit_code: int) -> None:
        try:
            if self.healthy:
                apply_events(self.conn, self.run_id, self.parser.finalize(exit_code))
            finish_run(self.conn, self.run_id, self.started, exit_code)
        except sqlite3.Error as exc:
            _warn(f"could not record run: {exc}")
        finally:
            self.log.close()
            self.conn.close()


def _open_session(paths: Paths, cwd: Path, user_args: list[str], run_id: str | None) -> _Session | None:
    conn: sqlite3.Connection | None = None
    log: BinaryIO | None = None
    try:
        conn = connect(paths)
        started = time.time()
        rid = new_run_id(run_id)
        register_run(conn, rid, cwd, user_args, started, os.getpid())
        log_path = paths.logs / f"{rid}.log"
        log = os.fdopen(os.open(log_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "wb", buffering=0)
        os.chmod(log_path, 0o600)
        return _Session(conn, rid, log, started)
    except (OSError, sqlite3.Error) as exc:
        _warn(f"could not record run: {exc}")
        if log is not None:
            log.close()
        if conn is not None:
            conn.close()
        return None


def _pump(proc: subprocess.Popen[bytes], session: _Session, echo: bool) -> None:
    assert proc.stdout is not None and proc.stderr is not None
    with selectors.DefaultSelector() as selector:
        selector.register(proc.stdout.fileno(), selectors.EVENT_READ, _Echo(echo, "stdout"))
        selector.register(proc.stderr.fileno(), selectors.EVENT_READ, _Echo(echo, "stderr"))
        while selector.get_map():
            for key, _mask in selector.select():
                chunk = os.read(key.fd, CHUNK_SIZE)
                if not chunk:
                    selector.unregister(key.fd)
                    continue
                key.data.write(chunk)
                session.record(chunk)


def run_recorded(
    argv: list[str],
    *,
    cwd: Path,
    user_args: list[str],
    paths: Paths,
    run_id: str | None = None,
    echo: bool = True,
) -> RecordResult:
    session = _open_session(paths, cwd, user_args, run_id)
    if session is None:
        return RecordResult(run_unrecorded(argv, cwd=cwd), None)
    if echo:
        _warn(f"run {session.run_id}")
    exit_code = NOT_FOUND_EXIT
    try:
        with _SignalGuard() as guard:
            proc = _spawn(argv, cwd, capture=True)
            if proc is not None:
                guard.proc = proc
                try:
                    _pump(proc, session, echo)
                finally:
                    for pipe in (proc.stdout, proc.stderr):
                        if pipe is not None:
                            pipe.close()
                    exit_code = _exit_code(proc.wait())
    finally:
        session.close(exit_code)
    return RecordResult(exit_code, session.run_id)
