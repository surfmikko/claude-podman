"""Unit tests for the git helpers in agent_common.py (issue/test-split.md,
task 3). Temp git repos, real git.

Assumed interface (the coder implements exactly this; `root` is a path to
the repo root, results use repo-relative POSIX paths, never absolute):

    changed_lines(root) -> dict[str, set[int]]
        New-side changed line numbers per tree file (tracked or
        untracked, not ignored) from `git diff HEAD -U0 -M` with
        core.quotePath=false. Staged and unstaged both count. Untracked
        file: all lines 1..n. No commits: every tree file is all lines.
        Deleted files and R100 renames are absent (or empty); an edited
        rename is keyed by the new path with only the edited lines. Not
        filtered by measured source (the caller does that).
    measured_files(root) -> list[str]
        Sorted tree `.py` files (git ls-files --cached --others
        --exclude-standard) minus tests/ and repos/.
    measured_source(root) -> list[str]
        Sorted coverage `source`: top-level directories of measured_files
        plus the module name (no .py) of root-level .py files.
    No git (git missing, or root not a git repo): both raise RuntimeError.
"""
from pathlib import Path

import pytest

from agent_helpers import git, load_agent_common


def fn(name):
    """The named function of agent_common; fail if it does not exist."""
    module = load_agent_common()
    if not hasattr(module, name):
        pytest.fail(f"agent_common.{name} is not implemented")
    return getattr(module, name)


def write(root, rel, text):
    """Write text to root/rel, creating parents."""
    path = Path(root) / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def lines(n, mark=""):
    """n numbered lines, each followed by mark."""
    return "".join(f"line{i}{mark}\n" for i in range(1, n + 1))


@pytest.fixture(name="repo")
def repo_fixture(tmp_path):
    """A fresh empty git repo."""
    git(tmp_path, "init", "-q")
    return tmp_path


def commit(root, files):
    """Write files (rel -> text) and commit them all."""
    for rel, text in files.items():
        write(root, rel, text)
    git(root, "add", "-A")
    git(root, "commit", "-qm", "c")


# -- changed lines ----------------------------------------------------------

def test_modified_lines(repo):
    """Modified lines."""
    commit(repo, {"a.py": lines(6)})
    write(repo, "a.py", "line1\nNEW2\nline3\nNEW4\nNEW5\nline6\n")
    assert fn("changed_lines")(repo) == {"a.py": {2, 4, 5}}


def test_unchanged_repo_has_no_changes(repo):
    """Unchanged repo has no changes."""
    commit(repo, {"a.py": lines(3)})
    assert not any(fn("changed_lines")(repo).values())


def test_added_lines_in_the_middle_and_at_end(repo):
    """Added lines in the middle and at end."""
    commit(repo, {"a.py": lines(3)})
    write(repo, "a.py", "line1\nadded\nline2\nline3\nend\n")
    assert fn("changed_lines")(repo) == {"a.py": {2, 5}}


def test_pure_deletion_hunk_d0_has_no_lines(repo):
    """Pure deletion hunk d0 has no lines."""
    commit(repo, {"a.py": lines(5)})
    write(repo, "a.py", "line1\nline2\nline5\n")
    assert not fn("changed_lines")(repo).get("a.py")


def test_deletion_and_addition_in_one_file(repo):
    """Deletion and addition in one file."""
    commit(repo, {"a.py": lines(6)})
    write(repo, "a.py", "line2\nline3\nline4\nline5\nline6\nlast\n")
    assert fn("changed_lines")(repo) == {"a.py": {6}}


def test_untracked_file_is_all_lines(repo):
    """Untracked file is all lines."""
    commit(repo, {"a.py": "x = 1\n"})
    write(repo, "new.py", "a = 1\nb = 2\nc = 3\n")
    assert fn("changed_lines")(repo)["new.py"] == {1, 2, 3}


def test_ignored_untracked_file_is_not_reported(repo):
    """Ignored untracked file is not reported."""
    commit(repo, {".gitignore": "ignored.py\n", "a.py": "x = 1\n"})
    write(repo, "ignored.py", "a = 1\n")
    assert "ignored.py" not in fn("changed_lines")(repo)


def test_staged_new_file_is_all_lines(repo):
    """Staged new file is all lines."""
    commit(repo, {"a.py": "x = 1\n"})
    write(repo, "new.py", "a = 1\nb = 2\n")
    git(repo, "add", "new.py")
    assert fn("changed_lines")(repo)["new.py"] == {1, 2}


def test_deleted_file_has_no_lines(repo):
    """Deleted file has no lines."""
    commit(repo, {"a.py": lines(3), "b.py": lines(2)})
    (repo / "a.py").unlink()
    result = fn("changed_lines")(repo)
    assert not result.get("a.py")


def test_pure_rename_has_no_lines(repo):
    """Pure rename has no lines."""
    commit(repo, {"old.py": lines(10)})
    git(repo, "mv", "old.py", "new.py")
    result = fn("changed_lines")(repo)
    assert not result.get("new.py")
    assert not result.get("old.py")


def test_edited_rename_reports_only_edits_under_new_path(repo):
    """Edited rename reports only edits under new path."""
    commit(repo, {"old.py": lines(10)})
    git(repo, "mv", "old.py", "new.py")
    text = lines(10).replace("line5\n", "EDITED\n")
    write(repo, "new.py", text)
    result = fn("changed_lines")(repo)
    assert result.get("new.py") == {5}
    assert not result.get("old.py")


def test_staged_plus_unstaged_both_count(repo):
    """Staged plus unstaged both count."""
    commit(repo, {"a.py": lines(8)})
    write(repo, "a.py", lines(8).replace("line2\n", "STAGED\n"))
    git(repo, "add", "a.py")
    write(repo, "a.py", (repo / "a.py").read_text().replace(
        "line7\n", "UNSTAGED\n"))
    assert fn("changed_lines")(repo) == {"a.py": {2, 7}}


def test_no_commits_every_tree_file_is_new(repo):
    """No commits every tree file is new."""
    write(repo, "a.py", lines(3))
    write(repo, "pkg/b.py", lines(2))
    git(repo, "add", "pkg/b.py")  # staged, never committed
    write(repo, ".gitignore", "skip.py\n")
    write(repo, "skip.py", "x = 1\n")
    result = fn("changed_lines")(repo)
    assert result["a.py"] == {1, 2, 3}
    assert result["pkg/b.py"] == {1, 2}
    assert "skip.py" not in result


# -- measured source --------------------------------------------------------

def tree(root):
    """Populate root with a mix of measured and unmeasured files."""
    write(root, "pkg/mod.py", "x = 1\n")
    write(root, "pkg/sub/deep.py", "x = 1\n")
    write(root, "tool.py", "x = 1\n")
    write(root, "bin/script", "#!/usr/bin/env python\n")
    write(root, "tests/test_a.py", "x = 1\n")
    write(root, "pkg/tests/test_b.py", "x = 1\n")  # not top-level tests/
    write(root, "repos/dep/dep.py", "x = 1\n")
    write(root, "README.md", "doc\n")
    write(root, "data/readme.txt", "doc\n")


def test_measured_files_excludes_tests_repos_and_non_python(repo):
    """Measured files excludes tests repos and non python."""
    tree(repo)
    assert fn("measured_files")(repo) == [
        "pkg/mod.py", "pkg/sub/deep.py", "pkg/tests/test_b.py", "tool.py"]


def test_measured_source_is_top_dirs_plus_root_modules(repo):
    """Measured source is top dirs plus root modules."""
    tree(repo)
    assert fn("measured_source")(repo) == ["pkg", "tool"]


def test_measured_source_skips_ignored_paths(repo):
    """Measured source skips ignored paths."""
    tree(repo)
    write(repo, ".gitignore", "pkg/\nbuild/\nvenv/\n")
    write(repo, "build/gen.py", "x = 1\n")
    write(repo, "venv/lib/site.py", "x = 1\n")
    assert fn("measured_files")(repo) == ["tool.py"]
    assert fn("measured_source")(repo) == ["tool"]


def test_measured_source_counts_tracked_and_untracked(repo):
    """Measured source counts tracked and untracked."""
    commit(repo, {"tracked/a.py": "x = 1\n"})
    write(repo, "untracked/b.py", "x = 1\n")
    assert fn("measured_source")(repo) == ["tracked", "untracked"]


def test_measured_source_without_python_is_empty(repo):
    """Measured source without python is empty."""
    write(repo, "README.md", "doc\n")
    write(repo, "tests/test_a.py", "x = 1\n")
    assert fn("measured_files")(repo) == []
    assert fn("measured_source")(repo) == []


def test_measured_source_with_root_modules_only(repo):
    """Measured source with root modules only."""
    write(repo, "one.py", "x = 1\n")
    write(repo, "two.py", "x = 1\n")
    assert fn("measured_source")(repo) == ["one", "two"]


# -- no git -----------------------------------------------------------------

@pytest.mark.parametrize("name", ["changed_lines", "measured_files",
                                  "measured_source"])
def test_not_a_git_repo_raises(tmp_path, name):
    """Not a git repo raises."""
    write(tmp_path, "a.py", "x = 1\n")
    with pytest.raises(RuntimeError):
        fn(name)(tmp_path)


@pytest.mark.parametrize("name", ["changed_lines", "measured_files",
                                  "measured_source"])
def test_git_missing_raises(repo, monkeypatch, name):
    """Git missing raises."""
    write(repo, "a.py", "x = 1\n")
    func = fn(name)
    monkeypatch.setenv("PATH", str(repo / "nowhere"))
    with pytest.raises(RuntimeError):
        func(repo)
