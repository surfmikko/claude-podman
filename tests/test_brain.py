"""Brain mount resolution (claude_podman.brain) and its CLI wiring."""
import io
import tarfile
from pathlib import Path

import pytest

from claude_podman import brain, cli
from claude_podman.cli import _gitconfig as gitconfig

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


@pytest.fixture(name="project")
def project_dir(tmp_path: Path) -> Path:
    """An empty project directory."""
    p = tmp_path / "proj"
    p.mkdir()
    return p.resolve()


@pytest.fixture(name="brain_dir")
def brain_root(home: Path, project: Path) -> Path:
    """A brain with the team and notes lobes, configured for `project`."""
    b = home / "scratch" / "brain"
    for sub in (".git", "local", "remote/team", "remote/notes"):
        (b / sub).mkdir(parents=True)
    (b / "brain.yaml").write_text(YAML.format(project=project))
    return b


def _specs(b: Path) -> list[str]:
    """The mounts every brain gets, whatever the set."""
    return [
        f"{b}/.git:/brain/.git",
        f"{b}/brain.yaml:/brain/brain.yaml:ro",
        f"{b}/local:/brain/local",
    ]


def _copied_files(fake_podman) -> set[str]:
    """Names in the tar the session streamed in with `podman cp`."""
    (cp,) = fake_podman.podman_calls("cp")
    with tarfile.open(fileobj=io.BytesIO(cp.input)) as tar:
        return set(tar.getnames())


@pytest.mark.usefixtures("home")
def test_no_brain_means_no_mounts(project):
    """Without a brain directory nothing is mounted."""
    assert not brain.mounts(project)


@pytest.mark.usefixtures("brain_dir")
def test_project_without_entry_gets_nothing(tmp_path):
    """A project with no brain.yaml entry gets no mounts."""
    other = tmp_path / "other"
    other.mkdir()
    assert not brain.mounts(other)


def test_set_mounts_lobes_in_rank_order(brain_dir, project):
    """The project's set mounts its lobes in rank order."""
    assert brain.mounts(project) == _specs(brain_dir) + [
        f"{brain_dir}/remote/team:/brain/remote/team",
        f"{brain_dir}/remote/notes:/brain/remote/notes",
    ]


def test_override_selects_another_set(brain_dir, project):
    """An explicit set overrides the project's own."""
    (brain_dir / "brain.yaml").write_text(
        'remote: {team: "x"}\nsets: {only: ["team"]}\n'
    )
    assert brain.mounts(project, "only") == _specs(brain_dir) + [
        f"{brain_dir}/remote/team:/brain/remote/team"
    ]


@pytest.mark.usefixtures("home")
def test_override_without_brain_errors(project):
    """An override set with no brain is an error."""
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
    """Malformed brain.yaml content is reported as a BrainError."""
    (brain_dir / "brain.yaml").write_text(
        yaml_text.replace("P", f'"{project}"')
    )
    with pytest.raises(brain.BrainError, match=message):
        brain.mounts(project)


def test_symlinked_lobe_refused(brain_dir, project, tmp_path):
    """A lobe that is a symlink is not mounted."""
    (brain_dir / "remote" / "team").rmdir()
    (brain_dir / "remote" / "team").symlink_to(tmp_path)
    with pytest.raises(brain.BrainError, match="not a real directory"):
        brain.mounts(project)


def test_missing_lobe_refused(brain_dir, project):
    """A listed lobe without a directory is refused."""
    (brain_dir / "remote" / "notes").rmdir()
    with pytest.raises(brain.BrainError, match="lobe notes"):
        brain.mounts(project)


@pytest.mark.parametrize("where", ["inside", "around"])
def test_overlap_with_project_refused(brain_dir, home, where):
    """A project inside or around the brain is refused."""
    target = brain_dir / "local" if where == "inside" else home
    (brain_dir / "brain.yaml").write_text(
        f'sets: {{a: []}}\nprojects: {{"{target}": {{use: a}}}}\n'
    )
    with pytest.raises(brain.BrainError, match="overlap"):
        brain.mounts(target)


@pytest.mark.usefixtures("brain_dir", "token")
def test_cli_mounts_brain_and_trusts_it(project, monkeypatch, fake_podman):
    """main() mounts the brain after the project dir."""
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


@pytest.mark.usefixtures("home")
def test_cli_brain_error_exits_before_podman(project, monkeypatch, fake_podman):
    """A brain error exits before podman is called."""
    monkeypatch.chdir(project)
    monkeypatch.setattr("sys.argv", ["claude-podman", "--brain", "x"])
    with pytest.raises(SystemExit, match="no brain"):
        cli.main()
    assert not fake_podman.calls


def test_gitconfig_trusts_brain_only_when_mounted(project):
    """The brain safe.directory entry appears only with a brain."""
    assert "/brain" not in gitconfig(project)
    assert "directory = /brain/*" in gitconfig(project, True)


@pytest.mark.usefixtures("brain_dir", "token")
def test_session_gets_brain_skill_and_agent_only_with_a_brain(
    project, monkeypatch, fake_podman
):
    """A session with a brain gets the brain skill and agent."""
    monkeypatch.chdir(project)
    monkeypatch.setattr("sys.argv", ["claude-podman"])
    cli.main()
    files = _copied_files(fake_podman)
    assert ".claude/skills/brain/SKILL.md" in files
    assert ".claude/agents/brain-curator.md" in files


@pytest.mark.usefixtures("home", "token")
def test_session_without_brain_has_no_brain_files(
    project, monkeypatch, fake_podman
):
    """A session without a brain gets no brain files."""
    monkeypatch.chdir(project)
    monkeypatch.setattr("sys.argv", ["claude-podman"])
    cli.main()
    assert not [n for n in _copied_files(fake_podman) if "brain" in n]


def test_gitconfig_survives_missing_git(project, monkeypatch):
    """A missing git binary does not break the gitconfig."""
    def no_git(*_a, **_k):
        """Stand-in for subprocess.run with no git installed."""
        raise FileNotFoundError

    monkeypatch.setattr(cli.subprocess, "run", no_git)
    assert not gitconfig(project)
    assert "directory = /brain" in gitconfig(project, True)


def test_index_is_mounted_read_only_when_present(brain_dir, project):
    """index.md is mounted read-only after the base mounts."""
    (brain_dir / "index.md").write_text("# Brain index\n")
    specs = brain.mounts(project)
    assert specs[2] == f"{brain_dir}/index.md:/brain/index.md:ro"


def test_required_without_entry_mounts_every_lobe(brain_dir, tmp_path):
    """Required mode mounts every lobe for an unlisted project."""
    other = tmp_path / "other"
    other.mkdir()
    assert brain.mounts(other, required=True) == _specs(brain_dir) + [
        f"{brain_dir}/remote/team:/brain/remote/team",
        f"{brain_dir}/remote/notes:/brain/remote/notes",
    ]


@pytest.mark.usefixtures("home")
def test_required_without_brain_errors(project):
    """Required mode with no brain is an error."""
    with pytest.raises(brain.BrainError, match="no brain"):
        brain.mounts(project, required=True)


@pytest.mark.usefixtures("token")
def test_bare_brain_flag_mounts_the_brain(
    brain_dir, project, monkeypatch, fake_podman
):
    """A bare --brain mounts the brain."""
    monkeypatch.chdir(project)
    monkeypatch.setattr("sys.argv", ["claude-podman", "--brain"])
    cli.main()
    (create,) = fake_podman.podman_calls("create")
    assert f"{brain_dir}/local:/brain/local" in create.args
