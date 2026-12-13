"""The agent-lint-python and agent-test-python installers, each run as a
subprocess in a temp repo.

The script runs through a launcher that sets `sys.executable` to a stub
base Python (as in test_agent_test.py). The stub creates a stub venv
whose `python -m pip` and `pip` keep a tiny package database in
STUB_DB and log every call to STUB_LOG, so nothing touches the network,
the real venv or /project/.claude-data.
"""
import os
import subprocess
import sys
from pathlib import Path
from typing import NamedTuple

import pytest

from agent_helpers import LAUNCHER, git

class Installer(NamedTuple):
    """What a test needs to know about one installer."""

    packages: list
    dropped: str
    mixed_case: str


INSTALLERS = {
    "agent-lint-python": Installer(
        ["pyflakes", "pylint", "radon", "bandit", "vulture",
         "code-quality-analyzer"],
        "radon",
        "PyFlakes\nPylint\nRadon\nBandit\nVulture\n"
        "Code_Quality.Analyzer\n",
    ),
    "agent-test-python": Installer(
        ["coverage", "pytest-reportlog"],
        "coverage",
        "Coverage\nPytest_ReportLog\n",
    ),
}

# `install ...` records packages; list/freeze/show answer from them.
PIP = r"""#!/bin/sh
# usage: pip-stub NAME ARGS...  (NAME is only for the log)
name=$1; shift
echo "$name $*" >> "$STUB_LOG"
[ -n "$STUB_PIP_EXIT" ] && [ "$1" = install ] && exit "$STUB_PIP_EXIT"
case $1 in
install)
    shift
    for a; do case $a in -*) ;; *) echo "$a" >> "$STUB_DB";; esac; done
    ;;
list|freeze)
    sed 's/$/==1.0/' "$STUB_DB" 2>/dev/null
    ;;
show)
    grep -qx "$2" "$STUB_DB" 2>/dev/null || exit 1
    echo "Name: $2"
    ;;
esac
exit 0
"""
BASE_PYTHON = f"""#!/bin/sh
echo "base-python $*" >> "$STUB_LOG"
[ "$1 $2" = "-m venv" ] || exit 0
[ -z "$STUB_VENV_EXIT" ] || exit "$STUB_VENV_EXIT"
mkdir -p "$3/bin"
cat > "$3/bin/pip-stub" <<'EOS'
{PIP}EOS
printf '#!/bin/sh\\nexec "%s" venv-python "$@"\\n' \\
    "$3/bin/pip-stub" > "$3/bin/pip-py"
printf '#!/bin/sh\\n[ "$1 $2" = "-m pip" ] && shift 2\\n' > "$3/bin/python"
printf 'exec "%s" "venv-python-m-pip" "$@"\\n' "$3/bin/pip-stub" \\
    >> "$3/bin/python"
printf '#!/bin/sh\\nexec "%s" pip "$@"\\n' "$3/bin/pip-stub" \\
    > "$3/bin/pip"
chmod +x "$3/bin/pip-stub" "$3/bin/pip-py" "$3/bin/python" "$3/bin/pip"
"""
class Repo:
    """A temp git repo plus stub base Python and pip logs for one installer."""

    def __init__(self, root: Path, tmp: Path, name: str) -> None:
        self.root = root
        self.tmp = tmp
        self.name = name
        self.spec = INSTALLERS[name]
        self.base.write_text(BASE_PYTHON)
        self.base.chmod(0o755)
        self.log.touch()
        self.home.mkdir()

    @property
    def script(self) -> Path:
        """The installer script under test."""
        return (Path(__file__).resolve().parent.parent
                / "claude_podman/rootfs/opt/installer" / self.name)

    @property
    def log(self) -> Path:
        """The stub call log."""
        return self.tmp / "stub.log"

    @property
    def db(self) -> Path:
        """The stub package database."""
        return self.tmp / "stub.db"

    @property
    def base(self) -> Path:
        """The stub base Python."""
        return self.tmp / "base-python"

    @property
    def home(self) -> Path:
        """The HOME the installer runs with."""
        return self.tmp / "home"

    @property
    def venv(self) -> Path:
        """The shared venv the installer creates."""
        return self.root / ".claude-data/opt/venv"

    def run(self, **env: str) -> subprocess.CompletedProcess:
        """Run the installer script through the stub launcher."""
        full = {
            "PATH": "/usr/bin:/bin",
            "HOME": str(self.home),
            "STUB_LOG": str(self.log),
            "STUB_DB": str(self.db),
            **env,
        }
        return subprocess.run(
            [sys.executable, "-c", LAUNCHER, str(self.base), str(self.script)],
            cwd=self.root,
            env=full,
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )

    def calls(self) -> list:
        """Every logged call."""
        return self.log.read_text().splitlines()

    def installs(self) -> list:
        """Every logged pip `install` call."""
        return [c for c in self.calls() if " install" in c]

    def installed(self) -> set:
        """Packages in the stub database."""
        text = self.db.read_text() if self.db.exists() else ""
        return set(text.split())


@pytest.fixture(name="repo", params=list(INSTALLERS))
def repo_fixture(request: pytest.FixtureRequest, tmp_path: Path) -> Repo:
    """A Repo for each installer."""
    root = tmp_path / "repo"
    root.mkdir()
    git(root, "init", "-q")
    return Repo(root, tmp_path, request.param)


def test_installer_script_exists_and_is_executable(repo: Repo) -> None:
    """Installer script exists and is executable."""
    assert repo.script.is_file()
    assert os.access(repo.script, os.X_OK)


def test_first_run_succeeds(repo: Repo) -> None:
    """First run succeeds."""
    result = repo.run()
    assert not result.returncode, result.stderr


def test_creates_shared_venv_with_base_python(repo: Repo) -> None:
    """Creates shared venv with base python."""
    repo.run()
    assert f"base-python -m venv {repo.venv}" in repo.calls()
    assert (repo.venv / "bin").is_dir()


def test_installs_the_full_package_list(repo: Repo) -> None:
    """Installs the full package list."""
    repo.run()
    assert repo.installed() == set(repo.spec.packages)


def test_installs_into_the_venv_not_the_base_python(repo: Repo) -> None:
    """Installs into the venv not the base python."""
    repo.run()
    installs = repo.installs()
    assert installs
    # Logged by the stubs that live in the venv's bin/, never by base python.
    assert all(c.startswith("venv-python-m-pip install") for c in installs)
    assert not [
        c for c in repo.calls()
        if c.startswith("base-python") and "pip" in c
    ]


def test_second_run_does_nothing(repo: Repo) -> None:
    """Second run does nothing."""
    repo.run()
    before = repo.calls()
    installs = len(repo.installs())
    result = repo.run()
    assert not result.returncode, result.stderr
    assert len(repo.installs()) == installs
    assert not [
        c for c in repo.calls()[len(before):] if c.startswith("base-python")
    ]


def test_existing_venv_is_not_recreated(repo: Repo) -> None:
    """Existing venv is not recreated."""
    repo.run()
    repo.run()
    venv_calls = [c for c in repo.calls() if "-m venv" in c]
    assert len(venv_calls) == 1


def test_missing_package_is_installed_again(repo: Repo) -> None:
    """Missing package is installed again."""
    repo.run()
    kept = [p for p in repo.spec.packages if p != repo.spec.dropped]
    repo.db.write_text("\n".join(kept) + "\n")
    before = len(repo.installs())
    result = repo.run()
    assert not result.returncode, result.stderr
    assert len(repo.installs()) > before
    assert repo.spec.dropped in repo.installed()


def test_host_venv_is_never_touched(repo: Repo) -> None:
    """Host venv is never touched."""
    host = repo.root / "venv"
    (host / "bin").mkdir(parents=True)
    marker = host / "marker"
    marker.write_text("host")
    repo.run()
    repo.run()
    assert (repo.venv / "bin").is_dir()  # the installer did run
    assert sorted(p.name for p in host.rglob("*")) == ["bin", "marker"]
    assert marker.read_text() == "host"
    assert not [c for c in repo.calls() if str(host) in c]


def test_venv_creation_failure_is_nonzero(repo: Repo) -> None:
    """Venv creation failure is nonzero."""
    result = repo.run(STUB_VENV_EXIT="1")
    assert f"base-python -m venv {repo.venv}" in repo.calls()
    assert result.returncode
    assert repo.installed() == set()


def test_pip_failure_is_nonzero(repo: Repo) -> None:
    """Pip failure is nonzero."""
    result = repo.run(STUB_PIP_EXIT="1")
    assert repo.installs()  # it tried to install
    assert result.returncode


def test_venv_dir_without_python_is_recreated(repo: Repo) -> None:
    """Venv dir without python is recreated."""
    (repo.venv / "bin").mkdir(parents=True)  # interrupted earlier creation
    result = repo.run()
    assert not result.returncode, result.stderr
    assert f"base-python -m venv {repo.venv}" in repo.calls()
    assert (repo.venv / "bin/python").exists()
    assert repo.installed() == set(repo.spec.packages)


def test_package_names_are_normalised_when_checking(repo: Repo) -> None:
    """Package names are normalised when checking."""
    repo.run()
    # pip may report the same distributions with other case/separators.
    repo.db.write_text(repo.spec.mixed_case)
    before = len(repo.installs())
    result = repo.run()
    assert not result.returncode, result.stderr
    assert len(repo.installs()) == before
