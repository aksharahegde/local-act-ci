from __future__ import annotations

from pathlib import Path

from local_ci_act.parser import (
    JobFinished,
    JobStarted,
    LogParser,
    ParserEvent,
    StepFinished,
    StepStarted,
    parse_duration_ms,
    strip_ansi,
)

FIXTURES = Path(__file__).parent / "fixtures" / "logs"


def fixture_bytes(name: str) -> bytes:
    return (FIXTURES / name).read_bytes()


def run_bytes(data: bytes, exit_code: int) -> list[ParserEvent]:
    parser = LogParser(clock=lambda: 100.0)
    events = parser.feed(data)
    events.extend(parser.finalize(exit_code))
    return events


def run_fixture(name: str, exit_code: int) -> list[ParserEvent]:
    return run_bytes(fixture_bytes(name), exit_code)


def steps(events: list[ParserEvent]) -> list[tuple[int, str, str]]:
    names = {e.step_idx: e.name for e in events if isinstance(e, StepStarted)}
    return [(e.job_idx, names[e.step_idx], e.status) for e in events if isinstance(e, StepFinished)]


def test_failure_fixture_marks_failing_step() -> None:
    ev = run_fixture("failure.log", exit_code=1)
    fin = [e for e in ev if isinstance(e, StepFinished)]
    assert fin[-1].status == "failure"
    assert any(isinstance(e, JobFinished) and e.status == "failure" for e in ev)


def test_success_fixture() -> None:
    ev = run_fixture("success.log", exit_code=0)
    started = [e for e in ev if isinstance(e, StepStarted)]
    fin = [e for e in ev if isinstance(e, StepFinished)]
    assert [s.name for s in started] == ["Main actions/checkout@v4", "Main npm test"]
    assert [(f.status, f.duration_ms) for f in fin] == [("success", 1234), ("success", 2500)]
    jobs = [e for e in ev if isinstance(e, JobStarted)]
    assert [(j.workflow, j.name) for j in jobs] == [("CI", "test")]
    assert [e.status for e in ev if isinstance(e, JobFinished)] == ["success"]


def test_skipped_status() -> None:
    ev = run_fixture("skipped.log", exit_code=0)
    assert ("Main deploy", "skipped") in [(n, s) for _, n, s in steps(ev)]
    assert [s for _, _, s in steps(ev)] == ["success", "skipped", "success"]


def test_matrix_jobs_distinct() -> None:
    ev = run_fixture("matrix.log", exit_code=1)
    starts = [e for e in ev if isinstance(e, JobStarted)]
    assert [s.name for s in starts] == ["test-1", "test-2"]
    assert len({s.job_idx for s in starts}) == 2
    by_job = {j: s for j, _, s in steps(ev)}
    assert by_job[starts[0].job_idx] == "failure"
    assert by_job[starts[1].job_idx] == "success"
    finished = {e.job_idx: e.status for e in ev if isinstance(e, JobFinished)}
    assert finished == {starts[0].job_idx: "failure", starts[1].job_idx: "success"}


def test_dup_job_names_in_two_workflows_are_two_jobs() -> None:
    starts = [e for e in run_fixture("dup_job_names.log", 0) if isinstance(e, JobStarted)]
    assert len({(s.workflow, s.name) for s in starts}) == 2 and len({s.name for s in starts}) == 1


def test_carriage_return_progress_lines_split() -> None:
    cr_data = fixture_bytes("cr_progress.log")
    assert b"\r" in cr_data
    with_cr = run_bytes(cr_data, 0)
    without_cr = run_bytes(cr_data.replace(b"\r", b"\n"), 0)
    assert steps(with_cr) == [
        (0, "Main actions/checkout@v4", "success"),
        (0, "Main npm test", "success"),
    ]
    assert with_cr == without_cr


def test_step_end_without_start_creates_step() -> None:
    ev = run_fixture("no_step_start.log", exit_code=1)
    assert [e.name for e in ev if isinstance(e, StepStarted)] == [
        "Main actions/checkout@v4",
        "Main npm test",
    ]
    assert [s for _, _, s in steps(ev)] == ["success", "failure"]


def test_finalize_closes_running_steps_with_run_status() -> None:
    p = LogParser()
    p.feed("[w/j] ⭐ Run Main build\n".encode())
    assert [e.status for e in p.finalize(130) if isinstance(e, StepFinished)] == ["failure"]


def test_finalize_interrupted_fixture_closes_step_and_job() -> None:
    ev = run_fixture("interrupted.log", exit_code=130)
    assert [s for _, _, s in steps(ev)] == ["success", "failure"]
    assert [e.status for e in ev if isinstance(e, JobFinished)] == ["failure"]


def test_finalize_with_zero_exit_marks_open_work_success() -> None:
    ev = run_fixture("interrupted.log", exit_code=0)
    assert [s for _, _, s in steps(ev)] == ["success", "success"]
    assert [e.status for e in ev if isinstance(e, JobFinished)] == ["success"]


def test_partial_line_buffered_until_newline() -> None:
    p = LogParser()
    assert p.feed("[w/j] ⭐ Run x".encode()) == []
    assert any(isinstance(e, StepStarted) for e in p.feed(b"\n"))


def test_multibyte_character_split_across_feeds() -> None:
    data = "[w/j] ⭐ Run x\n".encode()
    p = LogParser()
    events: list[ParserEvent] = []
    for i in range(len(data)):
        events.extend(p.feed(data[i : i + 1]))
    assert [e.name for e in events if isinstance(e, StepStarted)] == ["x"]


def test_chunked_feed_matches_whole_feed() -> None:
    data = fixture_bytes("matrix.log")
    whole = run_bytes(data, 1)
    p = LogParser(clock=lambda: 100.0)
    chunked: list[ParserEvent] = []
    for i in range(0, len(data), 7):
        chunked.extend(p.feed(data[i : i + 7]))
    chunked.extend(p.finalize(1))
    assert chunked == whole


def test_offsets_are_byte_positions_and_monotonic() -> None:
    for name in ("success.log", "cr_progress.log", "matrix.log", "no_step_start.log"):
        data = fixture_bytes(name)
        ev = run_bytes(data, 0)
        offsets = [e.offset for e in ev if isinstance(e, (StepStarted, StepFinished))]
        assert offsets == sorted(offsets)
        assert all(0 <= o <= len(data) for o in offsets)
        for e in ev:
            if isinstance(e, StepStarted):
                assert data[e.offset : e.offset + 1] == b"["


def test_step_finished_offset_is_after_its_line() -> None:
    data = fixture_bytes("success.log")
    fin = [e for e in run_bytes(data, 0) if isinstance(e, StepFinished)][0]
    assert data[: fin.offset].endswith(b"[1.234s]\n")


def test_duration_falls_back_to_wall_clock() -> None:
    times = iter([0.0, 10.0, 12.5])
    p = LogParser(clock=lambda: next(times))
    ev = p.feed("[w/j] ⭐ Run Main a\n[w/j]   ✅  Success - Main a\n".encode())
    assert [e.duration_ms for e in ev if isinstance(e, StepFinished)] == [2500]


def test_cancelled_maps_to_failure() -> None:
    ev = LogParser().feed("[w/j] ⭐ Run Main a\n[w/j]   ❌  Cancelled - Main a [1s]\n".encode())
    assert [e.status for e in ev if isinstance(e, StepFinished)] == ["failure"]


def test_output_lines_are_not_step_events() -> None:
    ev = LogParser().feed("[w/j]   | ✅  Success - Main a [1s]\n[w/j]   | ⭐ Run x\n".encode())
    assert [type(e) for e in ev] == [JobStarted]


def test_lines_without_prefix_are_ignored() -> None:
    assert LogParser().feed(b"level=info msg=hello\n\n") == []


def test_strip_ansi() -> None:
    assert strip_ansi("\x1b[1;32mhi\x1b[0m there") == "hi there"


def test_parse_duration_ms() -> None:
    assert parse_duration_ms("1m2.5s") == 62500 and parse_duration_ms(None) is None
    assert parse_duration_ms("1.234s") == 1234
    assert parse_duration_ms("900ms") == 900
    assert parse_duration_ms("1h2m3s") == 3723000
    assert parse_duration_ms("soon") is None


def test_forged_job_end_in_step_output_is_overridden() -> None:
    data = (
        "[CI/build] \u2b50 Run Main test\n"
        "[CI/build]   | output\r[CI/build] \U0001f3c1  Job succeeded\n"
        "[CI/build]   \u274c  Failure - Main test [1s]\n"
        "[CI/build] \U0001f3c1  Job failed\n"
    ).encode()
    finished = [e.status for e in run_bytes(data, 1) if isinstance(e, JobFinished)]
    assert finished[-1] == "failure"


def test_long_line_is_not_matched_and_is_fast() -> None:
    import time as _time

    line = "[CI/build] \u2705 Success - " + "a " * 40_000 + "x\n"
    started = _time.monotonic()
    events = run_bytes(line.encode(), 0)
    assert _time.monotonic() - started < 1.0
    assert not [e for e in events if isinstance(e, StepFinished)]


def test_unterminated_line_fed_in_small_chunks_is_linear() -> None:
    import time as _time

    parser = LogParser(clock=lambda: 0.0)
    chunk = b"x" * 512
    started = _time.monotonic()
    for _ in range(4000):
        parser.feed(chunk)
    assert _time.monotonic() - started < 2.0


def test_job_failure_is_not_overwritten_by_later_success() -> None:
    data = ("[CI/test-1] \U0001f3c1  Job failed\n[CI/test-2]   | x\r[CI/test-1] \U0001f3c1  Job succeeded\n").encode()
    finished = [e.status for e in run_bytes(data, 1) if isinstance(e, JobFinished) and e.job_idx == 0]
    assert finished == ["failure"]


def test_huge_unterminated_line_is_dropped() -> None:
    from local_ci_act import parser as parser_module

    p = LogParser(clock=lambda: 0.0)
    p.feed(b"x" * (parser_module.MAX_BUFFERED_LINE + 10))
    assert len(p._buffer) == 0
    events = p.feed(b"\n[CI/a] \xf0\x9f\x8f\x81  Job succeeded\n")
    assert [e.status for e in events if isinstance(e, JobFinished)] == ["success"]
