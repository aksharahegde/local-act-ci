from pathlib import Path

from local_ci_act.config import Paths
from local_ci_act.parser import strip_ansi

DEFAULT_LIMIT = 2_000_000
TAIL_WINDOW = 8_000_000


def _normalize(raw: bytes) -> str:
    text = strip_ansi(raw.decode("utf-8", errors="replace"))
    return text.replace("\r\n", "\n").replace("\r", "\n")


def _log_path(paths: Paths, run_id: str) -> Path:
    return paths.logs / f"{run_id}.log"


def _read_bytes(path: Path, start: int, size: int | None) -> bytes:
    try:
        with open(path, "rb") as handle:
            handle.seek(start)
            return handle.read() if size is None else handle.read(size)
    except OSError:
        return b""


def read_chunk(
    paths: Paths, run_id: str, offset: int, limit: int = DEFAULT_LIMIT, running: bool = False
) -> tuple[str, int]:
    raw = _read_bytes(_log_path(paths, run_id), max(0, offset), limit)
    if not raw:
        return "", offset
    if running or len(raw) >= limit:
        cut = raw.rfind(b"\n")
        if cut >= 0:
            raw = raw[: cut + 1]
        elif running:
            return "", offset
    return _normalize(raw), offset + len(raw)


def _last_lines(text: str, n: int) -> str:
    lines = text.splitlines()
    if n > 0:
        lines = lines[-n:]
    return "".join(f"{line}\n" for line in lines)


def tail_lines(paths: Paths, run_id: str, n: int) -> str:
    path = _log_path(paths, run_id)
    try:
        size = path.stat().st_size
    except OSError:
        return ""
    start = max(0, size - TAIL_WINDOW)
    raw = _read_bytes(path, start, None)
    if start > 0:
        newline = raw.find(b"\n")
        raw = raw[newline + 1 :] if newline >= 0 else b""
    return _last_lines(_normalize(raw), max(1, n))


def step_section(paths: Paths, run_id: str, log_start: int, log_end: int | None, last_lines: int) -> str:
    start = max(0, log_start)
    size = None if log_end is None else max(0, log_end - start)
    raw = _read_bytes(_log_path(paths, run_id), start, size)
    return _last_lines(_normalize(raw), last_lines)
