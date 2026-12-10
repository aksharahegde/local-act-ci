# Dashboard API Token Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Only the user who started `lci ui` can call the dashboard API. Other local processes and users that reach `127.0.0.1:<port>` get HTTP 401 on every `/api/*` request.

**Architecture:** `make_server` generates `secrets.token_urlsafe(32)` once per server start. `serve` writes it to `server.token` (`0600`) before the port file, so the launcher always finds it. `start_ui` reads it and returns `http://127.0.0.1:<port>/#token=<token>`. The fragment never reaches the server, server logs or a Referer. `app.js` moves the token from the fragment into `sessionStorage`, clears it from the address bar, and sends `Authorization: Bearer <token>` on every API call. The handler checks it with `hmac.compare_digest` before routing any `/api/` path.

**Tech Stack:** Python 3.12 stdlib (`secrets`, `hmac`), vanilla JS, pytest, ruff, mypy --strict.

**Spec:** No separate spec. The rulings below are provisional until approved.

## Global Constraints

- The Host allowlist and `X-Act-UI` checks stay as they are and run first. The token is an extra check, not a replacement.
- Static files (`/`, `/static/app.js`, `/static/app.css`) stay public. They hold no data, and the page must load before it can read its token.
- Every `/api/*` path, including unknown ones, needs the token. `/api/nope` without a token returns 401, not 404, so paths can't be probed without it.
- The token is compared as bytes (`hmac.compare_digest(a.encode(), b.encode())`). A non-ASCII header must give 401, not a 500 from a `TypeError`.
- The token never appears in `server.log`. `log_message` is already silenced, so keep it that way.
- No new dependencies. ruff, `mypy --strict src`, `python scripts/check_pii.py` and the full pytest suite stay green. No em dashes.

## Rulings

- **A new token on every server start, not a persistent one.** Restarting the server invalidates open tabs. Cost if wrong: the user runs `lci ui` again to get a fresh link.
- **Keep the token in `sessionStorage`, not `localStorage` or a cookie.** It stays scoped to one tab and survives a reload, and a cookie would bring CSRF back. Cost: a new tab or bookmark without the fragment shows "run `lci ui` to open the dashboard" instead of data.
- **`lci ui` prints the full URL including the token.** `--no-open` users need it, and the terminal belongs to the same user who can already read `server.token`. Cost if wrong: the token ends up in terminal scrollback, the same exposure as the file.
- **Reusing a server started before this change** (running, but with no token file): `start_ui` returns the URL without a fragment. That old server serves the old frontend, which needs no token. `lci ui --stop && lci ui` upgrades it. No migration code.
- **Keep `X-Act-UI`.** It is redundant once a bearer token is in place, since both force a CORS preflight, but it costs nothing and is already documented.

## Review Focus

1. Run the token check before route matching, so unknown `/api/` paths can't be probed.
2. Write `server.token` before `server.port`, otherwise the launcher can read a port while the token file is still missing.
3. `serve` and `stop_ui` both remove `server.token`.
4. A non-ASCII `Authorization` header gives 401, not 500.
5. `app.js` strips the token from the URL with `history.replaceState`, so it isn't left in history or the address bar.

---

### Task 1: Server requires the token

**Files:**
- Modify: `src/local_ci_act/config.py`, `src/local_ci_act/server.py`
- Test: `tests/test_server.py`, `tests/test_config.py`, `tests/test_store.py` and `tests/test_ui_launcher.py` (`Paths(...)` literals gain `token_file`)

**Interfaces:**
- `Paths.token_file: Path` = `data / "server.token"`.
- `DashboardServer.token: str`, set in `make_server` from `secrets.token_urlsafe(32)`.
- `make_server(...)` signature unchanged. Tests read `httpd.token`.

- [ ] **Step 1: Failing tests** in `tests/test_server.py`:
  - `Dash` gains `token`. `call()` sends `Authorization: Bearer <token>` by default and accepts `auth=False` to leave it out.
  - `test_api_requires_token`: `GET /api/runs`, `GET /api/nope` and `POST /api/clear` (with `X-Act-UI`) without the header each return 401 with `{"error": "unauthorized"}`.
  - `test_api_rejects_wrong_token`: `Bearer x`, `bearer <token>`, the raw token without a scheme, and `Bearer <token>x` all return 401.
  - `test_api_non_ascii_token_is_401`: `Authorization: Bearer é` (send it latin-1 encoded through `putheader`) returns 401.
  - `test_static_served_without_token`: `GET /` and `/static/app.js` without auth return 200.
  - `test_token_is_random_per_server`: two `make_server` calls produce different tokens, each at least 43 characters long.
  - `test_config.py`: assert `p.token_file == tmp_path / "server.token"`.
- [ ] **Step 2:** Run `pytest tests/test_server.py -q` and confirm the new tests fail.
- [ ] **Step 3: Implement.**
  - `config.py`: add `token_file` to `Paths` and to `resolve_paths`.
  - `server.py`: in `_guard(write)`, after the existing checks, add `if urlparse(self.path).path.startswith("/api/") and not self._authorized(): self._error(401, "unauthorized"); return False`.
  - `_authorized()`: read the header and require the `"Bearer "` prefix (case-sensitive). Return `hmac.compare_digest(got.encode("utf-8", "surrogateescape"), self.server.token.encode())`. Any exception means False.
  - `make_server`: generate the token once and pass it to each `DashboardServer` attempt.
- [ ] **Step 4:** Run `pytest tests/test_server.py -q` and confirm it passes, existing tests included.
- [ ] **Step 5:** Commit `fix(server): require a per-start bearer token on dashboard API`.

### Task 2: Token file lifecycle

**Files:**
- Modify: `src/local_ci_act/server.py` (`serve`), `src/local_ci_act/ui.py`
- Test: `tests/test_server.py`, `tests/test_ui_launcher.py`

**Interfaces:**
- `server.write_state(paths: Paths, httpd: DashboardServer) -> None`. It writes the token file with `os.open(..., O_WRONLY | O_CREAT | O_TRUNC, 0o600)` plus `os.chmod(0o600)`, then the pid file, then the port file. This is extracted from `serve` so it can be tested without blocking on `serve_forever`.
- `start_ui(...)` returns `http://127.0.0.1:<port>/#token=<token>` when `token_file` is readable and non-empty. Otherwise it returns `http://127.0.0.1:<port>`.

- [ ] **Step 1: Failing tests:**
  - `test_write_state_token_file_is_private`: after `write_state`, `stat.S_IMODE(token_file.stat().st_mode) == 0o600` and the content equals `httpd.token`.
  - `test_serve_removes_token_file`: run `serve` in a subprocess with `LCI_HOME=tmp`, wait for the port file, send SIGTERM, then assert that the pid, port and token files are all gone.
  - `test_ui_launcher.py`: `FakeSpawner` also writes `token_file`. `test_start_then_reuse_returns_same_url` now expects `.../#token=<t>`. Add `test_url_without_token_file` for the old-server case. `test_stop_removes_files` also asserts that `token_file` is gone.
- [ ] **Step 2:** Run the tests and confirm they fail.
- [ ] **Step 3: Implement.**
  - `serve` calls `write_state` and adds `paths.token_file` to its `_remove(...)` in `finally`.
  - `ui._remove_state` also unlinks `token_file`.
  - `ui._url(port, token)` appends `/#token=` + token when a token is present.
  - `start_ui` reads the token with a small `_read_text`, after `_wait_for_port`, on both the spawn and reuse paths.
- [ ] **Step 4:** Run `pytest -q` and confirm it passes.
- [ ] **Step 5:** Commit `fix(ui): hand the dashboard token to the browser in the URL fragment`.

### Task 3: Frontend sends the token

**Files:**
- Modify: `src/local_ci_act/static/app.js`

- [ ] **Step 1: Implement** at the top of `app.js`, before `route()` runs:
  ```js
  var m = /^#token=([A-Za-z0-9_-]+)$/.exec(location.hash);
  if (m) { sessionStorage.setItem("lciToken", m[1]); history.replaceState(null, "", location.pathname + "#/"); }
  var token = sessionStorage.getItem("lciToken") || "";
  ```
  - `api()`: always set `init.headers.Authorization = "Bearer " + token`.
  - In `api()`, a 401 response calls `clearTimer()` and renders one message into `#app`: "Session expired or missing. Run `lci ui` to open the dashboard." Then it throws, so callers stop. The message is set with `textContent`, so it stays text-only.
- [ ] **Step 2: Manual check**, since the repo has no JS test runner:
  - `lci ui` opens the dashboard, the address bar shows `#/`, and the list loads.
  - Reload still works.
  - Opening `http://127.0.0.1:<port>/` in a new tab shows the message.
  - `lci ui --stop && lci ui`, then reload the old tab: it shows the message.
  - Rerun and Clear Old Runs still work.
  - `curl -H 'Host: 127.0.0.1:<port>' http://127.0.0.1:<port>/api/runs` returns 401.
- [ ] **Step 3:** Commit `fix(ui): send dashboard token from session storage`.

### Task 4: Docs

**Files:**
- Modify: `docs/security.md` (Dashboard section), `docs/design/2026-12-09-local-ci-act-design.md` (protections list), `README.md` (one line saying that new tabs need the link from `lci ui`), `CHANGELOG.md`.

- [ ] **Step 1:** Write the docs.
  - Add to `security.md`: "Requires `Authorization: Bearer <token>` on every `/api/` request. The token is random per server start, stored in `server.token` (`0600`), and passed to the browser in the URL fragment."
  - Residual risk: any process running as the same user can read `server.token`. That user already owns `runs.db` and the logs, so this is out of scope.
- [ ] **Step 2:** Run `python scripts/check_pii.py && ruff check && mypy --strict src && pytest -q`.
- [ ] **Step 3:** Commit `docs: describe dashboard token`.
