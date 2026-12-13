"""Podman argv built by claude_podman.cli, with a fake podman."""
import json
import sys

import pytest
from conftest import TOKEN

from claude_podman import SESSION_LABEL_KEY, cli
from claude_podman.cli import _image_name as image_name
from claude_podman.cli import _reclaim_machine as reclaim_machine
from claude_podman.cli import _settings as settings
from claude_podman.cli import _stale_sessions as stale_sessions
from claude_podman.cli import _sweep_stale as sweep_stale

pytestmark = pytest.mark.usefixtures("fake_podman", "token")


def test_create_mounts_only_project(main_, fake_podman):
    """The container mounts the project directory and nothing else."""
    main_()
    c = fake_podman.podman_call("create")
    mounts = c.values("-v") + c.values("--mount")
    assert mounts == [f"{main_.project}:/project"]
    assert "--privileged" not in c.args
    assert not any(a.startswith("--volume") for a in c.args)


def test_create_basics(main_, fake_podman):
    """The create call has the expected image, workdir and flags."""
    main_()
    c = fake_podman.podman_call("create")
    assert c.args[:3] == ["create", "--rm", "-it"]
    assert c.value("--workdir") == "/project"
    assert c.args[-5:-3] == [image_name("base"), "claude"]
    assert "--dangerously-skip-permissions" in c.args
    if sys.platform == "linux":
        assert "--userns=keep-id:uid=1000,gid=1000" in c.args


def test_create_has_no_label_flag_without_mcp(main_, fake_podman):
    """Without --mcp-podman the container has no session label."""
    main_()
    assert "--label" not in fake_podman.podman_call("create").args


def test_cleanup_filters_by_session_label(main_, fake_podman):
    """Cleanup removes the session's containers by label."""
    main_()
    name = fake_podman.podman_call("create").value("--name")
    sid = name.removeprefix("claude-")
    rm = fake_podman.podman_calls("rm", "-f", "--filter")
    assert rm[0].args[-1] == f"label={SESSION_LABEL_KEY}={sid}"
    assert fake_podman.podman_calls("rm", "-f", name)


def test_token_via_stdin_only(main_, fake_podman):
    """The OAuth token reaches podman through stdin, never argv or env."""
    main_()
    c = fake_podman.podman_call("create")
    assert c.value("--env-file") == "/dev/stdin"
    assert c.input == f"CLAUDE_CODE_OAUTH_TOKEN={TOKEN}\n".encode()
    for call in fake_podman.calls:
        assert TOKEN not in " ".join(call.argv)
        assert TOKEN not in str(call.env or "")


def test_token_not_printed(main_, capsys):
    """The OAuth token is never printed."""
    main_()
    out = capsys.readouterr()
    assert TOKEN not in out.out + out.err


def test_default_type_uses_base_image(main_, fake_podman):
    """Without --type the base image is used."""
    main_()
    assert image_name("base") in fake_podman.podman_call("create").args
    assert fake_podman.podman_calls("image", "exists")


def test_type_selects_image(main_, fake_podman):
    """--type selects that type's image."""
    main_("--type", "python")
    assert "claude-podman-python" in fake_podman.podman_call("create").args


def test_unknown_type_errors(main_, fake_podman, capsys):
    """An unknown --type fails before podman is called."""
    with pytest.raises(SystemExit) as e:
        main_("--type", "nope")
    assert e.value.code == 2
    assert "nope" in capsys.readouterr().err
    assert not fake_podman.calls


def test_no_build_when_image_exists(main_, fake_podman):
    """An existing image is not rebuilt."""
    main_()
    assert not fake_podman.podman_calls("build")


def test_build_when_image_missing(main_, fake_podman):
    """A missing image is built once."""
    fake_podman.on(["podman", "image", "exists"], returncode=1)
    main_()
    builds = fake_podman.podman_calls("build")
    assert len(builds) == 1
    assert builds[0].value("-t") == "claude-podman"
    assert fake_podman.podman_call("create")


def test_typed_build_builds_base_first(main_, fake_podman):
    """A missing typed image builds the base image first."""
    fake_podman.on(["podman", "image", "exists"], returncode=1)
    main_("--type", "python")
    assert _build_tags(fake_podman) == ["claude-podman", "claude-podman-python"]


def test_typed_build_reuses_existing_base(main_, fake_podman):
    """A typed build reuses an existing base image."""
    fake_podman.on(
        ["podman", "image", "exists", "claude-podman-python"], returncode=1
    )
    main_("--type", "python")
    assert _build_tags(fake_podman) == ["claude-podman-python"]


def _build_tags(fake):
    """The -t tag of each `podman build`, in order."""
    return [c.value("-t") for c in fake.podman_calls("build")]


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
    """A podman machine with too little memory triggers a warning."""
    _machine(fake_podman, 2048)
    main_()
    err = capsys.readouterr().err
    assert "2048 MB" in err
    assert "podman machine set --memory 8192" in err
    assert fake_podman.podman_calls("machine", "inspect", "m")


def test_enough_memory_no_warning(main_, fake_podman, capsys):
    """A podman machine with enough memory gives no warning."""
    _machine(fake_podman, 8192)
    main_()
    assert "warning" not in capsys.readouterr().err


def test_memory_flag_raises_warning_threshold(main_, fake_podman, capsys):
    """--memory raises the memory the warning checks for."""
    _machine(fake_podman, 6144)
    main_()
    assert "warning" not in capsys.readouterr().err
    main_("--memory", "16g")
    assert "16384" in capsys.readouterr().err


def _podman_machine_missing(fake, monkeypatch):
    """`podman info` fails until a machine is initialised and started."""
    fake.on(["podman", "info"], returncode=1)
    monkeypatch.setattr(cli, "_wait_for_podman_ready", lambda: True)


def test_memory_passed_to_machine_init(main_, fake_podman, monkeypatch):
    """--memory is passed to `podman machine init`."""
    _podman_machine_missing(fake_podman, monkeypatch)
    main_("--memory", "6g")
    (init,) = fake_podman.podman_calls("machine", "init")
    assert init.args[-2:] == ["--memory", "6144"]
    assert fake_podman.podman_calls("machine", "start")


def test_machine_init_default_memory(main_, fake_podman, monkeypatch):
    """`podman machine init` defaults to 8192 MB."""
    _podman_machine_missing(fake_podman, monkeypatch)
    main_()
    (init,) = fake_podman.podman_calls("machine", "init")
    assert init.args[-2:] == ["--memory", "8192"]


def _dead_and_live_sessions(fake):
    """Script podman so session `dead` has leftovers and `live` is running."""
    fake.on(["podman", "ps"], stdout="dead\nlive\n")
    fake.on(
        ["podman", "images"], stdout="localhost/claude-podman-session-dead\n"
    )
    fake.on(["podman", "container", "exists", "claude-live"])
    fake.on(["podman", "container", "exists", "claude-dead"], returncode=1)


def test_sweep_removes_dead_sessions_only(fake_podman):
    """The sweep removes dead sessions and keeps live ones."""
    _dead_and_live_sessions(fake_podman)
    assert stale_sessions() == {"dead"}
    sweep_stale()
    label_args = [
        a
        for c in fake_podman.podman_calls("rm", "-f")
        for a in c.args
        if "label=" in a
    ]
    assert any("dead" in a for a in label_args)
    assert not any("live" in a for a in label_args)


def test_reclaim_trims_machine_only_when_present(fake_podman):
    """The machine is trimmed only when a podman machine exists."""
    reclaim_machine()
    assert not fake_podman.podman_calls("machine", "ssh")
    fake_podman.on(
        ["podman", "machine", "list"], stdout='[{"Name": "m"}]'
    )
    reclaim_machine()
    (c,) = fake_podman.podman_calls("machine", "ssh")
    assert "fstrim" in c.args


def test_settings_clean_container_tmp_only():
    """The settings hooks clean the container's tmp files only."""
    hooks = json.loads(settings())["hooks"]
    assert set(hooks) == {"SubagentStop", "Stop"}
    cmd = hooks["Stop"][0]["hooks"][0]["command"]
    assert "/project" not in cmd
    assert cmd.startswith("find /tmp/claude-* ")
