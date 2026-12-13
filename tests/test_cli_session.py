"""Session setup in claude_podman.cli: config tar, auth, cleanup."""
import io
import json
import subprocess
import sys
import tarfile
import types
from dataclasses import dataclass
from pathlib import Path

import pytest
from conftest import TOKEN

from claude_podman import cli
from claude_podman.cli import _MIN_GIT as MIN_GIT
from claude_podman.cli import _STATUSLINE as STATUSLINE
from claude_podman.cli import _prepare_worktree as prepare_worktree

pytestmark = pytest.mark.usefixtures("fake_podman")


def _tar(fake) -> tarfile.TarFile:
    (cp,) = fake.podman_calls("cp")
    assert cp.args[1] == "-"
    return tarfile.open(fileobj=io.BytesIO(cp.input))


def _json(tar: tarfile.TarFile, name: str) -> dict:
    return json.load(tar.extractfile(name))


def _session_rm(fake):
    return fake.podman_calls("rm", "-f", "--filter")


# --- config tar ---------------------------------------------------------


@pytest.mark.usefixtures("token")
def test_tar_contents(main_, fake_podman):
    """The config tar has the settings, memory, statusline and project name."""
    main_()
    names = _tar(fake_podman).getnames()
    for want in (
        ".claude.json",
        ".claude/settings.json",
        ".claude/CLAUDE.md",
        ".claude/statusline.sh",
        ".claude/project-name",
    ):
        assert want in names


@pytest.mark.usefixtures("token")
def test_tar_project_name(main_, fake_podman):
    """The tar records the project directory's name."""
    main_()
    t = _tar(fake_podman)
    name = t.extractfile(".claude/project-name").read().decode()
    assert name == main_.project.name


@pytest.mark.usefixtures("token")
def test_tar_owned_by_uid_1000(main_, fake_podman):
    """Every tar member is owned by the container user."""
    main_()
    members = _tar(fake_podman).getmembers()
    assert members
    for m in members:
        assert (m.uid, m.gid) == (1000, 1000), m.name


@pytest.mark.usefixtures("token")
def test_tar_parent_dirs_explicit(main_, fake_podman):
    """The tar lists its parent directories explicitly."""
    main_()
    dirs = {m.name for m in _tar(fake_podman) if m.isdir()}
    assert ".claude" in dirs
    assert ".claude/agents" in dirs


@pytest.mark.usefixtures("token")
def test_tar_copied_into_container_home(main_, fake_podman):
    """The tar is copied into the container's home."""
    main_()
    (cp,) = fake_podman.podman_calls("cp")
    assert cp.args[2].endswith(":/home/claude")


@pytest.mark.usefixtures("token")
def test_tar_statusline_keeps_mode(main_, fake_podman):
    """The statusline script keeps its file mode in the tar."""
    main_()
    m = _tar(fake_podman).getmember(".claude/statusline.sh")
    assert m.mode == STATUSLINE.stat().st_mode & 0o777


@pytest.mark.usefixtures("token")
def test_claude_json_pretrusts_project(main_, fake_podman):
    """The .claude.json skips onboarding and trusts /project."""
    main_()
    cfg = _json(_tar(fake_podman), ".claude.json")
    assert cfg["hasCompletedOnboarding"] is True
    assert cfg["projects"]["/project"]["hasTrustDialogAccepted"]


# --- MCP entry ----------------------------------------------------------


@pytest.fixture(name="fake_mcp")
def fake_mcp_server(monkeypatch, cache_dir):
    """Stub the MCP server process and the `mcp` import check."""
    started = []

    def start(session_id, port, project_dir, token):
        started.append((session_id, port, project_dir, token))
        proc = types.SimpleNamespace(terminate=lambda: started.append("T"))
        return proc, cache_dir / "mcp.log"

    stubs = {
        "_start_mcp_server": start,
        "_free_port": lambda: 5555,
        "_wait_for_port": lambda _port: True,
    }
    for name, stub in stubs.items():
        monkeypatch.setattr(cli, name, stub)
    monkeypatch.setitem(sys.modules, "mcp", types.ModuleType("mcp"))
    return started


@pytest.mark.usefixtures("token")
def test_no_mcp_entry_by_default(main_, fake_podman):
    """Without --mcp-podman no MCP server is configured."""
    main_()
    cfg = _json(_tar(fake_podman), ".claude.json")
    assert cfg["mcpServers"] == {}


@pytest.mark.usefixtures("token")
def test_mcp_entry_with_flag(main_, fake_podman, fake_mcp):
    """--mcp-podman configures the server with its own bearer token."""
    main_("--mcp-podman")
    cfg = _json(_tar(fake_podman), ".claude.json")
    srv = cfg["mcpServers"]["podman"]
    assert srv["type"] == "http"
    assert srv["url"] == "http://host.containers.internal:5555/mcp"
    bearer = srv["headers"]["Authorization"]
    assert bearer == f"Bearer {fake_mcp[0][3]}"
    assert len(fake_mcp[0][3]) == 64
    # Same token must not be the OAuth one.
    assert TOKEN not in bearer


@pytest.mark.usefixtures("token")
def test_mcp_session_id_matches_container(main_, fake_podman, fake_mcp):
    """The MCP session id is the container's session id."""
    main_("--mcp-podman")
    create = fake_podman.podman_call("create")
    name = create.value("--name")
    assert name == f"claude-{fake_mcp[0][0]}"
    assert "--add-host=host.containers.internal:host-gateway" in create.args


@pytest.mark.usefixtures("token")
def test_mcp_server_terminated_on_exit(main_, fake_mcp):
    """The MCP server process is terminated when the session ends."""
    main_("--mcp-podman")
    assert fake_mcp[-1] == "T"


@pytest.mark.usefixtures("token", "fake_mcp")
def test_mcp_server_not_ready_exits(
    main_, fake_podman, monkeypatch, cache_dir, capsys
):
    """An MCP server that does not start aborts with its log."""
    cache_dir.mkdir(parents=True, exist_ok=True)
    (cache_dir / "mcp.log").write_text("boom\n")
    monkeypatch.setattr(cli, "_wait_for_port", lambda port: False)
    with pytest.raises(SystemExit) as e:
        main_("--mcp-podman")
    assert "did not start" in str(e.value)
    assert "boom" in capsys.readouterr().err
    assert not fake_podman.podman_calls("create")


# --- auth token flow ----------------------------------------------------


def _login_script(monkeypatch, answer: str):
    monkeypatch.setattr("builtins.input", lambda _prompt="": answer)


def test_missing_token_triggers_login(
    main_, fake_podman, monkeypatch, capsys, token_file
):
    """A missing token runs the login and stores the answer privately."""
    _login_script(monkeypatch, " 'new-token' ")
    main_()
    assert token_file.read_text() == "new-token"
    assert token_file.stat().st_mode & 0o777 == 0o600
    (run,) = fake_podman.podman_calls("run")
    assert run.args[-2:] == ["claude", "setup-token"]
    create = fake_podman.podman_call("create")
    assert create.input == b"CLAUDE_CODE_OAUTH_TOKEN=new-token\n"
    assert "new-token" not in capsys.readouterr().out


def test_login_accepts_export_line(main_, monkeypatch, token_file):
    """The login accepts a pasted `export VAR='token'` line."""
    _login_script(
        monkeypatch, "export CLAUDE_CODE_OAUTH_TOKEN='abc123'"
    )
    main_()
    assert token_file.read_text() == "abc123"


def test_login_empty_token_exits(
    main_, fake_podman, monkeypatch, token_file
):
    """An empty login answer exits without a session."""
    _login_script(monkeypatch, "  ")
    with pytest.raises(SystemExit) as e:
        main_()
    assert "no token" in str(e.value)
    assert not token_file.exists()
    assert not fake_podman.podman_calls("create")


@pytest.mark.usefixtures("token")
def test_present_token_skips_login(main_, fake_podman):
    """A saved token skips the login and goes to podman on stdin."""
    main_()
    assert not fake_podman.podman_calls("run")
    create = fake_podman.podman_call("create")
    assert create.input == f"CLAUDE_CODE_OAUTH_TOKEN={TOKEN}\n".encode()


@pytest.mark.usefixtures("token")
def test_login_flag_logs_in_and_stops(
    main_, fake_podman, monkeypatch, token_file
):
    """--login replaces the token and starts no session."""
    _login_script(monkeypatch, "replaced")
    main_("--login")
    assert token_file.read_text() == "replaced"
    assert fake_podman.podman_calls("run")
    assert not fake_podman.podman_calls("create")
    assert not fake_podman.podman_calls("start")


# --- cleanup ------------------------------------------------------------


@pytest.mark.usefixtures("token")
def test_cleanup_on_normal_exit(main_, fake_podman):
    """A normal exit removes the container and the session images."""
    main_()
    create = fake_podman.podman_call("create")
    name = create.value("--name")
    assert fake_podman.podman_calls("rm", "-f", name)
    assert len(_session_rm(fake_podman)) == 1
    assert fake_podman.podman_calls("images")


@pytest.mark.usefixtures("token")
def test_cleanup_removes_session_images(main_, fake_podman):
    """Cleanup removes the images found for the session."""
    fake_podman.on(["podman", "images"], stdout="id1\nid2\n")
    main_()
    (rmi,) = fake_podman.podman_calls("rmi")
    assert rmi.args == ["rmi", "-f", "id1", "id2"]


@pytest.mark.usefixtures("token")
def test_cleanup_when_create_fails(main_, fake_podman):
    """A failed create exits and still cleans up."""
    fake_podman.on(["podman", "create"], returncode=125)
    with pytest.raises(SystemExit) as e:
        main_()
    assert "podman create failed" in str(e.value)
    assert not fake_podman.podman_calls("start")
    assert _session_rm(fake_podman)


@pytest.mark.usefixtures("token")
def test_cleanup_when_cp_fails(main_, fake_podman):
    """A failed config copy exits and still cleans up."""
    fake_podman.on(["podman", "cp"], returncode=1)
    with pytest.raises(SystemExit):
        main_()
    assert not fake_podman.podman_calls("start")
    assert _session_rm(fake_podman)


@pytest.mark.usefixtures("token")
def test_cleanup_on_keyboard_interrupt(main_, fake_podman):
    """Ctrl-C still cleans up the session."""
    def interrupt(call):
        raise KeyboardInterrupt

    fake_podman.on_call(["podman", "start"], interrupt)
    with pytest.raises(KeyboardInterrupt):
        main_()
    assert _session_rm(fake_podman)


@pytest.mark.usefixtures("token")
def test_cleanup_on_unexpected_error(main_, fake_podman, monkeypatch):
    """An unexpected error still cleans up the session."""
    monkeypatch.setattr(cli, "_gitconfig", _boom)
    with pytest.raises(RuntimeError):
        main_()
    assert _session_rm(fake_podman)


def _boom(*a, **k):
    raise RuntimeError("boom")


# --- worktree -----------------------------------------------------------


# The module-wide fake_podman replaces these; the worktree tests need git.
real_run = subprocess.run
RealPopen = subprocess.Popen


@dataclass
class Git:
    """Runs git in a real repository and returns the CompletedProcess."""

    repo: Path

    def __call__(self, *args: str) -> subprocess.CompletedProcess:
        """Run `git *args` in the repository; a failure raises."""
        return subprocess.run(
            ["git", *args], cwd=self.repo, capture_output=True, text=True,
            check=True,
        )


@pytest.fixture(name="git_repo")
def real_git_repo(tmp_path, monkeypatch) -> Git:
    """A real repo; skips if git is too old for relative links."""
    monkeypatch.setattr(subprocess, "run", real_run)
    monkeypatch.setattr(subprocess, "Popen", RealPopen)
    repo = tmp_path / "repo"
    repo.mkdir()
    git = Git(repo)
    try:
        out = git("--version").stdout
    except (OSError, subprocess.CalledProcessError):
        pytest.skip("git not available")
    nums = tuple(int(x) for x in out.split()[2].split(".")[:2])
    if nums < MIN_GIT:
        pytest.skip("git too old for --relative-paths")
    git("init", "-q", "-b", "main")
    git("-c", "user.name=t", "-c", "user.email=t@t",
        "commit", "-q", "--allow-empty", "-m", "init")
    return git


def test_worktree_path_maps_slashes(git_repo):
    """A branch with slashes maps to a flat worktree directory."""
    path = prepare_worktree(git_repo.repo, "feat/login")
    assert path == "/project/.claude/worktrees/feat-login"
    wt = git_repo.repo / ".claude/worktrees/feat-login"
    assert wt.is_dir()
    assert git_repo("branch", "--list", "feat/login").stdout.strip()


def test_worktree_links_are_relative(git_repo):
    """The worktree's git links are relative paths."""
    prepare_worktree(git_repo.repo, "feat/login")
    wt = git_repo.repo / ".claude/worktrees/feat-login"
    gitfile = (wt / ".git").read_text().split(": ", 1)[1].strip()
    assert not gitfile.startswith("/")
    back = next(
        (git_repo.repo / ".git/worktrees").iterdir()
    ) / "gitdir"
    assert not back.read_text().strip().startswith("/")
    assert git_repo("config", "worktree.useRelativePaths").stdout.strip() \
        == "true"


def test_worktree_reuses_existing_branch(git_repo):
    """An existing branch is checked out rather than recreated."""
    git_repo("branch", "topic")
    prepare_worktree(git_repo.repo, "topic")
    head = git_repo("-C", ".claude/worktrees/topic", "branch",
                    "--show-current")
    assert head.stdout.strip() == "topic"


def test_worktree_second_call_is_noop(git_repo, capsys):
    """A second call for the same branch creates nothing."""
    prepare_worktree(git_repo.repo, "topic")
    capsys.readouterr()
    prepare_worktree(git_repo.repo, "topic")
    assert "Created" not in capsys.readouterr().out


def test_worktree_dir_git_excluded(git_repo):
    """The worktrees directory is git-excluded exactly once."""
    prepare_worktree(git_repo.repo, "a")
    prepare_worktree(git_repo.repo, "b")
    exclude = (git_repo.repo / ".git/info/exclude").read_text()
    assert exclude.splitlines().count("/.claude/worktrees/") == 1
    assert not git_repo("status", "--porcelain").stdout


def test_worktree_invalid_branch(git_repo):
    """An invalid branch name is an error."""
    with pytest.raises(SystemExit) as e:
        prepare_worktree(git_repo.repo, "bad..name")
    assert "invalid branch" in str(e.value)


def test_worktree_requires_repo_root(tmp_path):
    """The project must be the root of a git repository."""
    with pytest.raises(SystemExit) as e:
        prepare_worktree(tmp_path, "x")
    assert "not the root of a git repository" in str(e.value)


def test_worktree_old_git_rejected(tmp_path, fake_podman):
    """A git older than the minimum is rejected."""
    (tmp_path / ".git").mkdir()
    fake_podman.on(["git", "--version"], stdout="git version 2.47.1")
    with pytest.raises(SystemExit) as e:
        prepare_worktree(tmp_path, "x")
    assert "git >= 2.48" in str(e.value)


@pytest.mark.usefixtures("token")
def test_worktree_session_workdir(main_, fake_podman, monkeypatch):
    """A worktree session starts in the worktree directory."""
    monkeypatch.setattr(
        cli, "_prepare_worktree",
        lambda _proj, _branch: "/project/.claude/worktrees/feat-x",
    )
    main_("--worktree", "feat/x")
    create = fake_podman.podman_call("create")
    assert create.value("--workdir") == (
        "/project/.claude/worktrees/feat-x"
    )
    cfg = _json(_tar(fake_podman), ".claude.json")
    assert "/project/.claude/worktrees/feat-x" in cfg["projects"]
