import hmac
import json
import os
import re
import secrets
import signal
import subprocess
import sys
import threading
import time
from collections.abc import Mapping
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib import resources
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

from local_ci_act import store
from local_ci_act.config import Paths
from local_ci_act.docker import has_repo_actrc
from local_ci_act.logs import read_chunk
from local_ci_act.redact import has_masked_secret, load_secret_values, redact

PORT_ATTEMPTS = 30
MAX_BODY_BYTES = 64 * 1024
RERUN_WAIT_SECONDS = 4.0
RERUN_POLL_SECONDS = 0.1
DEFAULT_LIMIT = 300
DEFAULT_CLEAR_DAYS = 7
STATUS_FILTERS = ("success", "failure", "running")
RUN_PATH = re.compile(r"^/api/runs/([0-9]{8}-[0-9]{6}-[0-9a-f]{6})(?:/(log|rerun))?$")
STATIC_FILES: Mapping[str, tuple[str, str]] = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/static/app.js": ("app.js", "text/javascript; charset=utf-8"),
    "/static/app.css": ("app.css", "text/css; charset=utf-8"),
}
CSP = "default-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'"
DEFAULT_LCI_ARGV = [sys.executable, "-m", "local_ci_act"]
_children: list[subprocess.Popen[bytes]] = []


class DashboardServer(ThreadingHTTPServer):
    daemon_threads = True
    # ponytail: fixed connection cap; slow clients beyond it are dropped instead of each holding a thread.
    max_connections = 64

    def process_request(self, request: Any, client_address: Any) -> None:
        if not self._slots.acquire(blocking=False):
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except BaseException:
            self._slots.release()
            raise

    def process_request_thread(self, request: Any, client_address: Any) -> None:
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._slots.release()

    def __init__(self, address: tuple[str, int], paths: Paths, lci_argv: list[str], token: str) -> None:
        self._slots = threading.BoundedSemaphore(self.max_connections)
        super().__init__(address, Handler)
        self.paths = paths
        self.lci_argv = lci_argv
        self.token = token


class Handler(BaseHTTPRequestHandler):
    server_version = "lci"
    timeout = 15
    server: DashboardServer

    def log_message(self, format: str, *args: Any) -> None:
        return

    def _send(self, status: int, body: bytes, content_type: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", CSP)
        self.send_header("Referrer-Policy", "no-referrer")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, payload: object, status: int = 200) -> None:
        self._send(status, json.dumps(payload).encode("utf-8"), "application/json")

    def _error(self, status: int, message: str) -> None:
        self._json({"error": message}, status)

    def _host_allowed(self) -> bool:
        port = self.server.server_address[1]
        return self.headers.get("Host", "") in (f"127.0.0.1:{port}", f"localhost:{port}")

    def _authorized(self) -> bool:
        header = self.headers.get("Authorization", "")
        if not header.startswith("Bearer "):
            return False
        got = header[len("Bearer ") :].encode("utf-8", "surrogateescape")
        return hmac.compare_digest(got, self.server.token.encode("ascii"))

    def _guard(self, write: bool) -> bool:
        if not self._host_allowed():
            self._error(403, "forbidden host")
            return False
        if write and self.headers.get("X-Act-UI") != "1":
            self._error(403, "missing header")
            return False
        if urlparse(self.path).path.startswith("/api/") and not self._authorized():
            self._error(401, "unauthorized")
            return False
        return True

    def do_GET(self) -> None:
        if not self._guard(False):
            return
        url = urlparse(self.path)
        try:
            if url.path in STATIC_FILES:
                name, content_type = STATIC_FILES[url.path]
                body = resources.files("local_ci_act").joinpath("static", name).read_bytes()
                self._send(200, body, content_type)
            elif url.path == "/api/runs":
                self._list(parse_qs(url.query))
            else:
                match = RUN_PATH.match(url.path)
                if match is None or match.group(2) == "rerun":
                    self._error(404, "not found")
                elif match.group(2) == "log":
                    self._log(match.group(1), parse_qs(url.query))
                else:
                    self._detail(match.group(1))
        except Exception:
            self._error(500, "internal error")

    def do_POST(self) -> None:
        if not self._guard(True):
            return
        url = urlparse(self.path)
        try:
            body = self._read_body()
            if body is None:
                return
            match = RUN_PATH.match(url.path)
            if match is not None and match.group(2) == "rerun":
                self._rerun(match.group(1))
            elif url.path == "/api/clear":
                self._clear(body)
            else:
                self._error(404, "not found")
        except Exception:
            self._error(500, "internal error")

    def _read_body(self) -> dict[str, Any] | None:
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            self._error(400, "invalid content length")
            return None
        if length < 0:
            self._error(400, "invalid content length")
            return None
        if length > MAX_BODY_BYTES:
            self.close_connection = True
            self._error(413, "request body too large")
            return None
        raw = self.rfile.read(length) if length else b""
        if not raw.strip():
            return {}
        try:
            parsed = json.loads(raw)
        except ValueError:
            self._error(400, "invalid json")
            return None
        if not isinstance(parsed, dict):
            self._error(400, "invalid json")
            return None
        return parsed

    def _list(self, query: dict[str, list[str]]) -> None:
        status = query.get("status", [""])[0]
        try:
            limit = int(query.get("limit", [str(DEFAULT_LIMIT)])[0])
        except ValueError:
            limit = DEFAULT_LIMIT
        conn = store.connect(self.server.paths)
        try:
            store.reconcile(conn)
            runs = store.list_runs(
                conn,
                repo=query.get("repo", [""])[0] or None,
                status=status if status in STATUS_FILTERS else None,
                query=query.get("q", [""])[0].strip() or None,
                limit=limit,
            )
            repos = store.list_repos(conn)
        finally:
            conn.close()
        self._json({"runs": runs, "repos": repos})

    def _detail(self, run_id: str) -> None:
        conn = store.connect(self.server.paths)
        try:
            store.reconcile(conn)
            run = store.get_run(conn, run_id)
        finally:
            conn.close()
        if run is None:
            self._error(404, "not found")
            return
        self._json(run)

    def _log(self, run_id: str, query: dict[str, list[str]]) -> None:
        try:
            offset = max(0, int(query.get("offset", ["0"])[0]))
        except ValueError:
            offset = 0
        conn = store.connect(self.server.paths)
        try:
            store.reconcile(conn)
            row = conn.execute("SELECT status, repo_path FROM runs WHERE id = ?", (run_id,)).fetchone()
        finally:
            conn.close()
        if row is None:
            self._error(404, "not found")
            return
        status = str(row["status"])
        text, new_offset = read_chunk(self.server.paths, run_id, offset, running=status == "running")
        text = redact(text, load_secret_values(Path(str(row["repo_path"]))))
        self._json({"text": text, "offset": new_offset, "status": status})

    def _rerun(self, run_id: str) -> None:
        paths = self.server.paths
        conn = store.connect(paths)
        try:
            run = store.get_run(conn, run_id)
            if run is None:
                self._error(404, "not found")
                return
            if has_masked_secret(run["command_args"]):
                self._error(409, "run used inline secrets; move them to .secrets or re-run from a terminal")
                return
            if not os.path.isdir(run["repo_path"]):
                self._error(400, "repo path no longer exists")
                return
            if has_repo_actrc(Path(run["repo_path"])):
                self._error(409, "repository has its own .actrc; review it and re-run from a terminal")
                return
            new_id = store.new_run_id()
            _children[:] = [child for child in _children if child.poll() is None]
            _children.append(
                subprocess.Popen(
                    [*self.server.lci_argv, "run", *run["command_args"]],
                    cwd=run["repo_path"],
                    env={**os.environ, "LCI_RUN_ID": new_id},
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    start_new_session=True,
                )
            )
            deadline = time.monotonic() + RERUN_WAIT_SECONDS
            while time.monotonic() < deadline:
                if conn.execute("SELECT 1 FROM runs WHERE id = ?", (new_id,)).fetchone() is not None:
                    self._json({"id": new_id})
                    return
                time.sleep(RERUN_POLL_SECONDS)
        finally:
            conn.close()
        self._error(500, "run did not start")

    def _clear(self, body: dict[str, Any]) -> None:
        days = body.get("days", DEFAULT_CLEAR_DAYS)
        if isinstance(days, bool) or not isinstance(days, int) or days < 0:
            self._error(400, "invalid days")
            return
        conn = store.connect(self.server.paths)
        try:
            store.reconcile(conn)
            deleted = store.clear_runs(conn, self.server.paths, days)
        finally:
            conn.close()
        self._json({"deleted": deleted})


def make_server(paths: Paths, port: int, *, lci_argv: list[str] | None = None) -> DashboardServer:
    argv = list(DEFAULT_LCI_ARGV if lci_argv is None else lci_argv)
    store.connect(paths).close()
    token = secrets.token_urlsafe(32)
    last_error: OSError | None = None
    for candidate in range(port, min(port + PORT_ATTEMPTS, 65536)):
        try:
            return DashboardServer(("127.0.0.1", candidate), paths, argv, token)
        except OSError as exc:
            last_error = exc
    raise OSError("no free port") from last_error


def _remove(*files: Path) -> None:
    for item in files:
        item.unlink(missing_ok=True)


def write_state(paths: Paths, httpd: DashboardServer) -> None:
    # The token goes first: the launcher waits for the port file and then reads the token.
    fd = os.open(paths.token_file, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
    os.chmod(paths.token_file, 0o600)
    with os.fdopen(fd, "w") as handle:
        handle.write(httpd.token)
    paths.pid_file.write_text(str(os.getpid()))
    paths.port_file.write_text(str(httpd.server_address[1]))


def serve(paths: Paths, port: int) -> int:
    try:
        httpd = make_server(paths, port)
    except OSError as exc:
        sys.stderr.write(f"lci: {exc}\n")
        return 1
    write_state(paths, httpd)
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    try:
        httpd.serve_forever()
    except (KeyboardInterrupt, SystemExit):
        pass
    finally:
        httpd.server_close()
        _remove(paths.pid_file, paths.port_file, paths.token_file)
    return 0
