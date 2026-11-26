"""Python coverage of `agent-test --full` (issue/test-split.md, task 5).

Same harness as test_agent_test.py: the stub venv Python answers
`-m coverage run|combine|json|report`. `run` exits like the tests would
(STUB_PYTEST_EXIT, after STUB_SLEEP) and touches "$COVERAGE_FILE.stub";
`report` prints a table; `json` copies the canned file named by
STUB_COV_JSON to the `-o` file (or the rcfile's `output`). STUB_COV_FAIL=
<sub> makes that subcommand exit 3.

The canned JSON has coverage's own `coverage json` shape, paths relative
to the repo root:

    {"files": {"pkg/mod.py": {"executed_lines": [1, 2],
                              "missing_lines": [3, 4]}},
     "totals": {"percent_covered": 87.4,
                "percent_covered_display": "87"}}

Repos are real git repos (the tool reads `git diff HEAD`): files are
committed, then changed, and the canned `missing_lines` say which lines
the "tests" did not execute. Assumed, not in the spec: the cap line says
"N more" (e.g. "2 more files").
"""
import json
import re
import shutil
import subprocess
from pathlib import Path
from typing import Optional

import pytest

from test_agent_test import (  # noqa: F401  (repo is a fixture)
    Repo, git_commit, python_repo, repo,
)

FIVE = "".join(f"x{i} = {i}\n" for i in range(1, 6))
CHANGED = "".join(f"x{i} = {i * 10}\n" for i in range(1, 6))
COV_DIR = ".claude-data/var/coverage"


def canned(repo: Repo, missing: dict, percent: float = 87.4) -> None:
    """Make the stub `coverage json` report `missing` lines per file."""
    data = {
        "files": {p: {"executed_lines": [], "missing_lines": m}
                  for p, m in missing.items()},
        "totals": {"percent_covered": percent,
                   "percent_covered_display": str(round(percent))},
    }
    path = repo.log.parent / "canned.json"
    path.write_text(json.dumps(data))
    repo.env_extra["STUB_COV_JSON"] = str(path)


def committed(repo: Repo, files: Optional[dict] = None) -> Repo:
    """Python repo with pkg/mod.py (five statements) committed."""
    python_repo(repo)
    repo.write("pkg/mod.py", FIVE)
    for rel, text in (files or {}).items():
        repo.write(rel, text)
    git_commit(repo)
    return repo


def cov_calls(repo: Repo) -> list:
    return [c for c in repo.calls("venv-python") if " -m coverage " in c]


def lines_of(r) -> list:
    return r.stdout.splitlines()


# -- gate ------------------------------------------------------------------

def test_uncovered_changed_line_fails(repo: Repo) -> None:
    committed(repo).write("pkg/mod.py", FIVE.replace("x3 = 3", "x3 = 33"))
    canned(repo, {"pkg/mod.py": [3]})
    r = repo.run("--full")
    assert r.returncode == 1, r.stdout
    out = lines_of(r)
    assert "agent-test: UNCOVERED CHANGED LINES (full)" in out[0]
    assert "coverage: 87% total (not gated)" in out
    assert "pkg/mod.py: 3" in out
    assert "Write tests that execute these lines." in out
    assert out[-1].startswith("log: .claude-data/var/log/agent-test-")


def test_covered_changed_line_passes(repo: Repo) -> None:
    committed(repo).write("pkg/mod.py", FIVE.replace("x3 = 3", "x3 = 33"))
    canned(repo, {"pkg/mod.py": [1, 5]})  # uncovered, but not changed
    r = repo.run("--full")
    assert r.returncode == 0, r.stdout
    out = lines_of(r)
    assert out[0] == "agent-test: PASSED (full)"
    assert "coverage: 87% total (not gated)" in out
    assert "Write tests that execute these lines." not in out
    assert not any(ln.startswith("pkg/mod.py") for ln in out)
    assert out[-1].startswith("log: .claude-data/var/log/agent-test-")


@pytest.mark.parametrize("percent", [0, 100])
def test_total_percentage_never_gates(repo: Repo, percent: int) -> None:
    changed = percent == 100  # 100% total with an uncovered changed line
    committed(repo).write("pkg/mod.py", FIVE.replace("x3 = 3", "x3 = 33"))
    canned(repo, {"pkg/mod.py": [3] if changed else [1]}, percent)
    r = repo.run("--full")
    assert r.returncode == (1 if changed else 0), r.stdout
    assert f"coverage: {percent}% total (not gated)" in r.stdout


def test_changed_non_statement_is_not_gated(repo: Repo) -> None:
    committed(repo, {"pkg/c.py": '"""doc"""\n# comment\nx = 1\n'})
    repo.write("pkg/c.py", '"""doc 2"""\n# comment 2\nx = 1\n')
    canned(repo, {"pkg/c.py": []})  # coverage reports no statement missing
    assert repo.run("--full").returncode == 0


def test_untracked_file_has_every_line_changed(repo: Repo) -> None:
    committed(repo).write("pkg/new.py", FIVE)
    canned(repo, {"pkg/new.py": [2, 3, 5]})
    r = repo.run("--full")
    assert r.returncode == 1
    assert "pkg/new.py: 2-3, 5" in r.stdout


def test_staged_change_counts(repo: Repo) -> None:
    committed(repo).write("pkg/mod.py", FIVE.replace("x2 = 2", "x2 = 22"))
    subprocess.run(["git", "add", "pkg/mod.py"], cwd=repo.root, check=True)
    canned(repo, {"pkg/mod.py": [2]})
    assert repo.run("--full").returncode == 1


def test_tests_and_repos_are_never_gated(repo: Repo) -> None:
    committed(repo, {"repos/dep/d.py": "a = 1\n"})
    repo.write("tests/test_x.py", "def test_x():\n    pass\n")
    repo.write("repos/dep/d.py", "a = 2\n")
    canned(repo, {"tests/test_x.py": [1, 2], "repos/dep/d.py": [1]})
    r = repo.run("--full")
    assert r.returncode == 0, r.stdout
    assert "test_x.py" not in r.stdout and "d.py" not in r.stdout


# -- output ----------------------------------------------------------------

def test_ranges_merged_and_files_sorted(repo: Repo) -> None:
    ten = "".join(f"v{i} = {i}\n" for i in range(1, 12))
    committed(repo, {"b/two.py": ten, "a/one.py": ten})
    new = "".join(f"v{i} = {i}\n" if i in (1, 5, 6) else f"v{i} = 0\n"
                 for i in range(1, 12))
    repo.write("b/two.py", new)
    repo.write("a/one.py", new)
    # Line 5 is unchanged-and-uncovered next to changed lines: not listed.
    missing = [2, 3, 4, 5, 7, 9, 10, 11]
    canned(repo, {"b/two.py": missing, "a/one.py": missing})
    r = repo.run("--full")
    assert r.returncode == 1
    out = lines_of(r)
    # Changed lines: 2-4, 7-11; line 5 and 6 are unchanged.
    assert "a/one.py: 2-4, 7, 9-11" in out
    assert "b/two.py: 2-4, 7, 9-11" in out
    assert out.index("a/one.py: 2-4, 7, 9-11") < out.index(
        "b/two.py: 2-4, 7, 9-11")  # canned in the other order


def test_at_most_30_files_listed_rest_counted_and_logged(repo: Repo) -> None:
    names = [f"pkg/f{i:02d}.py" for i in range(1, 33)]
    committed(repo, {n: "a = 1\n" for n in names})
    for n in names:
        repo.write(n, "a = 2\n")
    canned(repo, {n: [1] for n in reversed(names)})
    r = repo.run("--full")
    assert r.returncode == 1
    listed = [ln for ln in lines_of(r) if re.match(r"pkg/f\d\d\.py: ", ln)]
    assert [ln.split(":")[0] for ln in listed] == names[:30]
    assert re.search(r"\b2 more\b", r.stdout), r.stdout
    log = next((repo.root / ".claude-data/var/log").glob("agent-test-*"))
    assert "pkg/f32.py" in log.read_text()


def test_every_line_cut_to_200_chars(repo: Repo) -> None:
    long = "d" * 120 + "/" + "m" * 120 + ".py"
    committed(repo, {long: "a = 1\n"}).write(long, "a = 2\n")
    canned(repo, {long: [1]})
    r = repo.run("--full")
    assert r.returncode == 1
    assert all(len(ln) <= 200 for ln in lines_of(r))
    cut = [ln for ln in lines_of(r) if ln.startswith("d" * 20)]
    assert len(cut) == 1 and cut[0].endswith("…")


def test_no_coverage_table_in_output_but_in_log(repo: Repo) -> None:
    committed(repo)
    r = repo.run("--full")
    assert r.returncode == 0
    assert "Stmts" not in r.stdout and "TOTAL" not in r.stdout
    log = next((repo.root / ".claude-data/var/log").glob("agent-test-*"))
    assert "TOTAL 10 1 90%" in log.read_text()


# -- commands, config and data location ------------------------------------

def test_coverage_command_sequence_and_args(repo: Repo) -> None:
    committed(repo)
    assert repo.run("--full", "-k", "foo").returncode == 0
    cov = cov_calls(repo)
    assert [c.split()[3] for c in cov] == ["run", "combine", "json", "report"]
    rc = re.search(r"--rcfile=(\S+)", cov[0])[1]
    assert cov[0] == (f"venv-python -m coverage run --rcfile={rc} "
                      "-m pytest -svvv tests -k foo")
    assert all(f"--rcfile={rc}" in c for c in cov)
    assert "-m" in cov[3].split()  # report -m
    assert repo.calls("pytest") == []


def test_data_only_under_var_coverage_and_no_rc_in_repo(repo: Repo) -> None:
    committed(repo)
    before = {p for p in repo.root.rglob("*")
              if ".claude-data" not in p.parts and ".git" not in p.parts}
    assert repo.run("--full").returncode == 0
    after = {p for p in repo.root.rglob("*")
             if ".claude-data" not in p.parts and ".git" not in p.parts}
    assert after == before  # no .coveragerc, .coverage*, coverage.json
    (run_dir,) = (repo.root / COV_DIR).iterdir()
    assert re.fullmatch(r"\d{8}-\d{6}-\d+", run_dir.name)
    names = {p.name for p in run_dir.iterdir()}
    assert any("rc" in n for n in names)  # generated rcfile
    assert any(n.endswith(".stub") for n in names)  # data file
    assert any(n.endswith(".json") for n in names)


def test_rcfile_is_fixed_line_coverage(repo: Repo) -> None:
    committed(repo, {"top.py": "a = 1\n"})
    assert repo.run("--full").returncode == 0
    rc = re.search(r"--rcfile=(\S+)", cov_calls(repo)[0])[1]
    assert Path(rc).parent.parent == repo.root / COV_DIR
    text = Path(rc).read_text()
    assert re.search(r"^parallel\s*=\s*true", text, re.M | re.I)
    assert re.search(r"^patch\s*=\s*subprocess", text, re.M)
    assert not re.search(r"^branch\s*=\s*true", text, re.M | re.I)
    assert re.search(r"^exclude_lines\s*=\s*$", text, re.M)  # emptied
    assert "pragma" not in text
    source = re.search(r"^source\s*=((?:.*\n(?:[ \t]+.*\n?)*))", text, re.M)
    assert set(source[1].split()) >= {"pkg", "top"}  # dir and root module
    assert "tests" not in source[1].split()


def test_coverage_env_passed_to_tests(repo: Repo) -> None:
    committed(repo)
    assert repo.run("--full").returncode == 0
    rc = re.search(r"--rcfile=(\S+)", cov_calls(repo)[0])[1]
    (env,) = [c for c in repo.calls("cov-env") if c.startswith("cov-env run")]
    assert f"START={rc}" in env
    assert f"FILE={repo.root}/{COV_DIR}/" in env


def test_project_coverage_config_ignored(repo: Repo) -> None:
    committed(repo)
    config = {
        ".coveragerc": "[run]\nbranch = True\n",
        "setup.cfg": "[coverage:run]\nbranch = True\n",
        "tox.ini": "[coverage:run]\nbranch = True\n",
    }
    for rel, text in config.items():
        repo.write(rel, text)
    repo.write("pyproject.toml",
               "[project]\nname='x'\n[tool.coverage.run]\nbranch = true\n")
    assert repo.run("--full").returncode == 0
    rc = re.search(r"--rcfile=(\S+)", cov_calls(repo)[0])[1]
    assert Path(rc).is_relative_to(repo.root / COV_DIR)
    assert "branch = true" not in Path(rc).read_text().lower()
    for rel, text in config.items():  # and left untouched
        assert (repo.root / rel).read_text() == text


def test_old_coverage_folders_pruned(repo: Repo) -> None:
    import os
    import time
    committed(repo)
    old = repo.write(f"{COV_DIR}/old/data", "x")
    stale = time.time() - 2 * 86400
    os.utime(old.parent, (stale, stale))
    assert repo.run("--full").returncode == 0
    assert not old.parent.exists()


# -- other modes and failures ----------------------------------------------

def test_default_mode_runs_no_coverage(repo: Repo) -> None:
    committed(repo).write("pkg/mod.py", FIVE.replace("x3 = 3", "x3 = 33"))
    canned(repo, {"pkg/mod.py": [3]})
    r = repo.run()
    assert r.returncode == 0, r.stdout
    assert cov_calls(repo) == []
    assert not (repo.root / COV_DIR).exists()
    assert "coverage:" not in r.stdout and "PASSED (full)" not in r.stdout
    assert repo.calls("pytest") == ["pytest -svvv --sw tests"]


@pytest.mark.parametrize("sub", ["combine", "json", "report"])
def test_coverage_failure_is_exit_2(repo: Repo, sub: str) -> None:
    committed(repo)
    r = repo.run("--full", STUB_COV_FAIL=sub)
    assert r.returncode == 2, r.stdout
    assert "TOOLING FAILED" in r.stdout
    assert "Do not retry" in r.stdout
    assert "PASSED" not in r.stdout


def test_git_failure_is_exit_2(repo: Repo) -> None:
    committed(repo)
    subprocess.run(["rm", "-rf", ".git"], cwd=repo.root, check=True)
    r = repo.run("--full")
    assert r.returncode == 2, r.stdout
    assert "TOOLING FAILED" in r.stdout


def test_test_failure_skips_coverage(repo: Repo) -> None:
    committed(repo).write("pkg/mod.py", FIVE.replace("x3 = 3", "x3 = 33"))
    canned(repo, {"pkg/mod.py": [3]})
    r = repo.run("--full", STUB_PYTEST_EXIT="1")
    assert r.returncode == 1, r.stdout
    assert "FAILED" in r.stdout and "UNCOVERED" not in r.stdout
    assert "coverage:" not in r.stdout
    assert [c.split()[3] for c in cov_calls(repo)] == ["run"]


def test_test_timeout_skips_coverage(repo: Repo) -> None:
    committed(repo)
    r = repo.run("--full", STUB_SLEEP="5", AGENT_TEST_TIMEOUT="1")
    assert r.returncode == 1, r.stdout
    assert "timed out" in r.stdout
    assert "coverage:" not in r.stdout
    assert [c.split()[3] for c in cov_calls(repo)] == ["run"]


# -- review findings (issue/test-split-5-reviewer.md) ------------------------

def failing_git_diff(repo: Repo) -> None:
    """A git shim on PATH: everything works except `git diff` (exit 128)."""
    shim = repo.bindir / "git"
    real = shutil.which("git")
    shim.write_text(
        '#!/bin/sh\n'
        'for a; do [ "$a" != diff ] || { echo "fatal: diff broke" >&2;'
        ' exit 128; }; done\n'
        f'exec {real} "$@"\n')
    shim.chmod(0o755)


def test_git_failure_after_tests_is_clean_exit_2(repo: Repo) -> None:
    committed(repo).write("pkg/mod.py", FIVE.replace("x3 = 3", "x3 = 33"))
    failing_git_diff(repo)
    r = repo.run("--full")
    assert r.returncode == 2, r.stdout
    assert "TOOLING FAILED" in r.stdout
    assert "Do not retry" in r.stdout
    assert "PASSED" not in r.stdout
    # The last command's output (coverage's table) is not shown as the cause,
    # and neither is anything from provisioning.
    assert "pkg/mod.py" not in r.stdout.replace("agent-test: ", "")
    for noise in ("Name Stmts", "TOTAL", "Stmts", "venv", "pip"):
        assert noise not in r.stdout, r.stdout
    assert "diff" in r.stdout  # the git error itself is reported


def test_no_measured_source_skips_coverage(repo: Repo) -> None:
    # Chosen behavior: with no tracked .py outside tests/ and repos/, the
    # tests still run but no coverage is measured (an empty `source` would
    # measure every non-stdlib file); a clear line says so, exit 0.
    python_repo(repo)
    repo.write("repos/dep/d.py", "a = 1\n")
    git_commit(repo)
    r = repo.run("--full")
    assert r.returncode == 0, r.stdout
    assert cov_calls(repo) == []
    assert len(repo.calls("pytest")) == 1
    assert "agent-test: PASSED (full)" in r.stdout
    assert "coverage: no measured source" in r.stdout
    assert "% total" not in r.stdout


def test_no_measured_source_still_reports_test_failure(repo: Repo) -> None:
    python_repo(repo)
    git_commit(repo)
    r = repo.run("--full", STUB_PYTEST_EXIT="1")
    assert r.returncode == 1, r.stdout
    assert "FAILED" in r.stdout
