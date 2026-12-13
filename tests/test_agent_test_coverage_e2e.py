"""End-to-end `agent-test --full` with the real coverage (test-split task 7).

A tiny temp git repo with its own .claude-data (never the real one) gets
a real venv with pytest and coverage. Skipped when that cannot be
provisioned (no network). pkg/tool is an extensionless Python script that
the tests run as a subprocess; it must be measured.
"""
import os
import subprocess
import sys
from pathlib import Path

import pytest

from agent_helpers import git

AGENT_TEST = (Path(__file__).resolve().parent.parent
              / "claude_podman/rootfs/opt/agent-test/agent-test")

MOD = "def double(x):\n    return x * 2\n\n\ndef unused(x):\n    return x + 1\n"
TOOL = ("import sys\n"
        "if len(sys.argv) > 1:\n"
        "    print('args')\n"
        "else:\n"
        "    print('noargs')\n")
TEST = ("import subprocess, sys\n"
        "from pkg.mod import double\n\n"
        "def test_double():\n"
        "    assert double(2) == 4\n\n"
        "def test_tool():\n"
        "    out = subprocess.run([sys.executable, 'pkg/tool'],\n"
        "                         capture_output=True, text=True, check=True)\n"
        "    assert out.stdout.strip() == 'noargs'\n")


def full(root: Path) -> subprocess.CompletedProcess:
    """Run `agent-test --full` in root with a clean environment."""
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("COVERAGE", "AGENT_TEST", "VIRTUAL_ENV"))}
    env["AGENT_TEST_TIMEOUT"] = "280"
    return subprocess.run([sys.executable, str(AGENT_TEST), "--full"],
                          cwd=root, env=env, capture_output=True,
                          text=True, timeout=290, check=False)


@pytest.fixture(name="repo", scope="module")
def repo_fixture(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """A committed temp repo whose first full run has passed."""
    root = tmp_path_factory.mktemp("e2e")
    for rel, text in {"requirements.txt": "pytest\n",
                      "pkg/__init__.py": "", "pkg/mod.py": MOD,
                      "pkg/tool": TOOL,
                      "tests/test_pkg.py": TEST}.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text)
    (root / "pkg/tool").chmod(0o755)
    git(root, "init", "-q")
    git(root, "add", "-A")
    git(root, "commit", "-qm", "base")
    try:
        first = full(root)
    except subprocess.TimeoutExpired:
        pytest.skip("provisioning timed out (no network?)")
    if first.returncode == 2 and "PROVISIONING FAILED" in first.stdout:
        pytest.skip(f"coverage not installable here: {first.stdout[-300:]}")
    assert not first.returncode, first.stdout + first.stderr
    return root


def run_full(root: Path, expected: int) -> str:
    """Run `agent-test --full`, assert its exit code and return its output."""
    result = full(root)
    assert result.returncode == expected, result.stdout
    return result.stdout


def edit(root: Path, rel: str, old: str, new: str) -> None:
    """Replace `old` with `new` in root/rel."""
    path = root / rel
    path.write_text(path.read_text().replace(old, new))


def reset(root: Path) -> None:
    """Discard all uncommitted edits."""
    git(root, "checkout", "-q", "--", ".")


def test_clean_tree_passes(repo: Path) -> None:
    """Clean tree passes."""
    assert "PASSED (full)" in run_full(repo, 0)


def test_changed_covered_line_passes(repo: Path) -> None:
    """Changed covered line passes."""
    reset(repo)
    edit(repo, "pkg/mod.py", "x * 2", "x + x")
    run_full(repo, 0)


def test_changed_uncovered_line_fails(repo: Path) -> None:
    """Changed uncovered line fails."""
    reset(repo)
    edit(repo, "pkg/mod.py", "x + 1", "x + 100")
    out = run_full(repo, 1)
    assert "UNCOVERED CHANGED LINES" in out
    assert "pkg/mod.py: 6" in out


def test_subprocess_script_is_measured(repo: Path) -> None:
    """Subprocess script is measured."""
    reset(repo)
    edit(repo, "pkg/tool", "'args'", "'ARGS'")  # never run
    assert "pkg/tool: 3" in run_full(repo, 1)
    reset(repo)
    edit(repo, "pkg/tool", "print('noargs')", "print( 'noargs')")
    run_full(repo, 0)
