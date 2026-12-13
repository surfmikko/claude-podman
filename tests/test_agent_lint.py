"""agent-lint (the dispatcher) run as a subprocess in temp git repos.

A copy of the dispatcher sits next to agent_common.py and a stub
`agent-lint-python` in a temp tool directory, so no real linter, venv or
/project/.claude-data is touched (cwd is the temp repo, the environment
is rebuilt from scratch). The stub appends its argv, one argument per
line, to STUB_LOG and prints one finding per file it is given.
Stub controls: STUB_FINDINGS=none (no output), STUB_RAW (printed as is),
STUB_EXIT (exit code), STUB_COUNT (findings per file), STUB_MESSAGE.
"""
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

SRC = (Path(__file__).resolve().parent.parent
       / "claude_podman/rootfs/opt/agent-test")
PATH = "/usr/local/bin:/usr/bin:/bin"
STUB = r"""#!/bin/sh
printf '%s\n' "$@" >> "$STUB_LOG"
echo "log=$AGENT_LINT_LOG" >> "$STUB_LOG.env"
echo "raw tool output" >> "$AGENT_LINT_LOG"
[ -z "$STUB_RAW" ] || printf '%s\n' "$STUB_RAW"
[ "$STUB_FINDINGS" = none ] || [ -n "$STUB_RAW" ] || for f; do
  [ "$f" = --full ] && continue
  i=0
  while [ "$i" -lt "${STUB_COUNT:-1}" ]; do
    i=$((i + 1))
    printf '{"path": "%s", "line": %s, "tool": "stub", "code": "S%s",' \
      "$f" "$i" "$i"
    printf ' "message": "%s"}\n' "${STUB_MESSAGE:-problem}"
  done
done
exit "${STUB_EXIT:-0}"
"""


class Repo:
    """A temp git repo with a copy of the dispatcher and a stub linter."""
    def __init__(self, root: Path, tools: Path, log: Path) -> None:
        """Create the temp repo layout."""
        self.root, self.tools, self.log = root, tools, log
        self.cwd = root

    def write(self, rel: str, text: str = "x = 1\n") -> Path:
        """Write `text` to `rel` under the repo root."""
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        return path

    def git(self, *args: str) -> None:
        """Run git in the repo."""
        subprocess.run(["git", *args], cwd=self.root, check=True,
                       capture_output=True, env=self.env())

    def commit(self) -> None:
        """Commit everything."""
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "c")

    def env(self, **extra: str) -> dict:
        """The environment for subprocesses, plus `extra`."""
        return {
            "PATH": PATH, "HOME": str(self.root),
            "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_SYSTEM": "/dev/null",
            "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t",
            "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t",
            "STUB_LOG": str(self.log), **extra,
        }

    def run(self, *args: str, **env: str) -> subprocess.CompletedProcess:
        """Run the dispatcher with `args`, the stub controls in `env`."""
        return subprocess.run(
            [sys.executable, str(self.tools / "agent-lint"), *args],
            cwd=self.cwd, env=self.env(**env), capture_output=True,
            text=True, timeout=60, check=False)

    def linted(self) -> list:
        """Files the linter was given (sorted), without --full."""
        if not self.log.exists():
            return []
        lines = self.log.read_text().splitlines()
        return sorted(ln for ln in lines if ln != "--full")

    def linter_args(self) -> list:
        """Every argument the stub linter received."""
        return self.log.read_text().splitlines() if self.log.exists() else []

    @property
    def logs(self) -> list:
        """Files in the repo's log directory, sorted."""
        return sorted((self.root / ".claude-data/var/log").glob("*"))


@pytest.fixture(name="repo")
def repo_fixture(tmp_path: Path) -> Repo:
    """A fresh repo."""
    tools = tmp_path / "tools"
    tools.mkdir()
    shutil.copy(SRC / "agent_common.py", tools)
    if (SRC / "agent-lint").exists():
        shutil.copy(SRC / "agent-lint", tools)
    stub = tools / "agent-lint-python"
    stub.write_text(STUB)
    stub.chmod(0o755)
    root = tmp_path / "repo"
    root.mkdir()
    r = Repo(root, tools, tmp_path / "stub.log")
    r.git("init", "-q")
    return r


@pytest.fixture(name="committed")
def committed_fixture(repo: Repo) -> Repo:
    """A repo with a.py, b.py, notes.txt committed."""
    for name in ("a.py", "b.py", "notes.txt"):
        repo.write(name)
    repo.commit()
    return repo


def out(proc: subprocess.CompletedProcess) -> str:
    """Both output streams of a finished process."""
    return proc.stdout + proc.stderr


# -- file selection, default mode ----------------------------------------

def test_modified_file_is_linted(committed):
    """Modified file is linted."""
    committed.write("a.py", "x = 2\n")
    proc = committed.run()
    assert proc.returncode == 1, out(proc)
    assert committed.linted() == ["a.py"]


def test_untracked_and_added_files_are_linted(committed):
    """Untracked and added files are linted."""
    committed.write("new.py")
    committed.write("staged.py")
    committed.git("add", "staged.py")
    proc = committed.run()
    assert proc.returncode == 1, out(proc)
    assert committed.linted() == ["new.py", "staged.py"]


def test_deleted_file_is_not_linted(committed):
    """Deleted file is not linted."""
    (committed.root / "a.py").unlink()
    committed.write("b.py", "x = 3\n")
    proc = committed.run()
    assert proc.returncode == 1, out(proc)
    assert committed.linted() == ["b.py"]


def test_only_deleted_files_is_nothing_to_lint(committed):
    """Only deleted files is nothing to lint."""
    (committed.root / "a.py").unlink()
    proc = committed.run()
    assert not proc.returncode, out(proc)
    assert "NOTHING TO LINT" in out(proc)
    assert committed.linted() == []


def test_pure_rename_is_not_linted(committed):
    """Pure rename is not linted."""
    committed.git("mv", "a.py", "renamed.py")
    proc = committed.run()
    assert not proc.returncode, out(proc)
    assert "NOTHING TO LINT" in out(proc)
    assert committed.linted() == []


def test_edited_rename_is_linted_under_new_name(repo):
    """Edited rename is linted under new name."""
    body = "".join(f"line_{i} = {i}\n" for i in range(30))
    repo.write("old.py", body)
    repo.commit()
    repo.git("mv", "old.py", "new.py")
    repo.write("new.py", body + "extra = 1\n")
    proc = repo.run()
    assert proc.returncode == 1, out(proc)
    assert repo.linted() == ["new.py"]


def test_ignored_paths_are_not_linted(committed):
    """Ignored paths are not linted."""
    committed.write(".gitignore", "build/\nvenv/\n")
    committed.write("build/gen.py")
    committed.write("venv/lib.py")
    committed.write("c.py")
    proc = committed.run()
    assert proc.returncode == 1, out(proc)
    assert committed.linted() == ["c.py"]


def test_repos_directory_is_not_linted(committed):
    """Repos directory is not linted."""
    committed.write("repos/clone/x.py")
    committed.write("c.py")
    proc = committed.run()
    assert proc.returncode == 1, out(proc)
    assert committed.linted() == ["c.py"]


def test_no_commits_yet_every_tree_file_counts(repo):
    """No commits yet every tree file counts."""
    repo.write("a.py")
    repo.write("sub/b.py")
    repo.write("ignored.py")
    repo.write(".gitignore", "ignored.py\n")
    proc = repo.run()
    assert proc.returncode == 1, out(proc)
    assert repo.linted() == ["a.py", "sub/b.py"]


def test_committed_files_are_not_linted_in_default_mode(committed):
    """Committed files are not linted in default mode."""
    committed.write("c.py")
    committed.run()
    assert "a.py" not in committed.linted()
    assert "b.py" not in committed.linted()


# -- --full ---------------------------------------------------------------

def test_full_lints_every_tree_file(committed):
    """Full lints every tree file."""
    committed.write(".gitignore", "build/\n")
    committed.write("build/gen.py")
    committed.write("repos/clone/x.py")
    committed.write("sub/c.py")
    committed.commit()
    proc = committed.run("--full")
    assert proc.returncode == 1, out(proc)
    assert committed.linted() == ["a.py", "b.py", "sub/c.py"]


def test_full_works_on_a_clean_tree_and_passes_full(committed):
    """Full works on a clean tree and passes full."""
    proc = committed.run("--full")
    assert proc.returncode == 1, out(proc)
    assert "--full" in committed.linter_args()
    assert committed.linted() == ["a.py", "b.py"]


def test_default_mode_does_not_pass_full(committed):
    """Default mode does not pass full."""
    committed.write("a.py", "x = 2\n")
    committed.run()
    assert "--full" not in committed.linter_args()


def test_full_includes_untracked_files(committed):
    """Full includes untracked files."""
    committed.write("new.py")
    committed.run("--full")
    assert committed.linted() == ["a.py", "b.py", "new.py"]


# -- nothing to lint --------------------------------------------------------

def test_no_uncommitted_changes(committed):
    """No uncommitted changes."""
    proc = committed.run()
    assert not proc.returncode, out(proc)
    assert "agent-lint: NOTHING TO LINT: no uncommitted changes" in out(proc)
    assert committed.linted() == []


def test_changed_files_without_a_linter(committed):
    """Changed files without a linter."""
    committed.write("notes.txt", "changed\n")
    committed.write("new.md", "# hi\n")
    proc = committed.run()
    assert not proc.returncode, out(proc)
    assert ("agent-lint: NOTHING TO LINT: no changed files with a linter"
            in out(proc))
    assert committed.linter_args() == []


def test_full_with_no_file_with_a_linter(repo):
    """Full with no file with a linter."""
    repo.write("notes.txt")
    repo.commit()
    proc = repo.run("--full")
    assert not proc.returncode, out(proc)
    assert ("agent-lint: NOTHING TO LINT: no files with a linter"
            in out(proc))


def test_full_on_empty_repo(repo):
    """Full on empty repo."""
    proc = repo.run("--full")
    assert not proc.returncode, out(proc)
    assert "NOTHING TO LINT: no files with a linter" in out(proc)


def test_unmapped_files_are_skipped_silently(committed):
    """Unmapped files are skipped silently."""
    committed.write("notes.txt", "changed\n")
    committed.write("a.py", "x = 2\n")
    proc = committed.run()
    assert committed.linted() == ["a.py"]
    assert "notes.txt" not in out(proc)


# -- verdict, exit codes ----------------------------------------------------

def test_clean_fast(committed):
    """Clean fast."""
    committed.write("a.py", "x = 2\n")
    proc = committed.run(STUB_FINDINGS="none")
    assert not proc.returncode, out(proc)
    assert "agent-lint: CLEAN (fast)" in out(proc)


def test_clean_full(committed):
    """Clean full."""
    proc = committed.run("--full", STUB_FINDINGS="none")
    assert not proc.returncode, out(proc)
    assert "agent-lint: CLEAN (full)" in out(proc)


def test_blocked_fast_lists_findings(committed):
    """Blocked fast lists findings."""
    committed.write("a.py", "x = 2\n")
    proc = committed.run(STUB_MESSAGE="bad thing")
    assert proc.returncode == 1, out(proc)
    assert "agent-lint: BLOCKED (fast)" in proc.stdout
    assert "a.py:1: stub S1 bad thing" in proc.stdout


def test_blocked_full_header(committed):
    """Blocked full header."""
    proc = committed.run("--full")
    assert proc.returncode == 1, out(proc)
    assert "agent-lint: BLOCKED (full)" in proc.stdout
    assert "b.py:1: stub S1 problem" in proc.stdout


def test_linter_exit_zero_with_findings_is_blocked_not_failed(committed):
    """Linter exit zero with findings is blocked not failed."""
    committed.write("a.py", "x = 2\n")
    proc = committed.run(STUB_EXIT="0")
    assert proc.returncode == 1
    assert "TOOLING FAILED" not in out(proc)


def test_linter_crash_is_exit_2(committed):
    """Linter crash is exit 2."""
    committed.write("a.py", "x = 2\n")
    proc = committed.run(STUB_EXIT="3", STUB_FINDINGS="none")
    assert proc.returncode == 2, out(proc)
    assert "agent-lint: TOOLING FAILED" in out(proc)
    assert "BLOCKED" not in out(proc)


@pytest.mark.parametrize("raw", [
    "this is not json",
    "[1, 2]",
    '{"path": "a.py"}',
    '{"path": "a.py", "line": 1, "tool": "t", "code": "C"',
])
def test_unparseable_linter_output_is_exit_2(committed, raw):
    """Unparseable linter output is exit 2."""
    committed.write("a.py", "x = 2\n")
    proc = committed.run(STUB_RAW=raw)
    assert proc.returncode == 2, out(proc)
    assert "TOOLING FAILED" in out(proc)


def test_missing_linter_script_is_exit_2(committed):
    """Missing linter script is exit 2."""
    (committed.tools / "agent-lint-python").unlink()
    committed.write("a.py", "x = 2\n")
    proc = committed.run()
    assert proc.returncode == 2, out(proc)
    assert "TOOLING FAILED" in out(proc)


def test_dispatcher_crash_is_exit_2(committed):
    """Dispatcher crash is exit 2."""
    committed.write("a.py", "x = 2\n")
    (committed.root / ".claude-data").write_text("not a directory")
    proc = committed.run()
    assert proc.returncode == 2, out(proc)
    assert "agent-lint: TOOLING FAILED" in out(proc)


def test_stop_text_is_printed_on_tooling_failure(committed):
    """Stop text is printed on tooling failure."""
    committed.write("a.py", "x = 2\n")
    proc = committed.run(STUB_EXIT="3")
    assert "Do not retry" in proc.stdout


def test_unknown_argument_is_not_a_clean_run(committed):
    """Unknown argument is not a clean run."""
    proc = committed.run("--bogus")
    assert proc.returncode == 2, out(proc)
    assert "agent-lint:" in out(proc)


# -- no git, wrong directory -----------------------------------------------

def test_no_git_is_exit_2(tmp_path):
    """No git is exit 2."""
    tools = tmp_path / "tools"
    tools.mkdir()
    shutil.copy(SRC / "agent_common.py", tools)
    if (SRC / "agent-lint").exists():
        shutil.copy(SRC / "agent-lint", tools)
    plain = tmp_path / "plain"
    plain.mkdir()
    (plain / "a.py").write_text("x = 1\n")
    # a PATH without git: the command cannot run
    bare = tmp_path / "bin"
    bare.mkdir()
    proc = subprocess.run(
        [sys.executable, str(tools / "agent-lint")], cwd=plain,
        env={"PATH": str(bare), "HOME": str(plain)},
        capture_output=True, text=True, timeout=60, check=False)
    assert proc.returncode == 2, out(proc)
    assert "TOOLING FAILED" in out(proc)


def test_not_a_git_checkout_is_exit_2(tmp_path):
    """Not a git checkout is exit 2."""
    tools = tmp_path / "tools"
    tools.mkdir()
    shutil.copy(SRC / "agent_common.py", tools)
    if (SRC / "agent-lint").exists():
        shutil.copy(SRC / "agent-lint", tools)
    plain = tmp_path / "plain"
    plain.mkdir()
    proc = subprocess.run(
        [sys.executable, str(tools / "agent-lint")], cwd=plain,
        env={"PATH": PATH, "HOME": str(plain),
             "GIT_CEILING_DIRECTORIES": str(tmp_path)},
        capture_output=True, text=True, timeout=60, check=False)
    assert proc.returncode == 2, out(proc)
    assert "agent-lint: TOOLING FAILED" in out(proc)


@pytest.mark.parametrize("args", [(), ("--full",)])
def test_wrong_directory_from_a_subdirectory(committed, args):
    """Wrong directory from a subdirectory."""
    sub = committed.root / "sub"
    sub.mkdir()
    committed.cwd = sub
    proc = committed.run(*args)
    assert proc.returncode == 2, out(proc)
    assert "agent-lint: WRONG DIRECTORY" in out(proc)
    assert committed.linter_args() == []
    assert not (sub / ".claude-data").exists()


# -- output rules, log -------------------------------------------------------

def test_finding_cap_at_50_with_count_of_the_rest(committed):
    """Finding cap at 50 with count of the rest."""
    committed.write("a.py", "x = 2\n")
    proc = committed.run(STUB_COUNT="60")
    assert proc.returncode == 1, out(proc)
    shown = [ln for ln in proc.stdout.splitlines()
             if ln.startswith("a.py:")]
    assert len(shown) == 50
    assert "10" in proc.stdout.split("a.py:50:")[1]  # the rest, counted


def test_long_finding_line_is_cut_to_200(committed):
    """Long finding line is cut to 200."""
    committed.write("a.py", "x = 2\n")
    proc = committed.run(STUB_MESSAGE="y" * 500)
    assert proc.returncode == 1, out(proc)
    assert "a.py:1: stub S1" in proc.stdout
    assert all(len(ln) <= 200 for ln in proc.stdout.splitlines())
    assert "y" * 500 not in proc.stdout


def test_log_name_location_and_relative_path(committed):
    """Log name location and relative path."""
    committed.write("a.py", "x = 2\n")
    proc = committed.run()
    logs = committed.logs
    assert [p.name for p in logs if p.suffix == ".log"], logs
    log = [p for p in logs if p.suffix == ".log"][0]
    assert log.parent == committed.root / ".claude-data/var/log"
    assert (time.strftime("%Y%m%d") in log.name
            or log.name.startswith("agent-lint-"))
    assert log.name.startswith("agent-lint-")
    assert f"log: .claude-data/var/log/{log.name}" in proc.stdout
    assert str(committed.root) not in proc.stdout


def test_log_has_raw_tool_output_and_linter_gets_its_path(committed):
    """Log has raw tool output and linter gets its path."""
    committed.write("a.py", "x = 2\n")
    committed.run()
    log = [p for p in committed.logs if p.name.startswith("agent-lint-")][0]
    assert "raw tool output" in log.read_text()
    env_line = Path(str(committed.log) + ".env").read_text().strip()
    assert env_line == f"log={log}" or env_line.endswith(log.name)


def test_output_is_filtered_to_verdict_findings_and_log(committed):
    """Output is filtered to verdict findings and log."""
    committed.write("a.py", "x = 2\n")
    proc = committed.run()
    assert "raw tool output" not in out(proc)
    lines = [ln for ln in proc.stdout.splitlines() if ln.strip()]
    assert lines[0].startswith("agent-lint: BLOCKED (fast)")
    assert lines[-1].startswith("log: ")


def test_data_dir_is_created_and_ignored_by_git(committed):
    """Data dir is created and ignored by git."""
    committed.write("a.py", "x = 2\n")
    committed.run()
    data = committed.root / ".claude-data"
    assert (data / ".gitignore").read_text() == "*\n"
    status = subprocess.run(["git", "status", "--porcelain"],
                            cwd=committed.root, capture_output=True,
                            text=True, env=committed.env(),
                            check=False).stdout
    assert ".claude-data" not in status


def test_real_project_data_dir_is_untouched(committed):
    """Real project data dir is untouched."""
    before = os.path.exists("/project/.claude-data/var/log") and sorted(
        os.listdir("/project/.claude-data/var/log"))
    committed.write("a.py", "x = 2\n")
    committed.run()
    after = os.path.exists("/project/.claude-data/var/log") and sorted(
        os.listdir("/project/.claude-data/var/log"))
    assert before == after
