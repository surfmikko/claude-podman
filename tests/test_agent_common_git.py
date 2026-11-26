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
import importlib.util
import subprocess
import sys
from pathlib import Path

import pytest

sys.dont_write_bytecode = True

MODULE = (Path(__file__).resolve().parent.parent
          / "claude_podman/rootfs/opt/agent-test/agent_common.py")


def fn(name):
    """The named function of agent_common; fail if it does not exist."""
    if not MODULE.exists():
        pytest.fail(f"{MODULE} does not exist yet")
    spec = importlib.util.spec_from_file_location("agent_common", MODULE)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    if not hasattr(module, name):
        pytest.fail(f"agent_common.{name} is not implemented")
    return getattr(module, name)


def git(root, *args):
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t",
                    *args], cwd=root, check=True, capture_output=True)


def write(root, rel, text):
    path = Path(root) / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def lines(n, mark=""):
    return "".join(f"line{i}{mark}\n" for i in range(1, n + 1))


@pytest.fixture
def repo(tmp_path):
    git(tmp_path, "init", "-q")
    return tmp_path


def commit(root, files):
    for rel, text in files.items():
        write(root, rel, text)
    git(root, "add", "-A")
    git(root, "commit", "-qm", "c")


# -- changed lines ----------------------------------------------------------

def test_modified_lines(repo):
    commit(repo, {"a.py": lines(6)})
    write(repo, "a.py", "line1\nNEW2\nline3\nNEW4\nNEW5\nline6\n")
    assert fn("changed_lines")(repo) == {"a.py": {2, 4, 5}}


def test_unchanged_repo_has_no_changes(repo):
    commit(repo, {"a.py": lines(3)})
    assert not any(fn("changed_lines")(repo).values())


def test_added_lines_in_the_middle_and_at_end(repo):
    commit(repo, {"a.py": lines(3)})
    write(repo, "a.py", "line1\nadded\nline2\nline3\nend\n")
    assert fn("changed_lines")(repo) == {"a.py": {2, 5}}


def test_single_line_hunk_header_without_count(repo):
    # "+3" (count omitted) means exactly one line
    commit(repo, {"a.py": lines(4)})
    write(repo, "a.py", "line1\nline2\nCHANGED\nline4\n")
    assert fn("changed_lines")(repo) == {"a.py": {3}}


def test_pure_deletion_hunk_d0_has_no_lines(repo):
    commit(repo, {"a.py": lines(5)})
    write(repo, "a.py", "line1\nline2\nline5\n")
    assert not fn("changed_lines")(repo).get("a.py")


def test_deletion_and_addition_in_one_file(repo):
    commit(repo, {"a.py": lines(6)})
    write(repo, "a.py", "line2\nline3\nline4\nline5\nline6\nlast\n")
    assert fn("changed_lines")(repo) == {"a.py": {6}}


def test_untracked_file_is_all_lines(repo):
    commit(repo, {"a.py": "x = 1\n"})
    write(repo, "new.py", "a = 1\nb = 2\nc = 3\n")
    assert fn("changed_lines")(repo)["new.py"] == {1, 2, 3}


def test_ignored_untracked_file_is_not_reported(repo):
    commit(repo, {".gitignore": "ignored.py\n", "a.py": "x = 1\n"})
    write(repo, "ignored.py", "a = 1\n")
    assert "ignored.py" not in fn("changed_lines")(repo)


def test_staged_new_file_is_all_lines(repo):
    commit(repo, {"a.py": "x = 1\n"})
    write(repo, "new.py", "a = 1\nb = 2\n")
    git(repo, "add", "new.py")
    assert fn("changed_lines")(repo)["new.py"] == {1, 2}


def test_deleted_file_has_no_lines(repo):
    commit(repo, {"a.py": lines(3), "b.py": lines(2)})
    (repo / "a.py").unlink()
    result = fn("changed_lines")(repo)
    assert not result.get("a.py")


def test_pure_rename_has_no_lines(repo):
    commit(repo, {"old.py": lines(10)})
    git(repo, "mv", "old.py", "new.py")
    result = fn("changed_lines")(repo)
    assert not result.get("new.py")
    assert not result.get("old.py")


def test_edited_rename_reports_only_edits_under_new_path(repo):
    commit(repo, {"old.py": lines(10)})
    git(repo, "mv", "old.py", "new.py")
    text = lines(10).replace("line5\n", "EDITED\n")
    write(repo, "new.py", text)
    result = fn("changed_lines")(repo)
    assert result.get("new.py") == {5}
    assert not result.get("old.py")


def test_staged_plus_unstaged_both_count(repo):
    commit(repo, {"a.py": lines(8)})
    write(repo, "a.py", lines(8).replace("line2\n", "STAGED\n"))
    git(repo, "add", "a.py")
    write(repo, "a.py", (repo / "a.py").read_text().replace(
        "line7\n", "UNSTAGED\n"))
    assert fn("changed_lines")(repo) == {"a.py": {2, 7}}


def test_unstaged_edit_reverting_staged_one_is_not_changed(repo):
    commit(repo, {"a.py": lines(4)})
    write(repo, "a.py", lines(4, "!"))
    git(repo, "add", "a.py")
    write(repo, "a.py", lines(4))
    assert not fn("changed_lines")(repo).get("a.py")


def test_quoted_file_names(repo):
    names = ["naïve é.py", "with space.py", "tab\there.py"]
    commit(repo, {n: lines(3) for n in names})
    for n in names:
        write(repo, n, "line1\nCHANGED\nline3\n")
    write(repo, "ünt racked.py", "a = 1\n")
    result = fn("changed_lines")(repo)
    assert {n: result[n] for n in names} == {n: {2} for n in names}
    assert result["ünt racked.py"] == {1}


def test_non_utf8_content_and_path_do_not_raise(repo):
    (repo / "a.py").write_bytes(b"x = 1\n")
    try:  # macOS (APFS) rejects non-UTF-8 file names
        (repo / b"bad\xff.py".decode("utf-8", "surrogateescape")
         ).write_bytes(b"y = 1\n")
    except OSError:
        pass
    commit(repo, {})
    (repo / "a.py").write_bytes(b"x = 1\n# caf\xe9 \xff\n")
    result = fn("changed_lines")(repo)
    assert result["a.py"] == {2}


def test_form_feed_in_content_keeps_line_numbers(repo):
    commit(repo, {"a.py": "a\nb\nc\n"})
    write(repo, "a.py", "a\nb\x0c\nb2\x1c\nc\n")
    assert fn("changed_lines")(repo)["a.py"] == {2, 3}


def test_added_line_starting_with_plus_plus_space_is_content(repo):
    commit(repo, {"a.py": "a\nb\n", "b.py": "x\ny\nz\n"})
    write(repo, "a.py", "a\n++ evil.py\nb\n")  # diff line "+++ evil.py"
    write(repo, "b.py", "x\nY\nz\n")
    result = fn("changed_lines")(repo)
    assert result["a.py"] == {2}
    assert result["b.py"] == {2}
    assert "evil.py" not in result


def test_no_commits_every_tree_file_is_new(repo):
    write(repo, "a.py", lines(3))
    write(repo, "pkg/b.py", lines(2))
    git(repo, "add", "pkg/b.py")  # staged, never committed
    write(repo, ".gitignore", "skip.py\n")
    write(repo, "skip.py", "x = 1\n")
    result = fn("changed_lines")(repo)
    assert result["a.py"] == {1, 2, 3}
    assert result["pkg/b.py"] == {1, 2}
    assert "skip.py" not in result


def test_empty_untracked_file_has_no_lines(repo):
    commit(repo, {"a.py": "x = 1\n"})
    write(repo, "empty.py", "")
    assert not fn("changed_lines")(repo).get("empty.py")


# -- measured source --------------------------------------------------------

def tree(repo):
    write(repo, "pkg/mod.py", "x = 1\n")
    write(repo, "pkg/sub/deep.py", "x = 1\n")
    write(repo, "tool.py", "x = 1\n")
    write(repo, "bin/script", "#!/usr/bin/env python\n")
    write(repo, "tests/test_a.py", "x = 1\n")
    write(repo, "pkg/tests/test_b.py", "x = 1\n")  # not top-level tests/
    write(repo, "repos/dep/dep.py", "x = 1\n")
    write(repo, "README.md", "doc\n")
    write(repo, "data/readme.txt", "doc\n")


def test_measured_files_excludes_tests_repos_and_non_python(repo):
    tree(repo)
    assert fn("measured_files")(repo) == [
        "pkg/mod.py", "pkg/sub/deep.py", "pkg/tests/test_b.py", "tool.py"]


def test_measured_source_is_top_dirs_plus_root_modules(repo):
    tree(repo)
    assert fn("measured_source")(repo) == ["pkg", "tool"]


def test_measured_source_skips_ignored_paths(repo):
    tree(repo)
    write(repo, ".gitignore", "pkg/\nbuild/\nvenv/\n")
    write(repo, "build/gen.py", "x = 1\n")
    write(repo, "venv/lib/site.py", "x = 1\n")
    assert fn("measured_files")(repo) == ["tool.py"]
    assert fn("measured_source")(repo) == ["tool"]


def test_measured_source_counts_tracked_and_untracked(repo):
    commit(repo, {"tracked/a.py": "x = 1\n"})
    write(repo, "untracked/b.py", "x = 1\n")
    assert fn("measured_source")(repo) == ["tracked", "untracked"]


def test_measured_source_without_python_is_empty(repo):
    write(repo, "README.md", "doc\n")
    write(repo, "tests/test_a.py", "x = 1\n")
    assert fn("measured_files")(repo) == []
    assert fn("measured_source")(repo) == []


def test_measured_source_with_root_modules_only(repo):
    write(repo, "one.py", "x = 1\n")
    write(repo, "two.py", "x = 1\n")
    assert fn("measured_source")(repo) == ["one", "two"]


# -- no git -----------------------------------------------------------------

@pytest.mark.parametrize("name", ["changed_lines", "measured_files",
                                  "measured_source"])
def test_not_a_git_repo_raises(tmp_path, name):
    write(tmp_path, "a.py", "x = 1\n")
    with pytest.raises(RuntimeError):
        fn(name)(tmp_path)


@pytest.mark.parametrize("name", ["changed_lines", "measured_files",
                                  "measured_source"])
def test_git_missing_raises(repo, monkeypatch, name):
    write(repo, "a.py", "x = 1\n")
    func = fn(name)
    monkeypatch.setenv("PATH", str(repo / "nowhere"))
    with pytest.raises(RuntimeError):
        func(repo)
