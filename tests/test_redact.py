import os
from pathlib import Path

import pytest

from local_ci_act.redact import has_masked_secret, load_secret_values, mask_secret_args, redact


def test_redact_masks_secret_values() -> None:
    assert redact("token=abcd1234 and abcd", ["abcd1234", "abcd"]) == "token=*** and ***"


def test_short_values_not_masked() -> None:
    assert redact("a b abc", ["a", "abc"]) == "a b abc"


def test_load_secret_values_parses_and_orders(tmp_path: Path) -> None:
    (tmp_path / ".secrets").write_text(
        "# comment\nTOKEN='longer-secret'\nPASS=\"abcd\"\nTINY=xy\nnoequals\nEMPTY=\n", encoding="utf-8"
    )
    assert load_secret_values(tmp_path) == ["longer-secret", "abcd"]


def test_missing_secrets_file_returns_empty(tmp_path: Path) -> None:
    assert load_secret_values(tmp_path) == []


def test_only_secrets_file_is_read(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for name in (".secrets", ".env", ".vars"):
        (tmp_path / name).write_text("KEY=value-1234\n", encoding="utf-8")
    opened: list[str] = []
    real_open = os.open

    def recording_open(file, *args, **kwargs):  # type: ignore[no-untyped-def]
        opened.append(Path(file).name)
        return real_open(file, *args, **kwargs)

    monkeypatch.setattr(os, "open", recording_open)
    assert load_secret_values(tmp_path) == ["value-1234"]
    assert opened == [".secrets"]


@pytest.mark.parametrize(
    ("args", "expected"),
    [
        (["push", "-s", "GITHUB_TOKEN=ghp_abc123"], ["push", "-s", "GITHUB_TOKEN=***"]),
        (["--secret", "A=xyz1"], ["--secret", "A=***"]),
        (["--secret=A=xyz1"], ["--secret=A=***"]),
        (["-sA=xyz1"], ["-sA=***"]),
        (["-vsA=xyz1"], ["-vsA=***"]),
        (["-s=A=x"], ["-s=A=***"]),
        (["-vs=A=x"], ["-vs=A=***"]),
        (["-sclass=a=b"], ["-sclass=***"]),
        (["-saccess=Zm9vYmFy=="], ["-saccess=***"]),
        (["-sA=l1\nl2"], ["-sA=***"]),
        (["--secret=NAME"], ["--secret=NAME"]),
        (["--secret=NAME="], ["--secret=NAME="]),
        (["-vs", "A=xyz1"], ["-vs", "A=***"]),
        (["-s", "TOKEN=a=b"], ["-s", "TOKEN=***"]),
        (["-s", "NAME"], ["-s", "NAME"]),
        (["-s", "NAME="], ["-s", "NAME="]),
        (["push", "-s"], ["push", "-s"]),
        (
            ["--var", "A=1", "--env", "B=2", "-W", "ci.yml"],
            ["--var", "A=1", "--env", "B=2", "-W", "ci.yml"],
        ),
    ],
)
def test_mask_secret_args(args: list[str], expected: list[str]) -> None:
    original = list(args)
    assert mask_secret_args(args) == expected
    assert args == original


def test_mask_secret_args_is_idempotent() -> None:
    once = mask_secret_args(["-s", "A=xyz1", "--secret=B=q"])
    assert mask_secret_args(once) == once


def test_has_masked_secret() -> None:
    assert has_masked_secret(["-s", "A=***"])
    assert has_masked_secret(["-s", "A=xyz1"])
    assert has_masked_secret(["--secret=A=***"])
    assert not has_masked_secret(["-s", "A"])
    assert not has_masked_secret(["--env", "A=***"])
    assert not has_masked_secret(["push"])


@pytest.mark.parametrize(
    "args",
    [
        ["push", "-s", "GITHUB_TOKEN=ghp_abc123"],
        ["--secret", "A=xyz1"],
        ["--secret=A=xyz1"],
        ["-sA=xyz1"],
        ["-vsA=xyz1"],
        ["-s=A=x"],
        ["-vs=A=x"],
        ["-sclass=a=b"],
        ["-saccess=Zm9vYmFy=="],
        ["-sA=l1\nl2"],
        ["-vs", "A=xyz1"],
        ["-s", "TOKEN=a=b"],
        ["-s", "NAME"],
        ["-s", "NAME="],
        ["--secret=NAME="],
        ["push", "-s"],
        ["--env", "A=***"],
    ],
)
def test_masking_preserves_detection_and_is_idempotent(args: list[str]) -> None:
    masked = mask_secret_args(args)
    assert has_masked_secret(masked) == has_masked_secret(args)
    assert mask_secret_args(masked) == masked


def test_secrets_formats(tmp_path: Path) -> None:
    (tmp_path / ".secrets").write_text(
        "A=plain-value # comment\n"
        "B: yaml-value\n"
        "export C=exported-value\n"
        'D="quoted # hash" # trailing\n'
        "E='single-quoted'\n"
        "not a secret line\n",
        encoding="utf-8",
    )
    assert set(load_secret_values(tmp_path)) >= {
        "plain-value", "yaml-value", "exported-value", "quoted # hash", "single-quoted",
    }  # fmt: skip


def test_secrets_special_files_are_ignored(tmp_path: Path) -> None:
    (tmp_path / ".secrets").symlink_to("/dev/zero")
    assert load_secret_values(tmp_path) == []
    (tmp_path / ".secrets").unlink()
    os.mkfifo(tmp_path / ".secrets")
    assert load_secret_values(tmp_path) == []


def test_secrets_symlink_to_regular_file_is_read(tmp_path: Path) -> None:
    (tmp_path / "real").write_text("K=linked-value\n", encoding="utf-8")
    (tmp_path / ".secrets").symlink_to(tmp_path / "real")
    assert load_secret_values(tmp_path) == ["linked-value"]


def test_secrets_read_is_capped(tmp_path: Path) -> None:
    from local_ci_act import redact as redact_module

    (tmp_path / ".secrets").write_text(
        "A=first-value\n" + "#" * (redact_module.MAX_SECRETS_BYTES + 10) + "\nB=late-value\n"
    )
    assert load_secret_values(tmp_path) == ["first-value"]


def test_secrets_dotenv_edge_cases_are_all_redacted(tmp_path: Path) -> None:
    (tmp_path / ".secrets").write_text(
        'PEM="-----BEGIN KEY-----\nline-one-AAAA\nline-two-BBBB\n-----END KEY-----"\n'
        'ESC="ab\\"cd1234"\n'
        'NL="abcd\\nefgh"\n'
        "TAB=tabbed-value\t# comment\n"
        "MULTI=a #b # c\n"
        "1DIGIT=digit-key-value\n",
        encoding="utf-8",
    )
    values = load_secret_values(tmp_path)
    log = 'line-one-AAAA line-two-BBBB ab"cd1234 abcd\nefgh tabbed-value a #b digit-key-value'
    masked = redact(log, values)
    for leaked in ("line-one-AAAA", "line-two-BBBB", "cd1234", "efgh", "tabbed-value", "a #b", "digit-key-value"):
        assert leaked not in masked, leaked
