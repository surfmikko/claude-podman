Run linters and type checkers on the project. Detect the stack from project
files and run the appropriate tools.

Detection order:
- `pyproject.toml` or `setup.py` present → Python project
  - Run `agent-lint --full` (whole tree); report its exit code (0 passed,
    1 findings, 2 tooling failure such as provisioning, crash, timeout or
    bad output: report, do not retry; nothing to lint is 0) and the log path it prints
  - Run `mypy .` if mypy is available and a `mypy.ini`, `[mypy]` section
    in `pyproject.toml`, or `py.typed` marker exists
- `package.json` present → Node project
  - Run `npx eslint .` if eslint is listed in dependencies
  - Run `npx tsc --noEmit` if typescript is listed in dependencies
- Both present → run both stacks

Collect all output. Report a structured summary:
- Which tools ran
- Pass / fail status per tool
- For failures: file, line, error code, and message (compact, one line each)
- Which tools were skipped and why

If neither stack is detected, say so explicitly rather than reporting
nothing. If a tool is missing, install it per the sandbox rules (pip into the sandbox venv, `node_modules`, or a matching `/opt/installer/<tool>` script), otherwise skip it with a note.
