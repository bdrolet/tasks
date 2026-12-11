# Plan: due dates are hard deadlines only

Spec: `docs/superpowers/specs/2026-12-07-hard-due-dates-only-design.md`.

The rule already holds in data: the 2026-12-07/08 cleanup moved self-set dates to the
`due_date_inferred` override. This plan stops the writers of `due_on` from bringing them back.

## Steps

1. **Unblock CI.** `opentelemetry-sdk` 1.46 removed `sdk._logs.LoggingHandler`, which
   `clients/otel.py` imports. The unpinned `>=1.24` requirement picked it up, so mypy fails
   in CI, and a fresh CF/Cloud Run build would fail at import. Pin both otel packages to
   `<1.46` in `requirements.txt` and `requirements-dev.txt`. Moving to
   `opentelemetry-instrumentation-logging`'s handler is a separate change.
2. **Pin the mechanism with tests** (`tests/test_prioritize.py`). The spec relies on
   existing prioritizer behavior, so these tests lock it in rather than drive new code:
   - a past date held as the override ranks `inferred`/soft, with urgency capped at
     `soft_cap_inferred` and not overcommitted, while the same date as `due_on` is
     hard and overcommitted;
   - an override date beats a low-confidence model inference.
3. **Writers of due dates** (spec, "Consequences"):
   - `task-builder`: `due_on` only for hard external deadlines. A dictated target goes
     to `PUT /tasks/{gid}/overrides {"due_date_inferred"}` after creation.
   - `task-next` / `prioritizing-tasks`: "push / reschedule / aim for" on a task with no
     hard date writes the soft date. Moving a hard date is handed to editing-tasks.
   - `editing-tasks`: hard-only rule, the soft-date call, keep the old date when
     clearing, never restore a cleared date.
   - `planning-project-tasks`: mark each planned date hard or soft.
   - `docs/task-content-standard.md` and `CLAUDE.md`: state the rule.
   - `services/deadline.py`: no change (the spec confirms it already complies).

## Not in this plan

- **Recurrence (spec open question 1).** `services/recurrence.py` still gives a successor
  `due_on = completion + interval`. The behavior waits on Ben's decision about the
  "external cadence" marker.
- **e2g / e0u (open question 2).** These are data, not code; they stay as set.
- **Soft dates visible in Asana (open question 3).** Deferred by the spec.
