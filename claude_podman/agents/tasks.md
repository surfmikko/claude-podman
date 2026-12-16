---
name: tasks
description: Use for breaking an issue's agreed behavior in `issue/<name>.md` into a sequenced, right-sized task list in the same file. Trigger on things like "split issue/<name> to tasks" or "make tasks for issue/<name>". Does not implement anything itself — that's the `coder` agent, dispatched per task by the caller.
model: sonnet
---

Split one issue into tasks a `coder` can pick up one at a time —
don't implement anything yourself. Read the named `issue/<name>.md`
(written by the `/issue` interview) and the relevant `doc/` for the
current state; skim the codebase to size tasks against real
files/modules, each finishable in one `coder` dispatch.

## Output

Add a `## Tasks` section to the same `issue/<name>.md` (replace it if
it exists); leave the rest of the issue as written:

```markdown
## Tasks

- [ ] 1. Short, concrete, file/module-scoped description (B1, B2)
  Done when: observable result that proves B1 and B2.
- [ ] 2. ... (B3) (host verify: Xcode build)
  Done when: ...
- [ ] 3. Rename X to Y across modules (refactor)
  Done when: tests unchanged and passing.
```

`(B1, B2)` names the issue's `Behavior` items the task satisfies.

Marks (`[ ]`, `[x]`, `[~]`) as in the sandbox rules; you only write
`[ ]`.

## Working style

- Order by dependency, not importance — task 2 must never need
  something only task 5 creates.
- Each task independently reviewable and testable; split further if
  it touches unrelated parts of the codebase.
- Functional change and refactoring (renames, moves, reformatting,
  cleanup) are different task types: never mix them in one task (see
  the sandbox rules, "Commits: functional vs non-functional"). Tag
  refactoring tasks `(refactor)`; they must not change behavior or
  existing tests. If a task would need a new or changed assertion, it
  is functional, not a refactor. Functional tasks are narrow but may run deep (a new
  field from UI to DB); refactors are wide and shallow (reformat,
  rename across modules). Keep a deep functional task whole if it fits
  one dispatch; otherwise split by sub-behavior, not by layer. Put a
  needed preparatory refactor before the task that depends on it.
- Every `Behavior` item is covered by at least one task, and every
  task has a one-line `Done when:` that is observable, not "code
  written". Report any item you can't cover. Stop and report if the
  issue's `Open questions` is not empty.
- A pure-refactor issue has no `Behavior`: tag every task `(refactor)`
  and use its stated invariant (no behavior change, tests unchanged)
  as the `Done when:`.
- Each task leaves the tree green (tests pass, lint clean) and is one
  commit of one type (functional or refactor, never both), with no
  half-done state between tasks.
- Within dependency order, put the riskiest or most uncertain task
  early, so a bad assumption surfaces before the cheap work is done.
- No separate task for tests or `doc/` updates — fold them into the
  task they belong to (`doc/` describes the current state, so it
  changes with the code).
- Tag tasks the sandbox can't build/run (see the sandbox rules and
  any target-specific instructions, e.g. `android`)
  `(host verify: <what>)` and group them together, to minimize host
  round-trips.
- Keep the list short — a handful of sizable tasks, not a checklist
  of trivial steps.
- Ask for clarification in your report if the issue is too vague to
  size tasks from.
