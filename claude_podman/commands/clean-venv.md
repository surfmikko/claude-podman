Delete the sandbox Python virtualenv at `.claude-data/opt/venv/`. Touch
nothing in `.claude-data/` except the venv and `opt/provision.lock`.

Steps:
- Resolve `<repo>/.claude-data/opt/venv` (`<repo>` is the current checkout
  root: `/project` or `/project/.claude/worktrees/<name>`). Check that the
  resolved path is exactly that directory and not the host's `<repo>/venv/`
  or anything outside this checkout's `.claude-data/`. If not, stop.
- Delete the venv together with its stamps (`.provisioned`,
  `.lint-provisioned`, which live inside it) and
  `.claude-data/opt/provision.lock`.
- Report what was deleted, and that the next `agent-test` or `agent-lint`
  run reprovisions the venv.
