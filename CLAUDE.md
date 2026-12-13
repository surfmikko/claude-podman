# claude-podman

Run Claude Code in a sandboxed Podman container with read-write access
to the project directory and nothing else. There is no `claude` on the
host; it only runs inside the container.

# Rules

## Design

- KISS: simple, readable, straightforward code; no clever hacks.
- Convention over configuration.

## Versioning

- Semantic versioning (`MAJOR.MINOR.PATCH`): breaking CLI or behavior
  change bumps MAJOR (MINOR while 0.x), new feature or option MINOR,
  fix PATCH.
- The version lives only in `claude_podman/__version__.py`
  (`pyproject.toml` reads it). Bump it in the commit that makes the
  change; the user tags and releases.

# Sandbox rules

`claude_podman/sandbox-rules.md` is copied into the container as its
global `~/.claude/CLAUDE.md`. Edit the source file, never the copy;
agents and commands refer to it as "the sandbox rules".

# Docs (read the relevant one before working)

Read the relevant doc before working in its area.

- `doc/architecture.md`: lifecycle, auth, session directory, image
  files (`rootfs/`), images and image types, and the MCP server. Read
  before changing those.
- `doc/brain.md`: the shared brain: layout, `/brain` mounts, trust
  boundaries, the `brain` and `lobe` commands. Read before changing
  them.
- `doc/agent-test.md`: the `agent-test` harness: modes, exit codes,
  overrides, coverage. Read before running or changing tests.
- `doc/agent-lint.md`: the `agent-lint` tool and its rules.
- `doc/worktrees.md`: `--worktree` sessions.
- `issue/`: one file per piece of work in progress (`<name>.md`); work
  from the next unchecked task.
