"""Flag parsing in claude_podman.cli.main; side effects are stubbed."""
import sys
from dataclasses import dataclass
from pathlib import Path

import pytest
from conftest import CliRunner

from claude_podman import cli
from claude_podman.cli import _image_name as image_name
from claude_podman.cli import _run as run_session


@dataclass
class StubbedMain:
    """main() with every side effect stubbed; each call lands in `log`."""

    runner: CliRunner
    token: Path
    log: dict

    def __call__(self, *argv: str) -> dict:
        """Run main() with `argv` and return the recorded stub calls."""
        self.runner(*argv)
        return self.log


@pytest.fixture(name="run_main")
def stubbed_main(monkeypatch, tmp_path, token_file):
    """Call main() with argv; returns the recorded stubbed calls."""
    log: dict = {"ensure": [], "build": [], "login": [], "run": []}
    token_file.parent.mkdir(parents=True)
    token_file.write_text("tok")
    stubs = {
        "_ensure_podman": log["ensure"].append,
        "_sweep_stale": lambda: None,
        "_image_exists": lambda _tag: True,
        "_build": lambda tag, no_cache=False: log["build"].append(
            (tag, no_cache)
        ),
        "_login": log["login"].append,
        "_run": lambda *args: log["run"].append(args),
    }
    for name, stub in stubs.items():
        monkeypatch.setattr(cli, name, stub)
    return StubbedMain(CliRunner(monkeypatch, tmp_path), token_file, log)


def test_defaults(run_main, tmp_path):
    """With no flags main() runs the base image for the cwd."""
    log = run_main()
    project, image, mcp, worktree, brain_mounts = log["run"][0]
    assert project == tmp_path.resolve()
    assert image == image_name(cli.DEFAULT_TYPE)
    assert (mcp, worktree, brain_mounts) == (False, None, [])
    assert log["ensure"] == [None]
    assert not log["login"] and not log["build"]


def test_mcp_podman(run_main):
    """--mcp-podman turns the MCP server on."""
    assert run_main("--mcp-podman")["run"][0][2] is True


def test_worktree(run_main):
    """--worktree passes the branch to the session."""
    assert run_main("--worktree", "feat/x")["run"][0][3] == "feat/x"


def test_worktree_requires_value(run_main, capsys):
    """--worktree without a branch is a usage error."""
    with pytest.raises(SystemExit) as e:
        run_main("--worktree")
    assert e.value.code == 2
    assert "--worktree" in capsys.readouterr().err


def test_all_run_flags_together(run_main):
    """The run flags combine."""
    log = run_main("--mcp-podman", "--worktree", "b")
    assert log["run"][0][2:4] == (True, "b")


def test_type_selects_image(run_main):
    """--type selects the image for that type."""
    log = run_main("--type", "python")
    assert log["run"][0][1] == image_name("python")


def test_unknown_type_rejected(run_main, capsys):
    """An unknown --type is a usage error and nothing runs."""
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
    """--memory accepts MB and g/G sizes and passes MB on."""
    log = run_main("--memory", value)
    assert log["ensure"] == [mb]


@pytest.mark.parametrize("value", ["0", "-1", "abc", "8x", "", "1.5g"])
def test_memory_invalid(run_main, value, capsys):
    """A malformed --memory is a usage error."""
    with pytest.raises(SystemExit) as e:
        run_main("--memory", value)
    assert e.value.code == 2
    assert "invalid memory size" in capsys.readouterr().err
    assert not run_main.log["ensure"]


def test_login_only_logs_in(run_main):
    """--login logs in and does not start a session."""
    log = run_main("--login")
    assert len(log["login"]) == 1
    assert not log["run"]


def test_missing_token_triggers_login_then_run(run_main):
    """A missing token triggers the login, then the session runs."""
    run_main.token.unlink()
    log = run_main()
    assert len(log["login"]) == 1
    assert len(log["run"]) == 1


def test_build_and_update_return_early(run_main):
    """--build and --update build and return without a session."""
    log = run_main("--build")
    assert log["build"] == [("base", False)]
    assert not log["run"] and not log["login"]
    log = run_main("--update", "--type", "rust")
    assert log["build"][-1] == ("rust", True)
    assert not log["run"]


def test_missing_image_is_built_first(run_main, monkeypatch):
    """A missing image is built before the session runs."""
    monkeypatch.setattr(cli, "_image_exists", lambda t: False)
    log = run_main()
    assert log["build"] == [("base", False)]
    assert len(log["run"]) == 1


def test_project_dir_not_a_directory(run_main, tmp_path):
    """A project path that is not a directory is an error."""
    with pytest.raises(SystemExit) as e:
        run_main(str(tmp_path / "missing"))
    assert "is not a directory" in str(e.value)
    assert not run_main.log["ensure"]


def test_project_dir_positional(run_main, tmp_path):
    """The project directory can be given as an argument."""
    d = tmp_path / "proj"
    d.mkdir()
    assert run_main(str(d))["run"][0][0] == d.resolve()


def test_unknown_flag_rejected(run_main):
    """An unknown flag is a usage error."""
    with pytest.raises(SystemExit) as e:
        run_main("--privileged")
    assert e.value.code == 2


@pytest.mark.usefixtures("fake_podman")
def test_mcp_without_dependencies_exits(monkeypatch, home):
    """--mcp-podman exits cleanly when the mcp package is missing."""
    monkeypatch.setitem(sys.modules, "mcp", None)
    with pytest.raises(SystemExit) as e:
        run_session(home, "img", True)
    assert "MCP dependencies" in str(e.value)
