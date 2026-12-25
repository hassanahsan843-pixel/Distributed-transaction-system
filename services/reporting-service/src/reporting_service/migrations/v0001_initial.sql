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
CREATE TABLE fact_transactions (
    transaction_id         uuid          NOT NULL,
    created_at             timestamptz   NOT NULL,
    type                   text          NOT NULL,
    status                 text          NOT NULL,
    reason_code            text,
    amount                 numeric(20,4) NOT NULL,
    currency               char(3)       NOT NULL,
    source_account_id      uuid          NOT NULL,
    destination_account_id uuid          NOT NULL,
    risk_score             numeric(6,5),
    completed_at           timestamptz,
    version                bigint        NOT NULL,
    PRIMARY KEY (transaction_id, created_at)
) PARTITION BY RANGE (created_at);
CREATE TABLE fact_transactions_default PARTITION OF fact_transactions DEFAULT;
CREATE INDEX fact_tx_created_idx ON fact_transactions (created_at);

CREATE TABLE balance_history (
    account_id  uuid          NOT NULL,
    version     bigint        NOT NULL,
    posted      numeric(20,4) NOT NULL,
    held        numeric(20,4) NOT NULL,
    occurred_at timestamptz   NOT NULL,
    PRIMARY KEY (account_id, version)
);
CREATE TABLE dim_accounts (
    account_id uuid PRIMARY KEY,
    owner_id   uuid    NOT NULL,
    currency   char(3) NOT NULL
);

CREATE TABLE dead_letters (
    id                 uuid PRIMARY KEY,
    consumer           text        NOT NULL,
    source_partition   integer     NOT NULL,
    source_offset      bigint      NOT NULL,
    event_id           text,
    event_type         text,
    message_key        text,
    payload            jsonb,
    original_topic     text        NOT NULL,
    original_partition integer,
    original_offset    bigint,
    error              text        NOT NULL,
    attempts           integer     NOT NULL,
    failed_at          timestamptz NOT NULL,
    status             text        NOT NULL DEFAULT 'NEW' CHECK (status IN ('NEW','REPLAYED')),
    replayed_by        uuid,
    replayed_at        timestamptz,
    UNIQUE (consumer, source_partition, source_offset)
);

CREATE TABLE rollup_minute (
    bucket          timestamptz   NOT NULL,
    currency        char(3)       NOT NULL,
    created_count   integer       NOT NULL,
    completed_count integer       NOT NULL,
    rejected_count  integer       NOT NULL,
    failed_count    integer       NOT NULL,
    completed_value numeric(24,4) NOT NULL,
    latency_p95_ms  integer,
    computed_at     timestamptz   NOT NULL DEFAULT now(),
    PRIMARY KEY (bucket, currency)
);
CREATE TABLE rollup_dirty (
    bucket   timestamptz PRIMARY KEY,
    since    timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE report_jobs (
    id           uuid PRIMARY KEY,
    kind         text        NOT NULL,
    parameters   jsonb       NOT NULL,
    requested_by uuid        NOT NULL,
    status       text        NOT NULL DEFAULT 'QUEUED'
                 CHECK (status IN ('QUEUED','RUNNING','READY','FAILED')),
    object_key   text,
    data_as_of   timestamptz,
    error        text,
    created_at   timestamptz NOT NULL DEFAULT now(),
    finished_at  timestamptz
);

CREATE SCHEMA audit;
CREATE TABLE audit.chain_heads (
    chain_id  integer PRIMARY KEY,
    last_seq  bigint NOT NULL,
    last_hash bytea  NOT NULL
);
CREATE TABLE audit.audit_logs (
    chain_id       integer     NOT NULL,
    seq            bigint      NOT NULL,
    event_id       uuid        NOT NULL UNIQUE,
    occurred_at    timestamptz NOT NULL,
    producer       text        NOT NULL,
    actor_id       text,
    actor_type     text        NOT NULL CHECK (actor_type IN ('USER','SERVICE','ANONYMOUS')),
    actor_roles    text[]      NOT NULL DEFAULT '{}',
    action         text        NOT NULL,
    target_type    text,
    target_id      text,
    outcome        text        NOT NULL CHECK (outcome IN ('SUCCESS','DENIED','FAILURE')),
    reason         text,
    source_ip      text,
    correlation_id uuid        NOT NULL,
    details        jsonb       NOT NULL DEFAULT '{}'::jsonb,
    prev_hash      bytea       NOT NULL,
    hash           bytea       NOT NULL,
    PRIMARY KEY (chain_id, seq)
);
CREATE INDEX audit_correlation_idx ON audit.audit_logs (correlation_id);
CREATE INDEX audit_actor_idx ON audit.audit_logs (actor_id, occurred_at DESC);
CREATE INDEX audit_target_idx ON audit.audit_logs (target_id, occurred_at DESC);
CREATE FUNCTION audit.refuse_change() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'audit log is append-only' USING ERRCODE = 'insufficient_privilege';
END $$;
CREATE TRIGGER audit_immutable BEFORE UPDATE OR DELETE ON audit.audit_logs
    FOR EACH ROW EXECUTE FUNCTION audit.refuse_change();
CREATE TRIGGER audit_no_truncate BEFORE TRUNCATE ON audit.audit_logs
    FOR EACH STATEMENT EXECUTE FUNCTION audit.refuse_change();
GRANT USAGE ON SCHEMA audit TO reporting_app;
GRANT SELECT, INSERT ON audit.audit_logs TO reporting_app;
GRANT SELECT, INSERT, UPDATE ON audit.chain_heads TO reporting_app;

-- Used only while the read models are built again (section 6.8)
CREATE SCHEMA rebuild;
CREATE TABLE rebuild.fact_transactions (LIKE public.fact_transactions INCLUDING ALL);
CREATE TABLE rebuild.balance_history (LIKE public.balance_history INCLUDING ALL);
CREATE TABLE rebuild.dim_accounts (LIKE public.dim_accounts INCLUDING ALL);
GRANT USAGE ON SCHEMA rebuild TO reporting_app;
GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA rebuild TO reporting_app;
