"""agent-lint-python (part 1: provisioning, ast parse, pyflakes).

Assumed interface (the script does not exist yet):
  agent-lint-python [--full] FILE...   run from the repo root, one JSON
  finding per stdout line {path, line, tool, code, message}; exit 0 even
  with findings, non-zero on tooling failure. Provisioning calls
  ../installer/agent-lint-python (relative to the script's directory);
  the stamp is .claude-data/opt/venv/.lint-provisioned. pyflakes runs as
  `<venv>/bin/python -m pyflakes FILE...` (output `path:line:col: msg`),
  the ast check is done by the script. Raw tool output goes to
  $AGENT_LINT_LOG.

The temp tree mimics the image: tmp/opt/agent-test/{script,agent_common.py}
and tmp/opt/installer/agent-lint-python (a stub that creates a stub venv
python). The stub python logs each call to STUB_LOG: a `CALL <args>` line
and a `PYTHONPATH=<value>` line. STUB_PYFLAKES is printed as pyflakes
output, STUB_SLEEP makes it hang.
"""
import json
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

VENV_PYTHON = r"""#!/bin/sh
echo "CALL $*" >> "$STUB_LOG"
echo "PYTHONPATH=$PYTHONPATH" >> "$STUB_LOG"
case "$*" in
  *radon*|*bandit*) echo '{"results": []}'; exit 0 ;;
  *pylint*) echo '[]'; exit 0 ;;
esac
echo "raw-tool-marker" >&2
[ -z "$STUB_SLEEP" ] || sleep "$STUB_SLEEP"
if [ -n "$STUB_PYFLAKES" ]; then
  printf '%s\n' "$STUB_PYFLAKES"
  exit "${STUB_EXIT:-1}"
fi
[ -z "$STUB_EXIT" ] || exit "$STUB_EXIT"
exit 0
"""

# Provisioning requires analyze_code_quality in the venv; this stub reports
# nothing (header-only csv). Appended after the python stub.
CQA_INSTALL = r"""
cat > .claude-data/opt/venv/bin/analyze_code_quality <<'EOF'
#!/bin/sh
out=""
while [ $# -gt 0 ]; do [ "$1" = "--output" ] && out=$2; shift; done
[ -z "$out" ] || echo "Type,Name,Description,File,Module/Class,Line Number,Severity" > "$out"
exit 0
EOF
chmod +x .claude-data/opt/venv/bin/analyze_code_quality
"""

INSTALLER = r"""#!/bin/sh
echo "installer cwd=$PWD" >> "$STUB_LOG"
[ -z "$INSTALLER_EXIT" ] || { echo "pip broke" >&2; exit "$INSTALLER_EXIT"; }
mkdir -p .claude-data/opt/venv/bin
cat > .claude-data/opt/venv/bin/python <<'EOF'
%s
EOF
chmod +x .claude-data/opt/venv/bin/python
""" % VENV_PYTHON.rstrip("\n") + CQA_INSTALL


class Repo:
    """A temp image tree (script, installer) and a repo to lint in."""
    def __init__(self, tmp: Path) -> None:
        """Create the temp repo layout."""
        self.tools = tmp / "opt" / "agent-test"
        self.tools.mkdir(parents=True)
        self.installer = tmp / "opt" / "installer" / "agent-lint-python"
        self.installer.parent.mkdir()
        self.installer.write_text(INSTALLER)
        self.installer.chmod(0o755)
        shutil.copy(SRC / "agent_common.py", self.tools)
        shutil.copy(SRC / "agent-lint-python", self.script)
        self.root = tmp / "repo"
        self.root.mkdir()
        self.stub_log = tmp / "stub.log"
        self.raw_log = tmp / "raw.log"

    @property
    def script(self) -> Path:
        """The copy of agent-lint-python under test."""
        return self.tools / "agent-lint-python"

    @property
    def stamp(self) -> Path:
        """The provisioning stamp in the venv."""
        return self.root / ".claude-data/opt/venv/.lint-provisioned"

    def write(self, rel: str, text: str = "x = 1\n") -> str:
        """Write `text` to `rel` under the repo root."""
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        return rel

    def run(self, *args: str, **env: str) -> subprocess.CompletedProcess:
        """Run the dispatcher with `args`, the stub controls in `env`."""
        full_env = {"PATH": PATH, "HOME": str(self.root),
                    "STUB_LOG": str(self.stub_log),
                    "AGENT_LINT_LOG": str(self.raw_log), **env}
        return subprocess.run(
            [sys.executable, str(self.script), *args], cwd=self.root,
            env=full_env, capture_output=True, text=True, timeout=120,
            check=False)

    def all_calls(self) -> list:
        """Venv-python calls, one list of arguments each."""
        if not self.stub_log.exists():
            return []
        return [ln[5:].split() for ln in self.stub_log.read_text()
                .splitlines() if ln.startswith("CALL ")]

    def calls(self) -> list:
        """The pyflakes calls (the script also asks the venv Python for
        its version, to parse with)."""
        return [c for c in self.all_calls() if c[:2] == ["-m", "pyflakes"]]

    def pythonpaths(self) -> list:
        """The PYTHONPATH of each venv python call."""
        return [ln.split("=", 1)[1] for ln in
                self.stub_log.read_text().splitlines()
                if ln.startswith("PYTHONPATH=")]

    def installs(self) -> int:
        """How many times the stub installer ran."""
        if not self.stub_log.exists():
            return 0
        return self.stub_log.read_text().count("installer cwd=")


@pytest.fixture(name="repo")
def repo_fixture(tmp_path: Path) -> Repo:
    """A fresh repo."""
    if not (SRC / "agent-lint-python").exists():
        pytest.fail("agent-lint-python does not exist yet")
    return Repo(tmp_path)


def findings(proc: subprocess.CompletedProcess) -> list:
    """The parsed findings of a run that exited 0."""
    assert not proc.returncode, proc.stdout + proc.stderr
    return [json.loads(ln) for ln in proc.stdout.splitlines()]


# -- provisioning ---------------------------------------------------------

def test_first_run_calls_installer_from_repo_root_and_stamps(repo):
    """First run calls installer from repo root and stamps."""
    repo.write("a.py")
    findings(repo.run("a.py"))
    assert repo.installs() == 1
    assert f"installer cwd={repo.root}" in repo.stub_log.read_text()
    assert repo.stamp.exists()


def test_second_run_does_not_reinstall(repo):
    """Second run does not reinstall."""
    repo.write("a.py")
    findings(repo.run("a.py"))
    findings(repo.run("a.py"))
    assert repo.installs() == 1


def test_script_newer_than_stamp_reprovisions(repo):
    """Script newer than stamp reprovisions."""
    repo.write("a.py")
    findings(repo.run("a.py"))
    future = time.time() + 100
    os.utime(repo.script, (future, future))
    findings(repo.run("a.py"))
    assert repo.installs() == 2


def test_installer_failure_is_exit_2_and_no_stamp(repo):
    """Installer failure is exit 2 and no stamp."""
    repo.write("a.py")
    proc = repo.run("a.py", INSTALLER_EXIT="1")
    assert proc.returncode == 2, proc.stdout + proc.stderr
    assert not repo.stamp.exists()
    assert repo.calls() == []


def test_failed_install_is_retried_next_run(repo):
    """Failed install is retried next run."""
    repo.write("a.py")
    assert repo.run("a.py", INSTALLER_EXIT="1").returncode == 2
    findings(repo.run("a.py"))
    assert repo.installs() == 2


def test_shares_data_dir_and_leaves_host_venv_alone(repo):
    """Shares data dir and leaves host venv alone."""
    repo.write("a.py")
    repo.write("venv/marker", "host\n")
    findings(repo.run("a.py"))
    assert (repo.root / ".claude-data/opt/provision.lock").exists()
    assert sorted(p.name for p in (repo.root / "venv").iterdir()) == ["marker"]


# -- ast parse ------------------------------------------------------------

def test_syntax_error_is_reported_with_line(repo):
    """Syntax error is reported with line."""
    repo.write("bad.py", "x = 1\ndef f(:\n    pass\n")
    found = findings(repo.run("bad.py"))
    assert len(found) == 1
    assert found[0]["path"] == "bad.py"
    assert found[0]["tool"] == "ast"
    assert found[0]["line"] == 2


def test_syntax_error_file_is_skipped_by_other_tools(repo):
    """Syntax error file is skipped by other tools."""
    repo.write("bad.py", "def f(:\n")
    repo.write("good.py")
    findings(repo.run("bad.py", "good.py"))
    args = [a for call in repo.calls() for a in call]
    assert "good.py" in args
    assert "bad.py" not in args


def test_only_syntax_error_files_run_no_tool(repo):
    """Only syntax error files run no tool."""
    repo.write("bad.py", "def f(:\n")
    assert len(findings(repo.run("bad.py"))) == 1
    assert repo.calls() == []


def test_valid_file_gives_no_findings(repo):
    """Valid file gives no findings."""
    repo.write("a.py")
    assert findings(repo.run("a.py")) == []


# -- pyflakes -------------------------------------------------------------

def test_pyflakes_findings_are_mapped(repo):
    """Pyflakes findings are mapped."""
    repo.write("a.py", "import os\n")
    out = "a.py:1:1: 'os' imported but unused"
    found = findings(repo.run("a.py", STUB_PYFLAKES=out))
    assert len(found) == 1
    assert found[0]["path"] == "a.py"
    assert found[0]["line"] == 1
    assert found[0]["tool"] == "pyflakes"
    assert "'os' imported but unused" in found[0]["message"]


def test_pyflakes_invoked_with_venv_python(repo):
    """Pyflakes invoked with venv python."""
    repo.write("a.py")
    repo.write("sub/b.py")
    findings(repo.run("a.py", "sub/b.py"))
    (call,) = repo.calls()
    assert call[:2] == ["-m", "pyflakes"]
    assert call[2:] == ["a.py", "sub/b.py"]


def test_full_flag_is_accepted(repo):
    """Full flag is accepted."""
    repo.write("a.py")
    assert findings(repo.run("--full", "a.py")) == []


def test_noqa_comment_does_not_suppress(repo):
    """Noqa comment does not suppress."""
    repo.write("a.py", "import os  # noqa\n")
    out = "a.py:1:1: 'os' imported but unused"
    found = findings(repo.run("a.py", STUB_PYFLAKES=out))
    assert [f["line"] for f in found] == [1]


def test_project_config_is_not_passed_to_tools(repo):
    """Project config is not passed to tools."""
    repo.write("a.py")
    repo.write("setup.cfg", "[flake8]\nignore = F401\n")
    repo.write(".flake8", "[flake8]\nignore = F401\n")
    repo.write("pyproject.toml", "[tool.pylint]\ndisable = ['all']\n")
    findings(repo.run("a.py"))
    args = [a for call in repo.calls() for a in call]
    assert not [a for a in args if "cfg" in a or "toml" in a
                or "flake8" in a or a.startswith("--config")]


# -- environment ----------------------------------------------------------

def test_pythonpath_has_root(repo):
    """Pythonpath has root."""
    repo.write("a.py")
    findings(repo.run("a.py"))
    assert str(repo.root) in repo.pythonpaths()[0].split(":")


def test_pythonpath_has_root_and_src_when_src_exists(repo):
    """Pythonpath has root and src when src exists."""
    repo.write("src/pkg/__init__.py", "")
    repo.write("a.py")
    findings(repo.run("a.py"))
    parts = repo.pythonpaths()[0].split(":")
    assert str(repo.root) in parts
    assert str(repo.root / "src") in parts


def test_pythonpath_without_src_has_no_src(repo):
    """Pythonpath without src has no src."""
    repo.write("a.py")
    findings(repo.run("a.py"))
    assert str(repo.root / "src") not in repo.pythonpaths()[0].split(":")


# -- raw log, timeout, chunking ---------------------------------------------

def test_raw_tool_output_goes_to_agent_lint_log(repo):
    """Raw tool output goes to agent lint log."""
    repo.write("a.py", "import os\n")
    out = "a.py:1:1: 'os' imported but unused"
    findings(repo.run("a.py", STUB_PYFLAKES=out))
    raw = repo.raw_log.read_text()
    assert "raw-tool-marker" in raw
    assert "imported but unused" in raw


def test_hanging_tool_times_out_as_exit_2(repo):
    """Hanging tool times out as exit 2."""
    repo.write("a.py")
    start = time.time()
    proc = repo.run("a.py", STUB_SLEEP="30", AGENT_TEST_TIMEOUT="1")
    assert proc.returncode == 2, proc.stdout + proc.stderr
    assert time.time() - start < 20


def test_tool_within_timeout_is_fine(repo):
    """Tool within timeout is fine."""
    repo.write("a.py")
    findings(repo.run("a.py", STUB_SLEEP="0.3", AGENT_TEST_TIMEOUT="20"))


def test_long_file_list_is_chunked_and_complete(repo):
    """Long file list is chunked and complete."""
    # ~1 MB of arguments: launchable, but ten times the script's chunk budget
    names = []
    for i in range(5000):
        names.append(repo.write(f"d/{i:05d}_{'x' * 150}.py", ""))
    proc = repo.run(*names)
    assert not proc.returncode, proc.stdout[-500:] + proc.stderr[-500:]
    calls = repo.calls()
    assert len(calls) > 1
    seen = [a for call in calls for a in call[2:]]
    assert sorted(seen) == sorted(names)


# -- review findings (lint-3-reviewer) --------------------------------------

def test_pyflakes_crash_is_tooling_failure_not_clean(repo):
    """Pyflakes crash is tooling failure not clean."""
    repo.write("a.py")
    trace = ("Traceback (most recent call last):\n"
             "  File \"x.py\", line 1, in <module>\n"
             "ImportError: no pyflakes")
    proc = repo.run("a.py", STUB_PYFLAKES=trace)
    assert proc.returncode == 2, proc.stdout + proc.stderr
    assert not proc.stdout


def test_pyflakes_exit_above_1_is_tooling_failure(repo):
    """Pyflakes exit above 1 is tooling failure."""
    repo.write("a.py")
    assert repo.run("a.py", STUB_EXIT="3").returncode == 2


def test_ast_parse_runs_in_venv_python(repo):
    """Ast parse runs in venv python."""
    repo.write("a.py")
    proc = repo.run("a.py")
    assert proc.returncode in (0, 2), proc.stdout + proc.stderr
    # besides pyflakes, a venv python call must have done the parsing
    others = [c for c in repo.all_calls() if c[:2] != ["-m", "pyflakes"]]
    assert others, repo.calls()


def test_installer_newer_than_stamp_reprovisions(repo):
    """Installer newer than stamp reprovisions."""
    repo.write("a.py")
    findings(repo.run("a.py"))
    future = time.time() + 100
    os.utime(repo.installer, (future, future))
    findings(repo.run("a.py"))
    assert repo.installs() == 2
