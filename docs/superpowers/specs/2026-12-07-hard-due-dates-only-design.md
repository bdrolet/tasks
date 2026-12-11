# Due dates are hard deadlines only

**Status:** decided 2026-12-07; revised 2026-12-11. The soft date moves to an Asana "Target date"
custom field (D1 below), and recurrence is settled (D2).
**Related:** `services/prioritize.py` (`_due` source resolution), `services/recurrence.py`,
`services/deadline.py`, `.claude/agents/task-builder.md`, the `no-invented-due-dates`
working memory, `2026-10-08-hard-deadlines-over-inferred-waits-design.md`.

## Rule

An Asana `due_on` means one thing: **a hard date imposed from outside the task**: a court or
filing date, a vendor or agency cutoff, an expiry, a scheduled event. If missing the date
costs nothing beyond Ben's own plan, it is not a due date.

A date Ben *aims* for (a target, a cadence tick, a "get to this by") is a **soft date**. It
lives in the Asana **"Target date"** custom field (`target_date` on `POST`/`PATCH /tasks`), never
in `due_on`. (Until 2026-12-11 it lived in the prioritizer override `due_date_inferred`; see
the revision below.)

## Why (from the 2026-12-07 cleanup)

On 2026-12-07 Ben read a printed ranking of every open task and went through the top ~70
line by line. About 30 of his instructions were "remove the due date". The pattern behind
them:

1. **Cadence anchors that went stale.** Recurring routines carried a hard date that only
   marked the week they were last meant to run: groom the outreach pipeline (`repeat:1w`),
   line up a networking event (`repeat:1w`), review the social calendar (`repeat:1w`), sweep
   the job-search log (`repeat:1w`), check grades (`repeat:1w`), clear the Inbox board
   (`repeat:2d`), ingest the phone inbox (`repeat:1d`), apply for a job (`repeat:1d`). When
   one run slipped, the task read as "overdue 28 days" for good. That is false: the routine
   is not 28 days late, it simply hasn't run this week.
2. **Self-set targets with no outside consequence.** JPM Healthcare week invite, a podcast
   pitch list, testimonials, an RSVP for a session whose date had passed. These were
   intentions written as deadlines.
3. **The false hard dates took over the ranking.** The prioritizer treats `due_source ==
   "hard"` as must-do. Those tasks get EDF ordering, the overcommitment flag (50 of 189 Next
   tasks were "overcommitted" that day) and the `stale_dates` section of the weekly review.
   With dozens of fake deadlines all overdue, the top of the list was made of stale cadence
   ticks, real deadlines (an IRS balance, a UI certification, an LLC filing) sank among them,
   and the "overdue" signal stopped carrying information.
4. **It is the rule Ben already gave.** The `no-invented-due-dates` working memory
   (2026-09) says: date a task only when a real external deadline exists, and never restore
   one Ben cleared. This spec writes that rule down for the code and the agents, not only
   for conversation.

Ben wanted the old date kept somewhere rather than thrown away. It still says roughly when
he meant to do the thing, and the ranking should still feel that (softly).

## Why not Asana's start date

Ben's first instinct was "move the due date to the start date". Asana does not allow it:
`start_on` can only be set on a task that also has a due date (the API rejects a request
that sets `start_on` without `due_on`/`due_at`, and the UI does the same). A start date
also means "don't begin before", which is the wrong meaning for a past target date.

## Mechanism chosen

Of the options put to Ben, he chose the **prioritizer soft date** (2026-12-07):

- Clear `due_on` in Asana (`PATCH /tasks/{gid}` `{"due_on": null}`).
- Store the old date as `due_date_inferred` via `PUT /tasks/{gid}/overrides`. In
  `services/prioritize.py` an override inferred date gets `high` confidence, so it resolves
  as `due_source = "inferred"`. Its urgency is capped at `soft_cap_inferred` (0.6), and it
  never enters the hard-date must-do or overcommitment logic.
- Tasks that already showed a `~` (soft) date had no Asana due date to remove, so they were
  left alone. Their date is an enrichment inference or the priority horizon.

Rejected:

- **Drop the date entirely.** Loses Ben's intent, and soft-dated work would rank on
  priority and age alone.
- **A new Asana "Target date" custom field.** Visible in Asana, but it needs API and
  prioritizer work, and it holds the same information the override already does.
  *(Adopted on review, 2026-12-11. See "Revision 2026-12-11" below.)*

Trade-off accepted: the soft date is invisible in Asana and visible only in prioritizer
output (`GET /ranking`, `/next`, the printed listing, shown as `due YYYY-MM-DD~`).

## Revision 2026-12-11: target date as an Asana custom field

The mechanism above put Ben's target in `due_date_inferred`, the same slot the enrichment
model fills with a date it guesses from the text. Only a special case (an override counts
at `high` confidence) kept Ben's intent apart from a model guess. On review Ben chose a
dedicated field instead, and the custom-field option rejected above became the cheaper one
once recurrence was weighed: the recurrence handler already creates the successor in Asana,
so it can set an Asana field, while writing `task_overrides` from the webhook CF would give
that CF a table only tasks-api writes. Asana stays the source of truth (CLAUDE.md treats the
DB as best-effort), and the date is visible in Asana, which closes old open question 3.

### D1: a "Target date" date custom field

- A third field beside the prioritizer's "Story points" and "Started at"
  (`services/custom_fields.py`, created and attached to every managed project by
  `scripts/setup_custom_fields.py`). A subtask with no project shows its parent project's
  fields (checked against the live workspace on 2026-12-11), so subtasks can carry it too.
- tasks-api: `target_date` on `POST /tasks` (set right after creation, like
  `story_points`), on `PATCH /tasks/{gid}` (`null` clears) and on `GET /tasks/{gid}`.
- Prioritizer: gathered into `task_facts.target_date`. Effective-due resolution becomes
  own hard `due_on` → nearest ancestor's hard `due_on` → **own target date**
  (`due_source = "target"`) → model or override inference → horizon. A target is soft:
  urgency capped at `soft_cap_inferred`, never a must-do, never overcommitted, never in
  `stale_dates`; a passed target marks the task stale `soft_due_passed`, as a passed
  inference does. A subtask does not inherit its parent's target. A parent's target is
  only Ben's plan for the parent.
- `due_date_inferred` stays what it was before this spec: the model's inference, which a
  manual override can still correct. Agents no longer write it for Ben's targets.

### D2: recurrence writes a target date unless the series is marked hard

A `repeat:` successor's next date (`completion + interval`) goes to its **Target date** and
`due_on` stays empty, because every routine cleared in the cleanup is a self-set cadence. A
series whose cadence really is imposed from outside (e.g. a biweekly UI certification)
carries a **`due:hard`** tag, and its successor gets `due_on` as before. The marker lives
in a tag like the rule itself, so it travels with the series and is visible in Asana. The
target-date write happens after creation and is best-effort: a project without the field
attached loses the date (logged, naming `setup_custom_fields.py`), never the successor.

### D3: migration

`scripts/migrate_target_dates.py` copies every `due_date_inferred` override in
`task_overrides` onto the task's Target date, then clears the override. It is a dry run by
default; `--apply` writes. It runs once, after `setup_custom_fields.py` has attached the field.
Series that should stay hard need their `due:hard` tag before their next completion.

## Applied 2026-12-07

Hard `due_on` cleared, old date stored as the soft override:

| ref | task | old due | repeat |
|---|---|---|---|
| kwy | Groom the outreach pipeline | 2026-11-09 | 1w |
| jk5 | RSVP to and prep for AI bros follow-up session | 2026-11-18 | |
| op4 | Get invited into JPM Healthcare Conference week | 2026-10-15 | |
| o1q | Line up this week's networking event | 2026-11-11 | 1w |
| 9m6 | List 20 podcasts to pitch for guest spots | 2026-10-30 | |
| wvf | Review next week social calendar and invite people for drinks | 2026-11-03 | 1w |
| n7u | Clear out the Inbox project board | 2026-11-12 | 2d |
| 0gb | Sweep the job search log | 2026-11-02 | 1w |
| 4nq | Check Benjamin's grades in ParentVUE (older copy) | 2026-11-02 | |
| pwl | Check Benjamin's grades in ParentVUE | 2026-11-11 | 1w |
| k3q | Ingest phone Inbox list | 2026-11-05 | 1d |
| gal | Apply for a job | 2026-10-30 | 1d |

Second pass, 2026-12-08, same treatment:

| ref | task | old due | repeat |
|---|---|---|---|
| ecd | Mop at Carter | 2026-11-08 | 1mo |
| 890 | Build v1 of Packard's financial-plan automation | 2026-11-19 | |
| e48 | Publish production-readiness review checklist | 2026-11-19 | |
| 98f | Name and document the signature framework | 2026-10-30 | |

oh9, kme and z2s were also on the "remove" list, but none of them had an Asana `due_on`, so
nothing changed. uoy (Reply to Abby R. at Airbyte) was raised to P1 with a soft target of
2026-12-11 ("respond this week"), deliberately without a `due_on`. By contrast, 5l3 and 2sw
(the Homeward FSA claim) got a **hard** `due_on` of 2026-12-11. The claim has a real
year-end cutoff and could be worth thousands, so that is the rule working as intended.

Every date change on 2026-12-07 and 2026-12-08 carries a comment on the task saying what
was removed and where the old date went.

Special cases:

- **0x6** (Get testimonials from former colleagues, was 2026-11-12): `due_on` cleared with
  **no** soft date, on Ben's explicit instruction ("do not move to the start date").
- **Already soft, nothing to remove:** ncn, 6by, ojm, ios, 16v, cxs, ult, hk6, 7d4, car,
  r6o, 65o, lj2, gy8, 5w9, 16e. Each was checked on 2026-12-07 and none has an Asana
  `due_on`.
- **Dates Ben asked to set:** e2g (Reactivate Bupropion auto refill) got `due_on`
  2027-06-07, "six months from now". e0u (Fax the property damage release to USAA) got
  `due_on` 2026-12-18. That date was a subagent's pick, roughly two weeks out, with no
  external deadline. Both are hard dates by Ben's request, but neither is an external
  deadline under this rule. See Open questions.

## Consequences for writers of due dates

- **Pipeline (`services/deadline.py`).** Already compliant: it extracts only an *explicit*
  deadline stated in the email, and only for P0/P1. No change.
- **task-builder agent / creating-tasks.** Already says "`due_on` only when a real date is
  known … never invent a deadline to create urgency." Tighten the wording to name *external*
  deadlines specifically. A target date Ben dictates ("get to it next week") goes to
  `target_date`, not to `due_on`.
- **task-next / editing-tasks.** "Push the date", "reschedule" or "snooze" on a task with
  no external deadline should write `target_date` or a snooze, not `due_on`.

## Open questions

1. ~~Recurring successors re-create hard dates.~~ Settled 2026-12-11 by D2.
2. **e2g / e0u.** Keep them as hard dates because Ben asked for dates, or convert them to
   target dates under this rule? Default: leave them as set until Ben says otherwise.
3. ~~Soft dates are invisible in Asana.~~ Settled 2026-12-11 by D1.
