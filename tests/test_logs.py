from pathlib import Path

import pytest

from local_ci_act.config import Paths, resolve_paths
from local_ci_act.logs import read_chunk, step_section, tail_lines


@pytest.fixture
def paths(tmp_path: Path) -> Paths:
    resolved = resolve_paths(env={"LCI_HOME": str(tmp_path / "data")}, home=tmp_path)
    resolved.logs.mkdir(parents=True)
    return resolved


def _write(paths: Paths, data: bytes) -> None:
    (paths.logs / "r1.log").write_bytes(data)


def test_read_chunk_cuts_running_at_newline(paths: Paths) -> None:
    _write(paths, b"one\ntwo\npart")
    text, offset = read_chunk(paths, "r1", 0, running=True)
    assert (text, offset) == ("one\ntwo\n", 8)
    assert read_chunk(paths, "r1", offset, running=True) == ("", 8)
    assert read_chunk(paths, "r1", offset, running=False) == ("part", 12)


def test_read_chunk_full_chunk_cuts_at_newline(paths: Paths) -> None:
    _write(paths, b"aa\nbb\ncc\n")
    assert read_chunk(paths, "r1", 0, limit=8) == ("aa\nbb\n", 6)


def test_read_chunk_strips_ansi_and_normalizes_newlines(paths: Paths) -> None:
    _write(paths, b"\x1b[31mred\x1b[0m\r\nprogress\rdone\n")
    assert read_chunk(paths, "r1", 0)[0] == "red\nprogress\ndone\n"


def test_read_chunk_missing_file(paths: Paths) -> None:
    assert read_chunk(paths, "nope", 5) == ("", 5)


def test_tail_includes_last_line_without_newline(paths: Paths) -> None:
    _write(paths, b"a\nb\nc")
    assert tail_lines(paths, "r1", 2) == "b\nc\n"


def test_tail_missing_file(paths: Paths) -> None:
    assert tail_lines(paths, "nope", 3) == ""


def test_tail_window_drops_partial_first_line(paths: Paths, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("local_ci_act.logs.TAIL_WINDOW", 8)
    _write(paths, b"aaaa\nbbbb\ncccc\n")
    assert tail_lines(paths, "r1", 10) == "cccc\n"


def test_step_section_slices_and_tails(paths: Paths) -> None:
    _write(paths, b"head\nl1\nl2\nl3\ntail\n")
    assert step_section(paths, "r1", 5, 14, 0) == "l1\nl2\nl3\n"
    assert step_section(paths, "r1", 5, 14, 2) == "l2\nl3\n"
    assert step_section(paths, "r1", 14, None, 0) == "tail\n"
