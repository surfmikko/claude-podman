# Lint cleanliness of the test files

What: `agent-lint --full` reports about 1180 findings in `tests/`. Fix
them all, with no behavior change and no weaker tests.

Rules for every task:

- Fix, never suppress: no `# noqa`, `# pylint:`, `# nosec` or similar
  comments, no exclusions in config (`doc/agent-lint.md`).
- Tests keep their meaning: same assertions, same coverage. Do not
  delete tests. Refactor mechanically; share helpers and fixtures where a
  design smell asks for it.
- Typical fixes: docstrings (C0116, C0115, C0114); fixture shadowing
  (W0621, pyflakes redefinition): define the fixture as
  `@pytest.fixture(name="repo")` on a function with another name, as
  `tests/test_brain.py` does, and import the function under that name;
  `not x` instead of `x == 0` (C1805, C1803, C1804); unused arguments
  (W0613); protected access (W0212); toplevel imports (C0415);
  `check=` on `subprocess.run` (W1510); unused variables; too many
  arguments; long lines.
- The code-quality-analyzer smells (Feature Envy, Shotgun Surgery,
  Improper API Usage, Scattered Functionality, Long File, ...) also
  count. Fix them by real restructuring (a shared helper, a small
  class, a split module), never by renaming around the check. If a
  smell cannot be fixed without hurting the tests, say so in the report
  and leave it.
- Each task owns only the files named. Files import each other inside a
  task, so rename consistently. Do not touch other tasks' files.
- Do NOT run `agent-test`: other tasks run in parallel and overlapping
  runs break each other. Check with `agent-lint --full` and read only
  the findings of your files in its log, and check imports with
  `python -m pyflakes`-level care. The main session runs
  `agent-test --full` at the end.

## Tasks

- [ ] 1. `tests/test_agent_test.py`, `tests/test_agent_test_tools.py`,
  `tests/test_agent_test_coverage.py`,
  `tests/test_agent_test_coverage_other.py`.
  Done when: `agent-lint --full` reports nothing for these files.
- [ ] 2. `tests/test_agent_lint.py`, `tests/test_agent_lint_python.py`,
  `tests/test_agent_lint_python_tools.py`,
  `tests/test_agent_lint_python_cqa.py`.
  Done when: `agent-lint --full` reports nothing for these files.
- [x] 3. `tests/test_agent_common.py`, `tests/test_agent_common_git.py`,
  `tests/test_agent_installer.py`,
  `tests/test_agent_test_coverage_e2e.py`.
  Done when: `agent-lint --full` reports nothing for these files.
- [x] 4. `tests/conftest.py`, `tests/test_cli_args.py`,
  `tests/test_cli_podman.py`, `tests/test_cli_session.py`,
  `tests/test_mcp_server.py`, `tests/test_smoke.py`,
  `tests/test_brain.py`, `tests/test_brain_cli.py`.
  Done when: `agent-lint --full` reports nothing for these files.

## Remaining

All pylint, pyflakes, radon, bandit and vulture findings in `tests/` are
fixed and `agent-test --full` passes. About 140 code-quality-analyzer
smells remain in the test files (Feature Envy, Shotgun Surgery,
Improper API Usage, Scattered Functionality, Unstable Dependency).
They flag the normal shape of a test (one fixture object driven by
several calls) and shared helpers. Fixing them needs either a decision
to accept them or a restructuring that renames around the check. Tasks
1 and 2 stay open until that is decided; 3 and 4 are done apart from
the same smells.
