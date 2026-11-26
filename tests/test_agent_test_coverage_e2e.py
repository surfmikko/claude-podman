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


def git(root: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=root, check=True,
                   capture_output=True)


def full(root: Path) -> subprocess.CompletedProcess:
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("COVERAGE", "AGENT_TEST", "VIRTUAL_ENV"))}
    env["AGENT_TEST_TIMEOUT"] = "280"
    return subprocess.run([sys.executable, str(AGENT_TEST), "--full"],
                          cwd=root, env=env, capture_output=True,
                          text=True, timeout=290)


@pytest.fixture(scope="module")
def repo(tmp_path_factory: pytest.TempPathFactory) -> Path:
    root = tmp_path_factory.mktemp("e2e")
    for rel, text in {"requirements.txt": "pytest\n",
                      "pkg/__init__.py": "", "pkg/mod.py": MOD,
                      "pkg/tool": TOOL,
                      "tests/test_pkg.py": TEST}.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text)
    (root / "pkg/tool").chmod(0o755)
    git(root, "init", "-q")
    git(root, "config", "user.email", "t@example.com")
    git(root, "config", "user.name", "t")
    git(root, "add", "-A")
    git(root, "commit", "-qm", "base")
    try:
        first = full(root)
    except subprocess.TimeoutExpired:
        pytest.skip("provisioning timed out (no network?)")
    if first.returncode == 2 and "PROVISIONING FAILED" in first.stdout:
        pytest.skip(f"coverage not installable here: {first.stdout[-300:]}")
    assert first.returncode == 0, first.stdout + first.stderr
    return root


def reset(root: Path) -> None:
    git(root, "checkout", "-q", "--", ".")


def test_clean_tree_passes(repo: Path) -> None:
    r = full(repo)
    assert r.returncode == 0, r.stdout
    assert "PASSED (full)" in r.stdout


def test_changed_covered_line_passes(repo: Path) -> None:
    reset(repo)
    p = repo / "pkg/mod.py"
    p.write_text(p.read_text().replace("x * 2", "x + x"))
    r = full(repo)
    assert r.returncode == 0, r.stdout


def test_changed_uncovered_line_fails(repo: Path) -> None:
    reset(repo)
    p = repo / "pkg/mod.py"
    p.write_text(p.read_text().replace("x + 1", "x + 100"))
    r = full(repo)
    assert r.returncode == 1, r.stdout
    assert "UNCOVERED CHANGED LINES" in r.stdout
    assert "pkg/mod.py: 6" in r.stdout


def test_subprocess_script_is_measured(repo: Path) -> None:
    reset(repo)
    p = repo / "pkg/tool"
    p.write_text(p.read_text().replace("'args'", "'ARGS'"))  # never run
    r = full(repo)
    assert r.returncode == 1, r.stdout
    assert "pkg/tool: 3" in r.stdout
    reset(repo)
    p.write_text(p.read_text().replace("print('noargs')", "print( 'noargs')"))
    r = full(repo)
    assert r.returncode == 0, r.stdout
