from __future__ import annotations

import re
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Literal

StepStatus = Literal["running", "success", "failure", "skipped"]

# act status lines are short; longer lines are step output and skip the regexes (no quadratic matching).
MAX_STATUS_LINE = 2048
# An unterminated line longer than this is output, not a status line: drop it instead of buffering forever.
MAX_BUFFERED_LINE = 1024 * 1024
_LINE_PREFIX = re.compile(r"^\[([^\]]*)\]\s*(.*)$")
_STEP_START = re.compile(r"^⭐\s*Run\s+(.+)$")
_STEP_END = re.compile(r"^[^\w\s|]+\s+(Success|Failure|Skipped|Cancelled)\s+-\s+(.+?)(?:\s+\[([^\]]+)\])?\s*$")
_JOB_END = re.compile(r"^🏁\s+Job (succeeded|failed)")
_ANSI = re.compile(r"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07\x1b]*(?:\x07|\x1b\\))")
_DURATION_PART = re.compile(r"(\d+(?:\.\d+)?)(ms|us|µs|ns|h|m|s)")
_UNIT_MS = {"h": 3_600_000.0, "m": 60_000.0, "s": 1000.0, "ms": 1.0, "us": 0.001, "µs": 0.001, "ns": 0.000001}
_STATUS_MAP: dict[str, StepStatus] = {
    "Success": "success",
    "Failure": "failure",
    "Skipped": "skipped",
    "Cancelled": "failure",
}


@dataclass(frozen=True)
class JobStarted:
    job_idx: int
    workflow: str
    name: str
    ts: float


@dataclass(frozen=True)
class StepStarted:
    job_idx: int
    step_idx: int
    name: str
    ts: float
    offset: int


@dataclass(frozen=True)
class StepFinished:
    job_idx: int
    step_idx: int
    status: StepStatus
    duration_ms: int
    offset: int


@dataclass(frozen=True)
class JobFinished:
    job_idx: int
    status: Literal["success", "failure"]
    ts: float


ParserEvent = JobStarted | StepStarted | StepFinished | JobFinished


@dataclass
class _OpenStep:
    idx: int
    name: str
    started: float


@dataclass
class _Job:
    idx: int
    next_step: int = 0
    open_steps: list[_OpenStep] = field(default_factory=list)
    finished: bool = False


def strip_ansi(text: str) -> str:
    return _ANSI.sub("", text)


def parse_duration_ms(text: str | None) -> int | None:
    if not text:
        return None
    parts = _DURATION_PART.findall(text)
    if not parts:
        return None
    return round(sum(float(value) * _UNIT_MS[unit] for value, unit in parts))


class LogParser:
    def __init__(self, clock: Callable[[], float] = time.time) -> None:
        self._clock = clock
        self._buffer = bytearray()
        self._scanned = 0
        self._consumed = 0
        self._jobs: dict[tuple[str, str], _Job] = {}

    def feed(self, data: bytes) -> list[ParserEvent]:
        self._buffer.extend(data)
        events: list[ParserEvent] = []
        start = 0
        # Only scan bytes not seen before, so a long unterminated line is not rescanned on every chunk.
        for pos in range(self._scanned, len(self._buffer)):
            if self._buffer[pos] in (0x0A, 0x0D):
                self._handle_line(
                    bytes(self._buffer[start:pos]), self._consumed, self._consumed + pos - start + 1, events
                )
                self._consumed += pos - start + 1
                start = pos + 1
        del self._buffer[:start]
        if len(self._buffer) > MAX_BUFFERED_LINE:
            self._consumed += len(self._buffer)
            self._buffer.clear()
        self._scanned = len(self._buffer)
        return events

    def finalize(self, exit_code: int) -> list[ParserEvent]:
        events: list[ParserEvent] = []
        if self._buffer:
            end = self._consumed + len(self._buffer)
            self._handle_line(bytes(self._buffer), self._consumed, end, events)
            self._consumed = end
            self._buffer.clear()
            self._scanned = 0
        outcome: Literal["success", "failure"] = "success" if exit_code == 0 else "failure"
        for job in self._jobs.values():
            if job.finished:
                continue
            self._finish_job(job, outcome, self._consumed, events)
        return events

    def _handle_line(self, raw: bytes, start: int, end: int, events: list[ParserEvent]) -> None:
        if len(raw) > MAX_STATUS_LINE * 4:
            return
        text = strip_ansi(raw.decode("utf-8", errors="replace"))
        if len(text) > MAX_STATUS_LINE:
            return
        prefix = _LINE_PREFIX.match(text)
        if prefix is None:
            return
        job = self._job_for(prefix.group(1), events)
        content = prefix.group(2)
        if (m := _JOB_END.match(content)) is not None:
            # Step output can fake job result lines: a later real one may correct a faked success,
            # but nothing turns a recorded failure back into success.
            status: Literal["success", "failure"] = "success" if m.group(1) == "succeeded" else "failure"
            if not job.finished or status == "failure":
                self._finish_job(job, status, end, events)
        elif (m := _STEP_START.match(content)) is not None:
            self._start_step(job, m.group(1).strip(), start, events)
        elif (m := _STEP_END.match(content)) is not None:
            self._end_step(job, _STATUS_MAP[m.group(1)], m.group(2).strip(), m.group(3), start, end, events)

    def _job_for(self, label: str, events: list[ParserEvent]) -> _Job:
        workflow, _, name = label.partition("/")
        if not name:
            workflow, name = "", label
        key = (workflow, name)
        job = self._jobs.get(key)
        if job is None:
            job = _Job(idx=len(self._jobs))
            self._jobs[key] = job
            events.append(JobStarted(job.idx, workflow, name, self._clock()))
        return job

    def _start_step(self, job: _Job, name: str, offset: int, events: list[ParserEvent]) -> _OpenStep:
        ts = self._clock()
        step = _OpenStep(job.next_step, name, ts)
        job.next_step += 1
        job.open_steps.append(step)
        events.append(StepStarted(job.idx, step.idx, name, ts, offset))
        return step

    def _end_step(
        self,
        job: _Job,
        status: StepStatus,
        name: str,
        duration_text: str | None,
        start: int,
        end: int,
        events: list[ParserEvent],
    ) -> None:
        step = next((s for s in reversed(job.open_steps) if s.name == name), None)
        if step is None:
            step = self._start_step(job, name, start, events)
        job.open_steps.remove(step)
        duration = parse_duration_ms(duration_text)
        if duration is None:
            duration = max(0, round((self._clock() - step.started) * 1000))
        events.append(StepFinished(job.idx, step.idx, status, duration, end))

    def _finish_job(
        self, job: _Job, status: Literal["success", "failure"], offset: int, events: list[ParserEvent]
    ) -> None:
        now = self._clock()
        for step in job.open_steps:
            events.append(StepFinished(job.idx, step.idx, status, max(0, round((now - step.started) * 1000)), offset))
        job.open_steps.clear()
        job.finished = True
        events.append(JobFinished(job.idx, status, now))
