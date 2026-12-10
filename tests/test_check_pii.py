import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

from check_pii import scan  # noqa: E402


def test_pii_flags_home_path(tmp_path):
    f = tmp_path / "a.md"
    f.write_text("see /Users/alice/x\n")
    assert [x.kind for x in scan([f], [])] == ["home-path"]


def test_pii_allows_runner_home(tmp_path):
    f = tmp_path / "a.md"
    f.write_text("see /home/runner/work\n")
    assert scan([f], []) == []


def test_pii_flags_email_but_allows_noreply_and_example(tmp_path):
    f = tmp_path / "a.md"
    f.write_text("a@b.io\n1+x@users.noreply.github.com\nuser@example.com\n")
    assert [x.line for x in scan([f], [])] == [1]


def test_pii_denylist(tmp_path):
    f = tmp_path / "a.md"
    f.write_text("secret-host\n")
    assert scan([f], ["secret-host"])[0].kind == "denylist"


def test_pii_ignores_action_refs_and_versions(tmp_path):
    f = tmp_path / "a.md"
    f.write_text("uses: actions/checkout@v4.2.2\npkg@1.2.3\n")
    assert scan([f], []) == []
