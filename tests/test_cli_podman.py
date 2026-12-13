"""Podman argv built by claude_podman.cli, with a fake podman."""
import json
import sys

import pytest

from claude_podman import cli

TOKEN = "secret-oauth-token"


@pytest.fixture
def token(home):
    cli._TOKEN_FILE.parent.mkdir(parents=True)
    cli._TOKEN_FILE.write_text(TOKEN + "\n")


@pytest.fixture
def main_(monkeypatch, tmp_path, fake_podman, token):
    """Run the real main() against the fake podman."""
    project = tmp_path / "proj"
    project.mkdir()

    def call(*argv: str) -> None:
        monkeypatch.chdir(project)
        monkeypatch.setattr("sys.argv", ["claude-podman", *argv])
        cli.main()

    call.project = project.resolve()
    return call


def _create(fake):
    (c,) = fake.podman_calls("create")
    return c


def test_create_mounts_only_project(main_, fake_podman):
    main_()
    c = _create(fake_podman)
    mounts = [
        c.args[i + 1] for i, a in enumerate(c.args) if a in ("-v", "--mount")
    ]
    assert mounts == [f"{main_.project}:/project"]
    assert "--privileged" not in c.args
    assert not any(a.startswith("--volume") for a in c.args)


def test_create_basics(main_, fake_podman):
    main_()
    c = _create(fake_podman)
    assert c.args[:3] == ["create", "--rm", "-it"]
    assert c.args[c.args.index("--workdir") + 1] == "/project"
    assert c.args[-5:-3] == [cli._image_name("base"), "claude"]
    assert "--dangerously-skip-permissions" in c.args
    if sys.platform == "linux":
        assert "--userns=keep-id:uid=1000,gid=1000" in c.args


def test_create_has_no_label_flag_without_mcp(main_, fake_podman):
    main_()
    assert "--label" not in _create(fake_podman).args


def test_cleanup_filters_by_session_label(main_, fake_podman):
    from claude_podman import SESSION_LABEL_KEY

    main_()
    name = _create(fake_podman).args[
        _create(fake_podman).args.index("--name") + 1
    ]
    sid = name.removeprefix("claude-")
    rm = fake_podman.podman_calls("rm", "-f", "--filter")
    assert rm[0].args[-1] == f"label={SESSION_LABEL_KEY}={sid}"
    assert fake_podman.podman_calls("rm", "-f", name)


def test_token_via_stdin_only(main_, fake_podman):
    main_()
    c = _create(fake_podman)
    assert c.args[c.args.index("--env-file") + 1] == "/dev/stdin"
    assert c.input == f"CLAUDE_CODE_OAUTH_TOKEN={TOKEN}\n".encode()
    for call in fake_podman.calls:
        assert TOKEN not in " ".join(call.argv)
        assert TOKEN not in str(call.env or "")


def test_token_not_printed(main_, fake_podman, capsys):
    main_()
    out = capsys.readouterr()
    assert TOKEN not in out.out + out.err


def test_default_type_uses_base_image(main_, fake_podman):
    main_()
    assert cli._image_name("base") in _create(fake_podman).args
    assert fake_podman.podman_calls("image", "exists")


def test_type_selects_image(main_, fake_podman):
    main_("--type", "python")
    assert "claude-podman-python" in _create(fake_podman).args


def test_unknown_type_errors(main_, fake_podman, capsys):
    with pytest.raises(SystemExit) as e:
        main_("--type", "nope")
    assert e.value.code == 2
    assert "nope" in capsys.readouterr().err
    assert not fake_podman.calls


def test_no_build_when_image_exists(main_, fake_podman):
    main_()
    assert not fake_podman.podman_calls("build")


def test_build_when_image_missing(main_, fake_podman):
    fake_podman.on(["podman", "image", "exists"], returncode=1)
    main_()
    builds = fake_podman.podman_calls("build")
    assert len(builds) == 1
    assert builds[0].args[builds[0].args.index("-t") + 1] == "claude-podman"
    assert _create(fake_podman)


def test_typed_build_builds_base_first(main_, fake_podman):
    fake_podman.on(["podman", "image", "exists"], returncode=1)
    main_("--type", "python")
    tags = [
        c.args[c.args.index("-t") + 1]
        for c in fake_podman.podman_calls("build")
    ]
    assert tags == ["claude-podman", "claude-podman-python"]


def test_typed_build_reuses_existing_base(main_, fake_podman):
    fake_podman.on(
        ["podman", "image", "exists", "claude-podman-python"], returncode=1
    )
    main_("--type", "python")
    tags = [
        c.args[c.args.index("-t") + 1]
        for c in fake_podman.podman_calls("build")
    ]
    assert tags == ["claude-podman-python"]


def _machine(fake, memory_mb, running=True):
    fake.on(
        ["podman", "machine", "list"],
        stdout=json.dumps(
            [{"Name": "m*", "Default": True, "Running": running}]
        ),
    )
    fake.on(
        ["podman", "machine", "inspect"],
        stdout=json.dumps([{"Resources": {"Memory": memory_mb}}]),
    )


def test_low_memory_warns(main_, fake_podman, capsys):
    _machine(fake_podman, 2048)
    main_()
    err = capsys.readouterr().err
    assert "2048 MB" in err
    assert "podman machine set --memory 8192" in err
    assert fake_podman.podman_calls("machine", "inspect", "m")


def test_enough_memory_no_warning(main_, fake_podman, capsys):
    _machine(fake_podman, 8192)
    main_()
    assert "warning" not in capsys.readouterr().err


def test_memory_flag_raises_warning_threshold(main_, fake_podman, capsys):
    _machine(fake_podman, 6144)
    main_()
    assert "warning" not in capsys.readouterr().err
    main_("--memory", "16g")
    assert "16384" in capsys.readouterr().err


def test_memory_passed_to_machine_init(
    main_, fake_podman, monkeypatch, capsys
):
    fake_podman.on(["podman", "info"], returncode=1)
    monkeypatch.setattr(cli, "_wait_for_podman_ready", lambda: True)
    main_("--memory", "6g")
    (init,) = fake_podman.podman_calls("machine", "init")
    assert init.args[-2:] == ["--memory", "6144"]
    assert fake_podman.podman_calls("machine", "start")


def test_machine_init_default_memory(main_, fake_podman, monkeypatch):
    fake_podman.on(["podman", "info"], returncode=1)
    monkeypatch.setattr(cli, "_wait_for_podman_ready", lambda: True)
    main_()
    (init,) = fake_podman.podman_calls("machine", "init")
    assert init.args[-2:] == ["--memory", "8192"]



def test_sweep_removes_dead_sessions_only(main_, fake_podman):
    fake_podman.on(["podman", "ps"], stdout="dead\nlive\n")
    fake_podman.on(
        ["podman", "images"],
        stdout="localhost/claude-podman-session-dead\n",
    )
    fake_podman.on(["podman", "container", "exists", "claude-live"])
    fake_podman.on(
        ["podman", "container", "exists", "claude-dead"], returncode=1
    )
    assert cli._stale_sessions() == {"dead"}
    cli._sweep_stale()
    removed = [
        c.args for c in fake_podman.podman_calls("rm", "-f")
        if any("label=" in a and "dead" in a for a in c.args)
    ]
    assert removed
    assert not any(
        "live" in a
        for c in fake_podman.podman_calls("rm", "-f")
        for a in c.args
        if "label=" in a
    )


def test_reclaim_trims_machine_only_when_present(fake_podman):
    cli._reclaim_machine()
    assert not fake_podman.podman_calls("machine", "ssh")
    fake_podman.on(
        ["podman", "machine", "list"], stdout='[{"Name": "m"}]'
    )
    cli._reclaim_machine()
    (c,) = fake_podman.podman_calls("machine", "ssh")
    assert "fstrim" in c.args


def test_settings_clean_container_tmp_only():
    hooks = json.loads(cli._settings())["hooks"]
    assert set(hooks) == {"SubagentStop", "Stop"}
    cmd = hooks["Stop"][0]["hooks"][0]["command"]
    assert "/tmp/claude-" in cmd
    assert "/project" not in cmd
    assert cmd.startswith("find /tmp/claude-* ")
