Create an issue and drive it to implemented. Use $ARGUMENTS as the
issue name or an `issue/<name>.md` path. The issue is the only
upfront artifact: it holds the agreed behavior and the task list.
`doc/` describes the software as it is now, so it is never written
ahead of the code: the tasks update `doc/`, code and tests together.

    issue/  ->  doc/ + code + tests

1. Interview the user (you, the main agent, not a subagent): ask one
   question at a time until the behavior is agreed. Agree what
   matters: discuss risky or costly topics in depth (data loss,
   security, public CLI/API, irreversible actions, user-visible
   wording) and let `coder` decide the rest. Propose a default with
   each question and ask only what changes the outcome. Read `doc/`
   for the current state and skip what the issue or `doc/` already
   answers.
2. Write `issue/<name>.md` yourself (format below). Resolve every
   open question with the user first; one the user defers becomes
   explicitly out in `Scope`, is dropped, or is left to `coder` (it
   then lands in `Decisions`). `Open questions` must be empty before
   you dispatch `tasks`. Show the issue and wait until the user
   agrees with it.
3. Dispatch `tasks` to add the task list to the issue. Show the list
   and wait for the user's approval before implementing.
4. For each task still marked `[ ]`, in order, dispatch `coder` with
   the issue file path and that task, one task per dispatch. It
   commits the task and comes back `[x]` (done and verified) or `[~]`
   (needs host verification). Don't start a task that depends on an
   unfinished one; re-check the issue file's dependency notes. On
   `[~]`, note what the user must check and continue with tasks that
   don't depend on it. If `coder` reports a question about the
   issue, settle it with the user, update the issue (and tasks if
   affected), then re-dispatch.
5. Offer a `reviewer` pass on the diff before the user approves; if
   accepted, dispatch it. `security` and `ui-reviewer` stay the user's
   call. Each writes its findings to `issue/<topic>-<agent>.md` (`<topic>` is the issue name
   when reviewing an issue) and
   never edits `issue/<name>.md`. Show the findings to the user. When
   the user asks for fixes, dispatch `coder` with that findings file
   and one task per dispatch, like step 4; `coder` marks the tasks
   there. If a finding changes agreed behavior, settle it with the
   user and update `issue/<name>.md` (and tasks via `tasks`) first.
6. Present the result to the user for approval: what changed per
   task, `Decisions` coder made, what waits on host verification,
   anything coder reported as blocked, review findings.
7. After approval, if every task is `[x]`, tell the user the issue
   can be closed and list anything worth keeping that `doc/` doesn't
   already say (rejected alternatives, gotchas, how it was verified).
   Don't delete the issue file or commit its deletion until the user
   tells you to. Skip this while any task is `[~]` or open.

A pure refactor (no behavior change) has no `Behavior`: its issue
states the invariant (no behavior change, existing tests unchanged)
and the tasks; `doc/` changes only if the refactor changes what it
describes.

## Issue format

Concise (about one screen before the tasks), plain description with
no "fixes/improves/adds" or changelog language, behavior not
implementation. Name any target beyond plain Python/CLI/container
(Xcode/iOS, Android, M4L/Max for Live, a display or audio device) in
`Scope` or `Behavior`, so `tasks`/`coder` know it may not be
verifiable in the sandbox.

```markdown
# Title

## What
What this issue changes, in a sentence or two.

## Scope
What's in and explicitly out.

## Behavior
Numbered requirements, only for what matters:

- B1. The outcome an observer can check.
- B2 (exact). A detail that must be followed literally.

## Open questions
Unresolved items. Must be empty before `tasks` runs.

## Decisions
Filled in by `coder`: one line per decision it made on its own.

## Tasks
Added by `tasks`.
```

Write down only what matters; leave out the evident, irrelevant or
minor details. A requirement written as a full test script means the issue
is doing `coder`'s job. Strictness has three states:

- `(exact)`: the literal form matters (wording, format, value, limit,
  ordering); followed and checked literally.
- Plain item: the stated outcome is the contract (loosely
  given/when/then when that clarifies). Whatever the sentence doesn't
  state is free.
- Everything else is `coder`'s call. `coder` records each such
  decision in `Decisions`, so the issue stays the single record and
  isn't padded.

If implementation shows the issue is wrong or incomplete, update it
with the user so issue and code never disagree.
