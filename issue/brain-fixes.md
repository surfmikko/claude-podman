# Brain follow-ups

What: follow-ups to `issue/brain.md` stage 1: lint cleanliness of the
brain tests, making the agent aware of the brain, and a faster test run.

Scope: `tests/test_brain.py`, `tests/test_brain_cli.py`, `tests/conftest.py`
(task 1); `claude_podman/sandbox-rules.md`, `claude_podman/brain-skill.md`
(task 2); the slow test files, mainly `tests/test_agent_*.py` (task 3).
No behavior change in `claude_podman/*.py`.

## Tasks

- [ ] 1. Fix every `agent-lint` finding in the files this work added or
  changed: `tests/test_brain.py`, `tests/test_brain_cli.py` and the
  brain parts of `tests/conftest.py` (docstrings, unused fixture
  arguments, fixture-name shadowing, protected access, toplevel
  imports). No suppression comments. Refactor only mechanically; tests
  keep their meaning.
  Done when: `agent-lint` reports nothing for those files and
  `agent-test --full` passes.
- [ ] 2. Tell the agent what the brain is and when to search it. The
  always-loaded `sandbox-rules.md` section "The brain" gets two or three
  sentences: the brain is the user's general, curated knowledge store,
  Markdown lobes in git, not tied to this project (conventions,
  decisions, how-tos, rulings, wiki-style references), present only
  when `/brain` exists. It names the triggers for looking in it: before
  inventing a convention, style or process; when the user mentions
  earlier decisions, "how we do X", the team or the brain; when a task
  touches a domain the index lists. Keep it minimal. The `brain` skill
  `description:` states the same triggers so it is picked up, and its
  body points to `/brain/index.md` as the first read.
  Done when: both files say what the brain is and when to search it,
  without duplicating the full lookup procedure, and `agent-test --full`
  passes.
- [ ] 3. Make `agent-test --full` much faster; it takes about 4 minutes
  and has hit the 5 minute limit. The user approves refactoring the
  tests for this (`doc/agent-test.md` otherwise reserves that to the
  user); the limit stays as is. About 340 of 488 tests are the
  `test_agent_*.py` harness tests, which run real subprocesses, git,
  venv provisioning and nested coverage runs. The logs have no per-test
  timings, so first measure: record each test's duration with a
  temporary hook in `tests/conftest.py` that writes to
  `.claude-data/var/log/`, find the slowest tests, then remove the hook.
  Cut the cost where tests keep their meaning: share expensive setup
  through module- or session-scoped fixtures, replace real provisioning
  or nested runs with stubs where the test is not about them, avoid
  repeated installs. Do not delete tests or weaken assertions, and leave
  behavior of the harness and the CLI unchanged.
  Done when: `agent-test --full` passes in under 2 minutes of its own
  runtime, the same tests still run, and coverage does not drop.
