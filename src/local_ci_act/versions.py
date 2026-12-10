import re
import tomllib
from dataclasses import dataclass
from importlib import resources

_DIGEST = re.compile(r"^sha256:[0-9a-f]{64}$")
_HEX64 = re.compile(r"^[0-9a-f]{64}$")
_ACT_VERSION = re.compile(r"^[0-9]+\.[0-9]+\.[0-9]+$")
_UBUNTU_IMAGE = re.compile(r"^[^@\s]+@sha256:[0-9a-f]{64}$")


@dataclass(frozen=True)
class Versions:
    act_version: str
    alpine_digest: str
    act_sha256_amd64: str
    act_sha256_arm64: str
    ubuntu_runner_image: str


def _field(raw: dict[str, object], key: str, pattern: re.Pattern[str]) -> str:
    value = raw.get(key)
    if not isinstance(value, str) or not pattern.match(value):
        raise ValueError(f"versions.toml: {key} is missing or malformed")
    return value


def parse_versions(text: str) -> Versions:
    try:
        raw: dict[str, object] = tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        raise ValueError(f"versions.toml: invalid TOML: {exc}") from exc
    sums = raw.get("act_sha256")
    if not isinstance(sums, dict):
        raise ValueError("versions.toml: act_sha256 table is missing")
    return Versions(
        act_version=_field(raw, "act_version", _ACT_VERSION),
        alpine_digest=_field(raw, "alpine_digest", _DIGEST),
        act_sha256_amd64=_field(sums, "amd64", _HEX64),
        act_sha256_arm64=_field(sums, "arm64", _HEX64),
        ubuntu_runner_image=_field(raw, "ubuntu_runner_image", _UBUNTU_IMAGE),
    )


def load_versions() -> Versions:
    text = (resources.files("local_ci_act") / "image" / "versions.toml").read_text(encoding="utf-8")
    return parse_versions(text)


def image_tag(versions: Versions) -> str:
    return f"local-ci-act:{versions.act_version}"
