"""agent-lint-python (part 2: radon, bandit, pylint, vulture).

Assumed interface (extends test_agent_lint_python.py; script not yet
extended): each tool runs as `<venv>/bin/python -m <tool> ... FILE...`
(radon `cc -j`, `bandit -f json`, `pylint --output-format=json`,
`vulture`); radon, bandit, pylint run in both modes, vulture only with
--full, as one unchunked call. Findings are mapped to {path, line, tool,
code, message} with tool in radon|bandit|pylint|vulture; tool exit codes
1/16/3 (findings) are not failures. pylint gets `--rcfile=<shipped
file>`, vulture `--config <shipped file>` (or `--config=`), both with no
settings.

Stub tests: the venv python dispatches on `-m <tool>` and prints
STUB_RADON / STUB_BANDIT / STUB_PYLINT / STUB_VULTURE (exit codes 0/1/16/3
when non-empty). Semantic tests (B101, nosec, line length, vulture rules)
need the real tools: they use $AGENT_LINT_REAL_PYTHON or the sandbox venv
and are skipped when radon/bandit/pylint/vulture are not importable there.
"""
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from test_agent_lint_python import CQA_INSTALL, INSTALLER, PATH, SRC, Repo, findings

STUB_PYTHON = r"""#!/bin/sh
echo "CALL $*" >> "$STUB_LOG"
echo "PYTHONPATH=$PYTHONPATH" >> "$STUB_LOG"
[ "$1" = "-m" ] || exit 0
case "$2" in
  radon) out="$STUB_RADON"; code=0 ;;
  bandit) out="$STUB_BANDIT"; code=1 ;;
  pylint) out="$STUB_PYLINT"; code=16 ;;
  vulture) out="$STUB_VULTURE"; code=3 ;;
  pyflakes) out=""; code=0 ;;
  *) exit 0 ;;
esac
[ -n "$out" ] || exit 0
printf '%s\n' "$out"
exit $code
"""

WRAPPER = '#!/bin/sh\nexec "%s" "$@"\n'
TOOLS = ("radon", "bandit", "pylint", "vulture")


def install_python(repo: Repo, body: str) -> None:
    """Make the stub installer create a venv python with `body`."""
    start = INSTALLER.index("cat > ")
    head = INSTALLER[:start]
    repo.installer.write_text(
        head + "cat > .claude-data/opt/venv/bin/python <<'EOF'\n" + body
        + "EOF\nchmod +x .claude-data/opt/venv/bin/python\n" + CQA_INSTALL)


@pytest.fixture
def stub(tmp_path: Path) -> Repo:
    if not (SRC / "agent-lint-python").exists():
        pytest.fail("agent-lint-python does not exist yet")
    repo = Repo(tmp_path)
    install_python(repo, STUB_PYTHON)
    return repo


def real_python() -> str:
    cands = [os.environ.get("AGENT_LINT_REAL_PYTHON"),
             str(SRC.parents[3] / ".claude-data/opt/venv/bin/python"),
             sys.executable]
    for cand in filter(None, cands):
        try:
            probe = subprocess.run(
                [cand, "-c", "import " + ",".join(TOOLS)],
                capture_output=True)
        except OSError:  # candidate missing (e.g. sandbox venv on the host)
            continue
        if probe.returncode == 0:
            return cand
    return ""


@pytest.fixture
def real(tmp_path: Path) -> Repo:
    if not (SRC / "agent-lint-python").exists():
        pytest.fail("agent-lint-python does not exist yet")
    python = real_python()
    if not python:
        pytest.skip("radon/bandit/pylint/vulture not installed: host check")
    repo = Repo(tmp_path)
    install_python(repo, WRAPPER % python)
    return repo


def of(found: list, tool: str) -> list:
    return [f for f in found if f["tool"] == tool]


def modules(repo: Repo) -> list:
    return [c[1] for c in repo.all_calls() if c[0] == "-m"]


def args_of(repo: Repo, module: str) -> list:
    return [c for c in repo.all_calls() if c[:2] == ["-m", module]]


# -- findings mapped (stub output) -------------------------------------------

def test_radon_reports_only_complexity_over_10(stub):
    stub.write("a.py")
    out = json.dumps({"a.py": [
        {"type": "function", "name": "ten", "lineno": 1, "col_offset": 0,
         "complexity": 10, "rank": "B"},
        {"type": "function", "name": "eleven", "lineno": 7, "col_offset": 0,
         "complexity": 11, "rank": "C"}]})
    found = of(findings(stub.run("a.py", STUB_RADON=out)), "radon")
    assert [f["line"] for f in found] == [7]
    assert found[0]["path"] == "a.py"
    assert "eleven" in found[0]["message"]
    assert "11" in found[0]["message"]


def test_radon_runs_with_cc_json(stub):
    stub.write("a.py")
    findings(stub.run("a.py"))
    (call,) = args_of(stub, "radon")
    assert call[2] == "cc" and "-j" in call and "a.py" in call


def test_bandit_medium_and_high_mapped_low_dropped(stub):
    stub.write("a.py")
    res = [{"filename": "a.py", "line_number": n, "issue_severity": sev,
            "issue_confidence": conf, "test_id": tid, "issue_text": text}
           for n, sev, conf, tid, text in [
               (2, "MEDIUM", "LOW", "B108", "temp file"),
               (3, "HIGH", "HIGH", "B602", "shell true"),
               (4, "LOW", "HIGH", "B404", "import subprocess")]]
    out = json.dumps({"results": res, "errors": []})
    found = of(findings(stub.run("a.py", STUB_BANDIT=out)), "bandit")
    assert sorted((f["line"], f["code"]) for f in found) == [
        (2, "B108"), (3, "B602")]
    assert all(f["path"] == "a.py" for f in found)


def test_bandit_b101_is_not_reported(stub):
    stub.write("a.py")
    res = [{"filename": "a.py", "line_number": 2, "issue_severity": "HIGH",
            "issue_confidence": "HIGH", "test_id": "B101",
            "issue_text": "assert used"}]
    out = json.dumps({"results": res})
    assert not of(findings(stub.run("a.py", STUB_BANDIT=out)), "bandit")


def test_bandit_runs_json_and_skips_b101_and_ignores_config(stub):
    stub.write("a.py")
    stub.write(".bandit", "[bandit]\nskips: B602\n")
    stub.write("pyproject.toml", "[tool.bandit]\nskips = ['B602']\n")
    findings(stub.run("a.py"))
    (call,) = args_of(stub, "bandit")
    assert "json" in call
    skipped = " ".join(call)
    assert "B101" in skipped or "-s" in call  # skip or script-side filter
    assert not [a for a in call if "toml" in a or a == ".bandit"
                or a in ("-c", "--configfile", "--ini")]


def test_pylint_findings_mapped(stub):
    stub.write("a.py")
    out = json.dumps([{"type": "convention", "path": "a.py", "line": 3,
                       "column": 0, "symbol": "line-too-long",
                       "message-id": "C0301",
                       "message": "Line too long (81/80)"}])
    found = of(findings(stub.run("a.py", STUB_PYLINT=out)), "pylint")
    assert [f["line"] for f in found] == [3]
    assert found[0]["path"] == "a.py"
    assert found[0]["code"] in ("C0301", "line-too-long")
    assert "Line too long" in found[0]["message"]


def test_pylint_flags_enable_all_80_cols_no_import_errors(stub):
    stub.write("a.py")
    findings(stub.run("a.py"))
    (call,) = args_of(stub, "pylint")
    assert "--output-format=json" in call or "json" in call
    assert "--enable=all" in call
    assert "--max-line-length=80" in call
    disabled = " ".join(a for a in call if a.startswith("--disable"))
    for code in ("E0401", "E0402", "E0611"):
        assert code in disabled


@pytest.mark.parametrize("tool,flag", [("pylint", "--rcfile"),
                                       ("vulture", "--config")])
def test_config_file_is_shipped_and_empty_not_the_projects(stub, tool, flag):
    stub.write("a.py")
    stub.write("pylintrc", "[MASTER]\ndisable=all\n")
    stub.write("setup.cfg", "[pylint]\ndisable=all\n")
    stub.write("tox.ini", "[pylint]\ndisable=all\n")
    stub.write("pyproject.toml", "[tool.vulture]\nignore_names=['x']\n")
    findings(stub.run("a.py", "--full"))
    (call,) = args_of(stub, tool)
    given = [a.split("=", 1)[1] if a.startswith(flag + "=")
             else call[call.index(a) + 1] for a in call
             if a == flag or a.startswith(flag + "=")]
    assert len(given) == 1
    path = Path(given[0])
    if not path.is_absolute():
        path = stub.root / path
    assert path.parent != stub.root
    if path.exists():
        lines = [ln.strip() for ln in path.read_text().splitlines()]
        assert not [ln for ln in lines if ln and ln[0] not in "#;"]


def test_vulture_findings_mapped_and_exit_3_is_not_failure(stub):
    stub.write("a.py")
    stub.write("b.py")
    out = ("a.py:3: unused variable '_x' (60% confidence)\n"
           "b.py:9: unused import 'os' (90% confidence)")
    proc = stub.run("a.py", "b.py", "--full", STUB_VULTURE=out)
    found = of(findings(proc), "vulture")
    assert sorted((f["path"], f["line"]) for f in found) == [
        ("a.py", 3), ("b.py", 9)]
    assert "_x" in [f for f in found if f["path"] == "a.py"][0]["message"]


def test_vulture_post_filter_keeps_private_60_drops_public_60(stub):
    stub.write("a.py")
    out = ("a.py:1: unused function 'public' (60% confidence)\n"
           "a.py:2: unused function '_private' (60% confidence)\n"
           "a.py:3: unused import 'os' (90% confidence)\n"
           "a.py:4: unused variable 'v' (61% confidence)")
    found = of(findings(stub.run("a.py", "--full", STUB_VULTURE=out)),
               "vulture")
    assert sorted(f["line"] for f in found) == [2, 3, 4]


# -- tool set per mode ---------------------------------------------------------

def test_fast_mode_runs_radon_bandit_pylint_but_not_vulture(stub):
    stub.write("a.py")
    findings(stub.run("a.py"))
    assert {"radon", "bandit", "pylint", "pyflakes"} <= set(modules(stub))
    assert "vulture" not in modules(stub)


def test_fast_mode_vulture_output_would_not_appear(stub):
    stub.write("a.py")
    out = "a.py:2: unused function '_p' (60% confidence)"
    assert not of(findings(stub.run("a.py", STUB_VULTURE=out)), "vulture")


def test_full_mode_runs_all_tools(stub):
    stub.write("a.py")
    findings(stub.run("a.py", "--full"))
    assert {"radon", "bandit", "pylint", "vulture"} <= set(modules(stub))


def test_vulture_is_one_unchunked_run_over_all_files(stub):
    names = [stub.write(f"d/{i:05d}_{'x' * 150}.py", "")
             for i in range(2000)]  # ~330 KB, over the chunk budget
    proc = stub.run(*names, "--full")
    assert proc.returncode == 0, proc.stdout[-300:] + proc.stderr[-300:]
    calls = args_of(stub, "vulture")
    assert len(calls) == 1
    assert set(names) <= set(calls[0])


def test_tool_failure_is_exit_2_not_findings(stub):
    stub.write("a.py")
    install_python(stub, STUB_PYTHON.replace("code=3", "code=2"))
    proc = stub.run("a.py", "--full",
                    STUB_VULTURE="Traceback: boom")
    assert proc.returncode == 2, proc.stdout + proc.stderr


# -- semantics with the real tools ---------------------------------------------

def test_real_bandit_skips_b101_reports_high_not_low_ignores_nosec(real):
    real.write("a.py",
               "import subprocess\n"            # B404 low
               "def f(cmd):\n"
               "    assert cmd\n"               # B101
               "    subprocess.call(cmd, shell=True)  # nosec\n")
    found = of(findings(real.run("a.py")), "bandit")
    assert [f["code"] for f in found] == ["B602"]
    assert found[0]["line"] == 4


def test_real_bandit_ignores_project_config(real):
    real.write("a.py", "import subprocess\n\n\n"
               "def f(cmd):\n    subprocess.call(cmd, shell=True)\n")
    real.write(".bandit", "[bandit]\nskips: B602\n")
    real.write("pyproject.toml", "[tool.bandit]\nskips = ['B602']\n")
    found = of(findings(real.run("a.py")), "bandit")
    assert [f["code"] for f in found] == ["B602"]


def branchy(name: str, ifs: int) -> str:
    body = "".join(f"    if x == {i}:\n        return {i}\n"
                   for i in range(ifs))
    return f"def {name}(x):\n{body}    return -1\n"


def test_real_radon_complexity_boundary(real):
    real.write("a.py", branchy("nine", 9) + "\n\n" + branchy("ten", 10))
    found = of(findings(real.run("a.py")), "radon")
    assert [f["line"] for f in found] == [23]  # complexity 10 ok, 11 not


def test_real_pylint_line_length_81_reported_80_not(real):
    real.write("a.py", '"""Doc."""\n'
               + "# " + "a" * 78 + "\n"       # 80 chars
               + "# " + "b" * 79 + "\n")      # 81 chars
    found = [f for f in of(findings(real.run("a.py")), "pylint")
             if f["code"] in ("C0301", "line-too-long")]
    assert [f["line"] for f in found] == [3]


def test_real_pylint_ignores_project_config_and_reports_disable_pragma(real):
    # pylint cannot ignore inline pragmas; with --enable=all the pragma
    # itself is reported, so a suppression comment is never silent.
    real.write("a.py", '"""Doc."""\n'
               "# " + "c" * 79 + "\n"
               "VALUE = 1  # pylint: disable=invalid-name\n")
    real.write("pylintrc", "[MESSAGES CONTROL]\ndisable=all\n"
               "[FORMAT]\nmax-line-length=200\n")
    real.write("setup.cfg", "[pylint.messages_control]\ndisable=all\n")
    found = of(findings(real.run("a.py")), "pylint")
    assert any(f["code"] in ("C0301", "line-too-long") for f in found)
    assert any(f["line"] == 3 and f["code"] in (
        "I0011", "locally-disabled", "I0021", "useless-suppression")
        for f in found), found


def test_real_pylint_import_errors_are_off(real):
    real.write("a.py", '"""Doc."""\nimport no_such_module_xyz\n'
               "from no_such_pkg_xyz import thing\n\n\nprint(thing)\n"
               "print(no_such_module_xyz)\n")
    codes = {f["code"] for f in of(findings(real.run("a.py")), "pylint")}
    assert not codes & {"E0401", "E0402", "E0611", "import-error",
                        "relative-beyond-top-level", "no-name-in-module"}


def vulture(real: Repo, files: dict) -> list:
    for name, text in files.items():
        real.write(name, text)
    return of(findings(real.run(*files, "--full")), "vulture")


def test_real_vulture_findings_in_every_given_file(real):
    found = vulture(real, {"a.py": "def _one():\n    pass\n",
                     "pkg/b.py": "def _two():\n    pass\n"})
    assert {f["path"] for f in found} == {"a.py", "pkg/b.py"}


def test_real_vulture_dunder_all_name_not_flagged(real):
    found = vulture(real, {
        "a.py": "__all__ = ['_exported']\n\ndef _exported():\n    pass\n"})
    assert not [f for f in found if "_exported" in f["message"]]


def test_real_vulture_private_flagged_public_not(real):
    found = vulture(real, {
        "a.py": "def _unused_private():\n    pass\n\n\n"
                "def unused_public():\n    pass\n"})
    msgs = " ".join(f["message"] for f in found)
    assert "_unused_private" in msgs
    assert "unused_public" not in msgs


def test_real_vulture_function_used_only_from_tests_not_flagged(real):
    found = vulture(real, {
        "pkg/mod.py": "def _helper():\n    pass\n\n\n"
                      "def _dead():\n    pass\n",
        "tests/test_mod.py": "from pkg.mod import _helper\n\n\n"
                             "def test_it():\n    _helper()\n"})
    msgs = " ".join(f["message"] for f in found)
    assert "_helper" not in msgs
    assert "_dead" in msgs


def test_real_large_repo_runs_well_under_timeout(real):
    names = []
    for i in range(300):
        body = '"""Module."""\n\n\n' + "".join(
            f"def func_{j}(value):\n    \"\"\"Doc.\"\"\"\n"
            f"    return value + {j}\n\n\n" for j in range(15))
        names.append(real.write(f"pkg{i % 10}/mod_{i}.py", body))
    start = time.time()
    proc = real.run(*names, "--full", AGENT_TEST_TIMEOUT="300")
    assert proc.returncode == 0, proc.stdout[-300:] + proc.stderr[-300:]
    assert time.time() - start < 150


# -- review round: lint-4-reviewer tasks 2, 3, 5, 6 ----------------------------

UNREACHABLE = ("a.py:3: unreachable code after 'return' (100% confidence)\n"
               "a.py:5: unsatisfiable 'if' condition (100% confidence)")


def test_vulture_unreachable_and_unsatisfiable_100_are_kept(stub):
    stub.write("a.py")
    found = of(findings(stub.run("a.py", "--full", STUB_VULTURE=UNREACHABLE)),
               "vulture")
    assert sorted((f["path"], f["line"]) for f in found) == [
        ("a.py", 3), ("a.py", 5)]
    assert all(f["code"] and f["message"] for f in found)


def test_real_vulture_reports_unreachable_and_unsatisfiable(real):
    found = vulture(real, {
        "a.py": "def f():\n    return 1\n    print(2)\n\n\n"
                "def g():\n    if False:\n        return 1\n    return 2\n"})
    assert {f["line"] for f in found} >= {3, 7}


def test_radon_project_config_is_not_read_stub(stub):
    stub.write("a.py")
    install_python(stub, STUB_PYTHON.replace(
        'echo "CALL', 'echo "RADON_CFG=$RADON_CFG" >> "$STUB_LOG"\necho "CALL'))
    stub.write("setup.cfg", "[radon]\nexclude=a.py\n")
    findings(stub.run("a.py"))
    cfgs = [ln.split("=", 1)[1] for ln in stub.stub_log.read_text()
            .splitlines() if ln.startswith("RADON_CFG=")]
    path = Path(cfgs[-1])
    if not path.is_absolute():
        path = stub.root / path
    assert cfgs[-1] and path.parent != stub.root
    lines = [ln.strip() for ln in path.read_text().splitlines()]
    assert not [ln for ln in lines if ln and ln[0] not in "#;"]


def test_real_radon_ignores_project_config(real):
    real.write("setup.cfg", "[radon]\nexclude=a.py\n")
    real.write("radon.cfg", "[radon]\nexclude=a.py\n")
    real.write("a.py", "def f(x):\n" + "".join(
        f"    if x == {i}:\n        return {i}\n" for i in range(11))
        + "    return 0\n")
    assert of(findings(real.run("a.py")), "radon")


def test_dash_leading_file_name_is_given_to_vulture_as_dot_slash(stub):
    stub.write("-x.py")
    proc = stub.run("-x.py", "--full")
    findings(proc)
    (call,) = args_of(stub, "vulture")
    assert "./-x.py" in call and "-x.py" not in call


NOISE = STUB_PYTHON.replace(
    'printf', 'echo "WARNING: noise {not json}" >&2\nprintf')


@pytest.mark.parametrize("tool,var,out,code", [
    ("radon", "STUB_RADON", json.dumps({"a.py": [
        {"type": "function", "name": "big", "lineno": 4, "col_offset": 0,
         "complexity": 12, "rank": "C"}]}), 4),
    ("bandit", "STUB_BANDIT", json.dumps({"results": [
        {"filename": "a.py", "line_number": 6, "issue_severity": "HIGH",
         "issue_confidence": "HIGH", "test_id": "B602",
         "issue_text": "shell"}]}), 6),
    ("pylint", "STUB_PYLINT", json.dumps([
        {"path": "a.py", "line": 8, "message-id": "C0103",
         "message": "name"}]), 8)])
def test_stderr_noise_does_not_break_json_parsing(stub, tool, var, out, code):
    stub.write("a.py")
    install_python(stub, NOISE)
    found = of(findings(stub.run("a.py", **{var: out})), tool)
    assert [f["line"] for f in found] == [code]


def test_radon_error_entry_is_exit_2_with_message_not_traceback(stub):
    stub.write("a.py")
    out = json.dumps({"a.py": {"error": "invalid syntax"}})
    proc = stub.run("a.py", STUB_RADON=out)
    assert proc.returncode == 2, proc.stdout + proc.stderr
    assert "Traceback" not in proc.stderr
    assert "radon" in proc.stderr
