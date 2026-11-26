"""agent-test run as a subprocess in temp repos, tools stubbed.

The script runs with a stub `sys.executable` and stub `make`/`pytest`
on PATH; they only append their argv to STUB_LOG, so nothing touches the
network, the real venv or /project/.claude-data (cwd is the temp repo
and the environment is rebuilt from scratch).
"""
import fcntl
import os
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Optional

import pytest

SCRIPT = (
    Path(__file__).resolve().parent.parent
    / "claude_podman/rootfs/opt/agent-test/agent-test"
)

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
LAUNCHER = (
    "import runpy, sys; sys.executable = sys.argv[1];"
    " sys.argv = sys.argv[2:]; runpy.run_path(sys.argv[0],"
    " run_name='__main__')"
)


class Repo:
    def __init__(self, root: Path, bindir: Path, log: Path,
                 script: Path) -> None:
        self.script = script
        self.root = root
        self.bindir = bindir
        self.log = log
        self.env_extra: dict = {}
        self.cwd: Optional[Path] = None  # run here instead of root

    def write(self, rel: str, text: str = "") -> Path:
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        return path

    def run(self, *args: str, **env: str) -> subprocess.CompletedProcess:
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
            timeout=60,
        )

    def calls(self, prog: Optional[str] = None) -> list:
        if not self.log.exists():
            return []
        lines = self.log.read_text().splitlines()
        return [ln for ln in lines if prog is None or
                ln.split()[0] == prog]

    @property
    def venv(self) -> Path:
        return self.root / ".claude-data/opt/venv"


@pytest.fixture
def repo(tmp_path: Path) -> Repo:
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
    shutil.copytree(SCRIPT.parent, opt / "agent-test",
                    ignore=shutil.ignore_patterns("__pycache__"))
    (opt / "installer").mkdir()
    installer = opt / "installer/agent-test-python"
    installer.write_text(INSTALLER)
    installer.chmod(0o755)
    return Repo(root, bindir, tmp_path / "stub.log",
                opt / "agent-test" / SCRIPT.name)


def python_repo(repo: Repo) -> None:
    repo.write("pyproject.toml", "[project]\nname='x'\n")
    repo.write("tests/test_x.py")


def git_commit(repo: Repo, message: str = "init") -> None:
    """git init and commit everything; the run can then find git."""
    git = Path(shutil.which("git") or "/usr/bin/git").parent
    repo.env_extra["PATH"] = f"{repo.bindir}:/usr/bin:/bin:{git}"
    for args in (["init", "-q"], ["add", "-A"],
                 ["-c", "user.name=t", "-c", "user.email=t@t", "commit",
                  "-qm", message]):
        subprocess.run(["git", *args], cwd=repo.root, check=True,
                       capture_output=True)


def test_make_test_target(repo: Repo) -> None:
    repo.write("Makefile", "test:\n\techo hi\n")
    r = repo.run()
    assert r.returncode == 0, r.stdout
    assert "agent-test: PASSED" in r.stdout
    assert repo.calls("make") == ["make test"]
    assert (repo.root / ".claude-data/.gitignore").read_text() == "*\n"


def test_make_prefers_agent_test_target(repo: Repo) -> None:
    repo.write("Makefile", "test:\n\ttrue\nagent-test:\n\ttrue\n")
    assert repo.run().returncode == 0
    assert repo.calls("make") == ["make agent-test"]


def test_make_venv_target_uses_venv_var(repo: Repo) -> None:
    repo.write("Makefile", "venv:\n\tpython -m venv $(VENV)\ntest:\n\ttrue\n")
    assert repo.run().returncode == 0
    assert repo.calls("make") == [
        f"make venv VENV={repo.venv}", "make test"]


def test_make_venv_target_ignoring_venv_var_is_exit_2(repo: Repo) -> None:
    repo.write("Makefile", "venv:\n\tpython -m venv venv\ntest:\n\ttrue\n")
    r = repo.run()
    assert r.returncode == 2
    assert "ignores $(VENV)" in r.stdout
    assert repo.calls("make") == []


def test_make_failing_tests_exit_1(repo: Repo) -> None:
    repo.write("Makefile", "test:\n\tfalse\n")
    r = repo.run(STUB_MAKE_EXIT="3")
    assert r.returncode == 1
    assert "FAILED" in r.stdout and "exited 3" in r.stdout


def test_make_provisioning_failure_exit_2(repo: Repo) -> None:
    repo.write("Makefile", "venv:\n\t$(VENV)\ntest:\n\ttrue\n")
    r = repo.run(STUB_MAKE_EXIT="1")
    assert r.returncode == 2
    assert "PROVISIONING FAILED" in r.stdout
    assert "Do not retry" in r.stdout


def test_override_makefile_uses_make_f(repo: Repo) -> None:
    repo.write("Makefile", "test:\n\tfalse\n")
    override = repo.write(".claude-data/test/Makefile", "test:\n\ttrue\n")
    assert repo.run().returncode == 0
    assert repo.calls("make") == [f"make -f {override} test"]


def test_override_makefile_without_repo_makefile(repo: Repo) -> None:
    override = repo.write(
        ".claude-data/test/Makefile",
        "venv:\n\t$(VENV)\nagent-test:\n\ttrue\n")
    assert repo.run().returncode == 0
    assert repo.calls("make") == [
        f"make -f {override} venv VENV={repo.venv}",
        f"make -f {override} agent-test",
    ]


def test_python_harness_provisions_and_runs_stepwise(repo: Repo) -> None:
    python_repo(repo)
    r = repo.run("-k", "foo")
    assert r.returncode == 0, r.stdout
    assert repo.calls("installer") == ["installer "]
    assert repo.calls("base-python") == [f"base-python -m venv {repo.venv}"]
    pips = repo.calls("venv-python")
    assert "venv-python -m pip install -e .[dev,test]" in pips
    # The tool no longer embeds the coverage/reportlog pip list.
    assert not any("pytest-reportlog" in p for p in pips)
    assert repo.calls("pytest") == ["pytest -svvv --sw tests -k foo"]


def test_full_drops_stepwise_and_clears_state(repo: Repo) -> None:
    python_repo(repo)
    repo.write("pkg/mod.py")  # measured source, else coverage is skipped
    git_commit(repo)
    step = repo.write(".pytest_cache/v/cache/stepwise", "[]")
    assert repo.run("--full").returncode == 0
    assert repo.calls("pytest") == []  # pytest runs under coverage
    cov = [c for c in repo.calls("venv-python") if " -m coverage " in c]
    rc = cov[0].split("--rcfile=")[1].split()[0]
    assert cov[0] == (f"venv-python -m coverage run --rcfile={rc} "
                      "-m pytest -svvv tests")
    assert "--sw" not in cov[0]
    assert [c.split()[3] for c in cov] == ["run", "combine", "json", "report"]
    # Subprocesses of the tests are measured through these two.
    (env,) = [c for c in repo.calls("cov-env") if c.startswith("cov-env run")]
    assert f"START={rc}" in env
    assert f"FILE={repo.root}/.claude-data/var/coverage/" in env
    assert not step.exists()


def test_requirements_files_without_package(repo: Repo) -> None:
    repo.write("requirements.txt", "six\n")
    repo.write("tests/test_x.py")
    assert repo.run().returncode == 0
    pips = repo.calls("venv-python")
    assert any(
        p.endswith(f"--upgrade -r {repo.root}/requirements.txt")
        for p in pips), pips
    assert not any("-e" in p for p in pips)


def test_requirements_override_ignores_package_files(repo: Repo) -> None:
    python_repo(repo)
    repo.write("requirements.txt", "root-req\n")
    override = repo.write(".claude-data/test/requirements.txt", "-e .\n")
    assert repo.run().returncode == 0
    pips = repo.calls("venv-python")
    assert f"venv-python -m pip install --upgrade -r {override}" in pips
    assert not any("[dev,test]" in p for p in pips)
    assert not any("root-req" in p or "pyproject" in p for p in pips)


def test_requirements_dev_override_alone_enough(repo: Repo) -> None:
    repo.write("tests/test_x.py")
    dev = repo.write(".claude-data/test/requirements_dev.txt", "six\n")
    assert repo.run().returncode == 0
    assert f"venv-python -m pip install --upgrade -r {dev}" in repo.calls(
        "venv-python")


def test_second_run_skips_provisioning(repo: Repo) -> None:
    python_repo(repo)
    assert repo.run().returncode == 0
    repo.log.unlink()
    assert repo.run().returncode == 0
    assert repo.calls("base-python") == []
    assert repo.calls("venv-python") == []
    assert len(repo.calls("pytest")) == 1


def touch_future(path: Path) -> None:
    later = time.time() + 100
    os.utime(path, (later, later))


def test_reprovision_when_override_requirements_newer(repo: Repo) -> None:
    python_repo(repo)
    override = repo.write(".claude-data/test/requirements.txt", "six\n")
    assert repo.run().returncode == 0
    touch_future(override)
    repo.log.unlink()
    assert repo.run().returncode == 0
    assert repo.calls("base-python") == [f"base-python -m venv {repo.venv}"]


def test_reprovision_when_package_file_newer(repo: Repo) -> None:
    python_repo(repo)
    assert repo.run().returncode == 0
    touch_future(repo.root / "pyproject.toml")
    repo.log.unlink()
    assert repo.run().returncode == 0
    assert len(repo.calls("base-python")) == 1


def test_reprovision_when_installer_newer(repo: Repo) -> None:
    python_repo(repo)
    assert repo.run().returncode == 0
    touch_future(repo.script.parent.parent / "installer/agent-test-python")
    repo.log.unlink()
    assert repo.run().returncode == 0
    assert repo.calls("installer") == ["installer "]


def test_reprovision_when_override_makefile_newer(repo: Repo) -> None:
    override = repo.write(
        ".claude-data/test/Makefile", "venv:\n\t$(VENV)\ntest:\n\ttrue\n")
    assert repo.run().returncode == 0
    repo.log.unlink()
    assert repo.run().returncode == 0
    assert [c for c in repo.calls("make") if " venv " in c] == []
    touch_future(override)
    repo.log.unlink()
    assert repo.run().returncode == 0
    assert any(" venv " in c for c in repo.calls("make"))


def test_pytest_failure_exit_1(repo: Repo) -> None:
    python_repo(repo)
    r = repo.run(STUB_PYTEST_EXIT="1")
    assert r.returncode == 1
    assert "FAILED" in r.stdout


def test_pytest_timeout_is_failure(repo: Repo) -> None:
    python_repo(repo)
    r = repo.run(AGENT_TEST_TIMEOUT="1", STUB_SLEEP="30")
    assert r.returncode == 1
    assert "timed out after 1s" in r.stdout
    assert "Do not raise the limit" in r.stdout


@pytest.mark.parametrize(
    "failing", ["STUB_INSTALLER_EXIT", "STUB_VENV_EXIT", "STUB_PIP_EXIT"])
def test_python_provisioning_failure_exit_2(repo: Repo, failing: str) -> None:
    python_repo(repo)
    r = repo.run(**{failing: "1"})
    assert r.returncode == 2
    assert "PROVISIONING FAILED" in r.stdout
    assert repo.calls("pytest") == []


def test_missing_installer_is_provisioning_failure(repo: Repo) -> None:
    python_repo(repo)
    (repo.script.parent.parent / "installer/agent-test-python").unlink()
    r = repo.run()
    assert r.returncode == 2
    assert "PROVISIONING FAILED" in r.stdout
    assert repo.calls("pytest") == []


def test_nothing_to_run_exit_2(repo: Repo) -> None:
    r = repo.run()
    assert r.returncode == 2
    assert "NOTHING TO RUN" in r.stdout


def test_run_from_subdirectory_is_exit_2(repo: Repo) -> None:
    subprocess.run(["git", "init", "-q"], cwd=repo.root, check=True)
    repo.write("tests/test_x.py")
    repo.cwd = repo.root / "tests"
    git_dir = Path(shutil.which("git") or "/usr/bin/git").parent
    r = repo.run(PATH=f"{repo.bindir}:/usr/bin:/bin:{git_dir}")
    assert r.returncode == 2
    assert "WRONG DIRECTORY" in r.stdout
    assert not (repo.root / "tests/.claude-data").exists()


def test_tests_dir_without_dependency_files_is_nothing(repo: Repo) -> None:
    repo.write("tests/test_x.py")
    assert repo.run().returncode == 2


def test_log_written_and_env_not_inherited(
    repo: Repo, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AGENT_TEST_TIMEOUT", "1")
    monkeypatch.setenv("VIRTUAL_ENV", "/nonexistent")
    python_repo(repo)
    r = repo.run()
    assert r.returncode == 0
    logs = list((repo.root / ".claude-data/var/log").glob("agent-test-*"))
    assert len(logs) == 1
    assert "pytest" in logs[0].read_text()


def test_old_logs_pruned_after_one_day_venv_kept(repo: Repo) -> None:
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
    assert repo.run().returncode == 0
    assert not stale.exists()
    assert recent.exists()
    assert other.exists()
    assert repo.venv.is_dir()  # the venv is never pruned


SSH_REQ = "foo @ git+ssh://git@host/grp/foo.git@v1\n"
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
    fname, old, new = FORMS[form]
    if fname != "Makefile":
        python_repo(repo)
    (repo.root / "repos" / name).mkdir(parents=True)
    root = str(repo.root.resolve())
    path = repo.write(fname, old.format(name=name))
    return path, new.format(root=root, name=name)


def aged(path: Path) -> int:
    old = time.time() - 1000
    os.utime(path, (old, old))
    return path.stat().st_mtime_ns


def seen(repo: Repo, fname: str) -> str:
    return (Path(f"{repo.log}.seen") / fname).read_text()


@pytest.mark.parametrize("form", FORMS)
def test_git_ssh_rewritten_during_run_and_restored(
    repo: Repo, form: str
) -> None:
    path, expected = ssh_repo(repo, form)
    original = path.read_bytes()
    mtime = aged(path)
    r = repo.run(STUB_SEEN=path.name)
    assert r.returncode == 0, r.stdout
    assert seen(repo, path.name) == expected
    assert path.read_bytes() == original
    assert path.stat().st_mtime_ns == mtime
    assert list((repo.root / ".claude-data/var/backup").glob("*")) == []


def test_git_ssh_file_matched_by_two_spellings_is_restored(
    repo: Repo
) -> None:
    # A case-insensitive filesystem makes Makefile and makefile one file.
    path, _ = ssh_repo(repo, "makefile")
    alias = repo.root / "makefile"
    if not alias.exists():  # already the same file when case-insensitive
        alias.symlink_to("Makefile")
    original = path.read_bytes()
    r = repo.run(STUB_SEEN=path.name)
    assert r.returncode == 0, r.stdout
    assert path.read_bytes() == original
    assert alias.samefile(path)
    assert list((repo.root / ".claude-data/var/backup").glob("*")) == []


@pytest.mark.parametrize("how", ["failure", "timeout"])
def test_git_ssh_restored_after_failure(repo: Repo, how: str) -> None:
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


def test_git_ssh_stale_backup_restored_at_start(repo: Repo) -> None:
    python_repo(repo)
    req = repo.write("requirements.txt", "rewritten\n")
    stale = repo.write(".claude-data/var/backup/requirements.txt", "original\n")
    old = time.time() - 1000
    os.utime(stale, (old, old))
    assert repo.run().returncode == 0
    assert req.read_text() == "original\n"
    assert req.stat().st_mtime == pytest.approx(old, abs=1)
    assert not stale.exists()


def test_git_ssh_in_override_not_rewritten(repo: Repo) -> None:
    repo.write("tests/test_x.py")
    override = repo.write(".claude-data/test/requirements.txt", SSH_REQ)
    assert repo.run().returncode == 0
    assert override.read_text() == SSH_REQ


@pytest.mark.parametrize("with_ssh", [False, True])
def test_rewrite_lock_held_only_when_rewriting(
    repo: Repo, with_ssh: bool
) -> None:
    python_repo(repo)
    if with_ssh:
        (repo.root / "repos/foo").mkdir(parents=True)
        repo.write("requirements.txt", SSH_REQ)
    result = []
    worker = threading.Thread(
        target=lambda: result.append(repo.run(STUB_SLEEP="5")))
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
    assert result[0].returncode == 0, result[0].stdout
    assert held is with_ssh
    assert not list((repo.root / ".claude-data/var/backup").glob("*"))
