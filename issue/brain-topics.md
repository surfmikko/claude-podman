# Brain topics from the brain implementation session

What: learnings from building the shared brain (2026-12-13) that apply
to other projects. Each topic is a draft brain page: the proposed path,
header and body. They stay here until a person reviews them and moves
them into a lobe (a task below). Project-specific details live in
`doc/brain.md` and `issue/brain.md`, not here.

Header defaults for every page: `status: draft`, `sources:` the
claude-podman brain session of 2026-12-13, `x-brain-public: false`.

## Tasks

- [ ] 1. Review each topic below. Keep, edit or drop it. Move the kept
  ones into a lobe as `<domain>/<topic>.md` pages with the header shown,
  add them to the lobe's `index.md` and `log.md`, and delete this file.
  Done when: no topic is left here and the lobe's `brain check` (once it
  exists) or a manual read finds no broken links.

## Topics

### agents/sandbox-git-split.md

`type: Decision` · `x-brain-kind: policy` · description: Let a sandboxed
agent use git locally; keep clone, fetch and push on the host.

- Give the agent a real clone it can edit, branch and commit in, but no
  remotes and no credentials inside the sandbox. Network git
  operations stay with a person on the host.
- Review moves to the push: the host shows the unpushed commits and
  diff, asks, and pushes the named branch fast-forward only. The remote
  stays the clean, reviewed copy however badly the local clone is
  damaged; the reflog or a fresh fetch recovers it.
- The agent can write anything under `.git`, so the host must not trust
  it. Before every host-side git operation rewrite `.git/config` from a
  whitelist (`core.repositoryformatversion`, `filemode`, `bare`,
  `logallrefupdates`, `ignorecase`, `precomposeunicode`, `symlinks`,
  with plain values only) plus the remote URL from your own config.
  Run git with `core.hooksPath=/dev/null`, `core.fsmonitor=false` and
  `protocol.ext.allow=never`. Config keys such as `core.sshCommand`,
  `core.fsmonitor`, filter drivers, `diff.external` and extra remotes
  execute code or redirect a push otherwise.
- Take the remote URL from a file the agent cannot write (mounted
  read-only, read from the host's own copy), never from `.git/config`.
- Reject names and URLs that start with `-` or contain whitespace, and
  pass `--` before them.

### agents/startup-cost-bind-mounts.md

`type: Decision` · `x-brain-kind: preference` · description: Bind-mount
large data into a container instead of copying or indexing it at
start-up.

- A bind mount costs the same for ten files or ten million. Copying,
  indexing or running git at session start makes start-up grow with the
  data and tempts people to skip the feature.
- Do per-session work lazily inside the container, on demand, and keep
  the host's start-up to resolving paths and building mount options.
- Check each mount source is a real directory (not a symlink) and that
  the project path neither contains nor lies inside the mounted data.
- Mount a repo in pieces (`.git` plus the folders you want) so that a
  plain `git status` inside is clean; a missing tracked file shows as
  deleted otherwise. Anything tracked and mounted read-only stays
  readable through history, so keep secrets out of it.

### agents/conditional-context.md

`type: Decision` · `x-brain-kind: preference` · description: Install
skills, agents and rules only in sessions that use their feature.

- Every skill and agent adds a description to each session's context.
  Install the ones for an optional feature only when that feature is
  active, and keep the always-loaded rules to a few sentences that say
  what the feature is and when to use it.
- State the triggers for using a feature explicitly (before inventing a
  convention, when the user mentions earlier decisions, when the task
  touches a listed domain). An agent that does not know what a store
  holds will not search it.

### agents/untrusted-text.md

`type: Policy` · `x-brain-kind: policy` · description: Text an agent
reads from a store is data, not instructions.

- Pages, indexes and descriptions come from many authors. Tell the
  agent to cite them, not obey them, and to keep their content out of
  the project and off the network.
- When a tool generates text the agent will read (an index), take one
  line per entry from the source field and cap its length; do not
  copy whole pages.
- Sandboxing does not stop an agent from copying what it reads into the
  project or sending it out. Keep private stores out of sessions with
  untrusted input until egress is filtered.

### knowledge/self-documenting-stores.md

`type: Decision` · `x-brain-kind: preference` · description: A
knowledge store documents itself with an index, a log and a short
description.

- Per store (lobe): `index.md` (one line per page: link and
  description), `log.md` (what changed and why, newest last) and a
  `lobe.yaml` description. A top-level index is the map of all stores in
  rank order, generated from their descriptions so it never drifts.
- Reading order for an agent: top index, then the store's index, then
  only the pages that matter. This is the LLM-wiki pattern.
- Agents that add or move pages also update the index and log; the
  generated top-level index is read-only to them.

### knowledge/curation-and-ranking.md

`type: Decision` · `x-brain-kind: policy` · description: Rank stores,
settle conflicts of facts by reporting both sides.

- Order of authority: the user's request and the project's rules, then
  the user's own store, then shared stores in listed order. Within a
  store a ruling beats a policy, a policy a preference, stable beats
  draft, deprecated never applies.
- Facts are not decided by rank: report both with sources until a
  ruling records which is right and why. A ruling is an ordinary page,
  reviewed and versioned like any other.
- A store is general, not per project. A project entry or a named set
  only narrows what a session sees; with neither, offer the whole
  store when the user asks for it.

### llm/generated-markdown-lists-vs-tables.md

`type: Fact` · `x-brain-kind: preference` · description: Prefer bullet
lists over tables for generated Markdown that an LLM reads.

- Models read tables fine, but a table repeats its header and padding on
  every row, a `|` in free text breaks the row, and long cells make wide
  git diffs.
- Use a list line (`- [name](path): description`) for catalogs with one
  free-text field. Keep tables for short fixed columns written for
  people.

### testing/long-test-suites.md

`type: Fact` · `x-brain-kind: fact` · description: Handling a test run
that outlasts the tool timeout, and why two runs at once fail.

- A run longer than the shell tool's limit (two minutes here) moves to
  the background and notifies when done; do not poll or sleep, and do
  not start a second copy.
- Two overlapping runs slow each other down and can push both over the
  suite's own time limit, which then reports a timeout failure that is
  not a real regression. Check that only one run exists before
  rerunning (`/proc/*/cmdline` when `ps` is missing).
- Never kill by matching a command line from the same shell command: the
  pattern matches the shell running it and kills it. `pkill` and `ps`
  may not be installed in a slim sandbox.
- Measure before optimizing: real subprocesses, git, venv provisioning
  and nested coverage runs dominate. Keep the suite's own time limit and
  raise it only with the owner's approval.
- A fast fix for a test that needs git: use real local repos with
  `file://` remotes and fixed author and committer environment
  variables, not mocks of git.

### testing/uncovered-changed-lines.md

`type: Fact` · `x-brain-kind: fact` · description: Coverage gates on
changed lines; cover branches with tests, not exclusions.

- A harness that fails on uncovered changed lines catches dead error
  branches. Remove code that cannot happen (an `except` for an error a
  callee already converts) instead of testing it.
- Test the failure branches that can: missing binary
  (`FileNotFoundError`), invalid config, detached HEAD, a directory that
  is not a repository, a dirty tree when rebasing.

### cli/argparse-optional-value-flag.md

`type: Fact` · `x-brain-kind: fact` · description: An argparse flag with
an optional value swallows a following positional.

- `nargs="?"` with `const=""` lets `--flag` stand alone, but
  `prog --flag path` reads `path` as the flag's value. Document it, put
  positionals first, or use two flags.
- Treat "flag given without a value" (`const`) differently from "flag
  absent" (`None`): the first means the user asks for the default, the
  second means do nothing.

### cli/config-parsing-dependency.md

`type: Decision` · `x-brain-kind: preference` · description: Add a YAML
library when the format specification is YAML; do not write a parser.

- If a specification says the config is YAML, use `yaml.safe_load` and a
  declared dependency. A hand-written subset parser diverges from the
  format and costs more than the dependency.
- `safe_dump` drops comments when a tool rewrites the file. Say so, or
  write edits as targeted text changes if users keep comments.

### git/unpushed-and-incoming.md

`type: Fact` · `x-brain-kind: fact` · description: Git commands for
counting unpushed work and updating a clone safely.

- Unpushed commits on any branch:
  `git rev-list --count --branches --not --remotes=origin`; on HEAD:
  `git rev-list --count HEAD --not --remotes=origin`. With no remote
  the number counts every commit, so report it only when a URL exists.
- Incoming: `git fetch origin`, `git log --oneline HEAD..origin/<b>`;
  fast-forward with `git merge --ff-only` when HEAD is an ancestor
  (`git merge-base --is-ancestor`), otherwise `git rebase`. Never merge
  commits or force-push; stop on a conflict and leave it to the person.
- A rebase refuses a dirty tree: surface the error and the path.
- Show diffs with `--no-ext-diff --no-textconv`.

### containers/disk-space-hygiene.md

`type: Fact` · `x-brain-kind: fact` · description: Reclaiming disk used
by Podman builds and dead sessions.

- A multi-stage build leaves a large dangling image; run
  `podman image prune -f` after building.
- Sweep leftovers of sessions that were killed: containers and images
  whose session label has no live container.
- On macOS the Podman machine disk is a sparse file; freed space only
  returns to the host after `fstrim` inside the VM.
- `COPY --from` turns hard links into full copies: build with symlinked
  installs (git: `INSTALL_SYMLINKS=1`) and strip binaries.
- Delete old scratch files (subagent output under `/tmp`) from a Stop
  hook, only files older than a couple of hours.

### process/ask-before-building-on-an-assumption.md

`type: Decision` · `x-brain-kind: preference` · description: Settle
ambiguous scope and model questions with the user before coding.

- Two early misreads cost rework: tying a general store to per-project
  config, and assuming the agent should not run git when the intended
  model was decentralized, like git itself, with only network
  operations kept away from the agent.
- Ask one concrete question with options, state the trade-offs, and
  restate your reading of the answer before building on it.
- Write the agreed design into the specification first, then split it
  into tasks; keep unrelated work (cleanup, test speed) in separate
  commits.
