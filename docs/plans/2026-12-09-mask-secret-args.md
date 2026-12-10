# Mask Inline Secret Arguments Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Secret values passed to act on the command line (`-s NAME=value`, `--secret NAME=value`) are never stored in `runs.db` and therefore never shown by `lci runs`, `lci show`, the dashboard or MCP tools.

**Architecture:** One pure function `mask_secret_args` in `redact.py` rewrites secret values to `***` in a copy of the argument list. `store.register_run` (the only writer of `command_args`) stores the masked copy; act still receives the real arguments. A schema v2 migration masks rows recorded before the fix. Dashboard rerun refuses runs whose stored arguments contain a masked secret, because replaying `NAME=***` would pass the literal string `***` as the secret.

**Tech Stack:** Python 3.12, sqlite3, pytest, ruff, mypy --strict.

**Spec:** No separate spec. Rulings below are provisional until approved.

## Global Constraints

- Mask string is the existing `redact.MASK` (`"***"`). No new constant for the mask text.
- act receives the original, unmasked arguments. Only the stored copy changes.
- Bare `-s NAME` / `--secret NAME` (act reads the value from the environment) is not a secret value and stays unchanged.
- Masking errs toward over-masking: an ambiguous token is masked, never leaked.
- `--var`, `--env` and every other flag are out of scope and stay unchanged.
- No new dependencies. ruff, `mypy --strict src`, `python scripts/check_pii.py` and the full pytest suite stay green. No em-dashes in code, docs or messages.

## Rulings

- Mask in `store.register_run`, not in the recorder: single choke point, also covers any future caller. Cost if wrong: none, recorder passes `user_args` only there.
- Rerun of a masked run returns HTTP 409 with a message, instead of re-prompting for values or reading them from the environment. Cost if wrong: one-click rerun lost for those runs only; terminal rerun still works.
- No rewrite of existing raw log files: act already prints `***` for secrets it knows. Documented as residual risk.

## Review Focus

1. `--secret=NAME=value` (pflag equals form) must store `--secret=NAME=***`.
2. `-sNAME=value` (attached short form) must store `-sNAME=***`.
3. Combined short flags ending in `s`, e.g. `-vs NAME=value`, must mask the next token.
4. Value containing `=` (`-s TOKEN=a=b`) must store `TOKEN=***`, splitting on the first `=` only.
5. `-s` as the last argument (no following token) must not raise.

Tests for all five are in Task 1.

---

### Task 1: `mask_secret_args` and `has_masked_secret`

**Files:**
- Modify: `src/local_ci_act/redact.py`
- Test: `tests/test_redact.py`

**Interfaces:**
- Produces: `mask_secret_args(args: Sequence[str]) -> list[str]` and `has_masked_secret(args: Sequence[str]) -> bool` in `local_ci_act.redact`.

Token rules for `mask_secret_args` (returns a new list, input untouched):
- Token matching `^-[A-Za-z]*s$` or equal to `--secret`: the next token, if it contains `=`, becomes `NAME=***` (split on first `=`).
- Token starting with `--secret=`: the part after `--secret=`, if it contains `=`, becomes `NAME=***`.
- Token matching `^-s[^-].*=` (attached short form): becomes `-sNAME=***`.
- Empty value (`NAME=`) is left unchanged.
- Already masked input is returned unchanged (idempotent, required by Task 2 migration).

`has_masked_secret` returns True when `mask_secret_args` would produce a token ending in `=***` in a secret position, i.e. `mask_secret_args(args)` contains a secret-position value equal to `MASK`. Implement both on one shared internal token walker so the rules cannot drift.

- [ ] **Step 1: Write the failing tests**

```python
@pytest.mark.parametrize(
    ("args", "expected"),
    [
        (["push", "-s", "GITHUB_TOKEN=ghp_abc123"], ["push", "-s", "GITHUB_TOKEN=***"]),
        (["--secret", "A=xyz1"], ["--secret", "A=***"]),
        (["--secret=A=xyz1"], ["--secret=A=***"]),
        (["-sA=xyz1"], ["-sA=***"]),
        (["-vs", "A=xyz1"], ["-vs", "A=***"]),
        (["-s", "TOKEN=a=b"], ["-s", "TOKEN=***"]),
        (["-s", "NAME"], ["-s", "NAME"]),
        (["-s", "NAME="], ["-s", "NAME="]),
        (["push", "-s"], ["push", "-s"]),
        (["--var", "A=1", "--env", "B=2", "-W", "ci.yml"], ["--var", "A=1", "--env", "B=2", "-W", "ci.yml"]),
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
    assert has_masked_secret(["--secret=A=***"])
    assert not has_masked_secret(["-s", "A"])
    assert not has_masked_secret(["--env", "A=***"])
    assert not has_masked_secret(["push"])
```

- [ ] **Step 2:** Run `pytest tests/test_redact.py -v`. Expected: FAIL, `ImportError: cannot import name 'mask_secret_args'`.
- [ ] **Step 3:** Implement both functions in `src/local_ci_act/redact.py` per the token rules above.
- [ ] **Step 4:** Run `pytest tests/test_redact.py -v && ruff check src tests && mypy --strict src`. Expected: all pass.
- [ ] **Step 5:** Commit: `git commit -m "feat(redact): mask secret values in act arguments"`

### Task 2: Store masked arguments and migrate existing rows

**Files:**
- Modify: `src/local_ci_act/store.py` (`SCHEMA_VERSION` line 16, `_migrate` line 141, `register_run` line 194)
- Test: `tests/test_store.py`

**Interfaces:**
- Consumes: `mask_secret_args` from Task 1.
- Produces: `SCHEMA_VERSION = 2`; `runs.command_args` never holds a secret value.

- [ ] **Step 1: Write the failing tests**

```python
def test_register_run_masks_secret_args(conn: sqlite3.Connection, tmp_path: Path) -> None:
    store.register_run(conn, "20261209-000000-abcdef", tmp_path, ["push", "-s", "TOKEN=ghp_abc123"], time.time(), 1)
    raw = conn.execute("SELECT command_args FROM runs").fetchone()[0]
    assert "ghp_abc123" not in raw
    assert json.loads(raw) == ["push", "-s", "TOKEN=***"]


def test_migration_v2_masks_existing_rows(paths: Paths) -> None:
    # Build a v1 database containing one run whose command_args holds "-s", "TOKEN=ghp_abc123",
    # with schema_version = 1, then call store.connect(paths).
    ...
    assert json.loads(row["command_args"]) == ["-s", "TOKEN=***"]
    assert conn.execute("SELECT version FROM schema_version").fetchone()[0] == 2
```

The v1 fixture follows the pattern of the existing `test_migration_from_unversioned_db` (tests/test_store.py:224): create the schema with raw SQL, insert the row, set version 1, close, reconnect. The `...` above is that setup, written by the implementer.

- [ ] **Step 2:** Run `pytest tests/test_store.py -v`. Expected: both new tests FAIL.
- [ ] **Step 3:** In `register_run`, store `json.dumps(mask_secret_args(args))`. In `_migrate`, when the stored version is below 2, rewrite `command_args` for every row whose masked form differs, inside the same transaction as the version update. Bump `SCHEMA_VERSION` to 2.
- [ ] **Step 4:** Run `pytest tests/test_store.py -v`. Expected: PASS, including existing `SCHEMA_VERSION` assertion at line 68.
- [ ] **Step 5:** Commit: `git commit -m "fix(store): never persist inline secret values"`

### Task 3: Refuse dashboard rerun of masked runs, docs, changelog

**Files:**
- Modify: `src/local_ci_act/server.py` (`_rerun`, line 202)
- Modify: `docs/security.md` (secrets section, lines 25-27), `CHANGELOG.md` (Unreleased, Security)
- Test: `tests/test_server.py`

**Interfaces:**
- Consumes: `has_masked_secret` from Task 1.

- [ ] **Step 1: Write the failing test**

`test_rerun_refuses_masked_secret_args`, modelled on `test_rerun_spawns_lci_with_recorded_args` (tests/test_server.py:146): register a run with args `["push", "-s", "TOKEN=ghp_abc123"]`, POST `/api/runs/<id>/rerun` with the `X-Act-UI` header. Assert status 409, JSON `error` equals `"run used inline secrets; move them to .secrets or re-run from a terminal"`, and that `subprocess.Popen` was never called.

- [ ] **Step 2:** Run `pytest tests/test_server.py -v -k masked`. Expected: FAIL (status 200 or 500).
- [ ] **Step 3:** In `_rerun`, after the `run is None` check and before the repo path check, return `self._error(409, <message above>)` when `has_masked_secret(run["command_args"])`. The dashboard already toasts `data.error`, so no JS change.
- [ ] **Step 4:** Docs. In `docs/security.md` add: values given with `-s NAME=value` or `--secret NAME=value` are replaced with `***` before the run is recorded; such runs cannot be re-run from the dashboard; prefer `.secrets` or `-s NAME` with an environment variable, since inline values also land in shell history. In `CHANGELOG.md` under Unreleased, `### Security`: "Inline secret values in act arguments are masked before they are stored. Existing history is masked on first start."
- [ ] **Step 5:** Run the full gate: `pytest && ruff check . && ruff format --check . && mypy --strict src && python scripts/check_pii.py`. Expected: all pass.
- [ ] **Step 6:** Commit: `git commit -m "fix(server): refuse rerun of runs with masked secrets"`

## Residual risk after this plan

- Raw log files are unchanged. act masks secrets it was given, so inline secrets appear as `***` there unless `--insecure-secrets` is passed.
- Shell history still holds inline values. Documented, not fixable by lci.
- File permissions on the data directory are finding 2, a separate plan.
