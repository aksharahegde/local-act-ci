import re
from dataclasses import dataclass

_SEPARATOR = re.compile(r"\s{2,}")


@dataclass(frozen=True)
class WorkflowJob:
    stage: int
    job_id: str
    job_name: str
    workflow_name: str
    workflow_file: str
    events: list[str]


def parse_act_list(text: str) -> list[WorkflowJob]:
    jobs: list[WorkflowJob] = []
    in_table = False
    for line in text.splitlines():
        columns = _SEPARATOR.split(line.strip())
        if not in_table:
            in_table = columns[0] == "Stage" and len(columns) >= 5
            continue
        if len(columns) < 5 or not columns[0].isdigit():
            continue
        events = columns[5].split(",") if len(columns) > 5 else []
        jobs.append(
            WorkflowJob(
                stage=int(columns[0]),
                job_id=columns[1],
                job_name=columns[2],
                workflow_name=columns[3],
                workflow_file=columns[4],
                events=[event.strip() for event in events if event.strip()],
            )
        )
    return jobs
