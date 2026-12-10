import http.client
import json
import os
import stat
import subprocess
import sys
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from local_ci_act import server as server_module
from local_ci_act.config import Paths, resolve_paths
from local_ci_act.recorder import run_recorded
from local_ci_act.store import connect

TESTS = Path(__file__).parent
FAKE = str(TESTS / "fake_act.py")
POST = {"X-Act-UI": "1", "Content-Type": "application/json"}


class Dash:
    def __init__(self, paths: Paths, port: int, repo: Path, token: str) -> None:
        self.paths = paths
        self.port = port
        self.repo = repo
        self.token = token

    def call(
        self,
        method: str,
        path: str,
        body: bytes | None = None,
        headers: dict[str, str] | None = None,
        auth: bool = True,
    ) -> tuple[int, dict[str, str], bytes]:
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        sent = {"Authorization": f"Bearer {self.token}"} if auth else {}
        sent.update(headers or {})
        try:
            conn.request(method, path, body=body, headers=sent)
            resp = conn.getresponse()
            return resp.status, {k.lower(): v for k, v in resp.getheaders()}, resp.read()
        finally:
            conn.close()

    def get_json(self, path: str) -> Any:
        status, _h, data = self.call("GET", path)
        return status, json.loads(data)

    def post_json(self, path: str, payload: object = None) -> tuple[int, Any]:
        status, _h, data = self.call("POST", path, json.dumps(payload or {}).encode(), POST)
        return status, json.loads(data)

    def record(self, log: str = "failure.log", code: int = 1) -> str:
        result = run_recorded(
            [sys.executable, FAKE, log, str(code), "0"], cwd=self.repo, user_args=["push"], paths=self.paths, echo=False
        )
        assert result.run_id is not None
        return result.run_id


def _start(tmp_path: Path, argv: list[str] | None = None) -> Iterator[Dash]:
    paths = resolve_paths({"LCI_HOME": str(tmp_path / "data")}, tmp_path)
    repo = tmp_path / "demo-repo"
    repo.mkdir()
    httpd = server_module.make_server(paths, 0, lci_argv=argv or [sys.executable, "-c", "pass"])
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        yield Dash(paths, httpd.server_address[1], repo, httpd.token)
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join(5)


@pytest.fixture
def dash(tmp_path: Path) -> Iterator[Dash]:
    yield from _start(tmp_path)


def test_rejects_foreign_host(dash: Dash) -> None:
    status, _h, _b = dash.call("GET", "/api/runs", headers={"Host": f"evil.test:{dash.port}"})
    assert status == 403
    status, _h, _b = dash.call("GET", "/api/runs", headers={"Host": f"localhost:{dash.port}"})
    assert status == 200


def test_post_requires_header(dash: Dash) -> None:
    status, _h, _b = dash.call("POST", "/api/clear", b"{}", {"Content-Type": "application/json"})
    assert status == 403


def test_static_whitelist(dash: Dash) -> None:
    assert dash.call("GET", "/static/../server.py")[0] == 404
    assert dash.call("GET", "/static/app.py")[0] == 404
    for path, kind in (("/", "text/html"), ("/static/app.js", "text/javascript"), ("/static/app.css", "text/css")):
        status, headers, body = dash.call("GET", path)
        assert status == 200 and headers["content-type"].startswith(kind) and body


def test_list_and_detail(dash: Dash) -> None:
    run_id = dash.record()
    status, data = dash.get_json("/api/runs")
    assert status == 200 and data["repos"] == ["demo-repo"]
    assert [r["id"] for r in data["runs"]] == [run_id] and data["runs"][0]["command_args"] == ["push"]
    assert dash.get_json("/api/runs?status=success")[1]["runs"] == []
    assert dash.get_json("/api/runs?repo=demo-repo&status=failure&q=push&limit=x")[1]["runs"][0]["id"] == run_id
    status, detail = dash.get_json(f"/api/runs/{run_id}")
    assert status == 200 and detail["jobs"] and detail["jobs"][0]["steps"]
    assert dash.get_json("/api/runs/20200101-000000-abcdef")[0] == 404
    assert dash.get_json("/api/nope")[0] == 404
    assert dash.get_json(f"/api/runs/{run_id}/rerun")[0] == 404


def test_log_offsets_cover_large_file(dash: Dash) -> None:
    run_id = dash.record("success.log", 0)
    body = "".join(f"[job] line {i} {'x' * 40}\n" for i in range(60_000)) + "final line no newline"
    (dash.paths.logs / f"{run_id}.log").write_bytes(body.encode())
    assert len(body) > 3_000_000
    offset, parts = 0, []
    for _ in range(10):
        status, data = dash.get_json(f"/api/runs/{run_id}/log?offset={offset}")
        assert status == 200 and data["status"] == "success"
        if not data["text"]:
            break
        parts.append(data["text"])
        offset = data["offset"]
    assert len(parts) >= 2
    assert "".join(parts) == body
    assert "".join(parts).endswith("final line no newline")


def test_log_redacts_secrets(dash: Dash) -> None:
    run_id = dash.record("success.log", 0)
    (dash.repo / ".secrets").write_text("TOKEN=hunter2-secret\n")
    with open(dash.paths.logs / f"{run_id}.log", "ab") as handle:
        handle.write(b"\nleak hunter2-secret end\n")
    _status, data = dash.get_json(f"/api/runs/{run_id}/log")
    assert "hunter2-secret" not in data["text"] and "leak *** end" in data["text"]


def test_rerun_refuses_missing_path(dash: Dash) -> None:
    run_id = dash.record()
    conn = connect(dash.paths)
    conn.execute("UPDATE runs SET repo_path = ? WHERE id = ?", (str(dash.repo / "gone"), run_id))
    conn.commit()
    conn.close()
    status, data = dash.post_json(f"/api/runs/{run_id}/rerun")
    assert status == 400 and data["error"] == "repo path no longer exists"
    assert dash.post_json("/api/runs/20200101-000000-abcdef/rerun")[0] == 404


def test_rerun_spawns_lci_with_recorded_args(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    out = tmp_path / "argv.json"
    script = (
        "import json,os,sys;"
        "from local_ci_act.config import resolve_paths;"
        "from local_ci_act.store import connect;"
        f"json.dump([sys.argv[1:], os.environ['LCI_RUN_ID'], os.getcwd()], open({str(out)!r}, 'w'));"
        "c=connect(resolve_paths());"
        'c.execute("INSERT INTO runs (id, repo_path, command_args, started_at, status) '
        "VALUES (?, ?, '[]', '2026-01-01T00:00:00Z', 'success')\", (os.environ['LCI_RUN_ID'], os.getcwd()));"
        "c.commit()"
    )
    for dash in _start(tmp_path, [sys.executable, "-c", script]):
        run_id = dash.record()
        conn = connect(dash.paths)
        conn.execute("UPDATE runs SET command_args = ? WHERE id = ?", (json.dumps(["push", "-j", "build"]), run_id))
        conn.commit()
        conn.close()
        monkeypatch.setenv("LCI_HOME", str(dash.paths.data))
        status, data = dash.post_json(f"/api/runs/{run_id}/rerun")
        assert status == 200, data
        argv, new_id, cwd = json.loads(out.read_text())
        assert argv == ["run", "push", "-j", "build"] and new_id == data["id"] and cwd == str(dash.repo)


def test_rerun_refuses_masked_secret_args(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from local_ci_act import store

    spawned: list[object] = []
    for dash in _start(tmp_path, [sys.executable, "-c", "pass"]):
        conn = connect(dash.paths)
        run_id = store.new_run_id()
        store.register_run(conn, run_id, dash.repo, ["push", "-s", "TOKEN=ghp_abc123"], time.time(), os.getpid())
        conn.close()
        monkeypatch.setattr(server_module.subprocess, "Popen", lambda *args, **kwargs: spawned.append(args))
        status, data = dash.post_json(f"/api/runs/{run_id}/rerun")
        assert status == 409
        assert data["error"] == "run used inline secrets; move them to .secrets or re-run from a terminal"
        assert spawned == []


def test_rerun_reaps_finished_children(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from local_ci_act import server as server_module

    server_module._children.clear()
    for dash in _start(tmp_path, [sys.executable, "-c", "pass"]):
        run_id = dash.record()
        monkeypatch.setattr(server_module, "RERUN_WAIT_SECONDS", 0.2)
        dash.post_json(f"/api/runs/{run_id}/rerun")
        first = server_module._children[0]
        first.wait(timeout=10)
        dash.post_json(f"/api/runs/{run_id}/rerun")
        assert first not in server_module._children
        assert len(server_module._children) == 1
    for child in server_module._children:
        child.wait(timeout=10)
    server_module._children.clear()


def test_clear_rejects_negative_days(dash: Dash) -> None:
    assert dash.post_json("/api/clear", {"days": -1})[0] == 400
    assert dash.post_json("/api/clear", {"days": "7"})[0] == 400
    assert dash.post_json("/api/clear", {"days": True})[0] == 400


def test_clear_deletes_finished_runs(dash: Dash) -> None:
    run_id = dash.record()
    assert dash.post_json("/api/clear", {"days": 7}) == (200, {"deleted": 0})
    assert dash.post_json("/api/clear", {"days": 0}) == (200, {"deleted": 1})
    assert dash.get_json(f"/api/runs/{run_id}")[0] == 404
    assert not (dash.paths.logs / f"{run_id}.log").exists()


def test_body_limit_and_bad_json(dash: Dash) -> None:
    status, _h, _b = dash.call("POST", "/api/clear", b"x" * 70_000, POST)
    assert status == 413
    status, _h, _b = dash.call("POST", "/api/clear", b"{nope", POST)
    assert status == 400
    assert dash.post_json("/api/unknown")[0] == 404


def test_security_headers(dash: Dash) -> None:
    for path in ("/", "/api/runs", "/api/missing"):
        _s, headers, _b = dash.call("GET", path)
        assert headers["x-content-type-options"] == "nosniff"
        assert headers["cache-control"] == "no-store"


def test_make_server_skips_busy_port(tmp_path: Path) -> None:
    paths = resolve_paths({"LCI_HOME": str(tmp_path / "data")}, tmp_path)
    first = server_module.make_server(paths, 0)
    try:
        taken = first.server_address[1]
        second = server_module.make_server(paths, taken)
        try:
            assert taken < second.server_address[1] <= taken + 29
        finally:
            second.server_close()
    finally:
        first.server_close()


def test_api_requires_token(dash: Dash) -> None:
    for method, path, headers in (
        ("GET", "/api/runs", {}),
        ("GET", "/api/nope", {}),
        ("POST", "/api/clear", POST),
    ):
        status, _h, body = dash.call(method, path, b"{}" if method == "POST" else None, headers, auth=False)
        assert status == 401 and json.loads(body) == {"error": "unauthorized"}


def test_api_rejects_wrong_token(dash: Dash) -> None:
    for value in ("Bearer x", f"bearer {dash.token}", dash.token, f"Bearer {dash.token}x", "Bearer "):
        assert dash.call("GET", "/api/runs", headers={"Authorization": value}, auth=False)[0] == 401


def test_api_non_ascii_token_is_401(dash: Dash) -> None:
    conn = http.client.HTTPConnection("127.0.0.1", dash.port, timeout=10)
    try:
        conn.putrequest("GET", "/api/runs")
        conn.putheader("Authorization", "Bearer \xe9\xff".encode("latin-1"))
        conn.endheaders()
        assert conn.getresponse().status == 401
    finally:
        conn.close()


def test_static_served_without_token(dash: Dash) -> None:
    for path in ("/", "/static/app.js", "/static/app.css"):
        assert dash.call("GET", path, auth=False)[0] == 200


def test_token_is_random_per_server(tmp_path: Path) -> None:
    paths = resolve_paths({"LCI_HOME": str(tmp_path / "data")}, tmp_path)
    first = server_module.make_server(paths, 0)
    second = server_module.make_server(paths, 0)
    try:
        assert first.token != second.token and len(first.token) >= 43
    finally:
        first.server_close()
        second.server_close()


def test_write_state_token_file_is_private(tmp_path: Path) -> None:
    paths = resolve_paths({"LCI_HOME": str(tmp_path / "data")}, tmp_path)
    httpd = server_module.make_server(paths, 0)
    try:
        server_module.write_state(paths, httpd)
        assert stat.S_IMODE(paths.token_file.stat().st_mode) == 0o600
        assert paths.token_file.read_text() == httpd.token
        assert paths.port_file.read_text() == str(httpd.server_address[1])
    finally:
        httpd.server_close()


def test_serve_removes_state_files(tmp_path: Path) -> None:
    paths = resolve_paths({"LCI_HOME": str(tmp_path / "data")}, tmp_path)
    env = {**os.environ, "LCI_HOME": str(paths.data), "PYTHONPATH": str(TESTS.parent / "src")}
    proc = subprocess.Popen([sys.executable, "-m", "local_ci_act", "_serve", "--port", "0"], env=env)
    try:
        deadline = time.monotonic() + 10
        while not paths.port_file.exists() and time.monotonic() < deadline:
            time.sleep(0.05)
        assert paths.token_file.exists() and paths.pid_file.exists()
    finally:
        proc.terminate()
        proc.wait(10)
    assert not paths.token_file.exists() and not paths.pid_file.exists() and not paths.port_file.exists()


def test_rerun_refuses_repo_actrc(dash: Dash, monkeypatch: pytest.MonkeyPatch) -> None:
    run_id = dash.record()
    (dash.repo / ".actrc").write_text("--privileged\n")
    spawned: list[object] = []
    monkeypatch.setattr(server_module.subprocess, "Popen", lambda *a, **k: spawned.append(a))
    status, data = dash.post_json(f"/api/runs/{run_id}/rerun")
    assert status == 409 and ".actrc" in data["error"] and spawned == []


def test_idle_connections_time_out() -> None:
    assert 0 < server_module.Handler.timeout <= 30


def test_write_state_does_not_follow_token_symlink(tmp_path: Path) -> None:
    paths = resolve_paths({"LCI_HOME": str(tmp_path / "data")}, tmp_path)
    httpd = server_module.make_server(paths, 0)
    victim = tmp_path / "victim.txt"
    victim.write_text("keep")
    paths.token_file.symlink_to(victim)
    try:
        with pytest.raises(OSError):
            server_module.write_state(paths, httpd)
        assert victim.read_text() == "keep"
    finally:
        httpd.server_close()


def test_connection_cap_drops_extra_clients(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import socket

    monkeypatch.setattr(server_module.DashboardServer, "max_connections", 2)
    for dash in _start(tmp_path):
        idle = [socket.create_connection(("127.0.0.1", dash.port)) for _ in range(2)]
        try:
            time.sleep(0.2)
            extra = socket.create_connection(("127.0.0.1", dash.port))
            extra.settimeout(5)
            assert extra.recv(1) == b""
            extra.close()
        finally:
            for sock in idle:
                sock.close()
        deadline = time.monotonic() + 5
        status = 0
        while time.monotonic() < deadline:
            try:
                status = dash.call("GET", "/api/runs")[0]
                break
            except OSError:
                time.sleep(0.1)
        assert status == 200
