"""Helpers shared by the agent_common and agent-test end-to-end tests."""
import importlib.util
import subprocess
import sys
from pathlib import Path
from unittest import mock

MODULE = (
    Path(__file__).resolve().parent.parent
    / "claude_podman/rootfs/opt/agent-test/agent_common.py"
)


def load_agent_common():
    """Import agent_common.py without writing bytecode."""
    spec = importlib.util.spec_from_file_location("agent_common", MODULE)
    module = importlib.util.module_from_spec(spec)
    # keep __pycache__ out of rootfs/
    with mock.patch.object(sys, "dont_write_bytecode", True):
        spec.loader.exec_module(module)
    return module


def git(root: Path, *args: str) -> None:
    """Run git in `root` with a fixed identity; fail on a non-zero exit."""
    subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@t", *args],
        cwd=root, check=True, capture_output=True)


# Runs a script with sys.executable set to a stub base Python.
LAUNCHER = (
    "import runpy, sys; sys.executable = sys.argv[1];"
    " sys.argv = sys.argv[2:]; runpy.run_path(sys.argv[0],"
    " run_name='__main__')"
)
