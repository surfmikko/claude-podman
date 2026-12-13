"""`--full` coverage messages of agent-test-make
(issue/test-split.md, task 6). Neither affects the exit code; default
mode prints nothing about coverage.
"""
import pytest

from test_agent_test_tools import (  # noqa: F401  (fixtures)
    Repo, make_repo, repo, run_tool,
)

KINDS = {
    "make": (make_repo, "STUB_MAKE_EXIT", "coverage: not measured (make)"),
}


@pytest.mark.parametrize("via", [None, "direct"])
@pytest.mark.parametrize("kind", KINDS)
def test_full_prints_message_and_passes(
    repo: Repo, monkeypatch: pytest.MonkeyPatch, kind: str, via
) -> None:
    setup, _, msg = KINDS[kind]
    setup(repo)
    r = run_tool(monkeypatch, repo, f"agent-test-{kind}" if via else None,
                 "--full")
    assert r.returncode == 0, r.stdout
    assert msg in r.stdout


@pytest.mark.parametrize("via", [None, "direct"])
@pytest.mark.parametrize("kind", KINDS)
def test_full_message_does_not_change_failing_exit(
    repo: Repo, monkeypatch: pytest.MonkeyPatch, kind: str, via
) -> None:
    setup, exit_var, msg = KINDS[kind]
    setup(repo)
    r = run_tool(monkeypatch, repo, f"agent-test-{kind}" if via else None,
                 "--full", **{exit_var: "1"})
    assert r.returncode == 1
    assert msg in r.stdout


@pytest.mark.parametrize("via", [None, "direct"])
@pytest.mark.parametrize("kind", KINDS)
def test_default_mode_prints_no_coverage_line(
    repo: Repo, monkeypatch: pytest.MonkeyPatch, kind: str, via
) -> None:
    setup, _, _ = KINDS[kind]
    setup(repo)
    r = run_tool(monkeypatch, repo, f"agent-test-{kind}" if via else None)
    assert r.returncode == 0, r.stdout
    assert "coverage:" not in r.stdout
