Run a full local CI check: format verification, lint, and tests. Report a
single structured summary at the end.

Run each stage in order. Do not stop early on failure — run all stages and
collect all results.

Stage 1 — Format check (read-only, do not modify files):
- Python: `black --check .`, `isort --check .`
- Node: `npx prettier --check .`

Stage 2 — Lint:
- Python: `agent-lint --full` (report its exit code and log path on every
  outcome; exit 2 is a tooling failure: report not run, do not retry), `mypy .` if configured
- Node: `npx eslint .`, `npx tsc --noEmit` if typescript present

Stage 3 — Tests:
- Run `agent-test --full` (never `pytest`/`npm test` directly). On exit 2,
  report the stage as not run and stop retrying. Exit 1 includes tests
  that timed out and `UNCOVERED CHANGED LINES` (report them with the
  `coverage:` line; fix with tests, never exclusions): report them as failures, and do not refactor tests
  to fix them.

If a tool is missing, install it per the sandbox rules (pip into the
sandbox venv, `node_modules`, or a matching `/opt/installer/<tool>`
script), otherwise skip it with a note. If
neither `pyproject.toml`/`setup.py` nor `package.json` is present,
report that no recognized toolchain was found instead of an empty
PASS — don't let "nothing to check" read as "nothing wrong."

Final report format:

```
CI Summary
──────────
format   PASS / FAIL   (files with formatting issues, if any)
lint     PASS / FAIL   (error count, if any)
tests    PASS / FAIL   (passed/failed/skipped counts)
──────────
Overall  PASS / FAIL
```

If any stage failed, list the individual failures below the summary table,
grouped by stage, compact (one line per issue where possible).
Write the full summary to
`.claude-data/var/report/ci-<topic>-<YYYYmmdd-HHMM>.md` (topic: the
project or branch) so agents can reference the current project health.
