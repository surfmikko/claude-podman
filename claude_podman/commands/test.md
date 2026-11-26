Run the test suite with the harness: `agent-test $ARGUMENTS` from the repo
root. Never run `pytest`, `make test` or `unittest` directly.

The Python harness stops at the first failure and resumes there next
time; `--full` runs every test and Python coverage: exit 1 can also be
`UNCOVERED CHANGED LINES` (list them; fix with tests, never
exclusions). Run `--full` once before reporting done after changing
code. Other $ARGUMENTS reach the Python harness only.

Exit codes, the time limit and what needs the user's approval are in the
sandbox rules and `doc/agent-test.md`; on 2, stop and report to the
caller. The failing command's output and the log path are printed.

Report: overall pass/fail, the `coverage:` line (total, or no measured
source), and for failures the test name, file, line
and assertion message (the full output is in the printed log path).
