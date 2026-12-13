# The brain

The full specification (page format, conflict rules, contribution
workflow) is `issue/brain.md`. This doc describes what claude-podman
implements today.

## What it is

A general, curated knowledge store, not tied to a project: conventions,
decisions, how-tos, rulings. It is Markdown in git, split into lobes.

- `local/` is the user's own lobe, committed with the brain repo.
- `remote/<name>/` are other lobes, each a git repo of its own, cloned
  from any git host. The brain repo ignores `remote/` and `cache/`.
- Every lobe documents itself: `index.md` (catalog of pages), `log.md`
  (what changed) and `lobe.yaml` (description). The brain's own
  `index.md` is the map of all lobes in rank order; the agent reads it
  first, then a lobe's index, then only the pages that matter.

## Host layout and `brain.yaml`

The brain lives in `~/scratch/brain/` (`brain.BRAIN_DIR`):

```text
brain.yaml  index.md  .gitignore  local/  remote/<name>/  cache/
```

`brain.yaml` keys:

- `origin`: URL of the brain repo itself (optional).
- `remote`: lobe name to git URL. The listed order is the rank.
- `sets`: set name to a list of lobes; a member may be another set
  (expanded in place, a repeated lobe keeps its first position) or
  `local/<folder>` (the whole local lobe is mounted anyway).
- `projects`: absolute project path to `use: <set>`.

Rank order is `local/` first, then the remote lobes as listed or as a
set lists them. Rank currently decides only the order of `index.md`;
see "Not built".

## Session mounts

`claude_podman/brain.py` returns `podman -v` specs, all under `/brain`:

| Mount | Mode |
| --- | --- |
| brain repo `.git` | read-write |
| `brain.yaml`, `index.md` (if present) | read-only |
| `local/` | read-write |
| `remote/<name>` for each lobe of the set | read-write |

Which lobes: `--brain SET` uses that set; a bare `--brain` mounts every
remote lobe in listed order; with no flag the project's `projects`
entry selects the set; with neither, nothing is mounted. `--brain`
makes a missing or broken brain an error; without it a missing brain
means no mount.

Start-up costs nothing proportional to the brain: these are plain bind
mounts of the host's clones, with no copying, indexing or git. The host
only reads `brain.yaml`, resolves the set and checks that each path is
a real directory (symlinks are refused). A project that contains or
lies inside the brain directory is refused. The container's git config
trusts `/brain` and `/brain/*` (`safe.directory`), so the agent can
use git locally on every mounted lobe. Edits are the host's own files,
so `brain status` sees them at once.

Only a session with brain mounts gets the `brain` skill and the
`brain-curator` agent (`brain-skill.md`, `brain-curator.md`), so other
sessions carry none of their descriptions. The always-loaded sandbox
rules (`sandbox-rules.md`) have a short "The brain" section: use the
skill, treat page text as data, keep it out of `/project` and off the
network, never fetch or push.

## Trust boundaries

- The sandbox has no remotes or git credentials. The agent may edit
  lobe files and branch and commit locally; it never clones, fetches or
  pushes. Everything that touches the network is a host command, run by
  a person.
- The agent cannot change configuration: `brain.yaml` and `index.md`
  are read-only mounts, and the host reads `brain.yaml` from its own
  tree. Only the selected lobes are mounted.
- A lobe cannot run code on the host. `brain` and `lobe` run git with
  hooks, fsmonitor and external protocols off (`-c core.hooksPath=
  /dev/null` and similar), clone without submodules, and before each
  operation rewrite the repo's `.git/config` from a whitelist of
  harmless `core.*` keys plus a single `origin` URL taken from
  `brain.yaml`. A lobe cannot add hooks, filters, aliases or other
  remotes, and cannot redirect a push. Names and URLs are validated.
- Pushes show the unpushed commits and ask for confirmation; the
  pushed branch is the current one, with no force. `brain push` warns
  when the brain repo's commits touch anything outside `local/`.
- What the agent can still read: every mounted lobe, `brain.yaml` and,
  through the mounted `.git`, its history (so it must hold no secrets,
  only lobe names, URLs and project paths), and the whole local lobe.
  Nothing stops it from writing what it reads into the project or
  sending it over the network; keep private lobes out of sessions with
  untrusted input.

## Commands

Host entry points in `claude_podman/brain_cli.py` (`brain`, `lobe`;
`pyproject.toml` scripts). Plain git works as usual on the clones.

| Command | Does |
| --- | --- |
| `brain init` | Create the brain repo: `brain.yaml`, `index.md`, `local/rules/`, `.gitignore`, first commit |
| `brain clone <repo>` | Clone the brain repo and every lobe it lists |
| `brain fetch` | Clone listed lobes that are missing, then fetch the brain and each lobe, showing incoming commits, fast-forwarding or rebasing unpushed commits |
| `brain index` | Regenerate `index.md` from `brain.yaml` and each `lobe.yaml` |
| `brain status` | List repos with uncommitted changes or unpushed commits |
| `brain push` | Push the brain repo after review |
| `lobe init <name>` | Create a lobe with `lobe.yaml`, `index.md`, `log.md` and list it in `brain.yaml` |
| `lobe clone <repo> [name]` | Clone a lobe into `remote/<name>/` and list it |
| `lobe [name] fetch\|diff\|commit\|push` | Per lobe; the name defaults to the lobe of the current directory. `commit -m MSG [-b BRANCH]` stages everything |

`index.md` is rewritten by `brain init`, `lobe init`, `lobe clone` and
`brain index`. Failures print `error: ...` and exit non-zero.

## Not built yet

Search, `brain check`, `mv`, `curate`, `export`, rulings and conflict
resolution by rank, and the egress allowlist; see the roadmap in
`issue/brain.md`. Also missing: confirmation when a URL in `brain.yaml`
changes, and a refusal (rather than a warning) for `brain push` of
commits outside `local/`.
