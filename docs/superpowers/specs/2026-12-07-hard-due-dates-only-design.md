# Due dates are hard deadlines only

**Status:** decided 2026-12-07 (rule in effect; one code follow-up open, see Open questions)
**Related:** `services/prioritize.py` (`_due` source resolution), `services/recurrence.py`,
`services/deadline.py`, `.claude/agents/task-builder.md`, the `no-invented-due-dates`
working memory, `2026-10-08-hard-deadlines-over-inferred-waits-design.md`.

## Rule

An Asana `due_on` means one thing: **a hard date imposed from outside the task**: a court or
filing date, a vendor or agency cutoff, an expiry, a scheduled event. If missing the date
costs nothing beyond Ben's own plan, it is not a due date.

A date Ben *aims* for (a target, a cadence tick, a "get to this by") is a **soft date**. It
lives in the prioritizer, as the `due_date_inferred` override on `task_overrides`
(`PUT /tasks/{gid}/overrides`), and not in Asana.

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

Trade-off accepted: the soft date is invisible in Asana and visible only in prioritizer
output (`GET /ranking`, `/next`, the printed listing, shown as `due YYYY-MM-DD~`).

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
  deadlines specifically. A target date Ben dictates ("get to it next week") goes to the
  soft override after creation, not to `due_on`.
- **task-next / editing-tasks.** "Push the date", "reschedule" or "snooze" on a task with
  no external deadline should write a soft date or a snooze, not `due_on`.

## Open questions

1. **Recurring successors re-create hard dates.** `services/recurrence.py` sets the
   successor's `due_on = completion + interval`. Every routine whose date was cleared
   (kwy, o1q, wvf, n7u, 0gb, pwl, gal, ecd) gets a hard date back on its next completion,
   which recreates the problem. Proposed: write the successor's next date as a soft
   override (`due_date_inferred` on the new gid) and leave `due_on` unset, unless the
   predecessor had a hard date *and* a marker that says the cadence is external (e.g.
   biweekly UI certification). This needs a code change in `handlers/task_complete.py` /
   `services/recurrence.py` and a decision on that marker. **Needs Ben.**
2. **e2g / e0u.** Keep them as hard dates because Ben asked for dates, or convert them to
   soft dates under this rule? Default: leave them as set until Ben says otherwise.
3. **Soft dates are invisible in Asana.** If that becomes a problem, revisit the custom
   field option above. The override already holds the data, so a later sync would be
   mechanical.
