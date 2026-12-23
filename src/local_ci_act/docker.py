import os
import subprocess
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from importlib import resources
from pathlib import Path
from typing import Literal

from local_ci_act.config import Config
from local_ci_act.versions import Versions, image_tag

UNTRACKED_FLAGS = frozenset({"-l", "--list", "--version", "-h", "--help", "-g", "--graph"})

Runner = Callable[[list[str]], "subprocess.CompletedProcess[str]"]
RuntimeKind = Literal["docker-desktop", "orbstack", "colima", "podman", "docker", "unknown"]


def default_runner(argv: list[str]) -> "subprocess.CompletedProcess[str]":
    return subprocess.run(argv, capture_output=True, text=True, timeout=10, check=False)


def streaming_runner(argv: list[str]) -> "subprocess.CompletedProcess[str]":
    return subprocess.run(argv, text=True, check=False)


@dataclass(frozen=True)
class Runtime:
    kind: RuntimeKind
    host: str


def is_tracked(user_args: Sequence[str]) -> bool:
    return not any(arg in UNTRACKED_FLAGS for arg in user_args)


def has_repo_actrc(cwd: Path) -> bool:
    # act reads ./.actrc from the working directory, so a repository can add any act flag.
    # lexists: a dangling symlink can still resolve inside the container.
    return os.path.lexists(cwd / ".actrc")


def _has_flag(user_args: Sequence[str], flag: str) -> bool:
    return any(arg == flag or arg.startswith(flag + "=") for arg in user_args)


def build_act_argv(
    cfg: Config,
    cwd: Path,
    user_args: Sequence[str],
    *,
    tty: bool,
    home: Path,
) -> list[str]:
    argv = ["docker", "run", "--rm"]
    if tty:
        argv.append("-it")
    argv += [
        "-v",
        f"{cwd}:{cwd}",
        "-w",
        str(cwd),
        "-v",
        "/var/run/docker.sock:/var/run/docker.sock",
        "-v",
        "act-cache:/root/.cache/act",
        # act's actions/cache server stores outside its action cache; without this, --rm discards every saved cache.
        "-v",
        "act-cache-server:/root/.cache/actcache",
    ]
    actrc = home / ".actrc"
    if cfg.mount_actrc and actrc.is_file():
        argv += ["-v", f"{actrc}:/root/.actrc:ro"]
    argv.append(cfg.image)
    # act pulls on every run by default; with false it still pulls images that are missing locally.
    argv.append("--pull=false")
    if not _has_flag(user_args, "--env-file"):
        argv += ["--env-file", "/dev/null"]
    if (cwd / ".secrets").is_file() and not _has_flag(user_args, "--secret-file"):
        argv += ["--secret-file", ".secrets"]
    if (cwd / ".vars").is_file() and not _has_flag(user_args, "--var-file"):
        argv += ["--var-file", ".vars"]
    if cfg.reuse:
        argv.append("--reuse")
    for label, image in cfg.platforms.items():
        argv += ["-P", f"{label}={image}"]
    if cfg.container_architecture:
        argv += ["--container-architecture", cfg.container_architecture]
    argv += list(user_args)
    return argv


def _classify(host: str) -> RuntimeKind:
    lowered = host.lower()
    if "orbstack" in lowered:
        return "orbstack"
    if "colima" in lowered:
        return "colima"
    if "podman" in lowered:
        return "podman"
    if ".docker/run" in lowered:
        return "docker-desktop"
    return "docker"


def detect_runtime(run: Runner = default_runner) -> Runtime:
    argv = ["docker", "context", "inspect", "--format", "{{.Endpoints.docker.Host}}"]
    try:
        result = run(argv)
    except (OSError, subprocess.SubprocessError):
        return Runtime("unknown", "")
    if result.returncode != 0:
        return Runtime("unknown", "")
    host = result.stdout.strip()
    return Runtime(_classify(host), host)


def daemon_ok(run: Runner = default_runner) -> tuple[bool, str]:
    try:
        result = run(["docker", "info", "--format", "{{.ServerVersion}}"])
    except subprocess.TimeoutExpired:
        return False, "docker info timed out"
    except OSError:
        return False, "docker binary not found"
    if result.returncode != 0:
        lines = (result.stderr or result.stdout).strip().splitlines()
        return False, lines[-1] if lines else "docker daemon not reachable"
    return True, result.stdout.strip()


def image_present(tag: str, run: Runner = default_runner) -> bool:
    try:
        return run(["docker", "image", "inspect", tag]).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def image_id(tag: str, run: Runner = default_runner) -> str | None:
    try:
        result = run(["docker", "image", "inspect", "--format", "{{.Id}}", tag])
    except (OSError, subprocess.SubprocessError):
        return None
    return result.stdout.strip() or None if result.returncode == 0 else None


def build_image(versions: Versions, run: Runner | None = None) -> int:
    runner = streaming_runner if run is None else run
    with resources.as_file(resources.files("local_ci_act") / "image") as context:
        argv = [
            "docker",
            "build",
            "-t",
            image_tag(versions),
            "--build-arg",
            f"ALPINE_DIGEST={versions.alpine_digest}",
            "--build-arg",
            f"ACT_VERSION={versions.act_version}",
            "--build-arg",
            f"ACT_SHA256_AMD64={versions.act_sha256_amd64}",
            "--build-arg",
            f"ACT_SHA256_ARM64={versions.act_sha256_arm64}",
            str(context),
        ]
        return runner(argv).returncode
