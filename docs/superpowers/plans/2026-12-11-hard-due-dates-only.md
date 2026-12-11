# Plan: due dates are hard deadlines only

Spec: `docs/superpowers/specs/2026-12-07-hard-due-dates-only-design.md`, as revised on
2026-12-11 (D1 "Target date" custom field, D2 recurrence, D3 migration).

## Steps (each test-first)

1. **Unblock CI.** Two unpinned dev tools moved under the repo:
   - `opentelemetry-sdk` 1.46 removed `sdk._logs.LoggingHandler`, which `clients/otel.py`
     imports. This broke mypy, and would break any fresh build at import. Pin both otel
     packages `<1.46`. Moving to `opentelemetry-instrumentation-logging` is a separate change.
   - `ruff` 0.17 flags a loop variable in `api/routers/tasks.py` that shadows an import.
     Rename it, and pin ruff to `>=0.17,<0.18`.
2. **Field.** `services/custom_fields.py`: `TARGET_DATE` in the managed specs, so
   `ensure()` and `setup_custom_fields.py` create and attach it; add `read_target` and
   `set_target_date`.
3. **Prioritizer.** Add `TaskFacts.target_date`, the `task_facts.target_date` column
   (`ALTER … IF NOT EXISTS`), repo upsert/select, and gather it in the handler. In
   `_effective_due`: hard → ancestor hard → own target (`"target"`) → inferred → horizon.
   Target uses the `soft_cap_inferred` cap and the `soft_due_passed` stale rule. It is never
   inherited, and never part of must-do or overcommitment.
4. **tasks-api.** `target_date` (ISO date, validated) on `POST /tasks` (field resolved
   before creating, so a missing field gives 503 with nothing created), on `PATCH`
   (`null` clears) and on `GET /tasks/{gid}`.
5. **Recurrence.** By default the successor gets no `due_on`; `set_target_date` runs
   after creation through `_try`, so a failure costs the date but not the successor.
   `due:hard` on the series keeps the hard `due_on`.
6. **Migration.** `scripts/migrate_target_dates.py`, dry run by default. The per-override
   decision is a pure function (`move` / `clear` / `skip:<why>`) with tests.
7. **Agents, skills, docs.** task-builder, task-next, editing-tasks, prioritizing-tasks,
   planning-project-tasks, the content standard and CLAUDE.md now write `target_date`,
   never `due_on`, for a self-set date.

## Rollout (Ben's call, not part of the PR)

1. **Before** the deploy that ships this, run `scripts/migrate_db.py` (no workflow runs it)
   to add `task_facts.target_date`. Otherwise the prioritizer's facts upsert fails, and it
   raises by design, so Pub/Sub keeps redelivering until the column exists.
   `schema.sql` is idempotent. Then merge, which auto-deploys.
2. `scripts/setup_custom_fields.py` creates "Target date" and attaches it to the managed
   projects. This writes to the Asana workspace.
3. `scripts/migrate_target_dates.py`: dry run first, then `--apply`. This writes the ~16
   moved dates onto their tasks.
4. Tag real external cadences `due:hard` before their next completion.

## Not in this plan

- e2g / e0u (spec open question 2): data, left as set.
