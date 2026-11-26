"""agent-test dispatcher and the agent-test-make/-python/-rust tools
(issue/test-split.md, task 2).

Same harness as test_agent_test.py (stub make/pytest/python on PATH);
a cargo stub is added. Tools are run directly by pointing the shared
Repo helper at the tool script.
"""
from pathlib import Path
from typing import Optional

import pytest

import test_agent_test as base
from test_agent_test import (  # noqa: F401  (repo is a fixture)
    LOGGER, SSH_REQ, Repo, python_repo, repo, seen,
)

DIR = base.SCRIPT.parent
CARGO = (LOGGER.format(name="cargo")
         + '[ "$1" = test ] && exit "${STUB_CARGO_TEST_EXIT:-${STUB_CARGO_EXIT:-0}}"\n'
         + 'exit "${STUB_CARGO_EXIT:-0}"\n')
TOOLS = ["agent-test", "agent-test-make", "agent-test-python",
         "agent-test-rust"]


@pytest.fixture
def rrepo(repo: Repo) -> Repo:
    """repo with a cargo stub on PATH."""
    cargo = repo.bindir / "cargo"
    cargo.write_text(CARGO)
    cargo.chmod(0o755)
    return repo


def run_tool(monkeypatch: pytest.MonkeyPatch, repo: Repo, tool: Optional[str],
             *args: str, **env: str):
    """Run `tool` (None: the dispatcher) in the repo."""
    # Repo.run launches repo.script (the copy next to the stub installer),
    # so point it at the requested tool.
    repo.script = repo.script.parent / (tool or "agent-test")
    return repo.run(*args, **env)


def make_repo(repo: Repo) -> None:
    repo.write("Makefile", "test:\n\ttrue\n")


def rust_repo(repo: Repo) -> None:
    repo.write("Cargo.toml", "[package]\nname='x'\n")


@pytest.mark.parametrize("tool", TOOLS)
def test_tool_scripts_exist(tool: str) -> None:
    assert (DIR / tool).is_file()


def test_dispatcher_has_no_tool_code() -> None:
    text = (DIR / "agent-test").read_text()
    assert "def make_test" not in text
    assert "def python_test" not in text
    assert "def rust_test" not in text


# -- dispatch order --------------------------------------------------------

def test_make_beats_python(rrepo: Repo) -> None:
    make_repo(rrepo)
    python_repo(rrepo)
    assert rrepo.run().returncode == 0
    assert rrepo.calls("make") == ["make test"]
    assert rrepo.calls("pytest") == []


def test_make_beats_rust(rrepo: Repo) -> None:
    make_repo(rrepo)
    rust_repo(rrepo)
    assert rrepo.run().returncode == 0
    assert rrepo.calls("make") == ["make test"]
    assert rrepo.calls("cargo") == []


def test_python_beats_rust(rrepo: Repo) -> None:
    python_repo(rrepo)
    rust_repo(rrepo)
    assert rrepo.run().returncode == 0
    assert len(rrepo.calls("pytest")) == 1
    assert rrepo.calls("cargo") == []


def test_rust_runs_when_alone(rrepo: Repo) -> None:
    rust_repo(rrepo)
    r = rrepo.run("--", "-q")
    assert r.returncode == 0, r.stdout
    assert rrepo.calls("cargo") == ["cargo fetch", "cargo test -- -q"]


def test_nothing_to_run_exit_2_and_no_tool_called(rrepo: Repo) -> None:
    r = rrepo.run()
    assert r.returncode == 2
    assert "NOTHING TO RUN" in r.stdout
    assert rrepo.calls() == []


# -- dispatcher passes args and result through the tool --------------------

def test_dispatcher_passes_args_and_full(rrepo: Repo) -> None:
    python_repo(rrepo)
    rrepo.write("pkg/mod.py")  # measured source, else coverage is skipped
    base.git_commit(rrepo)
    assert rrepo.run("--full", "-k", "foo").returncode == 0
    (call,) = [c for c in rrepo.calls("venv-python")
               if " -m coverage run " in c]
    assert "--sw" not in call
    assert call.endswith("-m pytest -svvv tests -k foo")


def test_dispatcher_propagates_tool_exit_code(rrepo: Repo) -> None:
    python_repo(rrepo)
    assert rrepo.run(STUB_PYTEST_EXIT="1").returncode == 1


def test_dispatcher_runs_tool_in_process_one_log(rrepo: Repo) -> None:
    make_repo(rrepo)
    assert rrepo.run().returncode == 0
    logs = list((rrepo.root / ".claude-data/var/log").glob("agent-test-*"))
    assert len(logs) == 1


# -- each tool run directly: same args, same result ------------------------

def test_make_tool_direct_matches_dispatcher(
    rrepo: Repo, monkeypatch: pytest.MonkeyPatch
) -> None:
    make_repo(rrepo)
    r = run_tool(monkeypatch, rrepo, "agent-test-make", "--full")
    assert r.returncode == 0, r.stdout
    assert rrepo.calls("make") == ["make test"]
    assert (rrepo.root / ".claude-data/.gitignore").read_text() == "*\n"


def test_make_tool_direct_failure_exit_1(
    rrepo: Repo, monkeypatch: pytest.MonkeyPatch
) -> None:
    make_repo(rrepo)
    r = run_tool(monkeypatch, rrepo, "agent-test-make", STUB_MAKE_EXIT="2")
    assert r.returncode == 1
    assert "FAILED" in r.stdout


def test_python_tool_direct_matches_dispatcher(
    rrepo: Repo, monkeypatch: pytest.MonkeyPatch
) -> None:
    python_repo(rrepo)
    r = run_tool(monkeypatch, rrepo, "agent-test-python", "-k", "foo")
    assert r.returncode == 0, r.stdout
    (call,) = rrepo.calls("pytest")
    assert "--sw" in call and call.endswith("tests -k foo")
    assert rrepo.venv.is_dir()


def test_python_tool_direct_full_has_no_stepwise(
    rrepo: Repo, monkeypatch: pytest.MonkeyPatch
) -> None:
    python_repo(rrepo)
    rrepo.write("pkg/mod.py")  # measured source, else coverage is skipped
    base.git_commit(rrepo)
    r = run_tool(monkeypatch, rrepo, "agent-test-python", "--full")
    assert r.returncode == 0, r.stdout
    (call,) = [c for c in rrepo.calls("venv-python")
               if " -m coverage run " in c]
    assert "--sw" not in call


def test_python_tool_direct_does_not_dispatch(
    rrepo: Repo, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With a Makefile present the python tool still runs pytest."""
    make_repo(rrepo)
    python_repo(rrepo)
    r = run_tool(monkeypatch, rrepo, "agent-test-python")
    assert r.returncode == 0, r.stdout
    assert rrepo.calls("make") == []
    assert len(rrepo.calls("pytest")) == 1


def test_python_tool_direct_test_failure_exit_1(
    rrepo: Repo, monkeypatch: pytest.MonkeyPatch
) -> None:
    python_repo(rrepo)
    r = run_tool(monkeypatch, rrepo, "agent-test-python", STUB_PYTEST_EXIT="1")
    assert r.returncode == 1


def test_rust_tool_direct(rrepo: Repo, monkeypatch: pytest.MonkeyPatch) -> None:
    rust_repo(rrepo)
    r = run_tool(monkeypatch, rrepo, "agent-test-rust", "--", "-q")
    assert r.returncode == 0, r.stdout
    assert rrepo.calls("cargo") == ["cargo fetch", "cargo test -- -q"]


def test_rust_tool_direct_fetch_failure_exit_2(
    rrepo: Repo, monkeypatch: pytest.MonkeyPatch
) -> None:
    rust_repo(rrepo)
    r = run_tool(monkeypatch, rrepo, "agent-test-rust", STUB_CARGO_EXIT="1")
    assert r.returncode == 2
    assert rrepo.calls("cargo") == ["cargo fetch"]


# -- git+ssh rewrite: make and python only ---------------------------------

@pytest.mark.parametrize("via", [None, "direct"])
def test_python_tool_rewrites_git_ssh(
    rrepo: Repo, monkeypatch: pytest.MonkeyPatch, via: Optional[str]
) -> None:
    python_repo(rrepo)
    (rrepo.root / "repos/foo").mkdir(parents=True)
    path = rrepo.write("requirements.txt", SSH_REQ)
    tool = "agent-test-python" if via else None
    r = run_tool(monkeypatch, rrepo, tool, STUB_SEEN="requirements.txt")
    assert r.returncode == 0, r.stdout
    assert "git+ssh" not in seen(rrepo, "requirements.txt")
    assert path.read_text() == SSH_REQ


def test_make_tool_direct_rewrites_git_ssh(
    rrepo: Repo, monkeypatch: pytest.MonkeyPatch
) -> None:
    (rrepo.root / "repos/dep").mkdir(parents=True)
    rrepo.write("Makefile", "test:\n\tpip install git+ssh://git@h/g/dep.git\n")
    r = run_tool(monkeypatch, rrepo, "agent-test-make",
                 STUB_SEEN="Makefile")
    assert r.returncode == 0, r.stdout
    assert "git+ssh" not in seen(rrepo, "Makefile")


def test_python_tool_direct_missing_clone_exit_2(
    rrepo: Repo, monkeypatch: pytest.MonkeyPatch
) -> None:
    python_repo(rrepo)
    rrepo.write("requirements.txt", SSH_REQ)
    r = run_tool(monkeypatch, rrepo, "agent-test-python")
    assert r.returncode == 2


@pytest.mark.parametrize("via", [None, "direct"])
def test_rust_does_not_rewrite_git_ssh(
    rrepo: Repo, monkeypatch: pytest.MonkeyPatch, via: Optional[str]
) -> None:
    toml = "[dependencies]\nfoo = { git = \"ssh://git@host/grp/foo.git\" }\n"
    rrepo.write("Cargo.toml", toml)
    tool = "agent-test-rust" if via else None
    r = run_tool(monkeypatch, rrepo, tool, STUB_SEEN="Cargo.toml")
    assert r.returncode == 0, r.stdout  # no clone needed, no exit 2
    assert seen(rrepo, "Cargo.toml") == toml
    assert not (rrepo.root / ".claude-data/opt/rewrite.lock").exists()


# -- dispatcher detection and setup (issue/test-split-2-reviewer.md) -------

def test_override_package_file_alone_is_not_a_python_project(
        rrepo: Repo) -> None:
    """Spec: only Makefile / requirements*.txt can be overridden; an
    override pyproject.toml or setup.* is ignored by agent-test-python,
    so the dispatcher must not pick python for it either."""
    (rrepo.root / "tests").mkdir(exist_ok=True)
    for name in ("pyproject.toml", "setup.py", "setup.cfg"):
        rrepo.write(f".claude-data/test/{name}", "x = 1\n")
    r = rrepo.run()
    assert r.returncode == 2, r.stdout
    assert "NOTHING TO RUN" in r.stdout
    assert rrepo.calls("pytest") == []


def test_override_requirements_alone_selects_python(rrepo: Repo) -> None:
    (rrepo.root / "tests").mkdir(exist_ok=True)
    rrepo.write(".claude-data/test/requirements.txt", "pytest\n")
    assert rrepo.run().returncode == 0
    assert len(rrepo.calls("pytest")) == 1


def test_dispatcher_sets_up_run_before_picking_tool(
        rrepo: Repo, tmp_path: Path) -> None:
    """A stub tool sees .claude-data/.gitignore and the log dir already."""
    disp = tmp_path / "disp"
    disp.mkdir()
    for name in ("agent-test", "agent_common.py"):
        (disp / name).write_text((DIR / name).read_text())
    seen_file = tmp_path / "seen"
    (disp / "agent-test-make").write_text(
        "import sys\nfrom pathlib import Path\n"
        "d = Path('.claude-data')\n"
        f"Path({str(seen_file)!r}).write_text("
        "f\"{(d / '.gitignore').exists()} {(d / 'var/log').is_dir()}\")\n")
    make_repo(rrepo)
    rrepo.script = disp / "agent-test"
    assert rrepo.run().returncode == 0
    assert seen_file.read_text() == "True True"
