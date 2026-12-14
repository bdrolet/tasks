# tasks

Asana task automation service. Inbox publishes `email_classified` domain
events for **every** processed email to its `email-events` Pub/Sub topic;
this repo owns the task policy ("should this be a task" — `services/screening.py`),
Claude enrichment (summary + deadline), and all Asana interactions. Dividing
rule: mailbox-touching work (classification, invite detection, reply drafts)
stays in inbox; task-serving work lives here.

## Stack

| | |
|---|---|
| **GCP project** | `bens-project-462804`, `us-central1` |
| **Events CF** | `tasks-events` — Pub/Sub trigger on the inbox-owned `email-events` topic, entry point `process` in `main.py` |
| **Enrichment** | Claude via `clients/claude.py` (Haiku summary, Sonnet deadline extraction) — `ANTHROPIC_API_KEY`, mounted on **both** CFs: the events CF enriches, the webhook CF condenses digest bullets |
| **Embeddings** | Vertex AI `gemini-embedding-001` via `clients/vertex.py` (IAM auth — no key/secret; `VERTEX_*` env vars with in-code defaults). Corpus in `task_index`, maintained by `services/task_index.py::refresh` from pipeline/API/webhook write paths; seed/heal with `scripts/backfill_embeddings.py`. `POST /search` `semantic: true` ranks by cosine nearest-neighbor, falls back to substring on Vertex outage |
| **Webhook CF** | `tasks-webhook` — HTTP public, entry point `webhook` in `main.py` (same source zip) |
| **API** | `tasks-api` — Cloud Run FastAPI service (`api/`), search/fetch/add/update for tasks + comments; list/create projects, list tags, subtasks; auth is Cloud Run IAM — `roles/run.invoker` per caller in `terraform/api.tf`; callers send `gcloud auth print-identity-token`; image in AR repo `tasks`, deployed by `deploy-api.yml`; `tasks-api.drolet.cloud` |
| **Escalation** | Cloud Scheduler `tasks-escalation`, `0 6 * * *` America/New_York → `POST <webhook-url>/escalate` |
| **Digest** | Cloud Scheduler `tasks-digest`, `*/10 * * * *` → `POST <webhook-url>/digest` (same bearer as escalate) — rebuilds the due-day calendar digest when the Asana webhook has set `digest_state.dirty_at` or the last rebuild is > 60 min old; writes through `clients/schedule_api.py` (`SCHEDULE_API_URL`; auth is a Google ID token for the `tasks-webhook-cf` SA via `clients/gcp_auth.py` — schedule-api is behind Cloud Run IAM) |
| **Webhook sync** | Cloud Scheduler `tasks-webhook-sync`, `30 5 * * *` America/New_York → `POST <webhook-url>/webhook-sync` (same bearer as escalate) — reconciles per-project Asana webhook registrations against `ASANA_MANAGED_PROJECTS`, self-healing a registration Asana dropped after 24h of failed delivery |
| **Prioritizer** | `tasks-prioritize` CF — Pub/Sub trigger on the `task-events` topic (this repo's), entry point `prioritize` in `main.py`; Cloud Scheduler `tasks-day-changed` `45 5 * * *` America/New_York publishes `day_changed`; read side `GET /ranking`, `POST /next`, `GET /calibrate`, `PUT /tasks/{gid}/overrides` on tasks-api; `config/prioritize.toml` holds every weight. Design: `docs/superpowers/specs/2026-09-23-next-prioritizer-design.md` |
| **Weekly review** | Cloud Scheduler `tasks-weekly-review`, `0 7 * * 1` America/New_York → `POST <webhook-url>/review` (same bearer as escalate) — posts the rendered strategy review as a comment on the `review:weekly` standing task |
| **Database** | `tasks` DB + `tasks` user on Cloud SQL `bens-project-462804:us-central1:inbox` (Postgres 16, instance owned by inbox terraform) — tables `tasks`, `asana_tag_cache`, `task_index` (pgvector semantic-search corpus), `due_day_events`, `task_bullets`, `digest_state`, `asana_webhooks` (per-project webhook secrets), `task_facts`, `task_enrichment`, `task_overrides`, `task_scores`, `prioritize_runs`, `task_stats` (prioritizer), `goal_state`, `goal_reports`, `goal_overrides`, `strategy_snapshot` (strategy layer), `task_scores_history`, `task_override_events` (prioritizer audit trail — `docs/prioritize-audit.md`); schema in `repo/schema.sql` |
| **Observability** | OTel → Grafana Cloud OTLP; metrics prefixed `asana_` |
| **Infra** | `terraform/` — GCS backend `bens-project-462804-tf-state`, prefix `tasks` |

## Event schema (see models/events.py)

- `email_classified` — one per processed email, ALL categories
  (urgent|respond|review|reference|ignore): message_id, category, importance
  (P0–P3), confidence, subject/sender/sender_display/to/cc/received_at, tags, reasoning, full
  body (10k cap) + body_html (200k cap), web_link, draft_link? (respond),
  seed_key_points?/seed_links? (calendar-invite facts + RSVP links from inbox)
- `label_applied` — message_id, task_gid (nullable — resolved via the tasks DB,
  then Asana `external:{message_id}` lookup), label, source
- Completions arrive via the Asana webhook, not Pub/Sub.

## Task policy

`services/screening.py::screen` — gate 1. A Haiku call over **every** email
inbox publishes, whatever category it was filed under. It reads the email, its
attachment metadata (names/types/sizes, fetched via `graph_message_id` — NOT
`message_id`, which is inbox's UUID and gets rejected), and the `Roles` section
of the declared facts, and returns a three-way verdict:

- `task` → gate 2 (`services/triage.py`), then enrichment and creation.
- `relate` → `services/relating.py`: embed the email, take the nearest open
  tasks from `task_index`, apply a similarity floor (`SIMILARITY_FLOOR = 0.65`,
  tuned against a measured 1,266-email run), confirm with one Haiku call, verify
  the gid against Asana. A match becomes a **comment** on that task via
  `_suppress()`'s related-task branch; no match is a normal outcome and still
  records a row. Nothing here ever closes a task.
- `drop` → a `suppressed_emails` row.

Tasks owns its own priority from here: the `[PX]` prefix and the P0/P1 deadline
gate read the screener's verdict, not inbox's `importance`. Section placement
still reads inbox's `category` (a mailbox-routing fact); a rescued email (one
`screen` kept that inbox filed as ignore/reference) lands in Review, but only
where the caller opts in — `services/sections.py::for_category(category, *,
default=False)` defaults to no section, and only `handlers/task_create.py`
passes `default=True`. `handlers/label_applied.py` deliberately does not: it
passes a *label*, where `ignore`/`reference` mean "no section move", not "move
it to Review". `services/policy.py::warrants_task` is retained as the OUTAGE
fallback — a Claude failure degrades gate 1 to the old category rule
(`task`/`drop` only, never `relate`) rather than flooding the list.

**There is no urgent bypass.** `urgent` mail runs gate 2 like everything else.

Gate 1 also returns an `audience` (`self`|`shared`), judged against the
`Calendar Routing` section of the declared facts. `services/shared_tags.py`
adds the `cheryl` tag when the audience is `shared` **or** Cheryl is on the
email (`CHERYL_EMAILS`, a comma-separated list from tfvars → CF env, never
committed) — that tag is what routes the task's due-day digest to the shared
calendar. Manual tasks get it from the `task-builder` agent's tagging rule.

Then `services/triage.py::decide` (gate 2) — a Sonnet 5 tool-runner agent with
read-only `search_emails` / `get_email` / `search_tasks` / `get_task` tools
that reads the `Roles` section of the declared facts and decides whether the
email still requires anything; non-actionable emails are recorded
in `suppressed_emails` (optionally attached to a related task as a comment,
after `decide` verifies the model-supplied `related_task_gid` against Asana —
an unfetchable gid is treated as no match) and never created. Fail-open
everywhere. A deterministic no-action-phrase veto (`policy.no_action_phrase`)
runs on the Haiku key points as a backstop; its autopay/automatic-payment
patterns are conditional — they only veto a key point that carries no failure
or attention-needed language (see `CONDITIONAL_NO_ACTION_PATTERNS` in
`services/policy.py`). Changing what becomes a task is a change HERE, never an
inbox deploy. Changing a **declared fact** is a PR in the private
`bdrolet/context` repo: its CI publishes the `standing-context` secret, which
`terraform/cloud_functions.tf` mounts read-only at
`/etc/context/standing-context.md` on the events CF (`STANDING_CONTEXT_PATH`
points there; `services/standing_context.py` just reads a path). Facts are
personal and this repo is public — never commit one here; `context/` holds only
a README and an example, and is otherwise gitignored. A fact edit needs no
deploy of this service, only a cold start. Enrichment (summary via Claude
Haiku, deadline extraction for P0/P1 via Sonnet — the latter reads the
`Calendar` section) runs only for events that pass both gates. Design:
`docs/superpowers/specs/2026-08-18-standing-context-gate-design.md`,
`docs/superpowers/specs/2026-08-27-tasks-owned-screening-design.md`.

## Task title standard

Pipeline task titles are `[PX] {verb} {object}` — a context-driven action, not
the raw subject. Authoritative definition: the **"Title" section of
`docs/task-content-standard.md`** (the code defers to that doc). The
`{verb} {object}` is generated by the `email_summary` Haiku call
(`services/email_summary.py`); the `[PX]` prefix is added in
`handlers/task_create.py`; `create_task` falls back to `[PX] {subject}` if
enrichment yields no title; the manual/API path builds titles in
`api/routers/tasks.py::_title`.

## Section mapping

`ASANA_SECTION_REVIEW_GID`, `ASANA_SECTION_RESPOND_GID`,
`ASANA_SECTION_URGENT_GID` (optional — unset leaves urgent tasks unsectioned),
`ASANA_SECTION_DONE_GID`, `ASANA_SECTION_OVERDUE_GID` env vars (terraform
vars → CF env). `services/sections.py` maps category/label → GID. Optional
`ASANA_OVERDUE_TAG_GID` also tags escalated tasks.

Review/Respond/Urgent are default-project concepts — the pipeline only ever
creates there — but **Done is project-aware**: `sections.done(project_gid)`
returns the `done` entry from `ASANA_MANAGED_PROJECTS` for a managed project
(which may be `null`, meaning "no Done section, leave the task in place"),
`ASANA_SECTION_DONE_GID` for the default project or when no project is known,
and `None` — skip the move and log — for an unmanaged non-default project. The
project comes from `services/managed_projects.py::project_of`, which resolves
a task in several projects at once by preferring `ASANA_PROJECT_ID`, then the
managed map's declaration order; a subtask has no memberships and gets no Done
move at all.

## Due dates are hard deadlines only

An Asana `due_on` means a date imposed from outside the task: a filing or
court date, a vendor or agency cutoff, an expiry, a scheduled event. A date
Ben only aims for is a **target date**: the Asana "Target date" custom field
(`services/custom_fields.py`, beside "Story points" and "Started at"; tasks-api
`target_date` on create/patch/fetch). The prioritizer gathers it into
`task_facts.target_date` and ranks it as `due_source = "target"`: after a hard
date (own or an ancestor's), ahead of any inference, soft-capped, never
inherited, and never in the must-do, overcommitment or `stale_dates` logic.
`due_date_inferred` is the model's inference again. The pipeline
(`services/deadline.py`, explicit P0/P1 deadlines only) already complies, and
the agents and skills route self-set targets to `target_date`. Setup: run
`scripts/setup_custom_fields.py`, then once `scripts/migrate_target_dates.py`
(dry run by default) to move the old override dates. Design:
`docs/superpowers/specs/2026-12-07-hard-due-dates-only-design.md`.

## Recurring tasks

A task tagged `repeat:3mo` creates its next occurrence when it is completed,
with a **target date** of `completion date + interval`, completion-anchored and
not calendar-anchored. A series that also carries `due:hard` (its cadence is
imposed from outside) gets a hard `due_on` instead. The target is set after
creation and best-effort: a missing field loses the date, never the successor.
The rule lives in the Asana tag, not the database: `services/recurrence.py`
parses it, `handlers/task_complete.py` acts on it before the Done move.
Grammar is `repeat:<count><unit>` with unit `d`/`w`/`mo`/`y` (spelled-out
aliases accepted; bare `m` rejected as ambiguous). Set or clear it with the
ordinary `tags`/`add_tags`/`remove_tags` fields, or by hand in Asana.

The successor copies name, description, section, tags and assignee — not
comments, subtasks, attachments or time-of-day — and lands wherever its
predecessor lived: the same projects for a top-level task, the same parent
(unsectioned) for a subtask. `repeat:` fires in any project listed in
`ASANA_MANAGED_PROJECTS`, each of which has its own Asana webhook registered
and reconciled daily by `POST /webhook-sync` (Cloud Scheduler
`tasks-webhook-sync`), with its own `X-Hook-Secret` in the `asana_webhooks`
table. A project outside that map still never fires. It carries
`external.gid = recur:{completed_gid}`, which
is the idempotency guard against webhook redelivery and uncomplete/recomplete.
Completing strips the `repeat:` tag from the finished occurrence, so exactly
one open task per series carries it. Design:
`docs/superpowers/specs/2026-09-03-recurring-tasks-design.md`.

## Strategy layer

A `## Strategy` section of the private standing context (authoring guide:
the context repo's `docs/strategy.md`) declares outcome goals and areas.
`services/strategy.py` parses it; enrichment and gate 2 read it as a cached
system block and return what a task `serves` and in what `role`
(`path|derisk|support`), written to the task as `serves:<id>` / `role:<r>`
tags once (same claim guard as story points). `services/prioritize.py`
scores a `necessity` term behind `[necessity].mode` in `config/prioritize.toml`
— `flag` (ships; ranking unchanged), `demote`, `suppress` (adds the
`stop_doing` bucket and medium-confidence gate-2 suppression). A
high-confidence "serves nothing" at gate 2 never becomes a task in any mode;
`POST /suppressions/{message_id}/restore` reverses one. The daily tick
evaluates lead measures, lag reports, tripwires (fired → one `[P1]` task
with `external.gid = tripwire:{goal}:{n}:{by}`) and below-the-line signals
(debounced over 3 days; evidence signals boost path/derisk tasks, absence
signals only report), and saves a `strategy_snapshot` so tasks-api and the
webhook CF never mount the secret. `GET /review` and the Monday
`tasks-weekly-review` scheduler (comment on the `review:weekly` task) are
the read side, including `stale_dates` (hard dates 3+ days past on
non-`repeat:` tasks, grouped under the date's owner); `GET /calibrate` reports necessity agreement, which is what
justifies moving `mode`. Design:
`docs/superpowers/specs/2026-10-09-strategy-layer-design.md`.

## Due-day digest

One all-day event per day that has open tasks due, for a rolling 30-day
window, on the calendar the task belongs to: project membership first, from the
`ASANA_PROJECT_CALENDARS` map (project gid → `{calendar, order}`; ascending
`order`, first match wins — Family Board → Family, Cheryl's Board and Carter
Board → "Ben | Cheryl"); then a `cheryl` tag → "Ben | Cheryl"
(`CALENDAR_SHARED_ID`); everything else → primary. Each task is a linked
title plus 2–3 Haiku-condensed bullets (cached in `task_bullets` by content
hash, ≤40 calls per rebuild) and the doc links from its Links section.
`services/due_digest.py` is the pure policy, `handlers/due_digest.py` the
rebuild, `repo/due_digest.py` the state. A completed task drops off its day;
a day with nothing due has no event. Routing **configuration** lives in
`terraform.tfvars` and GitHub repo variables, never in a committed file, and
**calendar ids are personal** — they never appear here at all, in code, config
or prose (`terraform.tfvars.example` uses `c_...` placeholders). Asana project
and section gids are opaque without a workspace token, so naming one in a
design doc — "Carter Board (`1218...`)" — is fine, and is often the whole
point of the record; that is not licence to hardcode one where config is read.
The Asana webhook only flips a dirty flag (Asana wants a reply in 10 s); other
projects' edits land on the hourly rebuild. Design:
`docs/superpowers/specs/2026-09-03-due-day-digest-design.md`; project
routing: `docs/superpowers/specs/2026-09-08-project-calendar-routing-design.md`.

## Layer rules

- `clients/` — I/O only (Asana REST, Cloud SQL, OTel); every Asana call goes
  through `clients/asana.py::_request` (records `asana.api.duration`)
- `repo/` — DB read/write only; takes an open connection, never opens its own
- `services/` — business logic, one concern per file; no direct HTTP
- `handlers/` — orchestrate clients + repo + services; called only from `main.py`
  (`api/routers/` play the same role for the tasks-api service — thin
  transport, called only from `api/main.py`)
- `models/` — pure types, no imports from other layers
- `main.py` — CF entry points only; always `otel.flush()` in `finally`

DB usage in handlers is **best-effort**: Asana is the source of truth; a DB
outage degrades lookups to the `external:{message_id}` fallback and must never
crash an event. Four handlers depart from that deliberately, each because
failing is cheaper than acting on a state it cannot read:
`handlers/due_digest.py` skips a rebuild outright when the DB is unavailable,
since without `due_day_events` it cannot address its own calendar events and
would risk duplicating them (due-day digest spec D7);
`handlers/asana_webhook.py::_secret_for` returns 401 on a cold secret cache
plus a DB outage rather than validating a delivery it cannot authenticate —
safe only because Asana redelivers for 24 hours (cross-project recurrence spec
D6); `handlers/webhook_sync.py` lets a DB failure raise, because a
reconciler that cannot read its own secret rows would compute a diff that
deletes and re-registers every webhook (see its module docstring); and
`handlers/prioritize.py` raises on a DB or Asana failure so Pub/Sub
redelivers, since its whole job is writing the prioritizer tables — an
Anthropic failure alone does not raise (next-prioritizer spec D7).

## Secrets

Shared secrets (`asana-api-key`, `grafana-otlp-endpoint`,
`grafana-otlp-token`, `webhook-label-token`) are **owned by inbox terraform**
— referenced as data sources in `terraform/secrets.tf`; never create them
here. (Ownership moves to a platform state in `~/src/infra` eventually — see
`/Users/ben/.claude/plans/infra-platform-migration.md`.) `asana-webhook-secret`,
`tasks-db-password`, `tasks-anthropic-api-key`, and `tasks-escalate-token`
are owned here — the Anthropic key is **dedicated to this
service** (Console key name `tasks-cf`), deliberately separate from inbox's
`anthropic-api-key` for independent spend tracking and rotation; the escalate
token is the bearer credential Cloud Scheduler sends on `POST /escalate`,
`POST /digest`, `POST /review` and `POST /webhook-sync` (webhook CF only — IAM can't restrict that route since the CF
must stay publicly invokable for Asana's unauthenticated webhook posts).
`ASANA_PROJECT_ID` and section GIDs are plain env
vars, not secrets. Per-project webhook secrets (one `X-Hook-Secret` per
`ASANA_MANAGED_PROJECTS` entry, minted by Asana at registration and never
suppliable by the caller) live in the `asana_webhooks` table, deliberately
**not** Secret Manager: the webhook CF is public and unauthenticated by
necessity, and granting that identity `secretmanager.versions.add` is a worse
trade than another table in a database it already writes to; it also keeps
every secret's ownership either fully in Terraform (this table) or fully out
of it, rather than split (design D3).

## Asana webhook

Handshake = POST with `X-Hook-Secret` header (CF echoes + logs it). Events
validated via `X-Hook-Signature` HMAC-SHA256. Re-registration (needed if the
CF URL changes): `docs/asana-webhook-setup.md`.

## Consumer skills

The Asana consumer skills (`searching-tasks`, `fetching-task`,
`editing-tasks`, `creating-tasks`, `planning-project-tasks`,
`prioritizing-tasks`, `printing-tasks`) and the
`task-builder` / `task-lister` / `task-commenter` / `task-launcher` /
`task-next` agents
live in `.claude/skills/` / `.claude/agents/` and are symlinked into
`~/.claude/` by `scripts/link-skills.sh` (per-skill
symlinks — never the parent directory; run once per machine). That script
also puts `scripts/task_ref.py` on PATH as `task-ref`, which every task
listing pipes through, and `scripts/task_sessions.py` as `task-sessions`.

**Standing dispatch request** — treat this as the user asking for these
agents by name, so the Opus 5 default of not dispatching agents unprompted
does not apply here:

- A request to **list** tasks ("what's due today", "find my tasks about X")
  goes to the `task-lister` agent.
- A request to **create** a task from anything rougher than exact wording
  goes to the `task-builder` agent.
- A request to **comment** on an existing task ("note on that task that X")
  goes to the `task-commenter` agent.
- A request to **open a session** on a task ("give me a session for that",
  "open sessions for everything due today") goes to the `task-launcher`
  agent.
- A request to **rank or choose** work ("what should I do next", "what's my
  day look like", "why is X ranked there", "bump X up", "snooze that") goes
  to the `task-next` agent.

Use the underlying skills directly when agent dispatch is unavailable, or for
a single trivial lookup. Both paths must produce the same ref-first listing
format — that's the point of keeping them in sync.

## Per-task sessions

`scripts/task_sessions.py` (on PATH as `task-sessions`) gives each task its own
agent-deck Claude session with that task's notes, subtasks and comments in its
system prompt (a 0600 file under
`~/.claude/task-context/<gid>.md`, passed via `--extra-arg
--append-system-prompt-file`). A launch sends a start prompt (`START_PROMPT`:
re-fetch, research, safe prep, report — no outward-facing actions without
asking), so the session starts working at once; `--prompt` replaces it and
`--idle` sends nothing. Reopened sessions are never prompted.
`agent-deck session attach <id>`
opens one (needs a real terminal; Ctrl+Q detaches), `agent-deck -g tasks` is the
view. Dry-run by default; `--spawn` acts. `--print-context <gid>` shows what a
session would boot with. Design:
`docs/superpowers/specs/2026-11-02-agent-deck-task-sessions-design.md`.

agent-deck's registry is the only state — there is no GID map file. The
agent-deck mechanics live in **`deck-sessions`** (`~/src/scripts/deck-sessions`,
on PATH via its `install.sh`; umbrella spec
`~/src/scripts/docs/superpowers/specs/2026-11-02-deck-sessions-design.md`):
`task_sessions.py` builds one JSON spec per task (`key_hint: asana_gid`, title,
context, group, parent, prompt), pipes them to `deck-sessions ensure [--apply]`,
and maps the results back to its own rows. Design of the switch:
`docs/superpowers/specs/2026-11-02-task-sessions-on-deck-sessions-design.md`.

What that means for tasks: each session carries the hint `asana_gid=<gid>`; a
run reports a live session as `already open`, starts a stopped (or archived)
one again (`reopened`, same conversation), refuses two sessions for one task
(`duplicate`), adopts a hand-made session whose title starts with the task's
ref, and launches the rest. An unreadable registry, or `deck-sessions`
missing from PATH, launches nothing (exit 2). The context file stays at
`~/.claude/task-context/<gid>.md` (live sessions have that path baked into
their stored extra args).
Group: `--group`, else `TASK_SESSIONS_GROUP`, else `tasks`. Parent:
`--parent none|self|<session>`, else `TASK_SESSIONS_PARENT`, else
`conductor-tasks` — the agent-deck tasks conductor, whose
`~/.local/share/agent-deck/conductor/tasks/POLICY.md` scopes it to the task
sessions it parents. A missing default conductor degrades to no parent with a
warning; a missing explicit parent is an error.
`--refresh` sends fresh context as a message (a resumed conversation never
re-reads its system prompt); `--prune` lists the group's sessions
(`deck-sessions sessions`), fetches each task, and archives those whose task
is completed or deleted (`deck-sessions archive`), keeping busy ones.
Sublists of the group (`tasks/waiting-on-others`, `tasks/waiting-on-ben`,
`tasks/done`) count as the group: the conductor files sessions there by what
they wait on, and lookup and `--prune` still find them (deck-sessions'
`in_tree`).

**Task refs** — listings label each row with a three-character base36 ref
hashed from the GID (`scripts/task_ref.py`), stable across listings with
nothing stored. Refs are conversational handles only: every API path takes
the GID, so a ref in a URL is a bug.

## Local dev

```bash
scripts/fetch-env.sh        # .env from Secret Manager + terraform.tfvars
.venv/bin/pytest tests/ -q
.venv/bin/python scripts/test-task-create.py   # creates a REAL Asana task
(set -a; source .env; set +a; .venv/bin/uvicorn api.main:app --port 8080)  # run tasks-api locally
.venv/bin/python scripts/test-api-local.py                                  # smoke it (--write creates a REAL task)
.venv/bin/python scripts/backtest_screening.py --out backtest.tsv  # dry-run gate 1 over history
.venv/bin/python scripts/test-digest.py --dry-run   # due-day digest plan; without the flag writes REAL events
```

## Development workflow

Open a PR rather than committing to `main` (auto-deploy watches `main`):
branch off `main`, implement + verify, then use the `/pr-open` skill.

## Terraform

Use the `/terraform-plan` and `/terraform-apply` skills — they are repo-aware
and operate on this repo's `terraform/` when run from here. `terraform.tfvars`
is gitignored — holds the Asana project/section GIDs, `tasks_db_password`, and
(post-registration) `asana_webhook_secret`. After an apply that first creates
the database, run `scripts/migrate_db.py` (see README first-time setup).
