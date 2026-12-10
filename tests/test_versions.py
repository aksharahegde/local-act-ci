import re
from pathlib import Path

import pytest

from local_ci_act import config
from local_ci_act.docker import build_image
from local_ci_act.versions import Versions, image_tag, load_versions

DIGEST = re.compile(r"^sha256:[0-9a-f]{64}$")
HEX64 = re.compile(r"^[0-9a-f]{64}$")


def test_versions_file_complete() -> None:
    v = load_versions()
    assert v.act_version and re.match(r"^[0-9]+\.[0-9]+\.[0-9]+$", v.act_version)
    assert DIGEST.match(v.alpine_digest)
    assert HEX64.match(v.act_sha256_amd64) and HEX64.match(v.act_sha256_arm64)
    assert re.match(r"^catthehacker/ubuntu:act-latest@sha256:[0-9a-f]{64}$", v.ubuntu_runner_image)


def test_config_defaults_follow_versions() -> None:
    v = load_versions()
    assert config.DEFAULT_IMAGE == image_tag(v) == f"local-ci-act:{v.act_version}"
    assert config.DEFAULT_UBUNTU_IMAGE == v.ubuntu_runner_image


def test_dockerfile_ships_with_package() -> None:
    dockerfile = Path(__import__("local_ci_act").__file__).parent / "image" / "Dockerfile"
    assert "ARG ALPINE_DIGEST" in dockerfile.read_text(encoding="utf-8")


def test_build_image_passes_pins() -> None:
    v = load_versions()
    calls: list[list[str]] = []

    def fake(argv: list[str]) -> "object":
        calls.append(argv)
        return type("R", (), {"returncode": 0, "stdout": "", "stderr": ""})()

    assert build_image(v, fake) == 0  # type: ignore[arg-type]
    argv = calls[0]
    assert argv[:2] == ["docker", "build"]
    assert argv[argv.index("-t") + 1] == image_tag(v)
    args = {argv[i + 1] for i, a in enumerate(argv) if a == "--build-arg"}
    assert args == {
        f"ALPINE_DIGEST={v.alpine_digest}",
        f"ACT_VERSION={v.act_version}",
        f"ACT_SHA256_AMD64={v.act_sha256_amd64}",
        f"ACT_SHA256_ARM64={v.act_sha256_arm64}",
    }
    assert (Path(argv[-1]) / "Dockerfile").is_file()


def test_build_image_returns_failure_code() -> None:
    def fake(argv: list[str]) -> "object":
        return type("R", (), {"returncode": 7, "stdout": "", "stderr": ""})()

    assert build_image(load_versions(), fake) == 7  # type: ignore[arg-type]


@pytest.mark.parametrize("bad", ["", "act_version = 1\n", 'act_version = "1.0.0"\n'])
def test_parse_versions_rejects_bad_shape(bad: str) -> None:
    from local_ci_act.versions import parse_versions

    with pytest.raises(ValueError):
        parse_versions(bad)


def test_versions_is_frozen() -> None:
    v = load_versions()
    assert isinstance(v, Versions)
    with pytest.raises(AttributeError):
        v.act_version = "x"  # type: ignore[misc]
