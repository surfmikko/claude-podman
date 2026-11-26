# Remove semble

Drop the `semble` code-search CLI and everything installed only for it
(uv, Python 3.13, the embedding model, the index). Claude falls back to
`rg` and the `explorer` agent. Version bump: see task 5.
Verify with `agent-lint`, then
`agent-test --full`; the image build itself can't run in the sandbox.

## Tasks

- [~] 1. `claude_podman/images/base.Containerfile`: remove the "Local
  code search" block (the `pip install uv` / `uv tool install semble` /
  model-download / `uv cache clean` / `pip uninstall uv` RUN, its
  comment, `ARG TARGETARCH` and `ENV SEMBLE_CACHE_LOCATION`). Check
  nothing else in the base or the `<type>.Containerfile` files uses
  `TARGETARCH`, uv or the uv-managed Python 3.13 before removing it
  (`rg -n 'TARGETARCH|uv |3\.13' claude_podman/`); keep what other
  files need. Host verification: `[~]` rebuild the base image and
  check `claude` still starts and the image is smaller.
- [x] 2. `claude_podman/sandbox-rules.md`: delete the "Code search"
  section (lines about `semble search`/`find-related`, the index in
  `/project/.claude-index/`, `semble clear`) and the
  `.claude-index/` exception in the `.claude-data/` section. Tell
  Claude to use `rg` and the `explorer` agent instead, in one line if
  anything is kept.
- [x] 3. `claude_podman/agents/explorer.md`: remove the "try `semble
  search` first" line; keep the rest. Check the other agent and command
  files (`rg -n -i semble claude_podman/`) show nothing left.
- [x] 4. Docs: `doc/architecture.md`: delete the "Code search
  (`semble`)" section. `claude_podman/cli.py:54` comment: drop "or the
  semble index" (the memory note is about tests sharing the VM). Check
  `README.md` and `doc/` for other mentions (`rg -n -i
  'semble|claude-index' .`).
- [x] 5. `.gitignore`: remove `.claude-index/`. Existing indexes stay on
  disk under `.claude-index/`; note in the commit message that users can
  delete that directory (the tool no longer manages it). Bump
  `claude_podman/__version__.py` per `CLAUDE.md`.
