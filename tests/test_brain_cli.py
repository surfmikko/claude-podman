"""`brain` and `lobe` against real local git repos (no network)."""
import subprocess
from pathlib import Path

import pytest
import yaml

from claude_podman import brain, brain_cli


def _git_identity(monkeypatch: pytest.MonkeyPatch) -> None:
    """Give git a committer and keep it away from the system config."""
    for who in ("AUTHOR", "COMMITTER"):
        monkeypatch.setenv(f"GIT_{who}_NAME", "T")
        monkeypatch.setenv(f"GIT_{who}_EMAIL", "t@example.com")
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")


def git(cwd: Path, *args: str) -> str:
    """Run git in `cwd` and return its stdout."""
    return subprocess.run(
        ["git", *args], cwd=cwd, check=True, capture_output=True, text=True
    ).stdout


@pytest.fixture(name="upstream")
def upstream_repo(tmp_path, monkeypatch) -> Path:
    """A bare repo with one commit, like a lobe on a git host."""
    _git_identity(monkeypatch)
    work = tmp_path / "up-work"
    work.mkdir()
    git(work, "init", "-q", "-b", "main")
    (work / "a.md").write_text("a\n")
    git(work, "add", "-A")
    git(work, "commit", "-qm", "first")
    bare = tmp_path / "team.git"
    git(tmp_path, "clone", "-q", "--bare", str(work), str(bare))
    return bare


@pytest.fixture(name="ready")
def ready_brain(home, capsys, monkeypatch):
    """An initialised brain; returns its directory."""
    _git_identity(monkeypatch)
    brain_cli.brain_main(["init"])
    capsys.readouterr()
    return home / "scratch" / "brain"


def test_init_creates_brain(ready):
    """init writes the skeleton and commits it."""
    assert (ready / "local" / "rules" / "README.md").is_file()
    assert (ready / ".gitignore").read_text() == "remote/\ncache/\n"
    assert yaml.safe_load((ready / "brain.yaml").read_text()) == {
        "remote": {}, "sets": {}, "projects": {}
    }
    assert git(ready, "log", "--format=%s").strip() == "Create the brain"


@pytest.mark.usefixtures("ready")
def test_init_twice_fails():
    """init refuses to run over an existing brain."""
    with pytest.raises(SystemExit, match="already a brain"):
        brain_cli.brain_main(["init"])


def test_lobe_clone_lists_and_mounts(ready, upstream):
    """Cloning a lobe lists it in brain.yaml with an origin remote."""
    brain_cli.lobe_main(["clone", str(upstream), "team"])
    assert (ready / "remote" / "team" / "a.md").is_file()
    assert brain.load(ready)["remote"] == {"team": str(upstream)}
    assert "origin" in git(ready / "remote" / "team", "remote")


def test_lobe_clone_default_name(ready, upstream):
    """The lobe name defaults to the repository name."""
    brain_cli.lobe_main(["clone", str(upstream)])
    assert (ready / "remote" / "team").is_dir()


@pytest.mark.parametrize("name", ["..", "a/b", "-x", ""])
@pytest.mark.usefixtures("ready")
def test_bad_lobe_name_refused(upstream, name):
    """Names that could escape remote/ or look like options are refused."""
    with pytest.raises(SystemExit, match="invalid name"):
        brain_cli.lobe_main(["clone", str(upstream), name])


@pytest.mark.usefixtures("ready")
def test_failed_clone_reports(tmp_path):
    """A failed clone exits with a message."""
    with pytest.raises(SystemExit, match="clone of"):
        brain_cli.lobe_main(["clone", str(tmp_path / "missing.git")])


def test_lobe_init_registers_without_url(ready):
    """lobe init registers a lobe with no URL and refuses a repeat."""
    brain_cli.lobe_main(["init", "mine"])
    assert brain.load(ready)["remote"] == {"mine": ""}
    assert (ready / "remote" / "mine" / ".git").is_dir()
    with pytest.raises(SystemExit, match="already exists"):
        brain_cli.lobe_main(["init", "mine"])


def test_status_diff_commit_push_cycle(ready, upstream, capsys, monkeypatch):
    """status, diff, commit and push work through one lobe."""
    brain_cli.lobe_main(["clone", str(upstream), "team"])
    capsys.readouterr()
    lobe = ready / "remote" / "team"
    brain_cli.brain_main(["status"])
    assert capsys.readouterr().out == "brain: main, 2 uncommitted, 0 unpushed\n"

    (lobe / "b.md").write_text("b\n")
    git(ready, "add", "-A")
    git(ready, "commit", "-qm", "register team")
    brain_cli.brain_main(["status"])
    assert capsys.readouterr().out == (
        "remote/team: main, 1 uncommitted, 0 unpushed\n"
    )

    brain_cli.lobe_main(["team", "diff"])
    assert "?? b.md" in capsys.readouterr().out
    brain_cli.lobe_main(["team", "commit", "-m", "add b", "-b", "idea"])
    assert git(lobe, "branch", "--show-current").strip() == "idea"

    monkeypatch.setattr("builtins.input", lambda _: "n")
    brain_cli.lobe_main(["team", "push"])
    assert "not pushed" in capsys.readouterr().out
    monkeypatch.setattr("builtins.input", lambda _: "y")
    brain_cli.lobe_main(["team", "push"])
    assert "pushed idea" in capsys.readouterr().out
    assert "idea" in git(upstream, "branch")
    brain_cli.lobe_main(["team", "push"])
    assert "nothing to push" in capsys.readouterr().out


def test_fetch_fast_forwards_and_clones_missing(
    ready, upstream, tmp_path, capsys
):
    """fetch fast-forwards a lobe and reports what is new."""
    brain_cli.lobe_main(["clone", str(upstream), "team"])
    lobe = ready / "remote" / "team"
    other = tmp_path / "other"
    git(tmp_path, "clone", "-q", str(upstream), str(other))
    (other / "n.md").write_text("n\n")
    git(other, "add", "-A")
    git(other, "commit", "-qm", "news")
    git(other, "push", "-q")
    git(ready, "add", "-A")
    git(ready, "commit", "-qm", "register")
    capsys.readouterr()
    brain_cli.brain_main(["fetch"])
    out = capsys.readouterr().out
    assert "news" in out and (lobe / "n.md").is_file()
    brain_cli.lobe_main(["team", "fetch"])
    assert "up to date" in capsys.readouterr().out


def test_fetch_rebases_local_commits(ready, upstream, tmp_path):
    """fetch rebases local commits onto the new upstream ones."""
    brain_cli.lobe_main(["clone", str(upstream), "team"])
    lobe = ready / "remote" / "team"
    (lobe / "mine.md").write_text("m\n")
    brain_cli.lobe_main(["team", "commit", "-m", "mine"])
    other = tmp_path / "other"
    git(tmp_path, "clone", "-q", str(upstream), str(other))
    (other / "n.md").write_text("n\n")
    git(other, "add", "-A")
    git(other, "commit", "-qm", "news")
    git(other, "push", "-q")
    brain_cli.lobe_main(["team", "fetch"])
    log = git(lobe, "log", "--format=%s").split()
    assert log[:2] == ["mine", "news"]


def test_fetch_dirty_tree_stops(ready, upstream, tmp_path):
    """fetch stops when the working tree conflicts."""
    brain_cli.lobe_main(["clone", str(upstream), "team"])
    lobe = ready / "remote" / "team"
    other = tmp_path / "other"
    git(tmp_path, "clone", "-q", str(upstream), str(other))
    (other / "a.md").write_text("changed\n")
    git(other, "commit", "-qam", "edit")
    git(other, "push", "-q")
    (lobe / "a.md").write_text("mine\n")
    with pytest.raises(SystemExit, match="resolve it in"):
        brain_cli.lobe_main(["team", "fetch"])


def test_config_is_rewritten_before_use(ready, upstream):
    """A lobe's .git/config is rewritten from the whitelist before use."""
    brain_cli.lobe_main(["clone", str(upstream), "team"])
    lobe = ready / "remote" / "team"
    marker = lobe / "ran"
    with (lobe / ".git" / "config").open("a") as f:
        f.write(
            f"[core]\n\tfsmonitor = touch {marker}\n"
            f'\tsshCommand = touch {marker}\n'
            f'[remote "origin"]\n\turl = /somewhere/else\n'
        )
    brain_cli.lobe_main(["team", "fetch"])
    text = (lobe / ".git" / "config").read_text()
    assert str(upstream) in text and "/somewhere/else" not in text
    assert "fsmonitor" not in text and "sshCommand" not in text
    assert not marker.exists()


def test_hooks_do_not_run(ready, upstream):
    """Git hooks in a lobe never run."""
    brain_cli.lobe_main(["clone", str(upstream), "team"])
    lobe = ready / "remote" / "team"
    hook = lobe / ".git" / "hooks" / "pre-commit"
    hook.write_text(f"#!/bin/sh\ntouch {lobe}/hooked\n")
    hook.chmod(0o755)
    (lobe / "c.md").write_text("c\n")
    brain_cli.lobe_main(["team", "commit", "-m", "c"])
    assert not (lobe / "hooked").exists()


def test_brain_push_warns_outside_local(ready, tmp_path, capsys, monkeypatch):
    """Pushing the brain warns about files outside local/."""
    bare = tmp_path / "brain.git"
    git(tmp_path, "init", "-q", "--bare", "-b", "main", str(bare))
    data = brain.load(ready)
    data["origin"] = str(bare)
    brain.save(ready, data)
    git(ready, "add", "-A")
    git(ready, "commit", "-qm", "origin")
    monkeypatch.setattr("builtins.input", lambda _: "y")
    brain_cli.brain_main(["push"])
    out = capsys.readouterr().out
    assert "WARNING: outside local/: .gitignore, brain.yaml" in out
    assert "main" in git(bare, "branch")


@pytest.mark.usefixtures("ready")
def test_push_needs_url():
    """Pushing a lobe without a URL is refused."""
    brain_cli.lobe_main(["init", "mine"])
    with pytest.raises(SystemExit, match="no URL"):
        brain_cli.lobe_main(["mine", "push"])


def test_brain_clone_clones_listed_lobes(
    ready, upstream, tmp_path, monkeypatch
):
    """brain clone also clones the lobes the brain lists."""
    brain_cli.lobe_main(["clone", str(upstream), "team"])
    git(ready, "add", "-A")
    git(ready, "commit", "-qm", "team")
    copy = tmp_path / "copy"
    git(tmp_path, "clone", "-q", str(ready), str(copy))
    monkeypatch.setattr(brain, "BRAIN_DIR", tmp_path / "new" / "brain")
    brain_cli.brain_main(["clone", str(copy)])
    new = brain.BRAIN_DIR
    assert (new / "remote" / "team" / "a.md").is_file()
    assert brain.load(new)["origin"] == str(copy)
    with pytest.raises(SystemExit, match="not empty"):
        brain_cli.brain_main(["clone", str(copy)])


def test_lobe_name_from_cwd_and_usage(ready, upstream, monkeypatch, capsys):
    """The lobe name comes from the cwd, else usage errors."""
    brain_cli.lobe_main(["clone", str(upstream), "team"])
    monkeypatch.chdir(ready / "remote" / "team")
    brain_cli.lobe_main(["diff"])
    assert "## main" in capsys.readouterr().out
    monkeypatch.chdir(ready)
    with pytest.raises(SystemExit, match="name the lobe"):
        brain_cli.lobe_main(["diff"])
    with pytest.raises(SystemExit, match="usage"):
        brain_cli.lobe_main([])
    with pytest.raises(SystemExit, match="no cloned lobe"):
        brain_cli.lobe_main(["nope", "diff"])


@pytest.mark.usefixtures("ready")
def test_url_must_not_look_like_an_option():
    """A URL starting with a dash is refused."""
    with pytest.raises(SystemExit, match="invalid repository URL"):
        brain_cli.lobe_main(["clone", "--upload-pack=touch x", "bad"])


@pytest.mark.usefixtures("ready")
def test_status_clean(capsys):
    """status prints "clean" when nothing changed."""
    brain_cli.brain_main(["status"])
    assert capsys.readouterr().out == "clean\n"


@pytest.mark.usefixtures("home")
def test_no_brain_reports_error():
    """Without a brain, commands exit with a message."""
    with pytest.raises(SystemExit, match="cannot read"):
        brain_cli.brain_main(["status"])


def test_remote_must_be_a_mapping(ready):
    """A non-mapping remote section is reported."""
    (ready / "brain.yaml").write_text("remote: 1\n")
    with pytest.raises(SystemExit, match="'remote' must be a mapping"):
        brain_cli.brain_main(["status"])


def test_lobe_dir_without_git_refused(ready):
    """A listed lobe directory without .git is reported."""
    (ready / "remote" / "x").mkdir(parents=True)
    brain.save(ready, {"remote": {"x": ""}})
    with pytest.raises(SystemExit, match="not a git repository"):
        brain_cli.brain_main(["status"])


def test_fetch_clones_missing_lobe(ready, upstream, capsys):
    """fetch clones a listed lobe whose directory is missing."""
    brain_cli.lobe_main(["clone", str(upstream), "team"])
    subprocess.run(["rm", "-rf", str(ready / "remote" / "team")], check=True)
    brain_cli.brain_main(["fetch"])
    assert "cloning team" in capsys.readouterr().out
    assert (ready / "remote" / "team" / "a.md").is_file()


def test_relisting_a_lobe_refused(ready, upstream):
    """Cloning a lobe that is already listed is refused."""
    brain_cli.lobe_main(["clone", str(upstream), "team"])
    subprocess.run(["rm", "-rf", str(ready / "remote" / "team")], check=True)
    with pytest.raises(SystemExit, match="already listed"):
        brain_cli.lobe_main(["clone", str(upstream), "team"])


def test_branch_without_origin_counterpart_not_updated(
    ready, upstream, capsys
):
    """A local-only branch is not updated by fetch."""
    brain_cli.lobe_main(["clone", str(upstream), "team"])
    lobe = ready / "remote" / "team"
    (lobe / "b.md").write_text("b\n")
    brain_cli.lobe_main(["team", "commit", "-m", "b", "-b", "idea"])
    capsys.readouterr()
    brain_cli.lobe_main(["team", "fetch"])
    assert "nothing to update" in capsys.readouterr().out
    brain_cli.lobe_main(["team", "diff"])
    assert "unpushed:" in capsys.readouterr().out


def test_push_from_detached_head_refused(ready, upstream):
    """Pushing from a detached HEAD is refused."""
    brain_cli.lobe_main(["clone", str(upstream), "team"])
    git(ready / "remote" / "team", "checkout", "-q", "--detach")
    with pytest.raises(SystemExit, match="detached HEAD"):
        brain_cli.lobe_main(["team", "push"])


@pytest.mark.usefixtures("ready")
def test_unknown_lobe_operation(upstream):
    """An unknown lobe operation prints usage."""
    brain_cli.lobe_main(["clone", str(upstream), "team"])
    with pytest.raises(SystemExit, match="usage"):
        brain_cli.lobe_main(["team", "bogus"])


def test_init_writes_self_documenting_files(ready):
    """init writes the index and the local lobe files."""
    index = (ready / "index.md").read_text()
    assert "- [local](local/index.md): Your own pages" in index
    for name in ("lobe.yaml", "index.md", "log.md"):
        assert (ready / "local" / name).is_file()


def test_index_lists_lobes_in_rank_order(ready, upstream):
    """index lists lobes in rank order with their descriptions."""
    brain_cli.lobe_main(["clone", str(upstream), "team"])
    brain_cli.lobe_main(["init", "mine"])
    (ready / "remote" / "team" / "lobe.yaml").write_text(
        "description: |\n  Team\n  practices | all\n"
    )
    (ready / "remote" / "mine" / "lobe.yaml").write_text("- not a mapping\n")
    brain_cli.brain_main(["index"])
    items = [
        line for line in (ready / "index.md").read_text().splitlines()
        if line.startswith("- [")
    ]
    assert items == [
        "- [local](local/index.md): Your own pages, committed with the brain.",
        "- [team](remote/team/index.md): Team practices | all",
        "- [mine](remote/mine/index.md): (no description)",
    ]


def test_broken_lobe_yaml_is_ignored(ready):
    """An unparsable lobe.yaml does not stop indexing."""
    (ready / "local" / "lobe.yaml").write_text(": [\n")
    brain_cli.brain_main(["index"])
    assert "Your own pages" in (ready / "index.md").read_text()
