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
CREATE TABLE idempotency_keys (
    user_id         uuid        NOT NULL,
    idempotency_key text        NOT NULL CHECK (length(idempotency_key) BETWEEN 16 AND 128),
    request_hash    bytea       NOT NULL CHECK (octet_length(request_hash) = 32),
    resource_type   text        NOT NULL,
    resource_id     uuid        NOT NULL,
    response_status smallint    NOT NULL,
    response_body   jsonb,
    created_at      timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (user_id, idempotency_key)
);
CREATE TABLE accounts (
    id                 uuid PRIMARY KEY,
    owner_id           uuid          NOT NULL,
    account_number     text          NOT NULL UNIQUE CHECK (account_number ~ '^[0-9]{12}$'),
    type               text          NOT NULL CHECK (type IN ('CHECKING','SAVINGS','BUSINESS')),
    currency           char(3)       NOT NULL CHECK (currency ~ '^[A-Z]{3}$'),
    status             text          NOT NULL DEFAULT 'PENDING_ACTIVATION'
                       CHECK (status IN ('PENDING_ACTIVATION','ACTIVE','SUSPENDED','CLOSED')),
    display_name       text          NOT NULL CHECK (length(display_name) BETWEEN 1 AND 60),
    owner_masked_name  text          NOT NULL,
    per_transfer_limit numeric(20,4) NOT NULL DEFAULT 10000 CHECK (per_transfer_limit > 0),
    daily_limit        numeric(20,4) NOT NULL DEFAULT 25000 CHECK (daily_limit > 0),
    version            bigint        NOT NULL DEFAULT 1,
    created_at         timestamptz   NOT NULL DEFAULT now(),
    updated_at         timestamptz   NOT NULL DEFAULT now(),
    CHECK (daily_limit >= per_transfer_limit)
);
CREATE INDEX accounts_owner_idx ON accounts (owner_id);

CREATE TABLE account_history (
    id             bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    account_id     uuid        NOT NULL REFERENCES accounts (id),
    field          text        NOT NULL CHECK (field IN ('status','limits')),
    old_value      jsonb,
    new_value      jsonb       NOT NULL,
    reason         text        NOT NULL,
    changed_by     uuid        NOT NULL,
    changed_at     timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX account_history_idx ON account_history (account_id, id);

CREATE TABLE limit_approvals (
    id                 uuid PRIMARY KEY,
    account_id         uuid          NOT NULL REFERENCES accounts (id),
    per_transfer_limit numeric(20,4) NOT NULL CHECK (per_transfer_limit > 0),
    daily_limit        numeric(20,4) NOT NULL CHECK (daily_limit >= per_transfer_limit),
    reason             text          NOT NULL,
    status             text          NOT NULL DEFAULT 'PENDING'
                       CHECK (status IN ('PENDING','APPROVED','REJECTED','EXPIRED')),
    requested_by       uuid          NOT NULL,
    decided_by         uuid,
    decided_at         timestamptz,
    expires_at         timestamptz   NOT NULL,
    created_at         timestamptz   NOT NULL DEFAULT now(),
    CHECK (decided_by IS NULL OR decided_by <> requested_by),
    CHECK (status NOT IN ('APPROVED','REJECTED') OR decided_by IS NOT NULL)
);

CREATE TABLE verified_users (
    user_id     uuid PRIMARY KEY,
    status      text   NOT NULL,
    masked_name text   NOT NULL,
    version     bigint NOT NULL
);
