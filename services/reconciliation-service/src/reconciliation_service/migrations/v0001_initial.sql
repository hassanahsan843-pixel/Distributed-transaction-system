-- Source: docs/implementation/TECHNICAL-BLUEPRINT.md section 3. A test compares the two.
CREATE TABLE outbox_events (
    id                bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    event_id          uuid        NOT NULL UNIQUE,
    topic             text        NOT NULL,
    partition_key     text        NOT NULL,
    event_type        text        NOT NULL,
    aggregate_type    text        NOT NULL,
    aggregate_id      uuid        NOT NULL,
    aggregate_version bigint      NOT NULL,
    payload           jsonb       NOT NULL,
    headers           jsonb       NOT NULL DEFAULT '{}'::jsonb,
    created_at        timestamptz NOT NULL DEFAULT now(),
    published_at      timestamptz,
    parked_at         timestamptz,
    attempts          integer     NOT NULL DEFAULT 0,
    last_error        text
);
CREATE INDEX outbox_pending_idx ON outbox_events (id)
    WHERE published_at IS NULL AND parked_at IS NULL;
CREATE INDEX outbox_published_idx ON outbox_events (published_at)
    WHERE published_at IS NOT NULL;
CREATE INDEX outbox_parked_idx ON outbox_events (id)
    WHERE parked_at IS NOT NULL;

CREATE TABLE inbox_events (
    consumer     text        NOT NULL,
    event_id     uuid        NOT NULL,
    event_type   text        NOT NULL,
    processed_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (consumer, event_id)
);
CREATE INDEX inbox_processed_idx ON inbox_events (processed_at);
CREATE TABLE reconciliation_runs (
    id            uuid PRIMARY KEY,
    trigger       text        NOT NULL CHECK (trigger IN ('SCHEDULED','MANUAL','RECOVERY')),
    status        text        NOT NULL CHECK (status IN ('RUNNING','PASSED','DISCREPANCIES','FAILED')),
    cutoff_at     timestamptz NOT NULL,
    checks        jsonb       NOT NULL DEFAULT '{}'::jsonb,
    requested_by  uuid,
    error         text,
    started_at    timestamptz NOT NULL DEFAULT now(),
    finished_at   timestamptz
);
CREATE UNIQUE INDEX one_running_run_uq ON reconciliation_runs (status) WHERE status = 'RUNNING';
CREATE TABLE reconciliation_discrepancies (
    id           uuid PRIMARY KEY,
    fingerprint  text        NOT NULL,
    first_run_id uuid        NOT NULL REFERENCES reconciliation_runs (id),
    last_run_id  uuid        NOT NULL REFERENCES reconciliation_runs (id),
    type         text        NOT NULL CHECK (type IN (
                 'BALANCE_MISMATCH','HOLD_MISMATCH','UNBALANCED_JOURNAL','TRIAL_BALANCE',
                 'MISSING_JOURNAL','UNEXPECTED_JOURNAL','AMOUNT_MISMATCH','DUPLICATE_POSTING',
                 'STUCK_TRANSACTION','ORPHAN_HOLD','VERSION_GAP')),
    severity     text        NOT NULL CHECK (severity IN ('CRITICAL','HIGH','MEDIUM')),
    entity_id    uuid,
    expected     jsonb       NOT NULL,
    actual       jsonb       NOT NULL,
    status       text        NOT NULL DEFAULT 'OPEN'
                 CHECK (status IN ('OPEN','INVESTIGATING','RESOLVED','ACCEPTED')),
    notes        jsonb       NOT NULL DEFAULT '[]'::jsonb,
    updated_by   uuid,
    version      bigint      NOT NULL DEFAULT 1,
    detected_at  timestamptz NOT NULL DEFAULT now(),
    resolved_at  timestamptz
);
CREATE UNIQUE INDEX one_open_discrepancy_uq ON reconciliation_discrepancies (fingerprint)
    WHERE status IN ('OPEN','INVESTIGATING');
