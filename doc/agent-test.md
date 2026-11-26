# Test harness

## What

`agent-test` runs the project's tests in the container; agents run tests
only through it. `--full` also gates Python coverage of changed lines.
Linting is [agent-lint](agent-lint.md).

## Architecture

In `claude_podman/rootfs/opt/agent-test/` (`/opt/agent-test` on `PATH`):

- `agent-test`: dispatcher. Sets up the log and `.claude-data/`, then
  runs the first tool that applies, or exits 2 (`NOTHING TO RUN`).
- `agent-test-make`: a Makefile with `agent-test` or `test`.
- `agent-test-python`: a Python dependency file plus `tests/`; pytest.
- `agent-test-rust`: `Cargo.toml`; `cargo test` (stub, untested).
- `agent_common.py`: shared with `agent-lint`: run context, logging,
  time limit, verdict, provisioning, git+ssh rewrite, change detection.
- The Python tool set (venv, `coverage`, `pytest-reportlog`) is installed
  by `/opt/installer/agent-test-python`.

The dispatcher runs the tool in-process with `argv = [tool, --full?,
args...]`; the tool provisions, tests and sets the exit code.

## Modes

- `agent-test`: Python stops at the first failure and resumes there next
  run (pytest `--sw`). No coverage.
- `agent-test --full`: every test, stepwise state cleared, Python
  coverage. Agents run it before reporting done.

Coverage gate (Python only): line coverage (`relative_files`, so paths
match git's) of the tree's `.py` files outside `tests/` and `repos/`. An
unexecuted line changed since `HEAD` (or untracked) fails the run; the
total is printed, never gated. Fix such lines with tests, never with
exclusions (`# pragma: no cover` is ignored). When the tree has no
measured source the tests run without coverage and `coverage: no
measured source` is printed (exit 0). Other tools print `coverage: not
measured (make)` / `not implemented (rust)`. Verdict lines: `agent-test:
PASSED (full)` or `UNCOVERED CHANGED LINES (full)`, `coverage: N% total`,
and `log: <path>`.

## Overrides and local clones

- `.claude-data/test/` `Makefile` / `requirements*.txt` replace the
  repo's, to swap out unreachable dependencies without touching the repo.
- `git+ssh://.../<name>.git` dependencies are rewritten to `repos/<name>`
  for the run and restored after; a missing clone is exit 2.

## Exit codes

| Exit | Meaning |
|---|---|
| 0 | passed (with `--full`: no uncovered changed lines) |
| 1 | tests failed or timed out, uncovered changed lines, or a script crashed |
| 2 | nothing to run, provisioning failed, coverage tooling failed, or run from a subdirectory of the checkout (`WRONG DIRECTORY`) |

## Files under `.claude-data/`

| Path | Content |
|---|---|
| `test/` | overrides |
| `opt/venv/` | Python virtualenv (shared with `agent-lint`) |
| `opt/*.lock` | provisioning and rewrite locks |
| `opt/cargo-target/` | rust `CARGO_TARGET_DIR` (never the repo's `target/`) |
| `var/backup/` | originals of rewritten files |
| `var/coverage/` | coverage config and data, one folder per run (kept one day) |
| `var/log/agent-test-*.log` | full output of each run (kept one day) |

Provisioning stamps live in the venv: `.provisioned`, rewritten when the
dependency files, the tool script, the installer or `agent_common.py`
change (the make tool's inputs are the Makefile).

Shared output rules (`agent-test` and `agent-lint`): only a short verdict
and the failing tail are printed; each run logs to a timestamped
`.claude-data/var/log/agent-<tool>-<stamp>.log` of its own checkout, the
path printed relative to the run's root; logs older than one day are
deleted; the venv is never cleaned automatically, `/clean-venv` does it.

## Rules for agents

- 5 minute limit (`AGENT_TEST_TIMEOUT`) for each command the harness
  runs, so under `--full` (several commands: coverage run, combine,
  json, report, provisioning) the total can be a multiple of it; a
  timeout is a failure. Fix it only if your change caused it,
  otherwise ask.
- Never raise the limit or refactor tests without the user's approval.
- Printed lines are truncated; the full output is in the log.
- On exit 2: stop, do not retry, report as unverifiable.

## Key decisions and limits

- Never writes the host's `venv/` or caches in the repo tree.
- No fallbacks: any failing command ends the run.
- Python-only line coverage; project coverage config and pragmas ignored.

## Host checks

On the host, after changes to `cli.py`, `mcp_podman/` or image files:

1. Cold start creates machine and image, asks for login, opens a session.
2. Only `/project` is mounted from the host, read-write.
3. The saved token is reused; `--login` replaces it.
4. `--mcp-podman` controls only session-labelled containers and refuses
   requests without the bearer token (known gap: `name` is unvalidated).
5. `--worktree feat` creates and reuses `.claude/worktrees/feat`.
