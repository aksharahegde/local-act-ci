from pathlib import Path

import pytest

from local_ci_act.config import (
    DEFAULT_IMAGE,
    DEFAULT_UBUNTU_IMAGE,
    ConfigError,
    default_config_toml,
    load_config,
    resolve_paths,
)


def test_paths_respect_lci_home(tmp_path: Path) -> None:
    p = resolve_paths({"LCI_HOME": str(tmp_path)}, home=Path("/h"))
    assert p.db == tmp_path / "runs.db" and p.logs == tmp_path / "logs"
    assert p.pid_file == tmp_path / "server.pid"
    assert p.port_file == tmp_path / "server.port"
    assert p.token_file == tmp_path / "server.token"
    assert p.server_log == tmp_path / "server.log"


def test_paths_xdg_defaults() -> None:
    p = resolve_paths({}, home=Path("/h"))
    assert p.data == Path("/h/.local/share/local-ci-act")
    assert p.config_file == Path("/h/.config/local-ci-act/config.toml")


def test_paths_xdg_env(tmp_path: Path) -> None:
    env = {"XDG_DATA_HOME": str(tmp_path / "d"), "XDG_CONFIG_HOME": str(tmp_path / "c")}
    p = resolve_paths(env, home=Path("/h"))
    assert p.data == tmp_path / "d" / "local-ci-act"
    assert p.config_file == tmp_path / "c" / "local-ci-act" / "config.toml"


def test_missing_config_gives_defaults(tmp_path: Path) -> None:
    cfg, warn = load_config(tmp_path / "none.toml")
    assert cfg.reuse is True and cfg.ui_port == 4173 and cfg.record is True and warn == []


def test_valid_config_overrides(tmp_path: Path) -> None:
    f = tmp_path / "c.toml"
    f.write_text('image = "img:1"\nplatforms = { "ubuntu-latest" = "ubuntu:pinned" }\n')
    cfg, warn = load_config(f)
    assert cfg.image == "img:1" and cfg.platforms == {"ubuntu-latest": "ubuntu:pinned"} and warn == []
    f.write_text('ui_port = 5000\nrecord = false\nlog_retention_days = 7\ncontainer_architecture = "linux/amd64"\n')
    cfg, _ = load_config(f)
    assert (cfg.ui_port, cfg.record, cfg.log_retention_days, cfg.container_architecture) == (
        5000,
        False,
        7,
        "linux/amd64",
    )


def test_unknown_key_warns_wrong_type_errors(tmp_path: Path) -> None:
    f = tmp_path / "c.toml"
    f.write_text("foo = 1\n")
    assert load_config(f)[1] == ["unknown config key: foo"]
    f.write_text('ui_port = "x"\n')
    with pytest.raises(ConfigError, match="ui_port must be an integer"):
        load_config(f)


def test_bool_is_not_integer(tmp_path: Path) -> None:
    f = tmp_path / "c.toml"
    f.write_text("ui_port = true\n")
    with pytest.raises(ConfigError, match="ui_port must be an integer"):
        load_config(f)


def test_port_range_and_platforms_type(tmp_path: Path) -> None:
    f = tmp_path / "c.toml"
    f.write_text("ui_port = 70000\n")
    with pytest.raises(ConfigError):
        load_config(f)
    f.write_text("ui_port = 80\n")
    with pytest.raises(ConfigError):
        load_config(f)
    f.write_text("log_retention_days = -1\n")
    with pytest.raises(ConfigError):
        load_config(f)
    f.write_text('platforms = { "ubuntu-latest" = 3 }\n')
    with pytest.raises(ConfigError):
        load_config(f)


def test_invalid_toml_raises_config_error(tmp_path: Path) -> None:
    f = tmp_path / "c.toml"
    f.write_text("ui_port = = 1\n")
    with pytest.raises(ConfigError, match="invalid TOML"):
        load_config(f)


def test_default_config_file_round_trips_to_defaults(tmp_path: Path) -> None:
    f = tmp_path / "c.toml"
    f.write_text(default_config_toml(DEFAULT_IMAGE, DEFAULT_UBUNTU_IMAGE))
    assert f.read_text().startswith("# Uncomment a key to override the packaged default.\n")
    assert f'# image = "{DEFAULT_IMAGE}"' in f.read_text()
    cfg, warn = load_config(f)
    base, _ = load_config(tmp_path / "none.toml")
    assert cfg == base and warn == []
