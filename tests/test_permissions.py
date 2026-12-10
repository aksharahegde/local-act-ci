import os
import stat
import sys
from pathlib import Path

import pytest

from local_ci_act import config
from local_ci_act.config import Paths, resolve_paths
from local_ci_act.recorder import run_recorded
from local_ci_act.store import connect

pytestmark = pytest.mark.skipif(os.name != "posix", reason="POSIX modes only")

FAKE = str(Path(__file__).parent / "fake_act.py")


def _mode(p: Path) -> int:
    return stat.S_IMODE(p.stat().st_mode)


@pytest.fixture
def paths(tmp_path: Path) -> Paths:
    return resolve_paths(env={"LCI_HOME": str(tmp_path / "data")}, home=tmp_path)


def test_new_install_is_private(paths: Paths, tmp_path: Path) -> None:
    r = run_recorded(
        [sys.executable, FAKE, "success.log", "0", "0"], cwd=tmp_path, user_args=[], paths=paths, echo=False
    )
    assert r.run_id is not None
    assert _mode(paths.data) == 0o700 and _mode(paths.logs) == 0o700
    assert _mode(paths.db) == 0o600
    assert _mode(paths.logs / f"{r.run_id}.log") == 0o600


def test_existing_loose_modes_are_tightened(paths: Paths) -> None:
    paths.logs.mkdir(parents=True)
    paths.data.chmod(0o755)
    paths.logs.chmod(0o755)
    paths.db.touch()
    paths.db.chmod(0o644)
    connect(paths).close()
    assert _mode(paths.data) == 0o700 and _mode(paths.logs) == 0o700
    assert _mode(paths.db) == 0o600


def test_unowned_dir_is_refused(paths: Paths, monkeypatch: pytest.MonkeyPatch) -> None:
    other_uid = os.getuid() + 1
    monkeypatch.setattr(config.os, "getuid", lambda: other_uid)
    with pytest.raises(config.DataDirError, match="not owned by the current user"):
        config.ensure_data_dir(paths)


def test_cli_reports_unowned_dir(
    paths: Paths, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from local_ci_act import cli

    monkeypatch.setenv("LCI_HOME", str(paths.data))
    other_uid = os.getuid() + 1
    monkeypatch.setattr(config.os, "getuid", lambda: other_uid)
    assert cli.main(["runs"]) == 1
    assert "not owned by the current user" in capsys.readouterr().err


def test_chmod_failure_warns_once(
    paths: Paths, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(config, "_warned", set())

    def deny(*_a: object) -> None:
        raise PermissionError("read-only filesystem")

    monkeypatch.setattr(config.os, "chmod", deny)
    config.ensure_data_dir(paths)
    config.ensure_data_dir(paths)
    assert capsys.readouterr().err.count(f"permissions on {paths.data}:") == 1


def test_data_path_that_is_a_file_is_refused(paths: Paths) -> None:
    paths.data.parent.mkdir(parents=True, exist_ok=True)
    paths.data.write_text("not a dir")
    with pytest.raises(config.DataDirError, match="not a directory"):
        config.ensure_data_dir(paths)
