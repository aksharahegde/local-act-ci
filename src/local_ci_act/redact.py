import os
import re
import stat
from collections.abc import Sequence
from pathlib import Path

MIN_SECRET_LENGTH = 4
MASK = "***"
MAX_SECRETS_BYTES = 1024 * 1024
_ASSIGNMENT = re.compile(r"^\s*(?:export\s+)?[\w.-]+\s*[=:]\s*")
_COMMENT = re.compile(r"\s#")
_ESCAPES = {"n": "\n", "r": "\r", "t": "\t", '"': '"', "\\": "\\"}
MAX_QUOTED_LINES = 200

_SECRET_FLAG = re.compile(r"^-[A-Za-z]*s\Z")
_ATTACHED_SHORT = re.compile(r"^(-[A-Za-z]*?s=?)([^-][^=]*=.*)\Z", re.DOTALL)
_LONG_PREFIX = "--secret="


def _read_regular_file(path: Path) -> str | None:
    # The file is repository content: a symlink to /dev/zero or a FIFO must not hang or exhaust memory.
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOCTTY)
    except OSError:
        return None
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            return None
        with os.fdopen(fd, "rb", closefd=False) as handle:
            return handle.read(MAX_SECRETS_BYTES).decode("utf-8", errors="replace")
    except OSError:
        return None
    finally:
        os.close(fd)


def _closing_quote(text: str, quote: str) -> int:
    pos = 0
    while pos < len(text):
        if quote == '"' and text[pos] == "\\":
            pos += 2
            continue
        if text[pos] == quote:
            return pos
        pos += 1
    return -1


def _unescape(value: str) -> str:
    return re.sub(r"\\(.)", lambda m: _ESCAPES.get(m.group(1), m.group(0)), value)


def _secret_candidates(text: str) -> set[str]:
    # act's dotenv parsing differs in edge cases (comments, escapes, multi-line values), so every
    # plausible reading of a value is collected: redacting a few extra strings is harmless, missing one leaks it.
    found: set[str] = set()
    lines = text.splitlines()
    index = 0
    while index < len(lines):
        line = lines[index]
        index += 1
        match = _ASSIGNMENT.match(line)
        if line.lstrip().startswith("#") or match is None:
            continue
        raw = line[match.end() :].strip()
        quote = raw[:1]
        if quote in ("'", '"'):
            body = raw[1:]
            end = _closing_quote(body, quote)
            extra = 0
            while end < 0 and index < len(lines) and extra < MAX_QUOTED_LINES:
                body += "\n" + lines[index]
                index += 1
                extra += 1
                end = _closing_quote(body, quote)
            value = body[:end] if end >= 0 else body
            readings = {value}
            if quote == '"':
                readings.add(_unescape(value))
            for reading in list(readings):
                readings.update(part.strip() for part in reading.splitlines())
            found.update(readings)
            continue
        cuts = [m.start() for m in _COMMENT.finditer(raw)]
        found.add(raw)
        found.update(raw[:cut].strip() for cut in cuts)
    return found


def load_secret_values(repo: Path) -> list[str]:
    text = _read_regular_file(repo / ".secrets")
    if text is None:
        return []
    values = {value for value in _secret_candidates(text) if len(value) >= MIN_SECRET_LENGTH}
    return sorted(values, key=lambda item: (-len(item), item))


def redact(text: str, values: Sequence[str]) -> str:
    for value in sorted(values, key=len, reverse=True):
        if len(value) >= MIN_SECRET_LENGTH:
            text = text.replace(value, MASK)
    return text


def _mask_assignment(assignment: str) -> tuple[str, bool]:
    name, separator, value = assignment.partition("=")
    if not separator or not value:
        return assignment, False
    return f"{name}={MASK}", True


def _walk_secret_args(args: Sequence[str]) -> list[tuple[str, bool]]:
    walked: list[tuple[str, bool]] = []
    index = 0
    while index < len(args):
        token = args[index]
        index += 1
        if token == "--secret" or _SECRET_FLAG.match(token):
            walked.append((token, False))
            if index < len(args):
                walked.append(_mask_assignment(args[index]))
                index += 1
        elif token.startswith(_LONG_PREFIX):
            masked, hit = _mask_assignment(token[len(_LONG_PREFIX) :])
            walked.append((_LONG_PREFIX + masked, hit))
        elif attached := _ATTACHED_SHORT.match(token):
            masked, hit = _mask_assignment(attached.group(2))
            walked.append((attached.group(1) + masked, hit))
        else:
            walked.append((token, False))
    return walked


def mask_secret_args(args: Sequence[str]) -> list[str]:
    return [token for token, _ in _walk_secret_args(args)]


def has_masked_secret(args: Sequence[str]) -> bool:
    return any(hit for _, hit in _walk_secret_args(args))
