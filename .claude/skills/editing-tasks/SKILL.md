---
name: editing-tasks
version: 1.2.0
description: >
  Use when the user wants to update, complete, or comment on an existing Asana
  task — "mark that done", "push the due date", "move it to Done", "comment on
  that task", "tag it urgent" — or to create a task the user has already spelled
  out exactly. For a new task from a rough request, use creating-tasks. Does not
  search or read tasks — use searching-tasks / fetching-task for that.
metadata:
  depends-on: "fetching-task, searching-tasks, creating-tasks"
---

# Editing Tasks

## Auth token

```bash
TOKEN=$(gcloud auth print-identity-token)   # Cloud Run IAM; your gcloud login is the credential
BASE=https://tasks-api.drolet.cloud
```

## Task refs

Listings from [[searching-tasks]] label each row with a three-character ref
(`0eh`, `gd3`) and close with a `refs:` ref → GID map. When the user acts on a
task by ref ("mark `gd3` done"), resolve it through that map first. **Every
endpoint here takes a GID — a ref in a URL is a bug, not a 404 to retry.** If
no listing is in context, re-run the search to regenerate the map rather than
guessing at a GID.

## Create a task

**For a new task from a rough request, use [[creating-tasks]] instead** — it
dispatches the `task-builder` agent, which dedups, researches related email, and
fills the task out to the content standard. Create directly here only when the
user has already spelled the task out and wants it verbatim, or when you are
correcting/recreating one you just made.

```bash
curl -s -XPOST "$BASE/tasks" -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{"name":"Renew passport","context":"expires in Oct","key_points":["book appointment"],"due_on":"2026-08-01"}'
# -> {"task_gid":"...","permalink_url":"..."}
```

Optional fields: `priority` (`P0`–`P3` — prefixes the title), `context`
(lead prose), `key_points` (list), `links` (list of `[url, label]`),
`action_items` (list of `[label, url]`), `project` (name or GID — defaults to
the configured tasks project), `section` (name or GID), `due_at` (ISO datetime,
instead of `due_on`), `target_date` (a soft target, never a deadline; see below), `tags` (kebab-case topic names — created if missing),
`assignee` (`"me"`, an email, or a GID). There is no free-form `description` —
the API renders the description from these fields so every task looks the same.

**Recurring tasks.** A `repeat:<count><unit>` tag (`repeat:10d`, `repeat:2w`,
`repeat:3mo`, `repeat:1y`) makes the task come back: completing it creates the
next occurrence, with a **target date** that interval after the completion date.
Add a `due:hard` tag too when the cadence is imposed from outside (a biweekly
certification, a statutory filing): then the successor gets a hard `due_on`
instead. Pass it in
`tags` / `add_tags` like any other tag; remove it to stop the series. A
malformed rule is rejected with a 400 — bare `m` is not accepted, use `mo`.
It only works on tasks in the default project — the completion webhook isn't
registered anywhere else, so `repeat:` on a task in another project, or on a
subtask, is added successfully but silently never fires.

## Subtasks

Create with `parent` (task GID) and **no `project`/`section`** — a subtask
belongs to its parent, never a section:

```bash
curl -s -XPOST "$BASE/tasks" -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{"name":"Book flights","parent":"<parent_gid>"}'
```

All other create fields work as usual. An existing subtask is edited,
completed, and commented on like any task via its GID — [[fetching-task]]
on the parent lists subtask GIDs. Two operations don't apply to subtasks:
`section` moves (400 — no project membership) and moving under a different
parent (unsupported — do that in Asana).

## Update a task

`PATCH $BASE/tasks/<task_gid>` — send only what changes:

```bash
curl -s -XPATCH "$BASE/tasks/<gid>" -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{"completed": true}'                       # complete (false reopens)
  -d '{"due_on": "2026-08-15"}'                  # reschedule a HARD deadline (see below)
  -d '{"due_on": null}'                          # clear due date (explicit null)
  -d '{"section": "Done"}'                       # move section (name or GID)
  -d '{"project": "Ben'"'"'s Board", "section": "Inbox"}'  # move project (section optional)
  -d '{"add_tags": ["urgent"], "remove_tags": ["waiting"]}'
  -d '{"key_points": ["new point"]}'
  -d '{"assignee": "me"}'                        # null unassigns
  -d '{"add_dependencies": ["<blocker gid>"]}'   # this task is blocked by those tasks
  -d '{"remove_dependencies": ["<blocker gid>"]}'
```

`add_dependencies` / `remove_dependencies` take task GIDs (never refs); a task
cannot depend on itself (400). A dependency on an open task keeps the task —
and its subtasks — out of the prioritizer's **Next** until that task completes.
`GET /tasks/<gid>` shows both `dependencies` and `dependents`.

Unknown section/project names return 400 with the valid names — retry with one.

**Due dates are hard deadlines only.** `due_on` holds a date imposed from
outside the task: a filing or court date, a vendor or agency cutoff, an expiry,
a scheduled event. A date Ben only *aims* for is a **target date**, in the
Asana "Target date" field:

```bash
curl -s -XPATCH "$BASE/tasks/<gid>" -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{"target_date": "2026-08-15"}'             # set or move a target (null clears)
```

So "push the date", "reschedule" or "get to it next week" on a task with no
external deadline writes `target_date` (or the prioritizer's `snooze_until`, if
Ben means "not before"). It does not write `due_on`. When you clear a self-set
`due_on`, move the old date to `target_date` in the same PATCH unless Ben says
to drop it, and leave a comment saying what moved where. Never restore a `due_on` Ben cleared. Design:
`docs/superpowers/specs/2026-12-07-hard-due-dates-only-design.md`.

**To re-prioritize, send `name` and `priority` together** (priority alone is rejected). Any content field rewrite rewrites the description.

## Comments

**For a note that needs a task resolved or the wording tightened, dispatch the
`task-commenter` agent** — it finds the target, stops rather than guessing when
two tasks match, and posts a clean comment. Post directly here when you already
have the GID and the exact text.

```bash
# Add (also supports {"html_text": ...})
curl -s -XPOST "$BASE/tasks/<gid>/comments" -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{"text":"waiting on Alice"}'
# Edit / delete — only comments the API's token authored (403 otherwise);
# fetching-task marks these with is_editable: true
curl -s -XPUT "$BASE/comments/<comment_gid>" -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" -d '{"text":"edited"}'
curl -s -XDELETE "$BASE/comments/<comment_gid>" -H "Authorization: Bearer $TOKEN"
```

## Notes

- Task deletion is not supported (by design) — complete instead, or do it in Asana.
- Before updating a task found by search, confirm the task (name + project)
  with the user unless unambiguous.
