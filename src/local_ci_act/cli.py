import argparse
import json
import os
import sqlite3
import subprocess
import sys
import time
from collections.abc import Callable, Sequence
from dataclasses import asdict
from pathlib import Path

from local_ci_act import __version__, mcp_server
from local_ci_act.actlist import parse_act_list
from local_ci_act.agents import AGENT_NAMES, AgentFile, AgentName, apply, render
from local_ci_act.config import (
    DEFAULT_IMAGE,
    DEFAULT_UBUNTU_IMAGE,
    Config,
    ConfigError,
    DataDirError,
    Paths,
    default_config_toml,
    load_config,
    resolve_paths,
)
from local_ci_act.docker import (
    build_act_argv,
    build_image,
    daemon_ok,
    default_runner,
    has_repo_actrc,
    image_id,
    image_present,
    is_tracked,
)
from local_ci_act.doctor import format_check, has_blocking_failure, run_checks
from local_ci_act.logs import read_chunk, step_section, tail_lines
from local_ci_act.recorder import run_recorded, run_unrecorded
from local_ci_act.redact import load_secret_values, redact
from local_ci_act.server import serve
from local_ci_act.store import (
    RunDetail,
    RunRow,
    clear_runs,
    connect,
    count_clearable,
    get_run,
    list_runs,
    reconcile,
    resolve_run_id,
)
from local_ci_act.ui import UiStartError, start_ui, stop_ui
from local_ci_act.versions import image_tag, load_versions

USAGE_ERROR = 2
DAEMON_ERROR = 3
FOLLOW_POLL_SECONDS = 1.0


def _cmd_version(_args: argparse.Namespace) -> int:
    versions = load_versions()
    tag = image_tag(versions)
    print(f"local-ci-act {__version__}")
    print(f"act {versions.act_version}")
    print(f"image {tag} {image_id(tag, default_runner) or 'not built'}")
    return 0


def _cmd_doctor(args: argparse.Namespace) -> int:
    paths = resolve_paths()
    cfg = _load(paths)
    if cfg is None:
        return USAGE_ERROR
    checks = run_checks(paths, cfg, default_runner)
    if args.json:
        print(json.dumps([asdict(check) for check in checks], indent=2))
    else:
        for check in checks:
            print(format_check(check))
    return 1 if has_blocking_failure(checks) else 0


def _write_default_config(paths: Paths) -> None:
    if paths.config_file.exists():
        print(f"config exists: {paths.config_file}")
        return
    paths.config_file.parent.mkdir(parents=True, exist_ok=True)
    paths.config_file.write_text(default_config_toml(DEFAULT_IMAGE, DEFAULT_UBUNTU_IMAGE), encoding="utf-8")
    print(f"wrote {paths.config_file}")


def _agent_confirm(prompt: str) -> bool:
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        target = prompt.removeprefix("Overwrite existing lci entry in ").removesuffix("? [y/N] ")
        print(f"skipped {target} (exists; rerun in a terminal to confirm)")
        return False
    try:
        answer = input(prompt)
    except EOFError:
        return False
    return answer.strip().lower() in ("y", "yes")


def _print_agent_plan(files: list[AgentFile]) -> None:
    for item in files:
        label = "command" if item.kind == "command" else f"{item.kind} -> {item.target}"
        print(f"# {label}")
        print(item.content)
        print()


def _setup_agents(selection: str, write: bool) -> int:
    names: list[AgentName] = [name for name in AGENT_NAMES if selection in (name, "all")]
    if not names:
        print(f"lci: unknown agent {selection!r}; use one of {', '.join([*AGENT_NAMES, 'all'])}", file=sys.stderr)
        return USAGE_ERROR
    files = [item for name in names for item in render(name, Path.home(), Path.cwd())]
    if not write:
        _print_agent_plan(files)
        return 0
    for path in apply(files, _agent_confirm):
        print(f"wrote {path}")
    return 0


def _cmd_setup(args: argparse.Namespace) -> int:
    if args.agent is not None:
        return _setup_agents(args.agent, args.write)
    paths = resolve_paths()
    cfg = _load(paths)
    if cfg is None:
        return USAGE_ERROR
    checks = run_checks(paths, cfg, default_runner)
    if has_blocking_failure(checks):
        for check in checks:
            print(format_check(check))
        return 1
    versions = load_versions()
    tag = image_tag(versions)
    if args.rebuild or not image_present(tag, default_runner):
        print(f"building {tag}")
        if build_image(versions) != 0:
            print(f"lci: image build failed for {tag}", file=sys.stderr)
            return 1
    else:
        print(f"image present: {tag}")
    _write_default_config(paths)
    return 0


def _passthrough(args: list[str]) -> list[str]:
    return args[1:] if args[:1] == ["--"] else args


def _load(paths: Paths) -> Config | None:
    try:
        cfg, warnings = load_config(paths.config_file)
    except ConfigError as exc:
        print(f"lci: config error: {exc}", file=sys.stderr)
        return None
    for warning in warnings:
        print(f"lci: {warning}", file=sys.stderr)
    return cfg


def _cmd_run(args: argparse.Namespace) -> int:
    paths = resolve_paths()
    cfg = _load(paths)
    if cfg is None:
        return 2
    user_args = _passthrough(args.args)
    cwd = Path.cwd()
    tty = sys.stdin.isatty() and sys.stdout.isatty()
    tracked = is_tracked(user_args)
    if tracked:
        if not (cwd / ".github" / "workflows").is_dir():
            print(f"lci: no .github/workflows directory in {cwd}", file=sys.stderr)
            return USAGE_ERROR
        ok, detail = daemon_ok()
        if not ok:
            print(f"lci: Docker daemon not reachable ({detail}). Start Docker and retry.", file=sys.stderr)
            return DAEMON_ERROR
    if has_repo_actrc(cwd):
        print(
            "lci: warning: this repository has its own .actrc; act applies the flags in it. Review it first.",
            file=sys.stderr,
        )
    argv = build_act_argv(cfg, cwd, user_args, tty=tty, home=Path.home())
    if not (tracked and cfg.record) or os.environ.get("LCI_NO_RECORD") == "1":
        return run_unrecorded(argv, cwd=cwd)
    result = run_recorded(argv, cwd=cwd, user_args=user_args, paths=paths, run_id=os.environ.get("LCI_RUN_ID") or None)
    if cfg.log_retention_days > 0:
        _apply_retention(paths, cfg.log_retention_days)
    return result.exit_code


def _apply_retention(paths: Paths, days: int) -> None:
    try:
        conn = connect(paths)
        try:
            clear_runs(conn, paths, days)
        finally:
            conn.close()
    except (sqlite3.Error, OSError) as exc:
        print(f"lci: could not apply log retention: {exc}", file=sys.stderr)


def _cmd_list(args: argparse.Namespace) -> int:
    paths = resolve_paths()
    cfg = _load(paths)
    if cfg is None:
        return 2
    argv = build_act_argv(cfg, Path.cwd(), ["-l", *_passthrough(args.args)], tty=False, home=Path.home())
    try:
        result = subprocess.run(argv, capture_output=True, text=True, check=False)
    except OSError as exc:
        print(f"lci: could not start {argv[0]}: {exc}", file=sys.stderr)
        return 127
    if result.stderr:
        sys.stderr.write(result.stderr)
    if result.returncode != 0:
        return result.returncode
    if args.json:
        print(json.dumps([asdict(job) for job in parse_act_list(result.stdout)], indent=2))
    else:
        sys.stdout.write(result.stdout)
    return 0


def _seconds(duration_ms: int | None) -> str:
    return "-" if duration_ms is None else f"{duration_ms / 1000:.1f}s"


def _run_line(run: RunRow) -> str:
    return "  ".join(
        [
            run["id"],
            run["status"],
            run["repo_name"] or "-",
            run["git_branch"] or "-",
            _seconds(run["duration_ms"]),
            " ".join(run["command_args"]),
        ]
    ).rstrip()


def _runs_json(run: RunRow) -> dict[str, object]:
    return {
        "id": run["id"],
        "repo_name": run["repo_name"],
        "git_branch": run["git_branch"],
        "git_commit": run["git_commit"],
        "status": run["status"],
        "exit_code": run["exit_code"],
        "started_at": run["started_at"],
        "duration_ms": run["duration_ms"],
        "command_args": run["command_args"],
    }


def _cmd_runs(args: argparse.Namespace) -> int:
    conn = connect(resolve_paths())
    try:
        reconcile(conn)
        runs = list_runs(conn, repo=args.repo, status=args.status, limit=args.limit)
    finally:
        conn.close()
    if args.json:
        print(json.dumps([_runs_json(run) for run in runs], indent=2))
    else:
        for run in runs:
            print(_run_line(run))
    return 0


def _show_text(run: RunDetail) -> str:
    lines = [_run_line(run)]
    for job in run["jobs"]:
        lines.append(f"  {job['name'] or '-'}  {job['status']}  {_seconds(job['duration_ms'])}")
        for step in job["steps"]:
            lines.append(f"    {step['name'] or '-'}  {step['status']}  {_seconds(step['duration_ms'])}")
    return "\n".join(lines)


def _fetch_run(ref: str) -> tuple[Paths, RunDetail | None]:
    paths = resolve_paths()
    conn = connect(paths)
    try:
        reconcile(conn)
        run_id = resolve_run_id(conn, ref)
        return paths, get_run(conn, run_id) if run_id else None
    finally:
        conn.close()


def _not_found(ref: str) -> int:
    print(f"lci: run not found: {ref}", file=sys.stderr)
    return USAGE_ERROR


def _cmd_show(args: argparse.Namespace) -> int:
    _paths, run = _fetch_run(args.ref)
    if run is None:
        return _not_found(args.ref)
    print(json.dumps(run, indent=2) if args.json else _show_text(run))
    return 0


def _emit(text: str, secrets: list[str]) -> None:
    if text:
        sys.stdout.write(redact(text, secrets))
        sys.stdout.flush()


def _is_running(paths: Paths, run_id: str) -> bool:
    conn = connect(paths)
    try:
        reconcile(conn)
        run = get_run(conn, run_id)
    finally:
        conn.close()
    return run is not None and run["status"] == "running"


def _stream_logs(paths: Paths, run_id: str, offset: int, secrets: list[str], follow: bool) -> None:
    while True:
        running = _is_running(paths, run_id)
        text, offset = read_chunk(paths, run_id, offset, running=running)
        _emit(text, secrets)
        if text:
            continue
        if not (follow and running):
            return
        time.sleep(FOLLOW_POLL_SECONDS)


def _find_step(run: RunDetail, spec: str) -> tuple[int, int | None] | None:
    job_name, _, step_name = spec.partition("/")
    for job in run["jobs"]:
        for step in job["steps"]:
            if job["name"] == job_name and step["name"] == step_name and step["log_start"] is not None:
                return step["log_start"], step["log_end"]
    return None


def _cmd_logs(args: argparse.Namespace) -> int:
    paths, run = _fetch_run(args.ref)
    if run is None:
        return _not_found(args.ref)
    secrets = load_secret_values(Path(run["repo_path"]))
    run_id = run["id"]
    tail = args.tail
    if args.step is not None:
        section = _find_step(run, args.step) if "/" in args.step else None
        if section is None:
            print(f"lci: step not found: {args.step}", file=sys.stderr)
            return USAGE_ERROR
        _emit(step_section(paths, run_id, section[0], section[1], tail or 0), secrets)
        return 0
    offset = 0
    if tail is not None:
        _emit(tail_lines(paths, run_id, tail), secrets)
        if not args.follow:
            return 0
        log = paths.logs / f"{run_id}.log"
        offset = log.stat().st_size if log.exists() else 0
    _stream_logs(paths, run_id, offset, secrets, args.follow)
    return 0


def _confirm_delete(count: int) -> bool:
    try:
        answer = input(f"Delete {count} finished runs and their logs? [y/N] ")
    except EOFError:
        return False
    return answer.strip().lower() in ("y", "yes")


def _cmd_clear(args: argparse.Namespace) -> int:
    paths = resolve_paths()
    days = args.days or 0
    if not args.yes and not (sys.stdin.isatty() and sys.stdout.isatty()):
        print("lci: refusing to delete without --yes", file=sys.stderr)
        return USAGE_ERROR
    conn = connect(paths)
    try:
        reconcile(conn)
        count = count_clearable(conn, days)
        if not args.yes and not _confirm_delete(count):
            print("lci: aborted", file=sys.stderr)
            return 1
        deleted = clear_runs(conn, paths, days)
    finally:
        conn.close()
    print(f"Deleted {deleted} finished runs")
    return 0


def _cmd_ui(args: argparse.Namespace) -> int:
    paths = resolve_paths()
    if args.stop:
        print("lci ui stopped" if stop_ui(paths) else "lci ui not running")
        return 0
    cfg = _load(paths)
    if cfg is None:
        return USAGE_ERROR
    port = cfg.ui_port if args.port is None else args.port
    try:
        url = start_ui(paths, port, open_browser=not args.no_open)
    except UiStartError as exc:
        print(f"lci: dashboard failed to start, see {exc.server_log}", file=sys.stderr)
        return 1
    print(f"lci ui running at {url}")
    return 0


def _cmd_serve(args: argparse.Namespace) -> int:
    return serve(resolve_paths(), args.port)


def _cmd_mcp(args: argparse.Namespace) -> int:
    try:
        root = Path(args.root).resolve(strict=True)
    except OSError:
        print(f"lci: root not found: {args.root}", file=sys.stderr)
        return USAGE_ERROR
    return mcp_server.main(root)


def _positive(value: str) -> int:
    number = int(value)
    if number < 0:
        raise argparse.ArgumentTypeError("must not be negative")
    return number


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="lci", description="Run GitHub Actions locally with act in Docker.")
    sub = parser.add_subparsers(dest="command", required=True)
    version = sub.add_parser("version", help="print version information")
    version.set_defaults(handler=_cmd_version)
    doctor = sub.add_parser("doctor", help="check the local environment")
    doctor.add_argument("--json", action="store_true")
    doctor.set_defaults(handler=_cmd_doctor)
    setup = sub.add_parser("setup", help="build the act image and write the default config")
    setup.add_argument("--agent", help="configure an agent integration")
    setup.add_argument("--write", action="store_true", help="write agent configuration files")
    setup.add_argument("--rebuild", action="store_true", help="rebuild the image even if present")
    setup.set_defaults(handler=_cmd_setup)
    run = sub.add_parser("run", help="run act in Docker and record the run")
    run.add_argument("args", nargs=argparse.REMAINDER, help="arguments passed to act")
    run.set_defaults(handler=_cmd_run)
    listing = sub.add_parser("list", help="list workflow jobs")
    listing.add_argument("--json", action="store_true", help="print jobs as JSON")
    listing.add_argument("args", nargs=argparse.REMAINDER, help="arguments passed to act")
    listing.set_defaults(handler=_cmd_list)
    runs = sub.add_parser("runs", help="list recorded runs")
    runs.add_argument("--repo")
    runs.add_argument("--status")
    runs.add_argument("--limit", type=_positive, default=20)
    runs.add_argument("--json", action="store_true")
    runs.set_defaults(handler=_cmd_runs)
    show = sub.add_parser("show", help="show one run with jobs and steps")
    show.add_argument("ref", help="run id or 'latest'")
    show.add_argument("--json", action="store_true")
    show.set_defaults(handler=_cmd_show)
    logs = sub.add_parser("logs", help="print a run log with secrets redacted")
    logs.add_argument("ref", help="run id or 'latest'")
    logs.add_argument("--tail", type=_positive)
    logs.add_argument("--follow", action="store_true")
    logs.add_argument("--step", help="job/step")
    logs.set_defaults(handler=_cmd_logs)
    clear = sub.add_parser("clear", help="delete finished runs and logs")
    clear.add_argument("--days", type=_positive)
    clear.add_argument("--yes", action="store_true")
    clear.set_defaults(handler=_cmd_clear)
    ui = sub.add_parser("ui", help="start the local dashboard in the background")
    ui.add_argument("--port", type=_positive)
    ui.add_argument("--no-open", action="store_true", help="do not open a browser")
    ui.add_argument("--stop", action="store_true", help="stop the running dashboard")
    ui.set_defaults(handler=_cmd_ui)
    mcp_cmd = sub.add_parser("mcp", help="serve scoped tools to agents over MCP stdio")
    mcp_cmd.add_argument("--root", default=".", help="repository root (default: current directory)")
    mcp_cmd.set_defaults(handler=_cmd_mcp)
    serve_cmd = sub.add_parser("_serve", help=argparse.SUPPRESS)
    serve_cmd.add_argument("--port", type=_positive, required=True)
    serve_cmd.set_defaults(handler=_cmd_serve)
    return parser


def _shield_passthrough(argv: list[str]) -> list[str]:
    if not argv or argv[0] not in ("run", "list"):
        return argv
    head = argv[:1]
    rest = argv[1:]
    if argv[0] == "list" and rest[:1] == ["--json"]:
        head, rest = argv[:2], argv[2:]
    if rest[:1] == ["--"]:
        return argv
    return [*head, "--", *rest] if rest else argv


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(_shield_passthrough(list(sys.argv[1:] if argv is None else argv)))
    handler: Callable[[argparse.Namespace], int] = args.handler
    try:
        return handler(args)
    except DataDirError as exc:
        print(f"lci: {exc}", file=sys.stderr)
        return 1
