import os
import signal
import sys
import time
from pathlib import Path

FIXTURES = Path(__file__).parent / "fixtures" / "logs"
CHUNK_LINES = 3


def main() -> int:
    signal.signal(signal.SIGINT, lambda *_: sys.exit(130))
    name = sys.argv[1]
    code = int(sys.argv[2])
    delay = float(sys.argv[3]) if len(sys.argv) > 3 else 0.01
    lines = (FIXTURES / name).read_bytes().splitlines(keepends=True)
    if os.environ.get("FAKE_ACT_STDERR"):
        sys.stderr.write("fake-act-stderr-line\n")
        sys.stderr.flush()
    out = sys.stdout.buffer
    for start in range(0, len(lines), CHUNK_LINES):
        out.write(b"".join(lines[start : start + CHUNK_LINES]))
        out.flush()
        time.sleep(delay)
    return code


if __name__ == "__main__":
    sys.exit(main())
