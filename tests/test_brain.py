"""Brain mount resolution (claude_podman.brain) and its CLI wiring."""
from pathlib import Path

import pytest

from claude_podman import brain, cli

YAML = """
remote:
  team: "acme:team.git"
  notes: "github:me/notes"
sets:
  app: ["team", "local/scratch", "extra"]
  extra: ["notes", "team"]
projects:
  "{project}":
    use: "app"
"""


@pytest.fixture
def project(tmp_path: Path) -> Path:
    p = tmp_path / "proj"
    p.mkdir()
    return p.resolve()


@pytest.fixture
def brain_dir(home: Path, project: Path) -> Path:
    b = home / "scratch" / "brain"
    for sub in (".git", "local", "remote/team", "remote/notes"):
        (b / sub).mkdir(parents=True)
    (b / "brain.yaml").write_text(YAML.format(project=project))
    return b


def _specs(b: Path) -> list[str]:
    return [
        f"{b}/.git:/brain/.git",
        f"{b}/brain.yaml:/brain/brain.yaml:ro",
        f"{b}/local:/brain/local",
    ]


def test_no_brain_means_no_mounts(home, project):
    assert brain.mounts(project) == []


def test_project_without_entry_gets_nothing(brain_dir, tmp_path):
    other = tmp_path / "other"
    other.mkdir()
    assert brain.mounts(other) == []


def test_set_mounts_lobes_in_rank_order(brain_dir, project):
    assert brain.mounts(project) == _specs(brain_dir) + [
        f"{brain_dir}/remote/team:/brain/remote/team",
        f"{brain_dir}/remote/notes:/brain/remote/notes",
    ]


def test_override_selects_another_set(brain_dir, project):
    (brain_dir / "brain.yaml").write_text(
        'remote: {team: "x"}\nsets: {only: ["team"]}\n'
    )
    assert brain.mounts(project, "only") == _specs(brain_dir) + [
        f"{brain_dir}/remote/team:/brain/remote/team"
    ]


def test_override_without_brain_errors(home, project):
    with pytest.raises(brain.BrainError, match="no brain"):
        brain.mounts(project, "app")


@pytest.mark.parametrize(
    "yaml_text, message",
    [
        ("sets: [", "cannot read"),
        ("- a", "must be a mapping"),
        ("sets: 1\nprojects: {P: {use: a}}", "'sets' must be a mapping"),
        ("projects: {P: 1}", "needs 'use'"),
        ("projects: {P: {use: gone}}", "no set 'gone'"),
        ("projects: {P: {use: a}}\nsets: {a: [a]}", "contains itself"),
        ("projects: {P: {use: a}}\nsets: {a: [x]}", "unknown x"),
    ],
)
def test_bad_config_errors(brain_dir, project, yaml_text, message):
    (brain_dir / "brain.yaml").write_text(
        yaml_text.replace("P", f'"{project}"')
    )
    with pytest.raises(brain.BrainError, match=message):
        brain.mounts(project)


def test_symlinked_lobe_refused(brain_dir, project, tmp_path):
    (brain_dir / "remote" / "team").rmdir()
    (brain_dir / "remote" / "team").symlink_to(tmp_path)
    with pytest.raises(brain.BrainError, match="not a real directory"):
        brain.mounts(project)


def test_missing_lobe_refused(brain_dir, project):
    (brain_dir / "remote" / "notes").rmdir()
    with pytest.raises(brain.BrainError, match="lobe notes"):
        brain.mounts(project)


@pytest.mark.parametrize("where", ["inside", "around"])
def test_overlap_with_project_refused(brain_dir, home, where):
    project = brain_dir / "local" if where == "inside" else home
    (brain_dir / "brain.yaml").write_text(
        f'sets: {{a: []}}\nprojects: {{"{project}": {{use: a}}}}\n'
    )
    with pytest.raises(brain.BrainError, match="overlap"):
        brain.mounts(project)


def test_cli_mounts_brain_and_trusts_it(
    brain_dir, project, monkeypatch, fake_podman, token
):
    monkeypatch.chdir(project)
    monkeypatch.setattr("sys.argv", ["claude-podman"])
    cli.main()
    (create,) = fake_podman.podman_calls("create")
    mounts = [
        create.args[i + 1]
        for i, a in enumerate(create.args)
        if a == "-v"
    ]
    assert mounts == [f"{project}:/project"] + brain.mounts(project)


def test_cli_brain_error_exits_before_podman(
    home, project, monkeypatch, fake_podman
):
    monkeypatch.chdir(project)
    monkeypatch.setattr("sys.argv", ["claude-podman", "--brain", "x"])
    with pytest.raises(SystemExit, match="no brain"):
        cli.main()
    assert not fake_podman.calls


def test_gitconfig_trusts_brain_only_when_mounted(project):
    assert "/brain" not in cli._gitconfig(project)
    assert "directory = /brain/*" in cli._gitconfig(project, True)


def test_session_gets_brain_skill_and_agent_only_with_a_brain(
    brain_dir, project, monkeypatch, fake_podman, token
):
    def files() -> set[str]:
        import io
        import tarfile

        (cp,) = fake_podman.podman_calls("cp")
        with tarfile.open(fileobj=io.BytesIO(cp.input)) as tar:
            return set(tar.getnames())

    monkeypatch.chdir(project)
    monkeypatch.setattr("sys.argv", ["claude-podman"])
    cli.main()
    assert ".claude/skills/brain/SKILL.md" in files()
    assert ".claude/agents/brain-curator.md" in files()


def test_session_without_brain_has_no_brain_files(
    home, project, monkeypatch, fake_podman, token
):
    import io
    import tarfile

    monkeypatch.chdir(project)
    monkeypatch.setattr("sys.argv", ["claude-podman"])
    cli.main()
    (cp,) = fake_podman.podman_calls("cp")
    with tarfile.open(fileobj=io.BytesIO(cp.input)) as tar:
        assert not [n for n in tar.getnames() if "brain" in n]


def test_gitconfig_survives_missing_git(project, monkeypatch):
    def no_git(*_a, **_k):
        raise FileNotFoundError

    monkeypatch.setattr(cli.subprocess, "run", no_git)
    assert cli._gitconfig(project) == ""
    assert "directory = /brain" in cli._gitconfig(project, True)


def test_index_is_mounted_read_only_when_present(brain_dir, project):
    (brain_dir / "index.md").write_text("# Brain index\n")
    specs = brain.mounts(project)
    assert specs[2] == f"{brain_dir}/index.md:/brain/index.md:ro"


def test_required_without_entry_mounts_every_lobe(brain_dir, tmp_path):
    other = tmp_path / "other"
    other.mkdir()
    assert brain.mounts(other, required=True) == _specs(brain_dir) + [
        f"{brain_dir}/remote/team:/brain/remote/team",
        f"{brain_dir}/remote/notes:/brain/remote/notes",
    ]


def test_required_without_brain_errors(home, project):
    with pytest.raises(brain.BrainError, match="no brain"):
        brain.mounts(project, required=True)


def test_bare_brain_flag_mounts_the_brain(
    brain_dir, project, monkeypatch, fake_podman, token
):
    monkeypatch.chdir(project)
    monkeypatch.setattr("sys.argv", ["claude-podman", "--brain"])
    cli.main()
    (create,) = fake_podman.podman_calls("create")
    assert f"{brain_dir}/local:/brain/local" in create.args
