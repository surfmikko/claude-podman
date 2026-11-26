"""Unit tests for agent_common.py, the module shared by agent-test and
agent-lint (issue/test-split.md, task 1).

Assumed interface (the module does not exist yet; the coder implements
exactly this):

    ctx = agent_common.Context(tool, root, timeout=300)
        tool     "test" or "lint": log prefix is agent-<tool>-
        root     the run's root (repo root / checkout root)
        timeout  seconds for run()
    Importing the module does no work (no files, no output).
    Attributes: ctx.root, ctx.data (root/.claude-data), ctx.venv
        (data/opt/venv), ctx.log (Path of
        data/var/log/agent-<tool>-<YYYYmmdd-HHMMSS>-<pid>.log),
        ctx.env (dict commands run with; starts as a copy of os.environ).
    ctx.setup(): creates data/var/log and data/opt, writes
        data/.gitignore ("*\\n"), prunes: deletes agent-test-* and
        agent-lint-* files in var/log and run folders in var/coverage
        whose mtime is more than one day old. Nothing else is touched
        (no venv pruning, no other files).
    ctx.say(text): prints, every line cut to 200 chars (199 + "…").
    ctx.run(cmd, fail=1): runs cmd in root, all output appended to
        ctx.log; on non-zero exit, timeout or cannot-run calls
        ctx.die(fail, ...). Timeout kills the process group.
    ctx.die(code, message, verdict=None, hint=None): prints
        "agent-<tool>: <verdict or FAILED/PROVISIONING FAILED>: <message>",
        for code 1 and 2 the relevant last lines of the last command's
        output (filtered: no pip progress, passing-test lines, banners,
        duplicate lines; at most 50), then "log: <ctx.log relative to
        ctx.root>", STOP text for code 2, the hint; raises
        SystemExit(code).
    ctx.provision_once(inputs, build, stamp=".provisioned"): under
        data/opt/provision.lock, calls build() unless venv/<stamp>
        exists and is not older than every input file; then touches the
        stamp. (agent_common.py itself is an implicit input.)
    ctx.use_venv(): ctx.env["VIRTUAL_ENV"] = venv, venv/bin first in PATH.
"""
import importlib.util
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

sys.dont_write_bytecode = True  # keep __pycache__ out of rootfs/

MODULE = (
    Path(__file__).resolve().parent.parent
    / "claude_podman/rootfs/opt/agent-test/agent_common.py"
)
DAY = 86400


def common():
    """Import agent_common.py; fail with a clear message if missing."""
    if not MODULE.exists():
        pytest.fail(f"{MODULE} does not exist yet")
    spec = importlib.util.spec_from_file_location("agent_common", MODULE)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def make_ctx(root: Path, tool: str = "test", **kwargs):
    root.mkdir(parents=True, exist_ok=True)
    return common().Context(tool, root, **kwargs)


def age(path: Path, seconds: float) -> Path:
    when = time.time() - seconds
    os.utime(path, (when, when))
    return path


def touch(path: Path, seconds: float = 0, text: str = "x") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return age(path, seconds)


def test_import_does_no_work(tmp_path: Path) -> None:
    if not MODULE.exists():
        pytest.fail(f"{MODULE} does not exist yet")
    r = subprocess.run(
        [sys.executable, "-I", "-c",
         f"import sys; sys.path.insert(0, {str(MODULE.parent)!r});"
         " sys.dont_write_bytecode = True; import agent_common"],
        cwd=tmp_path, capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    assert r.stdout == ""
    assert list(tmp_path.iterdir()) == []


def test_paths_and_timestamped_log_name(tmp_path: Path) -> None:
    ctx = make_ctx(tmp_path, "lint")
    assert ctx.data == tmp_path / ".claude-data"
    assert ctx.venv == tmp_path / ".claude-data/opt/venv"
    assert ctx.log.parent == tmp_path / ".claude-data/var/log"
    stamp = time.strftime("%Y%m%d-%H%M")
    assert ctx.log.name.startswith(f"agent-lint-{stamp[:8]}-")
    assert ctx.log.name.endswith(f"-{os.getpid()}.log")
    assert len(ctx.log.name.split("-")[3]) == 6  # HHMMSS


def test_setup_creates_dirs_and_gitignore(tmp_path: Path) -> None:
    ctx = make_ctx(tmp_path)
    ctx.setup()
    assert (ctx.data / "var/log").is_dir()
    assert (ctx.data / "opt").is_dir()
    assert (ctx.data / ".gitignore").read_text() == "*\n"


def test_prune_deletes_only_logs_older_than_a_day(tmp_path: Path) -> None:
    ctx = make_ctx(tmp_path)
    log = ctx.data / "var/log"
    old_test = touch(log / "agent-test-20200101-000000-1.log", DAY + 3600)
    old_lint = touch(log / "agent-lint-20200101-000000-1.log", 5 * DAY)
    fresh_test = touch(log / "agent-test-20200101-000001-2.log", DAY - 3600)
    fresh_lint = touch(log / "agent-lint-20200101-000001-2.log", 60)
    ctx.setup()
    assert not old_test.exists()
    assert not old_lint.exists()
    assert fresh_test.exists()
    assert fresh_lint.exists()


def test_prune_leaves_other_files_alone(tmp_path: Path) -> None:
    ctx = make_ctx(tmp_path)
    other_log = touch(ctx.data / "var/log/other-tool.log", 9 * DAY)
    notes = touch(ctx.data / "var/log/notes.txt", 9 * DAY)
    report = touch(ctx.data / "var/report/review.md", 9 * DAY)
    backup = touch(ctx.data / "var/backup/Makefile", 9 * DAY)
    ctx.setup()
    assert all(p.exists() for p in (other_log, notes, report, backup))


def test_prune_coverage_run_folders(tmp_path: Path) -> None:
    ctx = make_ctx(tmp_path)
    cov = ctx.data / "var/coverage"
    old = cov / "20200101-000000-1"
    touch(old / ".coverage.x", 2 * DAY)
    age(old, 2 * DAY)
    fresh = touch(cov / "20200101-000001-2/.coverage.y", 60).parent
    ctx.setup()
    assert not old.exists()
    assert fresh.exists()


def test_venv_is_never_pruned_or_recreated(tmp_path: Path) -> None:
    ctx = make_ctx(tmp_path)
    opt = ctx.data / "opt"
    files = [
        touch(ctx.venv / "bin/python", 30 * DAY),
        touch(ctx.venv / ".provisioned", 30 * DAY),
        touch(ctx.venv / ".lint-provisioned", 30 * DAY),
        touch(opt / "provision.lock", 30 * DAY),
    ]
    age(ctx.venv, 30 * DAY)
    ctx.setup()
    assert all(p.exists() for p in files)
    assert (ctx.venv / "bin/python").read_text() == "x"


def test_die_prints_log_path_relative_to_root(
    tmp_path: Path, capsys: pytest.CaptureFixture
) -> None:
    ctx = make_ctx(tmp_path)
    ctx.setup()
    ctx.log.write_text("hello\n")
    with pytest.raises(SystemExit) as exc:
        ctx.die(1, "boom")
    assert exc.value.code == 1
    out = capsys.readouterr().out
    assert f"log: .claude-data/var/log/{ctx.log.name}" in out.splitlines()
    assert str(tmp_path) not in out


def test_log_path_relative_in_worktree_like_checkout(
    tmp_path: Path, capsys: pytest.CaptureFixture,
    monkeypatch: pytest.MonkeyPatch
) -> None:
    main = tmp_path / "project"
    (main / ".claude-data").mkdir(parents=True)
    wt = main / ".claude/worktrees/feat"
    ctx = make_ctx(wt, "lint")
    monkeypatch.chdir(tmp_path)  # cwd is not the root: still root-relative
    ctx.setup()
    ctx.log.write_text("x\n")
    with pytest.raises(SystemExit):
        ctx.die(1, "boom")
    out = capsys.readouterr().out
    assert f"log: .claude-data/var/log/{ctx.log.name}" in out.splitlines()
    assert ctx.log.parent == wt / ".claude-data/var/log"
    assert not (main / ".claude-data/var").exists()


def test_say_cuts_long_lines_to_200(capsys: pytest.CaptureFixture) -> None:
    ctx = make_ctx(Path("/tmp/agent-common-unused-root"))
    ctx.say("a" * 500 + "\n" + "b" * 200 + "\nshort")
    lines = capsys.readouterr().out.splitlines()
    assert len(lines[0]) == 200
    assert lines[0].endswith("…")
    assert lines[1] == "b" * 200
    assert lines[2] == "short"


NOISY = r"""
import sys
for line in (
    "============ test session starts ============",
    "platform linux -- Python 3.12, pytest-8",
    "Collecting coverage",
    "  Downloading coverage-7.0-py3-none-any.whl (200 kB)",
    "     ━━━━━━━━━━━━━━━━━━━━━━━━━━ 200.0/200.0 kB 5.0 MB/s",
    "Requirement already satisfied: pip in /venv",
    "Installing collected packages: coverage",
    "tests/test_a.py::test_one PASSED                [ 50%]",
    "tests/test_b.py::test_two PASSED                [ 75%]",
    "tests/test_c.py::test_bad FAILED                [100%]",
    "E   assert 1 == 2",
    "E   assert 1 == 2",
    "Name        Stmts   Miss  Cover",
    "TOTAL         10      2    80%",
    "============ 1 failed, 2 passed in 0.1s ============",
):
    print(line)
sys.exit(1)
"""


def test_failure_output_is_filtered_but_log_has_everything(
    tmp_path: Path, capsys: pytest.CaptureFixture
) -> None:
    ctx = make_ctx(tmp_path)
    ctx.setup()
    with pytest.raises(SystemExit) as exc:
        ctx.run([sys.executable, "-c", NOISY])
    assert exc.value.code == 1
    out = capsys.readouterr().out
    assert "test_bad FAILED" in out
    assert out.count("E   assert 1 == 2") == 1  # duplicates dropped
    for noise in ("PASSED", "Collecting", "Downloading", "━",
                  "already satisfied", "Installing collected",
                  "test session starts", "platform linux"):
        assert noise not in out, noise
    logged = ctx.log.read_text()
    for everything in ("test_one PASSED", "Downloading", "━",
                       "test session starts", "TOTAL", "test_bad FAILED"):
        assert everything in logged


def test_failure_output_is_capped_at_50_lines(
    tmp_path: Path, capsys: pytest.CaptureFixture
) -> None:
    ctx = make_ctx(tmp_path)
    ctx.setup()
    script = ("import sys\n"
              "for i in range(200): print(f'finding {i}')\nsys.exit(1)")
    with pytest.raises(SystemExit):
        ctx.run([sys.executable, "-c", script])
    out = capsys.readouterr().out
    assert "finding 199" in out
    assert "finding 100" not in out
    assert "finding 150" in out  # the last 50 (150..199) are kept
    assert "finding 149" not in out
    assert "finding 99" not in out


def test_run_exit_code_and_fail_code(
    tmp_path: Path, capsys: pytest.CaptureFixture
) -> None:
    ctx = make_ctx(tmp_path)
    ctx.setup()
    ctx.run(["true"])  # success: returns
    with pytest.raises(SystemExit) as exc:
        ctx.run(["false"], fail=2)
    assert exc.value.code == 2
    out = capsys.readouterr().out
    assert "Stop. Do not retry" in out  # exit 2 carries the STOP text


def test_run_timeout_kills_group_and_hints(
    tmp_path: Path, capsys: pytest.CaptureFixture
) -> None:
    ctx = make_ctx(tmp_path, timeout=1)
    ctx.setup()
    marker = tmp_path / "child-survived"
    script = ("import subprocess, sys, time\n"
              f"subprocess.Popen(['sh','-c','sleep 3; touch {marker}'])\n"
              "time.sleep(30)")
    start = time.time()
    with pytest.raises(SystemExit) as exc:
        ctx.run([sys.executable, "-c", script])
    assert exc.value.code == 1
    assert time.time() - start < 10
    out = capsys.readouterr().out
    assert "timed out after 1s" in out
    assert "Do not raise the limit" in out
    time.sleep(3.5)
    assert not marker.exists()


def test_run_missing_command_uses_fail_code(tmp_path: Path) -> None:
    ctx = make_ctx(tmp_path)
    ctx.setup()
    with pytest.raises(SystemExit) as exc:
        ctx.run(["/nonexistent/tool"], fail=2)
    assert exc.value.code == 2


def test_provision_once_builds_once_until_input_newer(tmp_path: Path) -> None:
    ctx = make_ctx(tmp_path)
    ctx.setup()
    ctx.venv.mkdir(parents=True)
    dep = touch(tmp_path / "requirements.txt", 100)
    calls = []
    ctx.provision_once([dep], lambda: calls.append(1))
    ctx.provision_once([dep], lambda: calls.append(2))
    assert calls == [1]
    touch(dep, -100)  # input modified in the future
    ctx.provision_once([dep], lambda: calls.append(3))
    assert calls == [1, 3]


def test_provision_once_stamp_name_per_caller(tmp_path: Path) -> None:
    ctx = make_ctx(tmp_path)
    ctx.setup()
    ctx.venv.mkdir(parents=True)
    calls = []
    ctx.provision_once([], lambda: calls.append("test"))
    ctx.provision_once([], lambda: calls.append("lint"),
                       stamp=".lint-provisioned")
    ctx.provision_once([], lambda: calls.append("again"),
                       stamp=".lint-provisioned")
    assert calls == ["test", "lint"]
    assert (ctx.venv / ".provisioned").exists()
    assert (ctx.venv / ".lint-provisioned").exists()


def test_provision_once_build_failure_leaves_no_stamp(tmp_path: Path) -> None:
    ctx = make_ctx(tmp_path)
    ctx.setup()
    ctx.venv.mkdir(parents=True)

    def build() -> None:
        raise RuntimeError("pip failed")

    with pytest.raises(RuntimeError):
        ctx.provision_once([], build)
    assert not (ctx.venv / ".provisioned").exists()


def test_use_venv_sets_env_not_process_env(tmp_path: Path) -> None:
    ctx = make_ctx(tmp_path)
    ctx.use_venv()
    assert ctx.env["VIRTUAL_ENV"] == str(ctx.venv)
    assert ctx.env["PATH"].split(":")[0] == str(ctx.venv / "bin")
    assert os.environ.get("VIRTUAL_ENV") != str(ctx.venv)


def test_prune_tolerates_file_vanishing_before_unlink(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ctx = make_ctx(tmp_path)
    log = ctx.data / "var/log"
    gone = touch(log / "agent-test-20200101-000000-1.log", 5 * DAY)
    other = touch(log / "agent-lint-20200101-000000-2.log", 5 * DAY)
    real_unlink = Path.unlink

    def racing_unlink(self, *args, **kwargs):
        real_unlink(self, *args, **kwargs)
        if self == gone:  # another run deleted it first
            raise FileNotFoundError(self)

    monkeypatch.setattr(Path, "unlink", racing_unlink)
    ctx.setup()
    assert not gone.exists() and not other.exists()


def test_prune_tolerates_file_vanishing_before_stat(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ctx = make_ctx(tmp_path)
    log = ctx.data / "var/log"
    gone = touch(log / "agent-test-20200101-000000-1.log", 5 * DAY)
    other = touch(log / "agent-lint-20200101-000000-2.log", 5 * DAY)
    real_stat = Path.stat

    def racing_stat(self, *args, **kwargs):
        if self == gone:
            gone.unlink()
            raise FileNotFoundError(self)
        return real_stat(self, *args, **kwargs)

    monkeypatch.setattr(Path, "stat", racing_stat)
    ctx.setup()
    assert not other.exists()


def test_run_timeout_tolerates_process_already_gone(
    tmp_path: Path, capsys: pytest.CaptureFixture,
    monkeypatch: pytest.MonkeyPatch
) -> None:
    ctx = make_ctx(tmp_path, timeout=0.3)
    ctx.setup()
    real_killpg = os.killpg

    def killpg_gone(pgid, sig):
        real_killpg(pgid, sig)
        raise ProcessLookupError(pgid)

    monkeypatch.setattr(os, "killpg", killpg_gone)
    with pytest.raises(SystemExit) as exc:
        ctx.run(["sleep", "30"])
    assert exc.value.code == 1
    assert "timed out after 0.3s" in capsys.readouterr().out


def test_failure_line_containing_box_char_is_kept(
    tmp_path: Path, capsys: pytest.CaptureFixture
) -> None:
    ctx = make_ctx(tmp_path)
    ctx.setup()
    script = (
        "import sys\n"
        "print('   ' + chr(0x2501) * 40 + ' 1.0/2.0 MB 3 MB/s eta 0:00:01')\n"
        "print('AssertionError: a' + chr(0x2501) + 'b != c')\n"
        "sys.exit(1)")
    with pytest.raises(SystemExit):
        ctx.run([sys.executable, "-c", script])
    out = capsys.readouterr().out
    assert "AssertionError: a\u2501b != c" in out
    assert "MB/s eta" not in out  # the real progress banner is still dropped


def test_die_without_output_prints_no_blank_line(
    tmp_path: Path, capsys: pytest.CaptureFixture
) -> None:
    ctx = make_ctx(tmp_path)
    ctx.setup()
    ctx.log.write_text("")
    with pytest.raises(SystemExit):
        ctx.die(1, "boom")
    assert "" not in capsys.readouterr().out.splitlines()
