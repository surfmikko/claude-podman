"""agent-lint-python (part 3: code-quality-analyzer, --full only).

Assumed interface: with --full, the script copies the files it was given
(same relative paths) into a temp dir under <root>/.claude-data and runs
`<venv>/bin/analyze_code_quality <dir> --output <x>.csv` once (no
--config, no --type), then maps each csv row (Type,Name,Description,File,
Module/Class,Line Number,Severity) to {path, line, tool
"code-quality-analyzer", code=Name, message=Description}: "./" stripped
from File, severity ignored, rows for files not in the set dropped, empty
line -> an int. Dir, csv and sibling .txt are deleted afterwards. Non-zero
exit, timeout or missing csv: script exit 2; stderr noise with exit 0 is
ignored. Stub tool env: CQA_CSV (csv text), CQA_EXIT, CQA_SLEEP, CQA_NOCSV,
CQA_STDERR; it logs "CQA <args>", "DIR <path>" and "FILE ./<rel>" lines.
"""
import csv
import io
import subprocess
from pathlib import Path

import pytest

from test_agent_lint_python import SRC, Repo, findings
from test_agent_lint_python_tools import (
    STUB_PYTHON, install_python, of, real_python)

HEADER = ["Type", "Name", "Description", "File", "Module/Class",
          "Line Number", "Severity"]
TOOL = "code-quality-analyzer"

STUB_CQA = r"""#!/bin/sh
echo "CQA $*" >> "$STUB_LOG"
dir=$1; out=""
while [ $# -gt 0 ]; do [ "$1" = "--output" ] && out=$2; shift; done
echo "DIR $dir" >> "$STUB_LOG"
echo "OUT $out" >> "$STUB_LOG"
echo "CWD $(pwd -P)" >> "$STUB_LOG"
(cd "$dir" && find . -type f | sort | sed 's/^/FILE /') >> "$STUB_LOG"
[ -z "$CQA_STDERR" ] || printf '%s\n' "$CQA_STDERR" >&2
[ -z "$CQA_SLEEP" ] || sleep "$CQA_SLEEP"
if [ -z "$CQA_NOCSV" ]; then
  printf '%s\n' "$CQA_CSV" > "$out"
  printf 'report\n' > "${out%.csv}.txt"
fi
exit "${CQA_EXIT:-0}"
"""


def csv_text(*rows: tuple) -> str:
    """A csv report: the header row, then `rows`."""
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow(HEADER)
    writer.writerows(rows)
    return buf.getvalue()


@pytest.fixture(name="cqa")
def cqa_fixture(tmp_path: Path) -> Repo:
    """A repo whose venv has the stub python and the stub analyzer."""
    if not (SRC / "agent-lint-python").exists():
        pytest.fail("agent-lint-python does not exist yet")
    repo = Repo(tmp_path)
    install_python(repo, STUB_PYTHON)
    repo.installer.write_text(
        repo.installer.read_text()
        + "cat > .claude-data/opt/venv/bin/analyze_code_quality <<'EOF'\n"
        + STUB_CQA + "EOF\n"
        "chmod +x .claude-data/opt/venv/bin/analyze_code_quality\n")
    return repo


def cqa_lines(repo: Repo, prefix: str) -> list:
    """Stub log lines starting with `prefix`, prefix removed."""
    if not repo.stub_log.exists():
        return []
    return [ln[len(prefix) + 1:] for ln in repo.stub_log.read_text()
            .splitlines() if ln.startswith(prefix + " ")]


def one_run_paths(repo: Repo) -> tuple:
    """Dir, csv path and arguments of the one analyzer run."""
    runs = cqa_lines(repo, "CQA")
    assert len(runs) == 1, f"expected one tool run, got {len(runs)}"
    args = runs[0]
    return (Path(cqa_lines(repo, "DIR")[0]),
            Path(cqa_lines(repo, "OUT")[0]), args)


def row(name="Long Method", desc="too long", file="./a.py", line="3",
        **cols: str) -> tuple:
    """One csv data row; `cols` may set the severity (`sev`) and `typ`."""
    return (cols.get("typ", "Code"), name, desc, file, "mod.func", line,
            cols.get("sev", "High"))


def test_tool_runs_outside_the_repo_root(cqa):
    """The tool writes code_analysis.log to its cwd: not the repo root."""
    cqa.write("a.py")
    findings(cqa.run("a.py", "--full", CQA_CSV=csv_text()))
    cwd = Path(cqa_lines(cqa, "CWD")[0])
    assert cwd == (cqa.root / ".claude-data" / "var" / "cache").resolve()


# -- mode ------------------------------------------------------------------

def test_not_run_without_full(cqa):
    """Not run without full."""
    cqa.write("a.py")
    found = findings(cqa.run("a.py", CQA_CSV=csv_text(row())))
    assert of(found, TOOL) == []
    assert cqa_lines(cqa, "CQA") == []


def test_full_runs_tool_once_on_a_dir_without_config(cqa):
    """Full runs tool once on a dir without config."""
    cqa.write("a.py")
    cqa.write("pkg/b.py")
    findings(cqa.run("a.py", "pkg/b.py", "--full", CQA_CSV=csv_text()))
    tmp, out, args = one_run_paths(cqa)
    assert args.split()[0] == str(tmp)
    assert out.suffix == ".csv"
    assert "--config" not in args
    assert cqa.root / ".claude-data" in tmp.parents


def test_temp_dir_is_not_a_direct_child_of_claude_data(cqa):
    """Temp dir is not a direct child of claude data."""
    # assumed: .claude-data/var/cache/ (or opt/), never the top level
    cqa.write("a.py")
    findings(cqa.run("a.py", "--full", CQA_CSV=csv_text()))
    tmp, _, _ = one_run_paths(cqa)
    data = cqa.root / ".claude-data"
    assert tmp.parent != data
    assert tmp.parent in (data / "var" / "cache", data / "opt")


def test_only_given_files_are_copied(cqa):
    """Only given files are copied."""
    for name in ("a.py", "pkg/b.py", "ignored/c.py", "repos/x/d.py"):
        cqa.write(name)
    findings(cqa.run("a.py", "pkg/b.py", "--full", CQA_CSV=csv_text()))
    assert cqa_lines(cqa, "FILE") == ["./a.py", "./pkg/b.py"]


# -- mapping ---------------------------------------------------------------

def test_rows_mapped_to_findings(cqa):
    """Rows mapped to findings."""
    cqa.write("a.py")
    cqa.write("pkg/b.py")
    text = csv_text(
        row("Too Many Branches", "has, 12 branches", "./a.py", "7",
            sev="high"),
        row("Potential Improper API Usage", "bad api", "./pkg/b.py", "9",
            sev="", typ="Architectural"),
        row("God Object", "huge", "./a.py", "1",
            sev="MEDIUM", typ="Structural"))
    found = of(findings(cqa.run("a.py", "pkg/b.py", "--full", CQA_CSV=text)),
               TOOL)
    assert sorted((f["path"], f["line"], f["code"]) for f in found) == [
        ("a.py", 1, "God Object"), ("a.py", 7, "Too Many Branches"),
        ("pkg/b.py", 9, "Potential Improper API Usage")]
    by_code = {f["code"]: f for f in found}
    assert "has, 12 branches" in by_code["Too Many Branches"]["message"]


def test_empty_line_number_is_still_reported_with_int_line(cqa):
    """Empty line number is still reported with int line."""
    cqa.write("a.py")
    found = of(findings(cqa.run("a.py", "--full",
                                CQA_CSV=csv_text(row(line="")))), TOOL)
    assert len(found) == 1
    assert isinstance(found[0]["line"], int) and found[0]["line"] >= 0


def test_non_numeric_line_number_is_reported_as_line_0(cqa):
    """Non numeric line number is reported as line 0."""
    cqa.write("a.py")
    res = cqa.run("a.py", "--full", CQA_CSV=csv_text(row(line="n/a")))
    found = of(findings(res), TOOL)
    assert res.returncode != 1 and len(found) == 1
    assert not found[0]["line"]


def test_rows_for_files_outside_the_set_are_dropped(cqa):
    """Rows for files outside the set are dropped."""
    cqa.write("a.py")
    text = csv_text(row(file="./a.py"), row(file="./ignored/c.py"),
                    row(file="./repos/x/d.py"), row(file="./missing.py"))
    found = of(findings(cqa.run("a.py", "--full", CQA_CSV=text)), TOOL)
    assert [f["path"] for f in found] == ["a.py"]


def test_header_only_csv_is_no_findings(cqa):
    """Header only csv is no findings."""
    cqa.write("a.py")
    proc = cqa.run("a.py", "--full", CQA_CSV=csv_text())
    assert of(findings(proc), TOOL) == []


def test_stderr_errors_with_exit_0_are_ignored(cqa):
    """Stderr errors with exit 0 are ignored."""
    cqa.write("a.py")
    proc = cqa.run("a.py", "--full", CQA_CSV=csv_text(row()),
                   CQA_STDERR="ERROR: Failed to parse bad.py: invalid syntax")
    assert len(of(findings(proc), TOOL)) == 1
    assert "invalid syntax" not in proc.stdout


# -- failures --------------------------------------------------------------

def test_nonzero_exit_is_tooling_failure(cqa):
    """Nonzero exit is tooling failure."""
    cqa.write("a.py")
    proc = cqa.run("a.py", "--full", CQA_CSV=csv_text(row()), CQA_EXIT="2")
    assert proc.returncode == 2


def test_timeout_is_tooling_failure(cqa):
    """Timeout is tooling failure."""
    cqa.write("a.py")
    proc = cqa.run("a.py", "--full", CQA_CSV=csv_text(), CQA_SLEEP="30",
                   AGENT_TEST_TIMEOUT="1")
    assert proc.returncode == 2


def test_missing_csv_is_tooling_failure(cqa):
    """Missing csv is tooling failure."""
    cqa.write("a.py")
    assert cqa.run("a.py", "--full", CQA_NOCSV="1").returncode == 2


# -- cleanup ---------------------------------------------------------------

def leftovers(repo: Repo) -> list:
    """Temp dir, csv and txt of the analyzer run still on disk."""
    tmp, out, _ = one_run_paths(repo)
    return [p for p in (tmp, out, out.with_suffix(".txt")) if p.exists()]


def test_temp_dir_csv_and_txt_deleted_after_success(cqa):
    """Temp dir csv and txt deleted after success."""
    cqa.write("a.py")
    findings(cqa.run("a.py", "--full", CQA_CSV=csv_text(row())))
    assert leftovers(cqa) == []


@pytest.mark.parametrize("env", [
    {"CQA_EXIT": "2", "CQA_CSV": csv_text()},
    {"CQA_NOCSV": "1"},
])
def test_temp_files_deleted_after_failure(cqa, env):
    """Temp files deleted after failure."""
    cqa.write("a.py")
    assert cqa.run("a.py", "--full", **env).returncode == 2
    assert leftovers(cqa) == []


# -- real tool -------------------------------------------------------------

def test_real_tool_reports_findings_with_mapped_fields(tmp_path):
    """Real tool reports findings with mapped fields."""
    if not (SRC / "agent-lint-python").exists():
        pytest.fail("agent-lint-python does not exist yet")
    python = real_python()
    probe = subprocess.run(
        [python or "false", "-c", "import code_quality_analyzer"],
        capture_output=True, check=False)
    exe = Path(python).parent / "analyze_code_quality" if python else None
    if probe.returncode or not exe or not exe.exists():
        pytest.skip("code-quality-analyzer not installed: host check")
    repo = Repo(tmp_path)
    install_python(repo, f'#!/bin/sh\nexec "{python}" "$@"\n')
    repo.installer.write_text(
        repo.installer.read_text()
        + "mkdir -p .claude-data/opt/venv/bin\n"
        + f"ln -sf '{exe}' .claude-data/opt/venv/bin/analyze_code_quality\n")
    branches = "".join(f"    if x == {i}:\n        return {i}\n"
                       for i in range(40))
    repo.write("a.py", "def f(x):\n" + branches + "    return 0\n")
    found = of(findings(repo.run("a.py", "--full",
                                 AGENT_TEST_TIMEOUT="120")), TOOL)
    assert found, "expected at least one smell for a 40-branch function"
    assert all(f["path"] == "a.py" and f["code"] and isinstance(f["line"], int)
               for f in found)
