import json
import subprocess
from pathlib import Path

import pytest

from local_ci_act import cli, doctor
from local_ci_act.config import Config, Paths, resolve_paths
from local_ci_act.doctor import Check, run_checks

CFG = Config(
    image="local-ci-act:test",
    platforms={},
    reuse=True,
    container_architecture="",
    mount_actrc=True,
    record=True,
    ui_port=4173,
    log_retention_days=0,
)


def make_runner(daemon: bool = True, host: str = "unix:///var/run/docker.sock", image: bool = True):
    def run(argv: list[str]) -> "subprocess.CompletedProcess[str]":
        if argv[:2] == ["docker", "info"]:
            return subprocess.CompletedProcess(
                argv, 0 if daemon else 1, "27.0.1\n" if daemon else "", "" if daemon else "Cannot connect"
            )
        if argv[:3] == ["docker", "context", "inspect"]:
            return subprocess.CompletedProcess(argv, 0, host + "\n", "")
        if argv[:3] == ["docker", "image", "inspect"]:
            return subprocess.CompletedProcess(argv, 0 if image else 1, "", "")
        return subprocess.CompletedProcess(argv, 1, "", "unexpected")

    return run


@pytest.fixture
def paths(tmp_path: Path) -> Paths:
    return resolve_paths({"LCI_HOME": str(tmp_path / "data"), "XDG_CONFIG_HOME": str(tmp_path / "cfg")}, tmp_path)


@pytest.fixture(autouse=True)
def stable_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(doctor.shutil, "which", lambda name: "/usr/bin/docker" if name == "docker" else None)
    monkeypatch.setattr(doctor.platform, "machine", lambda: "x86_64")


def by_name(checks: list[Check]) -> dict[str, Check]:
    return {c.name: c for c in checks}


def test_all_ok(paths: Paths) -> None:
    checks = run_checks(paths, CFG, make_runner())
    assert [c.name for c in checks] == ["python", "docker-cli", "daemon", "runtime", "image"]
    assert all(c.ok for c in checks)


def test_doctor_blocking_when_daemon_down(
    paths: Paths, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(cli, "default_runner", make_runner(daemon=False))
    monkeypatch.setenv("LCI_HOME", str(paths.data))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(paths.config_file.parent.parent))
    assert cli.main(["doctor"]) == 1
    out = capsys.readouterr().out
    assert "[fail] daemon: Cannot connect" in out
    assert "[ok] python" in out


def test_missing_docker_cli_is_blocking(paths: Paths, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(doctor.shutil, "which", lambda name: None)
    check = by_name(run_checks(paths, CFG, make_runner()))["docker-cli"]
    assert check.blocking and not check.ok


def test_old_python_is_blocking(paths: Paths, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(doctor.sys, "version_info", (3, 10, 0, "final", 0))
    check = by_name(run_checks(paths, CFG, make_runner()))["python"]
    assert check.blocking and not check.ok


def test_doctor_reports_real_act_on_path_as_info(paths: Paths, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(doctor.shutil, "which", lambda name: f"/usr/bin/{name}")
    check = by_name(run_checks(paths, CFG, make_runner()))["real-act"]
    assert check.ok and not check.blocking
    assert "lci does not use it" in check.detail


def test_doctor_warns_podman_best_effort(paths: Paths) -> None:
    check = by_name(run_checks(paths, CFG, make_runner(host="unix:///run/user/1/podman/podman.sock")))["runtime"]
    assert not check.ok and not check.blocking
    assert "Podman support is best effort and untested" in check.detail


def test_doctor_apple_silicon_hint(paths: Paths, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(doctor.platform, "machine", lambda: "arm64")
    check = by_name(run_checks(paths, CFG, make_runner()))["arch"]
    assert check.ok and not check.blocking
    assert 'container_architecture = "linux/amd64"' in check.detail


def test_missing_image_is_nonblocking(paths: Paths) -> None:
    check = by_name(run_checks(paths, CFG, make_runner(image=False)))["image"]
    assert not check.ok and not check.blocking
    assert "lci setup" in check.detail


def test_doctor_json(paths: Paths, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setattr(cli, "default_runner", make_runner())
    monkeypatch.setenv("LCI_HOME", str(paths.data))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(paths.config_file.parent.parent))
    assert cli.main(["doctor", "--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data[0]["name"] == "python" and set(data[0]) == {"name", "ok", "blocking", "detail"}


@pytest.fixture
def setup_env(paths: Paths, monkeypatch: pytest.MonkeyPatch) -> Paths:
    monkeypatch.setenv("LCI_HOME", str(paths.data))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(paths.config_file.parent.parent))
    monkeypatch.setattr(cli, "default_runner", make_runner(image=False))
    return paths


def test_setup_writes_default_config_once(
    setup_env: Paths, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    builds: list[str] = []
    monkeypatch.setattr(cli, "build_image", lambda v, run=None: builds.append(v.act_version) or 0)
    assert cli.main(["setup"]) == 0
    assert f"wrote {setup_env.config_file}" in capsys.readouterr().out
    assert len(builds) == 1
    setup_env.config_file.write_text("record = false\n", encoding="utf-8")
    assert cli.main(["setup"]) == 0
    assert f"config exists: {setup_env.config_file}" in capsys.readouterr().out
    assert setup_env.config_file.read_text(encoding="utf-8") == "record = false\n"


def test_setup_skips_build_when_image_present(setup_env: Paths, monkeypatch: pytest.MonkeyPatch) -> None:
    builds: list[int] = []
    monkeypatch.setattr(cli, "default_runner", make_runner(image=True))
    monkeypatch.setattr(cli, "build_image", lambda v, run=None: builds.append(1) or 0)
    assert cli.main(["setup"]) == 0
    assert builds == []
    assert cli.main(["setup", "--rebuild"]) == 0
    assert builds == [1]


def test_setup_blocked_by_failed_check(
    setup_env: Paths, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(cli, "default_runner", make_runner(daemon=False))
    monkeypatch.setattr(cli, "build_image", lambda v, run=None: pytest.fail("must not build"))
    assert cli.main(["setup"]) == 1
    assert "[fail] daemon" in capsys.readouterr().out
    assert not setup_env.config_file.exists()


def test_setup_build_failure_exits_nonzero(setup_env: Paths, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cli, "build_image", lambda v, run=None: 5)
    assert cli.main(["setup"]) == 1
    assert not setup_env.config_file.exists()


def test_version_includes_act_and_image(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setattr(cli, "default_runner", make_runner())
    assert cli.main(["version"]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert lines[0].startswith("local-ci-act ")
    assert any(line.startswith("act ") for line in lines)
    assert any(line.startswith("image ") for line in lines)
