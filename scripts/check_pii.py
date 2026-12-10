"""Fail when tracked files contain personal paths, emails or denylisted strings."""

from __future__ import annotations

import os
import re
import subprocess
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

HOME_PATH_RE = re.compile(r"/(Users|home)/([A-Za-z0-9._-]+)")
ALLOWED_HOME_NAMES = frozenset({"runner"})
EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@([A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,})")
ALLOWED_EMAIL_SUFFIXES = ("users.noreply.github.com", "example.com")
SELF_EXCLUDED = frozenset({"scripts/check_pii.py", "tests/test_check_pii.py", "docs/plans/2026-12-09-local-ci-act.md"})

Kind = Literal["home-path", "email", "denylist"]


@dataclass(frozen=True)
class Finding:
    path: Path
    line: int
    kind: Kind
    text: str


def _scan_line(line: str, denylist: Sequence[str]) -> list[tuple[Kind, str]]:
    found: list[tuple[Kind, str]] = []
    for match in HOME_PATH_RE.finditer(line):
        if match.group(2) not in ALLOWED_HOME_NAMES:
            found.append(("home-path", match.group(0)))
    for match in EMAIL_RE.finditer(line):
        domain = match.group(1).lower()
        if not any(domain == s or domain.endswith("." + s) for s in ALLOWED_EMAIL_SUFFIXES):
            found.append(("email", match.group(0)))
    for term in denylist:
        if term and term in line:
            found.append(("denylist", term))
    return found


def scan(paths: Sequence[Path], denylist: Sequence[str]) -> list[Finding]:
    findings: list[Finding] = []
    for path in paths:
        try:
            text = path.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue
        for number, line in enumerate(text.splitlines(), start=1):
            findings.extend(Finding(path, number, kind, hit) for kind, hit in _scan_line(line, denylist))
    return findings


def _load_denylist() -> list[str]:
    name = os.environ.get("LCI_PII_DENYLIST")
    if not name:
        return []
    return [t.strip() for t in Path(name).read_text(encoding="utf-8").splitlines() if t.strip()]


def _tracked_files() -> list[Path]:
    out = subprocess.run(["git", "ls-files", "-z"], check=True, capture_output=True, text=True).stdout
    return [Path(p) for p in out.split("\0") if p and p not in SELF_EXCLUDED]


def main() -> int:
    findings = scan(_tracked_files(), _load_denylist())
    for f in findings:
        print(f"{f.path}:{f.line}: {f.kind}: {f.text}")
    return 1 if findings else 0


if __name__ == "__main__":
    sys.exit(main())
