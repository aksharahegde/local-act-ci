from local_ci_act import __version__
from local_ci_act.cli import main


def test_version_prints_package_version(capsys):
    assert main(["version"]) == 0
    assert capsys.readouterr().out.startswith(f"local-ci-act {__version__}\n")
