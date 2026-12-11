CREATE TABLE IF NOT EXISTS tasks (
    task_gid     TEXT PRIMARY KEY,
    message_id   TEXT UNIQUE NOT NULL,
    category     TEXT NOT NULL,
    importance   TEXT NOT NULL,
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    completed_at TIMESTAMPTZ,
    escalated_at TIMESTAMPTZ
);

CREATE TABLE IF NOT EXISTS asana_tag_cache (
    tag_name TEXT PRIMARY KEY,
    tag_gid  TEXT NOT NULL
);

-- Semantic-search corpus: one row per workspace task (incl. manual ones).
-- embedding NULL = embed pending/failed; healed by scripts/backfill_embeddings.py.
CREATE EXTENSION IF NOT EXISTS vector;

CREATE TABLE IF NOT EXISTS task_index (
    task_gid      TEXT PRIMARY KEY,
    title         TEXT NOT NULL,
    notes         TEXT NOT NULL DEFAULT '',
    project       TEXT,
    completed     BOOLEAN NOT NULL DEFAULT false,
    due_on        DATE,
    permalink_url TEXT,
    content_hash  TEXT NOT NULL,
    embedding     vector(768),
    updated_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- Gate-2 audit trail: emails that passed the policy gate but were judged
-- moot by the triage agent (source='agent') or the no-action phrase veto
-- (source='phrase'). related_task_gid is set when the email was attached
-- to an existing task as a comment instead. evidence = the agent's list.
CREATE TABLE IF NOT EXISTS suppressed_emails (
    message_id       TEXT PRIMARY KEY,
    category         TEXT NOT NULL,
    importance       TEXT NOT NULL,
    subject          TEXT,
    sender           TEXT,
    reason           TEXT NOT NULL,
    source           TEXT NOT NULL,
    related_task_gid TEXT,
    evidence         JSONB,
    created_at       TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- Due-day digest (docs/superpowers/specs/2026-09-03-due-day-digest-design.md).
-- One row per calendar event this service created for a (day, calendar):
-- REQUIRED for the digest to run — without it we cannot tell our events
-- from anything else on the calendar, so a DB outage skips the rebuild.
CREATE TABLE IF NOT EXISTS due_day_events (
    day          DATE  NOT NULL,
    calendar_id  TEXT  NOT NULL,
    event_id     TEXT  NOT NULL,
    content_hash TEXT  NOT NULL,
    task_gids    JSONB NOT NULL,
    updated_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (day, calendar_id)
);

-- Haiku-condensed bullets per task, keyed on a hash of name + html_notes.
CREATE TABLE IF NOT EXISTS task_bullets (
    task_gid     TEXT PRIMARY KEY,
    content_hash TEXT NOT NULL,
    bullets      JSONB NOT NULL,
    updated_at   TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- Single-row rebuild state: the Asana webhook sets dirty_at; POST /digest
-- rebuilds when dirty_at > last_rebuilt_at or the last rebuild is stale.
CREATE TABLE IF NOT EXISTS digest_state (
    id              BOOLEAN PRIMARY KEY DEFAULT true CHECK (id),
    dirty_at        TIMESTAMPTZ,
    last_rebuilt_at TIMESTAMPTZ
);

-- One Asana webhook per managed project, each with its own X-Hook-Secret
-- (docs/superpowers/specs/2026-09-08-cross-project-recurrence-design.md, D3).
-- Written at handshake time keyed on project_gid, because the webhook gid
-- does not exist until the registering POST returns.
CREATE TABLE IF NOT EXISTS asana_webhooks (
    project_gid   TEXT PRIMARY KEY,
    webhook_gid   TEXT,
    secret        TEXT NOT NULL,
    registered_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- Deterministic Asana facts for every task in a managed project (and their
-- subtasks). Rewritten on every gather. priority is the [PX] prefix or NULL.
CREATE TABLE IF NOT EXISTS task_facts (
    task_gid           TEXT PRIMARY KEY,
    project_gid        TEXT,
    project_name       TEXT,
    parent_gid         TEXT,
    name               TEXT NOT NULL,
    permalink_url      TEXT,
    priority           TEXT,                 -- 'P0'..'P3' or NULL
    due_on             DATE,
    due_at             TIMESTAMPTZ,
    start_on           DATE,
    started_at         DATE,                 -- "Started at" custom field
    story_points       INTEGER,              -- "Story points" custom field
    points_estimated   INTEGER,              -- what enrichment wrote, once; NULL = never
    completed          BOOLEAN NOT NULL DEFAULT false,
    completed_at       TIMESTAMPTZ,
    created_at         TIMESTAMPTZ NOT NULL,
    modified_at        TIMESTAMPTZ NOT NULL,
    tags               JSONB NOT NULL DEFAULT '[]',   -- names
    dependencies       JSONB NOT NULL DEFAULT '[]',   -- gids
    dependents         JSONB NOT NULL DEFAULT '[]',   -- gids
    num_open_subtasks  INTEGER NOT NULL DEFAULT 0,
    content_hash       TEXT NOT NULL,        -- D5 hash of the text this gather saw
    fetched_at         TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- Model output, cached by content hash. Never carries manual state.
CREATE TABLE IF NOT EXISTS task_enrichment (
    task_gid     TEXT PRIMARY KEY,
    content_hash TEXT NOT NULL,
    raw          JSONB NOT NULL,             -- verbatim model JSON
    model        TEXT NOT NULL,
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- Manual state, written only by PUT /tasks/{gid}/overrides (D5 field
-- overrides; D11 pinned_rank / snooze_until). Survives re-enrichment and
-- re-gathering; pinned_rank is cleared by the subscriber on completion.
CREATE TABLE IF NOT EXISTS task_overrides (
    task_gid     TEXT PRIMARY KEY,
    overrides    JSONB NOT NULL DEFAULT '{}',   -- {waiting_on, impact, energy, story_points, due_date_inferred, ...}
    pinned_rank  INTEGER,
    snooze_until DATE,
    updated_at   TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- The whole scored set, rewritten on every rescore. GET /ranking and
-- POST /next read only this.
CREATE TABLE IF NOT EXISTS task_scores (
    task_gid     TEXT PRIMARY KEY,
    scored_at    TIMESTAMPTZ NOT NULL,
    today        DATE NOT NULL,
    bucket       TEXT NOT NULL,   -- 'next' | 'nudge' | 'snoozed' | 'excluded:blocked' | 'excluded:parent' | 'excluded:completed'
    score        DOUBLE PRECISION,
    position     INTEGER NOT NULL, -- 1-based order in the full ranking (pins first at their rank, then by score)
    rank         INTEGER,         -- position within the default `next` selection, NULL if not selected
    components   JSONB NOT NULL,  -- P,U,I,B,A,C, points, points_source, effort_days, effective_due, soft,
                                  -- days_until_due, slack, simulated_start, effective_slack, days_stale,
                                  -- energy, unenriched, override {pinned_rank?, snooze_until?, fields: [...]}
    overcommitted BOOLEAN NOT NULL DEFAULT false,
    stale         BOOLEAN NOT NULL DEFAULT false,
    stale_reason  TEXT
);

-- Run log. `top` is the default selection (the ranked picks) — capped at
-- TOP_N_LOGGED for event runs, uncapped for the daily run, which is the one
-- deferrals are counted against (D8); a manual run is what POST /next
-- returned. The full ranking of a daily run is in task_scores_history.
CREATE TABLE IF NOT EXISTS prioritize_runs (
    run_id      BIGSERIAL PRIMARY KEY,
    kind        TEXT NOT NULL,               -- 'event' | 'daily' | 'manual'
    ran_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    today       DATE NOT NULL,
    trigger_gid TEXT,
    top         JSONB NOT NULL               -- [{gid, rank, score, components, started}]
);
-- Fingerprint of config/prioritize.toml in effect, so a shift in scores can
-- be told apart from a retune. NULL on runs older than the column.
ALTER TABLE prioritize_runs ADD COLUMN IF NOT EXISTS config_hash TEXT;

-- Audit: the whole of task_scores as each daily run left it — every bucket,
-- not just the picks — so a task's position can be traced day by day.
-- Append-only; a few hundred rows a day.
CREATE TABLE IF NOT EXISTS task_scores_history (
    run_id        BIGINT NOT NULL REFERENCES prioritize_runs (run_id),
    task_gid      TEXT NOT NULL,
    scored_at     TIMESTAMPTZ NOT NULL,
    today         DATE NOT NULL,
    bucket        TEXT NOT NULL,
    score         DOUBLE PRECISION,
    position      INTEGER NOT NULL,
    rank          INTEGER,
    components    JSONB NOT NULL,
    overcommitted BOOLEAN NOT NULL,
    stale         BOOLEAN NOT NULL,
    stale_reason  TEXT,
    PRIMARY KEY (run_id, task_gid)
);
CREATE INDEX IF NOT EXISTS task_scores_history_gid_idx ON task_scores_history (task_gid, today);

-- Audit: every change to task_overrides, append-only. `patch` is what was
-- asked for (null = cleared), `result` the row it left behind.
CREATE TABLE IF NOT EXISTS task_override_events (
    event_id  BIGSERIAL PRIMARY KEY,
    task_gid  TEXT NOT NULL,
    at        TIMESTAMPTZ NOT NULL DEFAULT now(),
    patch     JSONB NOT NULL,
    result    JSONB NOT NULL,              -- {overrides, pinned_rank, snooze_until}
    source    TEXT NOT NULL                -- 'api' | 'completion'
);
CREATE INDEX IF NOT EXISTS task_override_events_gid_idx ON task_override_events (task_gid, at);

-- Feedback: deferrals and the completion snapshot calibrate reads.
CREATE TABLE IF NOT EXISTS task_stats (
    task_gid             TEXT PRIMARY KEY,
    project_name         TEXT,
    times_deferred       INTEGER NOT NULL DEFAULT 0,
    last_offered         DATE,
    started_at           DATE,
    completed_at         TIMESTAMPTZ,
    points_at_completion INTEGER,
    points_estimated     INTEGER,
    cycle_days           DOUBLE PRECISION     -- completed_at - started_at, NULL if never started
);

-- Strategy layer (docs/superpowers/specs/2026-10-09-strategy-layer-design.md)
ALTER TABLE task_facts ADD COLUMN IF NOT EXISTS serves_estimated JSONB;        -- D5: NULL = never judged for write-back
ALTER TABLE task_facts ADD COLUMN IF NOT EXISTS target_date DATE;              -- "Target date" custom field (hard-due-dates-only D1)
ALTER TABLE task_enrichment ADD COLUMN IF NOT EXISTS strategy_hash TEXT;       -- D4
ALTER TABLE tasks ADD COLUMN IF NOT EXISTS serves_estimated JSONB;             -- D14: gate-2 draft at creation
ALTER TABLE suppressed_emails ADD COLUMN IF NOT EXISTS web_link TEXT;          -- D14: the restore link
ALTER TABLE suppressed_emails ADD COLUMN IF NOT EXISTS restored_at TIMESTAMPTZ;
ALTER TABLE suppressed_emails ADD COLUMN IF NOT EXISTS restored_task_gid TEXT;

CREATE TABLE IF NOT EXISTS goal_reports (
    id            BIGSERIAL PRIMARY KEY,
    goal_id       TEXT NOT NULL,
    value         DOUBLE PRECISION NOT NULL,
    period_start  DATE,
    reported_at   TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS goal_reports_goal_idx ON goal_reports (goal_id, reported_at DESC);

CREATE TABLE IF NOT EXISTS goal_overrides (
    goal_id       TEXT PRIMARY KEY,
    mute_until    DATE,
    updated_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- The parsed strategy as the daily tick last saw it, so the tasks-api and
-- the webhook CF read goals from the database and never mount the secret
-- (spec D1: only tasks-prioritize mounts it). One row.
CREATE TABLE IF NOT EXISTS strategy_snapshot (
    id            INTEGER PRIMARY KEY DEFAULT 1 CHECK (id = 1),
    text_hash     TEXT NOT NULL,
    last_reviewed DATE,
    findings      JSONB NOT NULL DEFAULT '[]',
    goals         JSONB NOT NULL DEFAULT '[]',   -- [{id, kind, weight, horizon}]
    updated_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- One row per goal per day: leads, lag, tripwires, signals (raw, effective,
-- consecutive_days, state, tasks), below_the_line, muted_until, next_step,
-- diagnosis. Written by the daily tick (D7).
CREATE TABLE IF NOT EXISTS goal_state (
    goal_id       TEXT NOT NULL,
    day           DATE NOT NULL,
    kind          TEXT NOT NULL,
    state         JSONB NOT NULL,
    strategy_hash TEXT NOT NULL,
    PRIMARY KEY (goal_id, day)
);
