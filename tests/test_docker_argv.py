import subprocess
from pathlib import Path

import pytest

from local_ci_act.config import Config
from local_ci_act.docker import (
    build_act_argv,
    daemon_ok,
    detect_runtime,
    is_tracked,
)

CFG = Config(
    image="local-ci-act:dev",
    platforms={"ubuntu-latest": "catthehacker/ubuntu:act-latest"},
    reuse=True,
    container_architecture="linux/amd64",
    mount_actrc=True,
    record=True,
    ui_port=4173,
    log_retention_days=0,
)


def test_argv_shape(tmp_path: Path) -> None:
    a = build_act_argv(CFG, tmp_path, ["push", "-j", "test"], tty=False, home=tmp_path)
    assert a[:3] == ["docker", "run", "--rm"] and "-it" not in a
    assert f"{tmp_path}:{tmp_path}" in a and a[a.index("-w") + 1] == str(tmp_path)
    assert "/var/run/docker.sock:/var/run/docker.sock" in a and "act-cache:/root/.cache/act" in a
    assert a[-3:] == ["push", "-j", "test"]


def test_env_file_default_and_override(tmp_path: Path) -> None:
    d = build_act_argv(CFG, tmp_path, [], tty=False, home=tmp_path)
    assert d[d.index("--env-file") + 1] == "/dev/null"
    o = build_act_argv(CFG, tmp_path, ["--env-file", "x.env"], tty=False, home=tmp_path)
    assert o.count("--env-file") == 1
    e = build_act_argv(CFG, tmp_path, ["--env-file=x.env"], tty=False, home=tmp_path)
    assert "/dev/null" not in e


def test_path_with_spaces_and_unicode_kept_as_single_arg(tmp_path: Path) -> None:
    d = tmp_path / "my repo ü"
    d.mkdir()
    a = build_act_argv(CFG, d, [], tty=False, home=tmp_path)
    assert f"{d}:{d}" in a and a[a.index("-w") + 1] == str(d)


def test_untracked_flags() -> None:
    assert not is_tracked(["-l"]) and is_tracked(["push"])
    assert not is_tracked(["push", "--graph"])


def test_secrets_vars_added_only_when_present(tmp_path: Path) -> None:
    none = build_act_argv(CFG, tmp_path, [], tty=False, home=tmp_path)
    assert "--secret-file" not in none and "--var-file" not in none
    (tmp_path / ".secrets").write_text("", encoding="utf-8")
    (tmp_path / ".vars").write_text("", encoding="utf-8")
    both = build_act_argv(CFG, tmp_path, [], tty=False, home=tmp_path)
    assert both[both.index("--secret-file") + 1] == ".secrets"
    assert both[both.index("--var-file") + 1] == ".vars"
    own = build_act_argv(CFG, tmp_path, ["--secret-file", "s"], tty=False, home=tmp_path)
    assert own.count("--secret-file") == 1


def test_config_flags_precede_user_args(tmp_path: Path) -> None:
    a = build_act_argv(CFG, tmp_path, ["push"], tty=False, home=tmp_path)
    first_user = len(a) - 1
    assert a[first_user] == "push"
    assert a.index("--reuse") < first_user
    assert a[a.index("-P") + 1] == "ubuntu-latest=catthehacker/ubuntu:act-latest"
    assert a.index("-P") < first_user
    assert a[a.index("--container-architecture") + 1] == "linux/amd64"
    assert a.index("--container-architecture") < first_user


def test_actrc_mounted_readonly_when_present_and_enabled(tmp_path: Path) -> None:
    mount = f"{tmp_path}/.actrc:/root/.actrc:ro"
    assert mount not in build_act_argv(CFG, tmp_path, [], tty=False, home=tmp_path)
    (tmp_path / ".actrc").write_text("", encoding="utf-8")
    assert mount in build_act_argv(CFG, tmp_path, [], tty=False, home=tmp_path)
    off = Config(**{**CFG.__dict__, "mount_actrc": False})
    assert mount not in build_act_argv(off, tmp_path, [], tty=False, home=tmp_path)


def test_tty_adds_it(tmp_path: Path) -> None:
    a = build_act_argv(CFG, tmp_path, [], tty=True, home=tmp_path)
    assert a[:4] == ["docker", "run", "--rm", "-it"]


def _fake(stdout: str = "", stderr: str = "", code: int = 0):  # type: ignore[no-untyped-def]
    def run(argv: list[str]) -> "subprocess.CompletedProcess[str]":
        return subprocess.CompletedProcess(argv, code, stdout, stderr)

    return run


@pytest.mark.parametrize(
    ("host", "kind"),
    [
        ("unix:///work/demo-home/.orbstack/run/docker.sock", "orbstack"),
        ("unix:///work/demo-home/.colima/default/docker.sock", "colima"),
        ("unix:///work/demo-home/.docker/run/docker.sock", "docker-desktop"),
        ("unix:///run/user/1000/podman/podman.sock", "podman"),
        ("unix:///var/run/docker.sock", "docker"),
    ],
)
def test_detect_runtime_from_context_host(host: str, kind: str) -> None:
    rt = detect_runtime(_fake(stdout=host + "\n"))
    assert rt.kind == kind and rt.host == host


def test_detect_runtime_failure_is_unknown() -> None:
    assert detect_runtime(_fake(code=1)).kind == "unknown"

    def missing(argv: list[str]) -> "subprocess.CompletedProcess[str]":
        raise FileNotFoundError("docker")

    assert detect_runtime(missing).kind == "unknown"


def test_daemon_ok_paths() -> None:
    assert daemon_ok(_fake(stdout="27.0.1\n")) == (True, "27.0.1")
    ok, msg = daemon_ok(_fake(stderr="warn\nCannot connect to the Docker daemon", code=1))
    assert not ok and msg == "Cannot connect to the Docker daemon"

    def timeout(argv: list[str]) -> "subprocess.CompletedProcess[str]":
        raise subprocess.TimeoutExpired(argv, 10)

    def missing(argv: list[str]) -> "subprocess.CompletedProcess[str]":
        raise FileNotFoundError("docker")

    assert daemon_ok(timeout)[0] is False
    assert daemon_ok(missing)[0] is False


def test_actions_cache_server_storage_persists(tmp_path: Path) -> None:
    a = build_act_argv(CFG, tmp_path, [], tty=False, home=tmp_path)
    mount = a.index("act-cache-server:/root/.cache/actcache")
    assert a[mount - 1] == "-v" and mount < a.index(CFG.image)


def test_pull_disabled_by_default_and_overridable(tmp_path: Path) -> None:
    a = build_act_argv(CFG, tmp_path, ["--pull"], tty=False, home=tmp_path)
    assert a.index(CFG.image) < a.index("--pull=false") < a.index("--pull")
