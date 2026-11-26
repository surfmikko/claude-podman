import pytest


def test_import_cli():
    from claude_podman import cli

    assert callable(cli.main)


def test_import_mcp_server(mcp_server):
    assert callable(mcp_server.main)


def test_fake_podman_records_and_scripts(fake_podman):
    import subprocess

    fake_podman.on(["podman", "image", "exists"], returncode=1)
    r = subprocess.run(["podman", "image", "exists", "x"])
    assert r.returncode == 1
    assert fake_podman.podman_calls("image", "exists")[0].args[-1] == "x"


def test_home_fixture_repoints_cache(home, cache_dir):
    from claude_podman import cli

    assert cli._TOKEN_FILE == cache_dir / "auth" / "token"
    assert str(home) in str(cache_dir)
