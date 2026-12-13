"""`--full` coverage messages of agent-test-make
(issue/test-split.md, task 6). Neither affects the exit code; default
mode prints nothing about coverage.
"""
from typing import Optional

import pytest

from agent_test_stub import Repo, make_repo, repo_fixture, run_tool

__all__ = ["repo_fixture"]  # the `repo` fixture

KINDS = {
    "make": (make_repo, "STUB_MAKE_EXIT", "coverage: not measured (make)"),
}


@pytest.mark.parametrize("via", [None, "direct"])
@pytest.mark.parametrize("kind", KINDS)
def test_full_prints_message_and_passes(
    repo: Repo, kind: str, via: Optional[str]
) -> None:
    """--full prints the not-measured message and passes."""
    setup, _, msg = KINDS[kind]
    setup(repo)
    r = run_tool(repo, f"agent-test-{kind}" if via else None, "--full")
    assert not r.returncode, r.stdout
    assert msg in r.stdout


@pytest.mark.parametrize("via", [None, "direct"])
@pytest.mark.parametrize("kind", KINDS)
def test_full_message_does_not_change_failing_exit(
    repo: Repo, kind: str, via: Optional[str]
) -> None:
    """The message is printed and a failing run stays exit 1."""
    setup, exit_var, msg = KINDS[kind]
    setup(repo)
    r = run_tool(repo, f"agent-test-{kind}" if via else None,
                 "--full", **{exit_var: "1"})
    assert r.returncode == 1
    assert msg in r.stdout


@pytest.mark.parametrize("via", [None, "direct"])
@pytest.mark.parametrize("kind", KINDS)
def test_default_mode_prints_no_coverage_line(
    repo: Repo, kind: str, via: Optional[str]
) -> None:
    """Default mode prints no coverage line."""
    setup, _, _ = KINDS[kind]
    setup(repo)
    r = run_tool(repo, f"agent-test-{kind}" if via else None)
    assert not r.returncode, r.stdout
    assert "coverage:" not in r.stdout
