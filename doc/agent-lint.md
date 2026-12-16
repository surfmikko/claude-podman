# Lint harness

## What

`agent-lint` lints the uncommitted changes in the container, fast
enough to run before every commit; `agent-lint --full` lints the whole
tree and adds tools that need it. Each file is linted in full by a
per-language linter with fixed settings, and every finding blocks.
Only Python has a linter; other languages are skipped.

## Architecture

Scripts in `claude_podman/rootfs/opt/agent-test/`, on `PATH` as
`/opt/agent-test`:

- `agent-lint`: dispatcher. Picks the file set (git-tracked and
  untracked, not ignored, not `repos/`), groups files by extension and
  runs the matching linter. Unmapped files are skipped.
- `agent-lint-python`: Python linter. Provisions its tools into the
  sandbox venv shared with `agent-test` and runs them.
- `agent_common.py`: run context, logging, time limit and provisioning,
  shared with `agent-test`.
- The tool set (venv, pyflakes, pylint, radon, bandit, vulture,
  code-quality-analyzer) is installed by `/opt/installer/agent-lint-python`.

Provisioning stamp: `.lint-provisioned` in the venv (`agent-test` has its
own `.provisioned`), rewritten when `agent-lint-python`, the installer or
`agent_common.py` change.

Protocol: a linter gets `--full` (in full mode) and the file paths,
prints one JSON object per finding (`path`, `line`, `tool`, `code`,
`message`) and exits 0 when it ran. Anything else is a tooling failure.
Adding a language is a linter script plus one mapping line.

## Modes

Default (`fast`) lints added, modified and edited-renamed files not yet
committed; `--full` lints every tree file and works on a clean tree.

| Tool | Catches | fast | full |
|---|---|---|---|
| `ast` parse | syntax errors | yes | yes |
| pyflakes | undefined and unused names | yes | yes |
| pylint (all messages) | everything except import errors; 80-char lines | yes | yes |
| radon | complexity over 10 | yes | yes |
| bandit | medium/high security issues | yes | yes |
| vulture | dead code | no | yes |
| code-quality-analyzer | code, architectural and structural smells | no | yes |

## Exit codes

- 0: clean, or nothing to lint.
- 1: findings.
- 2: tooling failed (no git, provisioning, linter crash or timeout,
  bad output), bad usage (`USAGE`) or not run from the repo root
  (`WRONG DIRECTORY`). Never 1, so a broken linter cannot trap an agent.

## Output and logs

The verdict (`CLEAN`, `BLOCKED`, `TOOLING FAILED`, `NOTHING TO LINT`,
`USAGE` or `WRONG DIRECTORY`) with the mode, then findings as `path:line: tool code message` (capped;
the rest stay in the log), then the log path. Each run logs to
`.claude-data/var/log/agent-lint-*.log`, kept one day.

Same output rules as `agent-test`: filtered output, timestamped log of
the run's own checkout with the path printed relative to the run's root,
one-day cleanup; the venv is never cleaned automatically, `/clean-venv`
deletes it (and both stamps).

## Rules for agents

- Before every commit: `agent-lint`, then `agent-test --full`; fix
  every finding and failure first.
- `/lint` and `/ci` run `agent-lint --full` as the Python lint step.
- Touching a file means owning its existing findings.
- No suppression comments or project lint config; exit 2 is reported,
  not retried. Known exceptions: pylint pragmas and vulture `# noqa`
  still suppress (no flag disables them).

## Decisions and limits

- Time limit: `AGENT_TEST_TIMEOUT` (5 minutes) for each tool command; the
  whole run is capped at 3 times that, since a run chains several tools.
  A timeout is exit 2.
- pylint, vulture and radon get empty config files (temp dir, or
  `.claude-data/opt/radon.cfg`), so no project config is read.
- A file that fails the `ast` check is reported as a syntax error and
  skipped by the other tools. Tool stderr goes to `<log>.err`.
- Whole files, not changed lines: code is cleaned up as it is touched.
- Fast mode runs only per-file tools; vulture needs the whole tree.
- vulture reports unused functions, classes and attributes only for
  `_`-prefixed names, so an unused public function is not caught.
- code-quality-analyzer (PyExamine 0.2.3) only has a csv report: the
  `--full` file set is copied to a temp dir under `.claude-data/var/cache/` and
  analyzed in one run with default thresholds, with `var/cache/` as the
  working directory (the tool writes `code_analysis.log` to its cwd); each csv row is a
  finding (code = smell name, severity ignored). It exits 0 even for
  unparseable files, so only a non-zero exit, timeout or missing csv is
  exit 2.
- bandit skips B101 (`assert`), since pytest relies on it.
- Syntax is checked with the venv's Python, which may differ from the
  project's target version.
