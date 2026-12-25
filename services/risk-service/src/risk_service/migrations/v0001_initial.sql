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
CREATE TABLE risk_assessments (
    id               uuid PRIMARY KEY,
    transaction_id   uuid         NOT NULL,
    kind             text         NOT NULL CHECK (kind IN ('INLINE','RESCORE')),
    decision         text         NOT NULL CHECK (decision IN ('APPROVE','REVIEW','REJECT')),
    score            numeric(6,5) CHECK (score BETWEEN 0 AND 1),
    reasons          jsonb        NOT NULL,
    features         jsonb        NOT NULL,
    feature_version  text         NOT NULL,
    rules_version    text         NOT NULL,
    model_version    text,
    duration_ms      integer      NOT NULL,
    created_at       timestamptz  NOT NULL DEFAULT now(),
    UNIQUE (transaction_id, kind)
);
CREATE TABLE risk_rules (
    code       text        NOT NULL,
    version    integer     NOT NULL,
    parameters jsonb       NOT NULL,
    action     text        NOT NULL CHECK (action IN ('REVIEW','REJECT')),
    enabled    boolean     NOT NULL DEFAULT true,
    created_by uuid        NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (code, version)
);
INSERT INTO risk_rules (code, version, parameters, action, created_by)
SELECT code, 1, parameters::jsonb, action, '00000000-0000-7000-8000-000000000000' FROM (VALUES
    ('LARGE_AMOUNT',        '{"amount": "5000", "times": 5}',                        'REVIEW'),
    ('HIGH_FREQUENCY',      '{"count": 10}',                                         'REVIEW'),
    ('EXTREME_FREQUENCY',   '{"count": 50}',                                         'REJECT'),
    ('DORMANT_ACTIVITY',    '{"amount": "1000", "days": 90}',                        'REVIEW'),
    ('UNUSUAL_TIME',        '{"amount": "1000", "min_history": 100, "percent": 1}',  'REVIEW'),
    ('REPEATED_FAILURES',   '{"count": 5}',                                          'REVIEW'),
    ('NEW_RECIPIENT_LARGE', '{"amount": "2000"}',                                    'REVIEW'),
    ('RAPID_PASS_THROUGH',  '{"amount": "1000", "percent": 80}',                     'REVIEW'),
    ('NEW_ACCOUNT_LARGE',   '{"amount": "1000", "days": 7}',                         'REVIEW')
) AS rules (code, parameters, action);
CREATE TABLE risk_reviews (
    id                  uuid PRIMARY KEY,
    transaction_id      uuid        NOT NULL UNIQUE,
    status              text        NOT NULL DEFAULT 'OPEN'
                        CHECK (status IN ('OPEN','ESCALATED','APPROVED','REJECTED','CLOSED')),
    transaction_summary jsonb       NOT NULL,
    escalated_by        uuid,
    decided_by          uuid,
    comment             text,
    version             bigint      NOT NULL DEFAULT 1,
    expires_at          timestamptz NOT NULL,
    created_at          timestamptz NOT NULL DEFAULT now(),
    decided_at          timestamptz,
    CHECK (status NOT IN ('APPROVED','REJECTED') OR (decided_by IS NOT NULL AND comment IS NOT NULL)),
    CHECK (escalated_by IS NULL OR decided_by IS NULL OR escalated_by <> decided_by)
);
CREATE INDEX risk_reviews_queue_idx ON risk_reviews (created_at) WHERE status IN ('OPEN','ESCALATED');
CREATE TABLE risk_transactions (
    transaction_id         uuid PRIMARY KEY,
    type                   text          NOT NULL,
    source_account_id      uuid          NOT NULL,
    destination_account_id uuid          NOT NULL,
    amount                 numeric(20,4) NOT NULL,
    status                 text          NOT NULL,
    version                bigint        NOT NULL,
    created_at             timestamptz   NOT NULL
);
CREATE INDEX risk_tx_source_idx ON risk_transactions (source_account_id, created_at DESC);
CREATE INDEX risk_tx_destination_idx ON risk_transactions (destination_account_id, created_at DESC);
CREATE TABLE risk_accounts (
    account_id uuid PRIMARY KEY,
    opened_at  timestamptz NOT NULL
);
CREATE TABLE model_deployments (
    model_version  text PRIMARY KEY,
    artifact_uri   text        NOT NULL,
    sha256         text        NOT NULL CHECK (sha256 ~ '^[0-9a-f]{64}$'),
    feature_version text       NOT NULL,
    thresholds     jsonb       NOT NULL,
    metrics        jsonb       NOT NULL,
    status         text        NOT NULL CHECK (status IN ('SHADOW','ACTIVE','RETIRED')),
    deployed_by    uuid        NOT NULL,
    deployed_at    timestamptz NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX one_active_model_uq ON model_deployments (status) WHERE status = 'ACTIVE';
