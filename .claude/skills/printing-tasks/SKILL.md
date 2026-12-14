---
name: printing-tasks
description: >
  Use when the user wants Asana tasks on paper or as a printable PDF — "print my
  tasks", "print this week", "send my task list to the printer", "I want a
  printout of Ben's Board and Family", "reprint that". For an on-screen list use
  searching-tasks; for what to work on next use prioritizing-tasks.
metadata:
  depends-on: searching-tasks, editing-tasks, prioritizing-tasks
---

# Printing Tasks

Produces a sheet grouped by board, then section, each heading with its story
points and task count. Every card has rank, ref, due date, points and Why/Next
bullets. Root tasks only; open subtasks' points roll up to the parent.

`S=~/.claude/skills/printing-tasks/scripts/print_tasks.py`, and `DIR` is a fresh
scratch directory (task notes are private; never put it in a repo).

## Steps

1. **Fetch.** "This week", "today" and "soon" mean the board **section**, not
   due dates. Boards default to Ben's Board and Family; with no `--section`,
   every section prints.

   ```bash
   python3 $S fetch DIR --section "This Week"     # --board / --section repeat
   ```

2. **Write `DIR/bullets.json`** from the notes it prints:

   ```json
   {"abc": ["Why: what is at stake or overdue.", "Next: the first concrete action."]}
   ```

   One short sentence each, only facts in the notes or comments. Recent comments
   beat the description (a "Looks resolved" comment means Next is verify and
   close). Skip tasks with open subtasks: they list those instead.

3. **Render and look.** `python3 $S render DIR`, then Read `DIR/tasks.pdf` and
   check for clipped text or wrong totals.

4. **Print.** `python3 $S render DIR --print` uses the system default printer
   (`--printer NAME` overrides). Skip this if the user asked only for a PDF.

5. **Report** pages, points and task count, plus anything the notes show needs
   attention. Changing a task is a separate request: use editing-tasks.

## Reprints

Fetch again, since tasks and points move. Reuse bullets only for tasks whose
notes have not changed.

## Failures

- `no bullets for: …` — add those refs to `bullets.json`.
- Unknown board returns HTTP 400; get the exact name from searching-tasks.
- `still queued` — report it and check `lpstat -p`. Don't resend: the job will
  print when the printer wakes.
