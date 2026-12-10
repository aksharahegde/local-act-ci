import platform
import shutil
import subprocess
import sys
from dataclasses import dataclass

from local_ci_act.config import Config, Paths
from local_ci_act.docker import Runner, daemon_ok, default_runner, detect_runtime, image_present

MIN_PYTHON = (3, 11)


@dataclass(frozen=True)
class Check:
    name: str
    ok: bool
    blocking: bool
    detail: str


def _python_check() -> Check:
    found = ".".join(str(part) for part in sys.version_info[:3])
    ok = tuple(sys.version_info[:2]) >= MIN_PYTHON
    return Check("python", ok, True, found if ok else f"{found} found, 3.11 or newer required")


def _runtime_check(run: Runner) -> Check:
    runtime = detect_runtime(run)
    if runtime.kind == "podman":
        return Check("runtime", False, False, "Podman support is best effort and untested")
    if runtime.kind == "unknown":
        return Check("runtime", False, False, "container runtime not detected")
    return Check("runtime", True, False, runtime.kind)


def run_checks(paths: Paths, cfg: Config, run: Runner = default_runner) -> list[Check]:
    docker_path = shutil.which("docker")
    daemon, daemon_detail = daemon_ok(run)
    try:
        present = image_present(cfg.image, run)
    except subprocess.SubprocessError:
        present = False
    checks = [
        _python_check(),
        Check("docker-cli", docker_path is not None, True, docker_path or "docker not found on PATH"),
        Check("daemon", daemon, True, daemon_detail),
        _runtime_check(run),
        Check("image", present, False, cfg.image if present else f"{cfg.image} not found, run lci setup"),
    ]
    if shutil.which("act"):
        checks.append(Check("real-act", True, False, "a separate act binary is on PATH; lci does not use it"))
    if platform.machine() in ("arm64", "aarch64"):
        checks.append(
            Check(
                "arch",
                True,
                False,
                'arm64 host; if images fail to run, set container_architecture = "linux/amd64" in the config',
            )
        )
    return checks


def format_check(check: Check) -> str:
    level = "ok" if check.ok else ("fail" if check.blocking else "warn")
    return f"[{level}] {check.name}: {check.detail}"


def has_blocking_failure(checks: list[Check]) -> bool:
    return any(c.blocking and not c.ok for c in checks)
