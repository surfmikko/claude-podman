"""Harness shared by the agent-test test modules (a pytest plugin).

agent-test runs as a subprocess in a temp repo with a stub
`sys.executable` and stub `make`/`pytest` on PATH; they only append their
argv to STUB_LOG, so nothing touches the network, the real venv or
/project/.claude-data (cwd is the temp repo and the environment is
rebuilt from scratch). Test modules load the `repo` fixture with
`pytest_plugins = ["agent_test_stub"]`.
"""
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Optional

import pytest

from agent_helpers import LAUNCHER

SCRIPT = (
    Path(__file__).resolve().parent.parent
    / "claude_podman/rootfs/opt/agent-test/agent-test"
)
DIR = SCRIPT.parent
SSH_REQ = "foo @ git+ssh://git@host/grp/foo.git@v1\n"
COV_DIR = ".claude-data/var/coverage"

__all__ = ["Repo", "repo_fixture"]

# STUB_SEEN: files (relative to cwd) copied to $STUB_LOG.seen/ when run.
LOGGER = (
    '#!/bin/sh\necho "{name} $*" >> "$STUB_LOG"\n'
    'for f in $STUB_SEEN; do mkdir -p "$STUB_LOG.seen";'
    ' cp "$f" "$STUB_LOG.seen/$f"; done\n'
)
MAKE = (
    LOGGER.format(name="make")
    + 'for a; do case $a in VENV=*) mkdir -p "${a#VENV=}";; esac; done\n'
    + 'exit "${STUB_MAKE_EXIT:-0}"\n'
)
PYTEST = (
    LOGGER.format(name="pytest")
    + '[ -n "$STUB_SLEEP" ] && sleep "$STUB_SLEEP"\n'
    + 'exit "${STUB_PYTEST_EXIT:-0}"\n'
)
# `-m coverage <sub> ...` is stubbed too (see tests/test_agent_test_coverage.py
# for the canned JSON). Failing/slow/canned behavior comes from the env:
# STUB_COV_FAIL=<sub> exits 3, `run` exits STUB_PYTEST_EXIT (like coverage
# run does for the tests) after STUB_SLEEP, `json` copies $STUB_COV_JSON to
# the -o file (a "no files, 100%" report when unset).
COVERAGE = r"""
if [ "$1 $2" = "-m coverage" ]; then
  [ "$3" != "$STUB_COV_FAIL" ] || exit 3
  echo "cov-env $3 START=$COVERAGE_PROCESS_START FILE=$COVERAGE_FILE" >> "$STUB_LOG"
  case $3 in
    run)
      [ -z "$STUB_SLEEP" ] || sleep "$STUB_SLEEP"
      [ -z "$COVERAGE_FILE" ] || touch "$COVERAGE_FILE.stub"
      exit "${STUB_PYTEST_EXIT:-0}";;
    report)
      echo "Name Stmts Miss Cover"; echo "TOTAL 10 1 90%"; exit 0;;
    json)
      out=; prev=; rc=
      for a; do
        [ "$prev" = -o ] && out=$a
        case $a in --rcfile=*) rc=${a#--rcfile=};; -o=*) out=${a#-o=};; esac
        prev=$a
      done
      [ -n "$out" ] || out=$(sed -n 's/^output *= *//p' "$rc")
      [ -n "$out" ] || out=coverage.json
      if [ -n "$STUB_COV_JSON" ]; then cp "$STUB_COV_JSON" "$out"
      else echo '{"files": {}, "totals": {"percent_covered": 100.0,'\
' "percent_covered_display": "100"}}' > "$out"; fi
      exit 0;;
  esac
  exit 0
fi
"""
VENV_PYTHON = (
    LOGGER.format(name="venv-python") + COVERAGE
    + 'exit "${STUB_PIP_EXIT:-0}"\n'
)
# Stands in for sys.executable: `-m venv DIR` creates a stub venv.
BASE_PYTHON = f"""#!/bin/sh
echo "base-python $*" >> "$STUB_LOG"
[ "$1 $2" = "-m venv" ] || exit 0
[ -z "$STUB_VENV_EXIT" ] || exit "$STUB_VENV_EXIT"
mkdir -p "$3/bin"
cat > "$3/bin/python" <<'EOS'
{VENV_PYTHON}EOS
cat > "$3/bin/pytest" <<'EOS'
{PYTEST}EOS
chmod +x "$3/bin/python" "$3/bin/pytest"
"""
# Stands in for installer/agent-test-python: creates the stub venv the
# way the real one does (through the base python) unless told to fail.
INSTALLER = (
    LOGGER.format(name="installer")
    + '[ -z "$STUB_INSTALLER_EXIT" ] || exit "$STUB_INSTALLER_EXIT"\n'
    + 'exec base-python -m venv "$PWD/.claude-data/opt/venv"\n'
)
class Repo:
    """A temp repo, the stub tools on its PATH and the agent-test script."""

    def __init__(self, root: Path, bindir: Path, log: Path,
                 script: Path) -> None:
        self.script = script
        self.root = root
        self.bindir = bindir
        self.log = log
        self.env_extra: dict = {}
        self.cwd: Optional[Path] = None  # run here instead of root

    def write(self, rel: str, text: str = "") -> Path:
        """Write `text` to `rel` under the repo root, making directories."""
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        return path

    def run(self, *args: str, **env: str) -> subprocess.CompletedProcess:
        """Run the script with `args` and extra environment variables."""
        full = {
            "PATH": f"{self.bindir}:/usr/bin:/bin",
            "HOME": str(self.root),
            "STUB_LOG": str(self.log),
            **self.env_extra,
            **env,
        }
        return subprocess.run(
            [
                sys.executable, "-I", "-c", LAUNCHER,
                str(self.bindir / "base-python"), str(self.script), *args,
            ],
            cwd=self.cwd or self.root, env=full, capture_output=True, text=True,
            timeout=60, check=False,
        )

    def calls(self, prog: Optional[str] = None) -> list:
        """The logged stub invocations, only those of `prog` when given."""
        if not self.log.exists():
            return []
        lines = self.log.read_text().splitlines()
        return [ln for ln in lines if prog is None or
                ln.split()[0] == prog]

    @property
    def venv(self) -> Path:
        """The sandbox venv the tool provisions."""
        return self.root / ".claude-data/opt/venv"


@pytest.fixture(name="repo")
def repo_fixture(tmp_path: Path) -> Repo:
    """A temp repo with stub tools and a copy of the tool dir."""
    bindir = tmp_path / "bin"
    bindir.mkdir()
    for name, text in (("make", MAKE), ("pytest", PYTEST),
                       ("base-python", BASE_PYTHON)):
        (bindir / name).write_text(text)
        (bindir / name).chmod(0o755)
    root = tmp_path / "repo"
    root.mkdir()
    # Copy of the tool dir next to a stub installer, laid out like the
    # image (opt/agent-test and opt/installer) so ../installer resolves.
    opt = tmp_path / "opt"
    shutil.copytree(DIR, opt / "agent-test",
                    ignore=shutil.ignore_patterns("__pycache__"))
    (opt / "installer").mkdir()
    installer = opt / "installer/agent-test-python"
    installer.write_text(INSTALLER)
    installer.chmod(0o755)
    return Repo(root, bindir, tmp_path / "stub.log",
                opt / "agent-test" / SCRIPT.name)


def python_repo(repo: Repo) -> None:
    """Make `repo` a Python project with a tests directory."""
    repo.write("pyproject.toml", "[project]\nname='x'\n")
    repo.write("tests/test_x.py")


def make_repo(repo: Repo) -> None:
    """Make `repo` a make project whose test target succeeds."""
    repo.write("Makefile", "test:\n\ttrue\n")


def git_commit(repo: Repo, message: str = "init") -> None:
    """git init and commit everything; the run can then find git."""
    git = Path(shutil.which("git") or "/usr/bin/git").parent
    repo.env_extra["PATH"] = f"{repo.bindir}:/usr/bin:/bin:{git}"
    for args in (["init", "-q"], ["add", "-A"],
                 ["-c", "user.name=t", "-c", "user.email=t@t", "commit",
                  "-qm", message]):
        subprocess.run(["git", *args], cwd=repo.root, check=True,
                       capture_output=True)


def seen(repo: Repo, fname: str) -> str:
    """The content `fname` had while the stub tools ran (STUB_SEEN)."""
    return (Path(f"{repo.log}.seen") / fname).read_text()


def run_tool(repo: Repo, tool: Optional[str], *args: str,
             **env: str) -> subprocess.CompletedProcess:
    """Run `tool` (None: the dispatcher) in the repo."""
    # Repo.run launches repo.script (the copy next to the stub installer),
    # so point it at the requested tool.
    repo.script = repo.script.parent / (tool or "agent-test")
    return repo.run(*args, **env)


def log_text(repo: Repo) -> str:
    """The text of the run's only log file."""
    (log,) = (repo.root / ".claude-data/var/log").glob("agent-test-*")
    return log.read_text()


def cov_calls(repo: Repo) -> list:
    """The `-m coverage` calls of the stub venv python."""
    return [c for c in repo.calls("venv-python") if " -m coverage " in c]


def rcfile(repo: Repo) -> str:
    """The `--rcfile` the first coverage call was given."""
    return re.search(r"--rcfile=(\S+)", cov_calls(repo)[0])[1]


def cov_run_env(repo: Repo) -> str:
    """The coverage environment the stub saw on `coverage run`."""
    (env,) = [c for c in repo.calls("cov-env")
              if c.startswith("cov-env run")]
    return env
