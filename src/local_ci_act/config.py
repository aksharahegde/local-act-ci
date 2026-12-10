import json
import os
import sys
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from local_ci_act.versions import image_tag, load_versions

APP_DIR = "local-ci-act"
_VERSIONS = load_versions()
DEFAULT_IMAGE = image_tag(_VERSIONS)
DEFAULT_UBUNTU_IMAGE = _VERSIONS.ubuntu_runner_image


class ConfigError(ValueError):
    pass


class DataDirError(PermissionError):
    pass


@dataclass(frozen=True)
class Paths:
    data: Path
    logs: Path
    db: Path
    pid_file: Path
    port_file: Path
    token_file: Path
    server_log: Path
    config_file: Path


@dataclass(frozen=True)
class Config:
    image: str
    platforms: dict[str, str]
    reuse: bool
    container_architecture: str
    mount_actrc: bool
    record: bool
    ui_port: int
    log_retention_days: int


def resolve_paths(env: Mapping[str, str] | None = None, home: Path | None = None) -> Paths:
    env = os.environ if env is None else env
    home = Path.home() if home is None else home
    if env.get("LCI_HOME"):
        data = Path(env["LCI_HOME"])
    else:
        data = Path(env.get("XDG_DATA_HOME") or home / ".local" / "share") / APP_DIR
    config_home = Path(env.get("XDG_CONFIG_HOME") or home / ".config")
    return Paths(
        data=data,
        logs=data / "logs",
        db=data / "runs.db",
        pid_file=data / "server.pid",
        port_file=data / "server.port",
        token_file=data / "server.token",
        server_log=data / "server.log",
        config_file=config_home / APP_DIR / "config.toml",
    )


_warned: set[Path] = set()


def ensure_data_dir(paths: Paths) -> None:
    dirs = (paths.data, paths.logs)
    for d in dirs:
        try:
            d.mkdir(mode=0o700, parents=True, exist_ok=True)
        except FileExistsError as exc:
            raise DataDirError(f"{d} exists but is not a directory; set LCI_HOME to a directory you own") from exc
    for d in dirs:
        # Another user owning the directory could swap the database, pid, port or token files.
        if d.lstat().st_uid != os.getuid() or d.is_symlink() and d.stat().st_uid != os.getuid():
            raise DataDirError(f"{d} is not owned by the current user; set LCI_HOME to a directory you own")
        try:
            os.chmod(d, 0o700)
        except OSError as exc:
            if d not in _warned:
                _warned.add(d)
                print(f"warning: could not restrict permissions on {d}: {exc}", file=sys.stderr)


def _defaults() -> Config:
    return Config(
        image=DEFAULT_IMAGE,
        platforms={"ubuntu-latest": DEFAULT_UBUNTU_IMAGE},
        reuse=True,
        container_architecture="",
        mount_actrc=True,
        record=True,
        ui_port=4173,
        log_retention_days=0,
    )


def _string(key: str, value: object) -> str:
    if not isinstance(value, str):
        raise ConfigError(f"{key} must be a string")
    return value


def _boolean(key: str, value: object) -> bool:
    if not isinstance(value, bool):
        raise ConfigError(f"{key} must be a boolean")
    return value


def _integer(key: str, value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ConfigError(f"{key} must be an integer")
    return value


def _platforms(value: object) -> dict[str, str]:
    if not isinstance(value, dict):
        raise ConfigError("platforms must be a table of strings")
    result: dict[str, str] = {}
    for label, image in value.items():
        if not isinstance(image, str):
            raise ConfigError("platforms must be a table of strings")
        result[str(label)] = image
    return result


def _port(value: object) -> int:
    port = _integer("ui_port", value)
    if not 1024 <= port <= 65535:
        raise ConfigError("ui_port must be between 1024 and 65535")
    return port


def _retention(value: object) -> int:
    days = _integer("log_retention_days", value)
    if days < 0:
        raise ConfigError("log_retention_days must be >= 0")
    return days


def load_config(path: Path) -> tuple[Config, list[str]]:
    base = _defaults()
    if not path.exists():
        return base, []
    try:
        raw = tomllib.loads(path.read_text(encoding="utf-8"))
    except (tomllib.TOMLDecodeError, UnicodeDecodeError) as exc:
        raise ConfigError(f"invalid TOML in {path.name}: {exc}") from exc
    values: dict[str, object] = {
        "image": base.image,
        "platforms": base.platforms,
        "reuse": base.reuse,
        "container_architecture": base.container_architecture,
        "mount_actrc": base.mount_actrc,
        "record": base.record,
        "ui_port": base.ui_port,
        "log_retention_days": base.log_retention_days,
    }
    warnings: list[str] = []
    for key, value in raw.items():
        if key not in values:
            warnings.append(f"unknown config key: {key}")
            continue
        if key == "image" or key == "container_architecture":
            values[key] = _string(key, value)
        elif key == "platforms":
            values[key] = _platforms(value)
        elif key in ("reuse", "mount_actrc", "record"):
            values[key] = _boolean(key, value)
        elif key == "ui_port":
            values[key] = _port(value)
        else:
            values[key] = _retention(value)
    return (
        Config(
            image=str(values["image"]),
            platforms=dict(_platforms(values["platforms"])),
            reuse=bool(values["reuse"]),
            container_architecture=str(values["container_architecture"]),
            mount_actrc=bool(values["mount_actrc"]),
            record=bool(values["record"]),
            ui_port=_port(values["ui_port"]),
            log_retention_days=_retention(values["log_retention_days"]),
        ),
        warnings,
    )


def default_config_toml(image: str, ubuntu_image: str) -> str:
    return (
        "# Uncomment a key to override the packaged default.\n"
        f"# image = {json.dumps(image)}\n"
        f'# platforms = {{ "ubuntu-latest" = {json.dumps(ubuntu_image)} }}\n'
        "# reuse = true\n"
        '# container_architecture = ""\n'
        "# mount_actrc = true\n"
        "# record = true\n"
        "# ui_port = 4173\n"
        "# log_retention_days = 0\n"
    )
