"""Smoke tests: the modules import and the shared fixtures work."""
import subprocess

from claude_podman import brain, cli


def test_import_cli():
    """The cli module imports and has an entry point."""
    assert callable(cli.main)


def test_import_mcp_server(mcp_server):
    """The MCP server module imports and has an entry point."""
    assert callable(mcp_server.main)


def test_fake_podman_records_and_scripts(fake_podman):
    """The fake podman replays scripted replies and records calls."""
    fake_podman.on(["podman", "image", "exists"], returncode=1)
    r = subprocess.run(
        ["podman", "image", "exists", "x"], check=False
    )
    assert r.returncode == 1
    assert fake_podman.podman_calls("image", "exists")[0].args[-1] == "x"


def test_home_fixture_repoints_cache(home, cache_dir):
    """The home fixture moves the cache and the brain under the temp HOME."""
    assert brain.BRAIN_DIR == home / "scratch" / "brain"
    assert cache_dir == home / ".cache" / "claude-podman"
