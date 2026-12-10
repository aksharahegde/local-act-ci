from pathlib import Path

from local_ci_act.actlist import WorkflowJob, parse_act_list

FIXTURE = Path(__file__).parent / "fixtures" / "act_list.txt"


def test_parse_act_list_fixture() -> None:
    jobs = parse_act_list(FIXTURE.read_text(encoding="utf-8"))
    assert jobs[0] == WorkflowJob(0, "lint", "lint", "CI", "ci.yml", ["push", "pull_request"])
    assert jobs[1].job_name == "Unit tests"
    assert jobs[2] == WorkflowJob(1, "deploy", "deploy", "Release", "release.yml", ["workflow_dispatch"])
    assert len(jobs) == 3


def test_parse_act_list_empty_or_no_header() -> None:
    assert parse_act_list("") == []
    assert parse_act_list("INFO something\n") == []
