"""Flag parsing in claude_podman.cli.main; side effects are stubbed."""
import pytest

from claude_podman import cli


@pytest.fixture
def run_main(monkeypatch, tmp_path, home):
    """Call main() with argv; returns the recorded stubbed calls."""
    log: dict = {"ensure": [], "build": [], "login": [], "run": []}
    token = cli._TOKEN_FILE
    token.parent.mkdir(parents=True)
    token.write_text("tok")

    monkeypatch.setattr(cli, "_ensure_podman", log["ensure"].append)
    monkeypatch.setattr(cli, "_sweep_stale", lambda: None)
    monkeypatch.setattr(cli, "_image_exists", lambda t: True)
    monkeypatch.setattr(
        cli, "_build", lambda t, no_cache=False: log["build"].append(
            (t, no_cache)
        )
    )
    monkeypatch.setattr(cli, "_login", log["login"].append)
    monkeypatch.setattr(
        cli, "_run", lambda *a: log["run"].append(a)
    )

    def call(*argv: str) -> dict:
        monkeypatch.chdir(tmp_path)
        monkeypatch.setattr("sys.argv", ["claude-podman", *argv])
        cli.main()
        return log

    call.log = log
    call.token = token
    return call


def test_defaults(run_main, tmp_path):
    log = run_main()
    project, image, mcp, worktree, brain_mounts = log["run"][0]
    assert project == tmp_path.resolve()
    assert image == cli._image_name(cli.DEFAULT_TYPE)
    assert (mcp, worktree, brain_mounts) == (False, None, [])
    assert log["ensure"] == [None]
    assert not log["login"] and not log["build"]


def test_mcp_podman(run_main):
    assert run_main("--mcp-podman")["run"][0][2] is True


def test_worktree(run_main):
    assert run_main("--worktree", "feat/x")["run"][0][3] == "feat/x"


def test_worktree_requires_value(run_main, capsys):
    with pytest.raises(SystemExit) as e:
        run_main("--worktree")
    assert e.value.code == 2
    assert "--worktree" in capsys.readouterr().err


def test_all_run_flags_together(run_main):
    log = run_main("--mcp-podman", "--worktree", "b")
    assert log["run"][0][2:4] == (True, "b")


def test_type_selects_image(run_main):
    log = run_main("--type", "python")
    assert log["run"][0][1] == cli._image_name("python")


def test_unknown_type_rejected(run_main, capsys):
    with pytest.raises(SystemExit) as e:
        run_main("--type", "nope")
    assert e.value.code == 2
    assert "invalid choice" in capsys.readouterr().err
    assert not run_main.log["run"]


@pytest.mark.parametrize(
    "value,mb",
    [("8192", 8192), ("8192m", 8192), ("8g", 8192), ("2G", 2048)],
)
def test_memory_values(run_main, value, mb):
    log = run_main("--memory", value)
    assert log["ensure"] == [mb]


@pytest.mark.parametrize("value", ["0", "-1", "abc", "8x", "", "1.5g"])
def test_memory_invalid(run_main, value, capsys):
    with pytest.raises(SystemExit) as e:
        run_main("--memory", value)
    assert e.value.code == 2
    assert "invalid memory size" in capsys.readouterr().err
    assert not run_main.log["ensure"]


def test_login_only_logs_in(run_main):
    log = run_main("--login")
    assert len(log["login"]) == 1
    assert not log["run"]


def test_missing_token_triggers_login_then_run(run_main):
    run_main.token.unlink()
    log = run_main()
    assert len(log["login"]) == 1
    assert len(log["run"]) == 1


def test_build_and_update_return_early(run_main):
    log = run_main("--build")
    assert log["build"] == [("base", False)]
    assert not log["run"] and not log["login"]
    log = run_main("--update", "--type", "rust")
    assert log["build"][-1] == ("rust", True)
    assert not log["run"]


def test_missing_image_is_built_first(run_main, monkeypatch):
    monkeypatch.setattr(cli, "_image_exists", lambda t: False)
    log = run_main()
    assert log["build"] == [("base", False)]
    assert len(log["run"]) == 1


def test_project_dir_not_a_directory(run_main, tmp_path):
    with pytest.raises(SystemExit) as e:
        run_main(str(tmp_path / "missing"))
    assert "is not a directory" in str(e.value)
    assert not run_main.log["ensure"]


def test_project_dir_positional(run_main, tmp_path):
    d = tmp_path / "proj"
    d.mkdir()
    assert run_main(str(d))["run"][0][0] == d.resolve()


def test_unknown_flag_rejected(run_main):
    with pytest.raises(SystemExit) as e:
        run_main("--privileged")
    assert e.value.code == 2


def test_mcp_without_dependencies_exits(monkeypatch, fake_podman, home):
    """--mcp-podman exits cleanly when the mcp package is missing."""
    import sys

    monkeypatch.setitem(sys.modules, "mcp", None)
    with pytest.raises(SystemExit) as e:
        cli._run(home, "img", True)
    assert "MCP dependencies" in str(e.value)
