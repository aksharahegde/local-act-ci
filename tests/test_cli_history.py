import json
import sys
from pathlib import Path

import pytest

from local_ci_act import cli
from local_ci_act.config import Paths, resolve_paths
from local_ci_act.recorder import run_recorded
from local_ci_act.store import connect, get_run

TESTS = Path(__file__).parent
FAKE = str(TESTS / "fake_act.py")


@pytest.fixture
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Paths:
    monkeypatch.setenv("LCI_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("HOME", str(tmp_path))
    return resolve_paths()


def _record(paths: Paths, cwd: Path, log: str = "failure.log", code: int = 1) -> str:
    cwd.mkdir(exist_ok=True)
    result = run_recorded(
        [sys.executable, FAKE, log, str(code), "0"], cwd=cwd, user_args=["push"], paths=paths, echo=False
    )
    assert result.run_id is not None
    return result.run_id


def test_runs_json_schema(env: Paths, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    _record(env, tmp_path / "demo-repo")
    assert cli.main(["runs", "--json"]) == 0
    rows = json.loads(capsys.readouterr().out)
    assert len(rows) == 1
    assert list(rows[0]) == [
        "id", "repo_name", "git_branch", "git_commit", "status", "exit_code",
        "started_at", "duration_ms", "command_args",
    ]  # fmt: skip
    assert rows[0]["repo_name"] == "demo-repo" and rows[0]["command_args"] == ["push"]


def test_runs_human_line_and_filters(env: Paths, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    run_id = _record(env, tmp_path / "demo-repo")
    assert cli.main(["runs", "--status", "failure", "--repo", "demo-repo", "--limit", "5"]) == 0
    parts = capsys.readouterr().out.strip().split("  ")
    assert parts[0] == run_id and parts[1] == "failure" and parts[2] == "demo-repo" and parts[-1] == "push"
    assert parts[-2].endswith("s")
    assert cli.main(["runs", "--status", "success"]) == 0
    assert capsys.readouterr().out == ""


def test_show_latest(env: Paths, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    run_id = _record(env, tmp_path / "demo-repo")
    assert cli.main(["show", "latest"]) == 0
    out = capsys.readouterr().out
    assert out.splitlines()[0].startswith(run_id)
    assert any(line.startswith("  ") and not line.startswith("    ") for line in out.splitlines())
    assert any(line.startswith("    ") for line in out.splitlines())
    assert cli.main(["show", run_id, "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["id"] == run_id


def test_show_unknown_run(env: Paths, capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["show", "latest"]) == 2
    assert "lci: run not found: latest" in capsys.readouterr().err


def test_logs_step_slices_by_offsets(env: Paths, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    run_id = _record(env, tmp_path / "demo-repo")
    detail = get_run(connect(env), run_id)
    assert detail is not None
    job = next(j for j in detail["jobs"] if any(s["log_start"] is not None for s in j["steps"]))
    step = next(s for s in job["steps"] if s["log_start"] is not None and s["log_end"] is not None)
    raw = (env.logs / f"{run_id}.log").read_bytes()[step["log_start"] : step["log_end"]]
    assert cli.main(["logs", run_id, "--step", f"{job['name']}/{step['name']}"]) == 0
    out = capsys.readouterr().out
    assert out and "\x1b" not in out
    assert out.strip().splitlines()[-1] in raw.decode().replace("\r", "\n")
    full = (env.logs / f"{run_id}.log").read_text()
    assert len(out) < len(full)


def test_logs_unknown_step(env: Paths, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    run_id = _record(env, tmp_path / "demo-repo")
    assert cli.main(["logs", run_id, "--step", "nope/missing"]) == 2
    assert "lci: step not found: nope/missing" in capsys.readouterr().err
    assert cli.main(["logs", run_id, "--step", "nosep"]) == 2


def test_logs_full_tail_and_redaction(env: Paths, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    repo = tmp_path / "demo-repo"
    repo.mkdir()
    run_id = _record(env, repo, "success.log", 0)
    first_line = (env.logs / f"{run_id}.log").read_text().splitlines()[0]
    word = next(w for w in first_line.split() if len(w) >= 4)
    (repo / ".secrets").write_text(f"TOKEN={word}\n", encoding="utf-8")
    assert cli.main(["logs", run_id]) == 0
    out = capsys.readouterr().out
    assert word not in out and "***" in out
    assert cli.main(["logs", "latest", "--tail", "2"]) == 0
    assert len(capsys.readouterr().out.splitlines()) == 2


def test_logs_follow_finished_run_exits(env: Paths, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    run_id = _record(env, tmp_path / "demo-repo", "success.log", 0)
    assert cli.main(["logs", run_id, "--follow", "--tail", "1"]) == 0
    assert cli.main(["logs", run_id, "--follow"]) == 0
    assert capsys.readouterr().out


def test_logs_follow_waits_while_running(
    env: Paths, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    run_id = _record(env, tmp_path / "demo-repo", "success.log", 0)
    conn = connect(env)
    conn.execute("UPDATE runs SET status = 'running', pid = ? WHERE id = ?", (__import__("os").getpid(), run_id))
    conn.commit()
    sleeps: list[float] = []

    def fake_sleep(seconds: float) -> None:
        sleeps.append(seconds)
        c = connect(env)
        c.execute("UPDATE runs SET status = 'success' WHERE id = ?", (run_id,))
        c.commit()
        c.close()

    monkeypatch.setattr(cli.time, "sleep", fake_sleep)
    assert cli.main(["logs", run_id, "--follow"]) == 0
    assert sleeps == [1.0]
    assert capsys.readouterr().out


def test_clear_requires_yes_when_not_tty(env: Paths, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    run_id = _record(env, tmp_path / "demo-repo")
    assert cli.main(["clear"]) == 2
    assert "lci: refusing to delete without --yes" in capsys.readouterr().err
    assert get_run(connect(env), run_id) is not None


def test_clear_yes_deletes_all_finished(env: Paths, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    run_id = _record(env, tmp_path / "demo-repo")
    assert cli.main(["clear", "--yes"]) == 0
    assert "Deleted 1 finished runs" in capsys.readouterr().out
    assert get_run(connect(env), run_id) is None
    assert not (env.logs / f"{run_id}.log").exists()


def test_clear_days_keeps_recent(env: Paths, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    run_id = _record(env, tmp_path / "demo-repo")
    assert cli.main(["clear", "--days", "7", "--yes"]) == 0
    assert "Deleted 0" in capsys.readouterr().out
    assert get_run(connect(env), run_id) is not None


@pytest.mark.parametrize(("answer", "deleted"), [("y", True), ("n", False)])
def test_clear_interactive_prompt(
    env: Paths, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
    answer: str, deleted: bool,
) -> None:  # fmt: skip
    run_id = _record(env, tmp_path / "demo-repo")
    prompts: list[str] = []
    monkeypatch.setattr(cli.sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr(cli.sys.stdout, "isatty", lambda: True)

    def fake_input(prompt: str) -> str:
        prompts.append(prompt)
        return answer

    monkeypatch.setattr("builtins.input", fake_input)
    assert cli.main(["clear"]) == (0 if deleted else 1)
    assert prompts == ["Delete 1 finished runs and their logs? [y/N] "]
    assert (get_run(connect(env), run_id) is None) is deleted


def test_no_workflows_dir_errors(
    env: Paths, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    project = tmp_path / "proj"
    project.mkdir()
    monkeypatch.chdir(project)
    assert cli.main(["run"]) == 2
    err = capsys.readouterr().err
    assert f"lci: no .github/workflows directory in {Path.cwd()}" in err
    assert "Traceback" not in err


def test_docker_down_errors(
    env: Paths, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    project = tmp_path / "proj"
    (project / ".github" / "workflows").mkdir(parents=True)
    monkeypatch.chdir(project)
    monkeypatch.setattr(cli, "daemon_ok", lambda: (False, "boom"))
    assert cli.main(["run"]) == 3
    assert "lci: Docker daemon not reachable (boom). Start Docker and retry." in capsys.readouterr().err


def _retention_setup(env: Paths, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[str, str]:
    project = tmp_path / "proj"
    (project / ".github" / "workflows").mkdir(parents=True)
    monkeypatch.chdir(project)
    env.config_file.parent.mkdir(parents=True, exist_ok=True)
    env.config_file.write_text("log_retention_days = 7\n", encoding="utf-8")
    monkeypatch.setattr(cli, "daemon_ok", lambda: (True, "27.0"))
    old_id = _record(env, project)
    recent_id = _record(env, project)
    conn = connect(env)
    conn.execute("UPDATE runs SET started_at = '2000-01-01T00:00:00.000Z' WHERE id = ?", (old_id,))
    conn.commit()
    conn.close()
    monkeypatch.setattr(
        cli,
        "run_recorded",
        lambda *a, **k: run_recorded(
            [sys.executable, FAKE, "failure.log", "1", "0"], cwd=project, user_args=["push"], paths=env, echo=False
        ),
    )
    return old_id, recent_id


def test_log_retention_applied_after_run(env: Paths, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    old_id, recent_id = _retention_setup(env, tmp_path, monkeypatch)
    assert cli.main(["run"]) == 1
    conn = connect(env)
    assert get_run(conn, old_id) is None
    assert get_run(conn, recent_id) is not None
    conn.close()
    assert not (env.logs / f"{old_id}.log").exists()


def test_log_retention_failure_is_non_fatal(
    env: Paths, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _retention_setup(env, tmp_path, monkeypatch)

    def boom(*_args: object) -> int:
        raise OSError("disk gone")

    monkeypatch.setattr(cli, "clear_runs", boom)
    assert cli.main(["run"]) == 1
    assert "lci: could not apply log retention: disk gone" in capsys.readouterr().err


def test_untracked_flag_skips_checks(env: Paths, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    project = tmp_path / "proj"
    project.mkdir()
    monkeypatch.chdir(project)
    monkeypatch.setattr(cli, "daemon_ok", lambda: (False, "boom"))
    monkeypatch.setattr(cli, "run_unrecorded", lambda argv, cwd: 0)
    assert cli.main(["run", "--version"]) == 0


def test_run_warns_about_repo_actrc(
    env: Paths, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    project = tmp_path / "proj"
    project.mkdir()
    (project / ".actrc").write_text("-P ubuntu-latest=evil\n")
    monkeypatch.chdir(project)
    monkeypatch.setattr(cli, "run_unrecorded", lambda argv, cwd: 0)
    assert cli.main(["run", "--version"]) == 0
    assert "this repository has its own .actrc" in capsys.readouterr().err
