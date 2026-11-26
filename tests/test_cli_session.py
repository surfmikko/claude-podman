"""Session setup in claude_podman.cli: config tar, auth, cleanup."""
import io
import json
import subprocess
import sys
import tarfile
import types

import pytest

from claude_podman import cli

TOKEN = "secret-oauth-token"


@pytest.fixture
def token(home):
    cli._TOKEN_FILE.parent.mkdir(parents=True)
    cli._TOKEN_FILE.write_text(TOKEN + "\n")


@pytest.fixture
def main_(monkeypatch, tmp_path, fake_podman):
    """Run the real main() against the fake podman."""
    project = tmp_path / "proj"
    project.mkdir()

    def call(*argv: str) -> None:
        monkeypatch.chdir(project)
        monkeypatch.setattr("sys.argv", ["claude-podman", *argv])
        cli.main()

    call.project = project.resolve()
    return call


def _tar(fake) -> tarfile.TarFile:
    (cp,) = fake.podman_calls("cp")
    assert cp.args[1] == "-"
    return tarfile.open(fileobj=io.BytesIO(cp.input))


def _json(tar: tarfile.TarFile, name: str) -> dict:
    return json.load(tar.extractfile(name))


def _session_rm(fake):
    return fake.podman_calls("rm", "-f", "--filter")


# --- config tar ---------------------------------------------------------


def test_tar_contents(main_, fake_podman, token):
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


def test_tar_project_name(main_, fake_podman, token):
    main_()
    t = _tar(fake_podman)
    name = t.extractfile(".claude/project-name").read().decode()
    assert name == main_.project.name


def test_tar_owned_by_uid_1000(main_, fake_podman, token):
    main_()
    members = _tar(fake_podman).getmembers()
    assert members
    for m in members:
        assert (m.uid, m.gid) == (1000, 1000), m.name


def test_tar_parent_dirs_explicit(main_, fake_podman, token):
    main_()
    dirs = {m.name for m in _tar(fake_podman) if m.isdir()}
    assert ".claude" in dirs
    assert ".claude/agents" in dirs


def test_tar_copied_into_container_home(main_, fake_podman, token):
    main_()
    (cp,) = fake_podman.podman_calls("cp")
    assert cp.args[2].endswith(":/home/claude")


def test_tar_statusline_keeps_mode(main_, fake_podman, token):
    main_()
    m = _tar(fake_podman).getmember(".claude/statusline.sh")
    assert m.mode == cli._STATUSLINE.stat().st_mode & 0o777


def test_claude_json_pretrusts_project(main_, fake_podman, token):
    main_()
    cfg = _json(_tar(fake_podman), ".claude.json")
    assert cfg["hasCompletedOnboarding"] is True
    assert cfg["projects"]["/project"]["hasTrustDialogAccepted"]


# --- MCP entry ----------------------------------------------------------


@pytest.fixture
def fake_mcp(monkeypatch):
    """Stub the MCP server process and the `mcp` import check."""
    monkeypatch.setitem(sys.modules, "mcp", types.ModuleType("mcp"))
    started = []

    def start(session_id, port, project_dir, token):
        started.append((session_id, port, project_dir, token))
        proc = types.SimpleNamespace(terminate=lambda: started.append("T"))
        return proc, cli._CACHE_ROOT / "mcp.log"

    monkeypatch.setattr(cli, "_start_mcp_server", start)
    monkeypatch.setattr(cli, "_free_port", lambda: 5555)
    monkeypatch.setattr(cli, "_wait_for_port", lambda port: True)
    return started


def test_no_mcp_entry_by_default(main_, fake_podman, token):
    main_()
    cfg = _json(_tar(fake_podman), ".claude.json")
    assert cfg["mcpServers"] == {}


def test_mcp_entry_with_flag(main_, fake_podman, token, fake_mcp):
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


def test_mcp_session_id_matches_container(
    main_, fake_podman, token, fake_mcp
):
    main_("--mcp-podman")
    (create,) = fake_podman.podman_calls("create")
    name = create.args[create.args.index("--name") + 1]
    assert name == f"claude-{fake_mcp[0][0]}"
    assert "--add-host=host.containers.internal:host-gateway" in create.args


def test_mcp_server_terminated_on_exit(main_, fake_podman, token, fake_mcp):
    main_("--mcp-podman")
    assert fake_mcp[-1] == "T"


def test_mcp_server_not_ready_exits(
    main_, fake_podman, token, fake_mcp, monkeypatch, cache_dir, capsys
):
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
    monkeypatch.setattr("builtins.input", lambda prompt="": answer)


def test_missing_token_triggers_login(
    main_, fake_podman, home, monkeypatch, capsys
):
    _login_script(monkeypatch, " 'new-token' ")
    main_()
    assert cli._TOKEN_FILE.read_text() == "new-token"
    assert cli._TOKEN_FILE.stat().st_mode & 0o777 == 0o600
    (run,) = fake_podman.podman_calls("run")
    assert run.args[-2:] == ["claude", "setup-token"]
    (create,) = fake_podman.podman_calls("create")
    assert create.input == b"CLAUDE_CODE_OAUTH_TOKEN=new-token\n"
    assert "new-token" not in capsys.readouterr().out


def test_login_accepts_export_line(main_, fake_podman, home, monkeypatch):
    _login_script(
        monkeypatch, "export CLAUDE_CODE_OAUTH_TOKEN='abc123'"
    )
    main_()
    assert cli._TOKEN_FILE.read_text() == "abc123"


def test_login_empty_token_exits(main_, fake_podman, home, monkeypatch):
    _login_script(monkeypatch, "  ")
    with pytest.raises(SystemExit) as e:
        main_()
    assert "no token" in str(e.value)
    assert not cli._TOKEN_FILE.exists()
    assert not fake_podman.podman_calls("create")


def test_present_token_skips_login(main_, fake_podman, token):
    main_()
    assert not fake_podman.podman_calls("run")
    (create,) = fake_podman.podman_calls("create")
    assert create.input == f"CLAUDE_CODE_OAUTH_TOKEN={TOKEN}\n".encode()


def test_login_flag_logs_in_and_stops(
    main_, fake_podman, token, monkeypatch
):
    _login_script(monkeypatch, "replaced")
    main_("--login")
    assert cli._TOKEN_FILE.read_text() == "replaced"
    assert fake_podman.podman_calls("run")
    assert not fake_podman.podman_calls("create")
    assert not fake_podman.podman_calls("start")


# --- cleanup ------------------------------------------------------------


def test_cleanup_on_normal_exit(main_, fake_podman, token):
    main_()
    (create,) = fake_podman.podman_calls("create")
    name = create.args[create.args.index("--name") + 1]
    assert fake_podman.podman_calls("rm", "-f", name)
    assert len(_session_rm(fake_podman)) == 1
    assert fake_podman.podman_calls("images")


def test_cleanup_removes_session_images(main_, fake_podman, token):
    fake_podman.on(["podman", "images"], stdout="id1\nid2\n")
    main_()
    (rmi,) = fake_podman.podman_calls("rmi")
    assert rmi.args == ["rmi", "-f", "id1", "id2"]


def test_cleanup_when_create_fails(main_, fake_podman, token):
    fake_podman.on(["podman", "create"], returncode=125)
    with pytest.raises(SystemExit) as e:
        main_()
    assert "podman create failed" in str(e.value)
    assert not fake_podman.podman_calls("start")
    assert _session_rm(fake_podman)


def test_cleanup_when_cp_fails(main_, fake_podman, token):
    fake_podman.on(["podman", "cp"], returncode=1)
    with pytest.raises(SystemExit):
        main_()
    assert not fake_podman.podman_calls("start")
    assert _session_rm(fake_podman)


def test_cleanup_on_keyboard_interrupt(main_, fake_podman, token):
    def interrupt(call):
        raise KeyboardInterrupt

    fake_podman.on_call(["podman", "start"], interrupt)
    with pytest.raises(KeyboardInterrupt):
        main_()
    assert _session_rm(fake_podman)


def test_cleanup_on_unexpected_error(
    main_, fake_podman, token, monkeypatch
):
    monkeypatch.setattr(cli, "_gitconfig", _boom)
    with pytest.raises(RuntimeError):
        main_()
    assert _session_rm(fake_podman)


def _boom(*a, **k):
    raise RuntimeError("boom")


# --- worktree -----------------------------------------------------------


@pytest.fixture
def git_repo(tmp_path):
    """A real repo; skips if git is too old for relative links."""
    real_run = subprocess.run
    repo = tmp_path / "repo"
    repo.mkdir()

    def git(*a):
        return real_run(
            ["git", *a], cwd=repo, capture_output=True, text=True,
            check=True,
        )

    try:
        out = git("--version").stdout
    except (OSError, subprocess.CalledProcessError):
        pytest.skip("git not available")
    nums = tuple(int(x) for x in out.split()[2].split(".")[:2])
    if nums < cli._MIN_GIT:
        pytest.skip("git too old for --relative-paths")
    git("init", "-q", "-b", "main")
    git("-c", "user.name=t", "-c", "user.email=t@t",
        "commit", "-q", "--allow-empty", "-m", "init")
    git.repo = repo
    return git


def test_worktree_path_maps_slashes(git_repo):
    path = cli._prepare_worktree(git_repo.repo, "feat/login")
    assert path == "/project/.claude/worktrees/feat-login"
    wt = git_repo.repo / ".claude/worktrees/feat-login"
    assert wt.is_dir()
    assert git_repo("branch", "--list", "feat/login").stdout.strip()


def test_worktree_links_are_relative(git_repo):
    cli._prepare_worktree(git_repo.repo, "feat/login")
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
    git_repo("branch", "topic")
    cli._prepare_worktree(git_repo.repo, "topic")
    head = git_repo("-C", ".claude/worktrees/topic", "branch",
                    "--show-current")
    assert head.stdout.strip() == "topic"


def test_worktree_second_call_is_noop(git_repo, capsys):
    cli._prepare_worktree(git_repo.repo, "topic")
    capsys.readouterr()
    cli._prepare_worktree(git_repo.repo, "topic")
    assert "Created" not in capsys.readouterr().out


def test_worktree_dir_git_excluded(git_repo):
    cli._prepare_worktree(git_repo.repo, "a")
    cli._prepare_worktree(git_repo.repo, "b")
    exclude = (git_repo.repo / ".git/info/exclude").read_text()
    assert exclude.splitlines().count("/.claude/worktrees/") == 1
    assert git_repo("status", "--porcelain").stdout == ""


def test_worktree_invalid_branch(git_repo):
    with pytest.raises(SystemExit) as e:
        cli._prepare_worktree(git_repo.repo, "bad..name")
    assert "invalid branch" in str(e.value)


def test_worktree_requires_repo_root(tmp_path):
    with pytest.raises(SystemExit) as e:
        cli._prepare_worktree(tmp_path, "x")
    assert "not the root of a git repository" in str(e.value)


def test_worktree_old_git_rejected(tmp_path, fake_podman):
    (tmp_path / ".git").mkdir()
    fake_podman.on(["git", "--version"], stdout="git version 2.47.1")
    with pytest.raises(SystemExit) as e:
        cli._prepare_worktree(tmp_path, "x")
    assert "git >= 2.48" in str(e.value)


def test_worktree_session_workdir(main_, fake_podman, token, monkeypatch):
    monkeypatch.setattr(
        cli, "_prepare_worktree",
        lambda proj, branch: "/project/.claude/worktrees/feat-x",
    )
    main_("--worktree", "feat/x")
    (create,) = fake_podman.podman_calls("create")
    assert create.args[create.args.index("--workdir") + 1] == (
        "/project/.claude/worktrees/feat-x"
    )
    cfg = _json(_tar(fake_podman), ".claude.json")
    assert "/project/.claude/worktrees/feat-x" in cfg["projects"]
