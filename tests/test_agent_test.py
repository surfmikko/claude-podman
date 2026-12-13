"""agent-test run as a subprocess in temp repos, tools stubbed.

The stubs and the `repo` fixture are in agent_test_stub.py.
"""
import fcntl
import os
import shutil
import subprocess
import threading
import time
from pathlib import Path

import pytest

from agent_test_stub import (
    SSH_REQ, Repo, cov_calls, cov_run_env, git_commit, python_repo, rcfile,
    repo_fixture, seen,
)

__all__ = ["repo_fixture"]  # the `repo` fixture


def pip_has(calls: list, *needles: str) -> bool:
    """Whether any logged call contains any of the `needles`."""
    return any(n in c for c in calls for n in needles)


def test_make_test_target(repo: Repo) -> None:
    """A Makefile test target is run and passes."""
    repo.write("Makefile", "test:\n\techo hi\n")
    r = repo.run()
    assert not r.returncode, r.stdout
    assert "agent-test: PASSED" in r.stdout
    assert repo.calls("make") == ["make test"]
    assert (repo.root / ".claude-data/.gitignore").read_text() == "*\n"


def test_make_prefers_agent_test_target(repo: Repo) -> None:
    """The agent-test target wins over test."""
    repo.write("Makefile", "test:\n\ttrue\nagent-test:\n\ttrue\n")
    assert not repo.run().returncode
    assert repo.calls("make") == ["make agent-test"]


def test_make_venv_target_uses_venv_var(repo: Repo) -> None:
    """A venv target is built first with VENV set."""
    repo.write("Makefile", "venv:\n\tpython -m venv $(VENV)\ntest:\n\ttrue\n")
    assert not repo.run().returncode
    assert repo.calls("make") == [
        f"make venv VENV={repo.venv}", "make test"]


def test_make_venv_target_ignoring_venv_var_is_exit_2(repo: Repo) -> None:
    """A venv target that ignores $(VENV) is refused."""
    repo.write("Makefile", "venv:\n\tpython -m venv venv\ntest:\n\ttrue\n")
    r = repo.run()
    assert r.returncode == 2
    assert "ignores $(VENV)" in r.stdout
    assert repo.calls("make") == []


def test_make_failing_tests_exit_1(repo: Repo) -> None:
    """A failing make test is exit 1."""
    repo.write("Makefile", "test:\n\tfalse\n")
    r = repo.run(STUB_MAKE_EXIT="3")
    assert r.returncode == 1
    assert "FAILED" in r.stdout and "exited 3" in r.stdout


def test_make_provisioning_failure_exit_2(repo: Repo) -> None:
    """A failing venv target is a provisioning failure."""
    repo.write("Makefile", "venv:\n\t$(VENV)\ntest:\n\ttrue\n")
    r = repo.run(STUB_MAKE_EXIT="1")
    assert r.returncode == 2
    assert "PROVISIONING FAILED" in r.stdout
    assert "Do not retry" in r.stdout


def test_override_makefile_uses_make_f(repo: Repo) -> None:
    """The override Makefile replaces the repo one."""
    repo.write("Makefile", "test:\n\tfalse\n")
    override = repo.write(".claude-data/test/Makefile", "test:\n\ttrue\n")
    assert not repo.run().returncode
    assert repo.calls("make") == [f"make -f {override} test"]


def test_override_makefile_without_repo_makefile(repo: Repo) -> None:
    """The override Makefile works without a repo Makefile."""
    override = repo.write(
        ".claude-data/test/Makefile",
        "venv:\n\t$(VENV)\nagent-test:\n\ttrue\n")
    assert not repo.run().returncode
    assert repo.calls("make") == [
        f"make -f {override} venv VENV={repo.venv}",
        f"make -f {override} agent-test",
    ]


def test_python_harness_provisions_and_runs_stepwise(repo: Repo) -> None:
    """A Python repo is provisioned and pytest runs stepwise."""
    python_repo(repo)
    r = repo.run("-k", "foo")
    assert not r.returncode, r.stdout
    assert repo.calls("installer") == ["installer "]
    assert repo.calls("base-python") == [f"base-python -m venv {repo.venv}"]
    pips = repo.calls("venv-python")
    assert "venv-python -m pip install -e .[dev,test]" in pips
    # The tool no longer embeds the coverage/reportlog pip list.
    assert not pip_has(pips, "pytest-reportlog")
    assert repo.calls("pytest") == ["pytest -svvv --sw tests -k foo"]


def test_full_drops_stepwise_and_clears_state(repo: Repo) -> None:
    """--full runs under coverage, without stepwise and its state."""
    python_repo(repo)
    repo.write("pkg/mod.py")  # measured source, else coverage is skipped
    git_commit(repo)
    step = repo.write(".pytest_cache/v/cache/stepwise", "[]")
    assert not repo.run("--full").returncode
    assert repo.calls("pytest") == []  # pytest runs under coverage
    cov = cov_calls(repo)
    rc = rcfile(repo)
    assert cov[0] == (f"venv-python -m coverage run --rcfile={rc} "
                      "-m pytest -svvv tests")
    assert "--sw" not in cov[0]
    assert [c.split()[3] for c in cov] == ["run", "combine", "json", "report"]
    # Subprocesses of the tests are measured through these two.
    env = cov_run_env(repo)
    assert f"START={rc}" in env
    assert f"FILE={repo.root}/.claude-data/var/coverage/" in env
    assert not step.exists()


def test_requirements_files_without_package(repo: Repo) -> None:
    """requirements.txt alone is installed with -r."""
    repo.write("requirements.txt", "six\n")
    repo.write("tests/test_x.py")
    assert not repo.run().returncode
    pips = repo.calls("venv-python")
    assert any(
        p.endswith(f"--upgrade -r {repo.root}/requirements.txt")
        for p in pips), pips
    assert not pip_has(pips, "-e")


def test_requirements_override_ignores_package_files(repo: Repo) -> None:
    """An override requirements.txt replaces the package files."""
    python_repo(repo)
    repo.write("requirements.txt", "root-req\n")
    override = repo.write(".claude-data/test/requirements.txt", "-e .\n")
    assert not repo.run().returncode
    pips = repo.calls("venv-python")
    assert f"venv-python -m pip install --upgrade -r {override}" in pips
    assert not pip_has(pips, "[dev,test]", "root-req", "pyproject")


def test_requirements_dev_override_alone_enough(repo: Repo) -> None:
    """An override requirements_dev.txt alone selects Python."""
    repo.write("tests/test_x.py")
    dev = repo.write(".claude-data/test/requirements_dev.txt", "six\n")
    assert not repo.run().returncode
    assert f"venv-python -m pip install --upgrade -r {dev}" in repo.calls(
        "venv-python")


def test_second_run_skips_provisioning(repo: Repo) -> None:
    """A provisioned venv is reused."""
    python_repo(repo)
    assert not repo.run().returncode
    repo.log.unlink()
    assert not repo.run().returncode
    assert repo.calls("base-python") == []
    assert repo.calls("venv-python") == []
    assert len(repo.calls("pytest")) == 1


def touch_future(path: Path) -> None:
    """Set the mtime of `path` 100 seconds ahead."""
    later = time.time() + 100
    os.utime(path, (later, later))


def test_reprovision_when_override_requirements_newer(repo: Repo) -> None:
    """A newer override requirements file reprovisions."""
    python_repo(repo)
    override = repo.write(".claude-data/test/requirements.txt", "six\n")
    assert not repo.run().returncode
    touch_future(override)
    repo.log.unlink()
    assert not repo.run().returncode
    assert repo.calls("base-python") == [f"base-python -m venv {repo.venv}"]


def test_reprovision_when_package_file_newer(repo: Repo) -> None:
    """A newer package file reprovisions."""
    python_repo(repo)
    assert not repo.run().returncode
    touch_future(repo.root / "pyproject.toml")
    repo.log.unlink()
    assert not repo.run().returncode
    assert len(repo.calls("base-python")) == 1


def test_reprovision_when_installer_newer(repo: Repo) -> None:
    """A newer installer reprovisions."""
    python_repo(repo)
    assert not repo.run().returncode
    touch_future(repo.script.parent.parent / "installer/agent-test-python")
    repo.log.unlink()
    assert not repo.run().returncode
    assert repo.calls("installer") == ["installer "]


def test_reprovision_when_override_makefile_newer(repo: Repo) -> None:
    """A newer override Makefile rebuilds the venv target."""
    override = repo.write(
        ".claude-data/test/Makefile", "venv:\n\t$(VENV)\ntest:\n\ttrue\n")
    assert not repo.run().returncode
    repo.log.unlink()
    assert not repo.run().returncode
    assert [c for c in repo.calls("make") if " venv " in c] == []
    touch_future(override)
    repo.log.unlink()
    assert not repo.run().returncode
    assert pip_has(repo.calls("make"), " venv ")


def test_pytest_failure_exit_1(repo: Repo) -> None:
    """A failing pytest is exit 1."""
    python_repo(repo)
    r = repo.run(STUB_PYTEST_EXIT="1")
    assert r.returncode == 1
    assert "FAILED" in r.stdout


def test_pytest_timeout_is_failure(repo: Repo) -> None:
    """A pytest timeout is exit 1."""
    python_repo(repo)
    r = repo.run(AGENT_TEST_TIMEOUT="1", STUB_SLEEP="30")
    assert r.returncode == 1
    assert "timed out after 1s" in r.stdout
    assert "Do not raise the limit" in r.stdout


@pytest.mark.parametrize(
    "failing", ["STUB_INSTALLER_EXIT", "STUB_VENV_EXIT", "STUB_PIP_EXIT"])
def test_python_provisioning_failure_exit_2(repo: Repo, failing: str) -> None:
    """Each failing provisioning step is exit 2."""
    python_repo(repo)
    r = repo.run(**{failing: "1"})
    assert r.returncode == 2
    assert "PROVISIONING FAILED" in r.stdout
    assert repo.calls("pytest") == []


def test_missing_installer_is_provisioning_failure(repo: Repo) -> None:
    """A missing installer is a provisioning failure."""
    python_repo(repo)
    (repo.script.parent.parent / "installer/agent-test-python").unlink()
    r = repo.run()
    assert r.returncode == 2
    assert "PROVISIONING FAILED" in r.stdout
    assert repo.calls("pytest") == []


def test_nothing_to_run_exit_2(repo: Repo) -> None:
    """An empty repo is exit 2."""
    r = repo.run()
    assert r.returncode == 2
    assert "NOTHING TO RUN" in r.stdout


def test_run_from_subdirectory_is_exit_2(repo: Repo) -> None:
    """Running from a subdirectory is refused."""
    subprocess.run(["git", "init", "-q"], cwd=repo.root, check=True)
    repo.write("tests/test_x.py")
    repo.cwd = repo.root / "tests"
    git_dir = Path(shutil.which("git") or "/usr/bin/git").parent
    r = repo.run(PATH=f"{repo.bindir}:/usr/bin:/bin:{git_dir}")
    assert r.returncode == 2
    assert "WRONG DIRECTORY" in r.stdout
    assert not (repo.root / "tests/.claude-data").exists()


def test_tests_dir_without_dependency_files_is_nothing(repo: Repo) -> None:
    """A tests directory alone is nothing to run."""
    repo.write("tests/test_x.py")
    assert repo.run().returncode == 2


def test_log_written_and_env_not_inherited(
    repo: Repo, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The run writes one log and ignores the caller environment."""
    monkeypatch.setenv("AGENT_TEST_TIMEOUT", "1")
    monkeypatch.setenv("VIRTUAL_ENV", "/nonexistent")
    python_repo(repo)
    r = repo.run()
    assert not r.returncode
    logs = list((repo.root / ".claude-data/var/log").glob("agent-test-*"))
    assert len(logs) == 1
    assert "pytest" in logs[0].read_text()


def test_old_logs_pruned_after_one_day_venv_kept(repo: Repo) -> None:
    """Logs older than a day are pruned, the venv is not."""
    python_repo(repo)
    log = repo.root / ".claude-data/var/log"
    log.mkdir(parents=True)
    stale = log / "agent-test-20200101-000000-1.log"
    recent = log / "agent-test-20200101-000001-2.log"
    other = log / "notes.txt"
    for path, hours in ((stale, 30), (recent, 12), (other, 100)):
        path.write_text("x")
        when = time.time() - hours * 3600
        os.utime(path, (when, when))
    assert not repo.run().returncode
    assert not stale.exists()
    assert recent.exists()
    assert other.exists()
    assert repo.venv.is_dir()  # the venv is never pruned


SSH_BARE = "git+ssh://git@host/grp/bar.git@v2#egg=bar\n"

# (file, original, rewritten with {root} and {name} filled in)
FORMS = {
    "bare": (
        "requirements.txt", "git+ssh://git@host/grp/{name}.git@v2#egg=x\n",
        "{root}/repos/{name}\n"),
    "editable": (
        "requirements-dev.txt", "-e git+ssh://git@host/grp/{name}.git\n",
        "-e {root}/repos/{name}\n"),
    "named": (
        "requirements.txt", "x @ git+ssh://git@host/grp/{name}.git@v1\n",
        "x @ file://{root}/repos/{name}\n"),
    "port": (
        "requirements.txt", "git+ssh://git@host:2222/grp/{name}\n",
        "{root}/repos/{name}\n"),
    "makefile": (
        "Makefile",
        "test:\n\tpip install git+ssh://git@host/g/{name}.git@v1\n",
        "test:\n\tpip install {root}/repos/{name}\n"),
    "setup.cfg": (
        "setup.cfg",
        "[options]\ninstall_requires =\n"
        "    x @ git+ssh://git@host/g/{name}.git@v1\n",
        "[options]\ninstall_requires =\n"
        "    x @ file://{root}/repos/{name}\n"),
    "pyproject": (
        "pyproject.toml",
        '[project]\nname = "p"\n'
        'dependencies = ["x @ git+ssh://git@host/g/{name}.git@v1"]\n',
        '[project]\nname = "p"\n'
        'dependencies = ["x @ file://{root}/repos/{name}"]\n'),
}


def ssh_repo(repo: Repo, form: str, name: str = "dep") -> tuple:
    """Write `form` with a git+ssh dependency; return it and its rewrite."""
    fname, old, new = FORMS[form]
    if fname != "Makefile":
        python_repo(repo)
    (repo.root / "repos" / name).mkdir(parents=True)
    root = str(repo.root.resolve())
    path = repo.write(fname, old.format(name=name))
    return path, new.format(root=root, name=name)


def aged(path: Path) -> int:
    """Make `path` old; return its mtime in ns."""
    old = time.time() - 1000
    os.utime(path, (old, old))
    return path.stat().st_mtime_ns


@pytest.mark.parametrize("form", FORMS)
def test_git_ssh_rewritten_during_run_and_restored(
    repo: Repo, form: str
) -> None:
    """git+ssh is rewritten for the run, then restored."""
    path, expected = ssh_repo(repo, form)
    original = path.read_bytes()
    mtime = aged(path)
    r = repo.run(STUB_SEEN=path.name)
    assert not r.returncode, r.stdout
    assert seen(repo, path.name) == expected
    assert path.read_bytes() == original
    assert path.stat().st_mtime_ns == mtime
    assert not list((repo.root / ".claude-data/var/backup").glob("*"))


@pytest.mark.parametrize("how", ["failure", "timeout"])
def test_git_ssh_restored_after_failure(repo: Repo, how: str) -> None:
    """git+ssh is restored after a failure or timeout."""
    path, expected = ssh_repo(repo, "named")
    original = path.read_bytes()
    mtime = aged(path)
    env = ({"STUB_PYTEST_EXIT": "1"} if how == "failure" else
           {"AGENT_TEST_TIMEOUT": "1", "STUB_SLEEP": "30"})
    assert repo.run(STUB_SEEN=path.name, **env).returncode == 1
    assert seen(repo, path.name) == expected
    assert path.read_bytes() == original
    assert path.stat().st_mtime_ns == mtime


def test_git_ssh_missing_clone_is_exit_2(repo: Repo) -> None:
    """A git+ssh dependency without a clone is exit 2."""
    python_repo(repo)
    (repo.root / "repos/foo").mkdir(parents=True)
    req = repo.write("requirements.txt", SSH_REQ + SSH_BARE)
    mtime = aged(req)
    r = repo.run()
    assert r.returncode == 2
    assert "PROVISIONING FAILED" in r.stdout
    assert "repos/bar" in r.stdout and "repos/foo" not in r.stdout
    assert req.read_text() == SSH_REQ + SSH_BARE
    assert req.stat().st_mtime_ns == mtime
    assert repo.calls() == []


def test_git_ssh_in_override_not_rewritten(repo: Repo) -> None:
    """An override requirements file is not rewritten."""
    repo.write("tests/test_x.py")
    override = repo.write(".claude-data/test/requirements.txt", SSH_REQ)
    assert not repo.run().returncode
    assert override.read_text() == SSH_REQ


def test_rewrite_lock_held_while_rewriting(repo: Repo) -> None:
    """The rewrite lock is held while the tests run."""
    python_repo(repo)
    (repo.root / "repos/foo").mkdir(parents=True)
    repo.write("requirements.txt", SSH_REQ)
    result = []
    worker = threading.Thread(
        target=lambda: result.append(repo.run(STUB_SLEEP="2")))
    worker.start()
    deadline = time.time() + 30
    while not repo.calls("pytest") and time.time() < deadline:
        time.sleep(0.1)
    assert repo.calls("pytest"), "run never reached pytest"
    with (repo.root / ".claude-data/opt/rewrite.lock").open("w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            held = False
        except BlockingIOError:
            held = True
    worker.join()
    assert not result[0].returncode, result[0].stdout
    assert held
    assert not list((repo.root / ".claude-data/var/backup").glob("*"))
