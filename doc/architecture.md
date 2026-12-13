# Architecture

## Lifecycle

`claude_podman` (host CLI) starts the Podman machine, builds the image
on first run, generates a per-session bearer token, creates the container,
copies the generated config in and starts it, then cleans up on exit.
The project directory is bind-mounted as `/project`; it is the only
mount, unless the project uses a brain (below).

## Auth

If `~/.cache/claude-podman/auth/token` is missing, the CLI runs
`claude setup-token` in a throwaway container and saves the resulting
token there. Every session injects it as `CLAUDE_CODE_OAUTH_TOKEN`.
`claude-podman --login` redoes the login to replace the token.

## Session config

Nothing is staged on the host. The CLI builds the MCP config
(`~/.claude.json`) and the container's `~/.claude` dir (settings,
memory, agents, commands, status line) in memory and streams them as
a tar into the created container with `podman cp -` before
`podman start`. Files are owned by the container's `claude` user
(uid 1000). Copying instead of bind-mounting avoids single-file mount
breakage when Claude replaces `.claude.json` by rename, and keeps the
MCP bearer token off the host disk.

## Brain mounts

With a brain, `claude_podman/brain.py` bind-mounts the selected lobes
under `/brain` and the session gets the `brain` skill and the
`brain-curator` agent. See `doc/brain.md`.

## Host `venv/`

The bind mount also exposes the host's `venv/`, which has the wrong
OS/arch for the container. `claude_podman/sandbox-rules.md` is
injected into the session's global memory and tells Claude to use
`.claude-data/opt/venv` instead.

## Image files (`rootfs/`)

`claude_podman/rootfs/` mirrors the container's filesystem root and is
copied in one layer (`COPY rootfs/ /`). Adding a file there needs no
Containerfile edit; it does need an image rebuild.

- `opt/statusline-footer`: the status line plugin, loaded with
  `--plugin-dir`.
- `opt/installer/<tool>`: per-session install scripts (no root,
  installs under `~/.local`), for tools with no Debian package such as
  `mongod`. `sandbox-rules.md` tells Claude to prefer
  `sudo apt-get install` and fall back to these.

The `claude` user has passwordless sudo for `apt-get` and `dpkg` only
(`/etc/sudoers.d/claude`). This is effectively container root, since
maintainer scripts run arbitrary code; it is acceptable because the
container is rootless (root maps to a subuid, never host root).

## `mcp_podman` (opt-in, `--mcp-podman`)

MCP server on the host, reached via `host.containers.internal`. It
gives the sandboxed Claude a narrow, session-scoped set of tools:
`container_run`, `container_build`, `container_stop`,
`container_remove`, `container_logs`, `container_list`,
`container_exec`. Requests need the session's bearer token, and
containers/images are labeled with the session ID so a session can
only manage what it created.

## Images

Base image: `python:3-slim-trixie` plus tools, with `claude` installed
by the official script, running as the `claude` user. Other types
(`--type rust`, `--type python`) are
`claude_podman/images/<type>.Containerfile` layered on the base. Adding
a `<type>.Containerfile` there adds an image type.

Rules for project images: prefer `debian:bookworm-slim` or an official
service image; avoid Alpine (musl libc compatibility risk).
