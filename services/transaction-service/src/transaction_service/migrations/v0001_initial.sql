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
CREATE TABLE transactions (
    id                      uuid PRIMARY KEY,
    type                    text          NOT NULL
                            CHECK (type IN ('TRANSFER','DEPOSIT','REVERSAL','ADJUSTMENT')),
    status                  text          NOT NULL DEFAULT 'PENDING',
    source_account_id       uuid          NOT NULL,
    destination_account_id  uuid          NOT NULL,
    source_owner_id         uuid,
    destination_owner_id    uuid,
    amount                  numeric(20,4) NOT NULL CHECK (amount > 0),
    currency                char(3)       NOT NULL CHECK (currency ~ '^[A-Z]{3}$'),
    description             text          CHECK (length(description) <= 140),
    reason_code             text,
    risk_mode               text          CHECK (risk_mode IN ('NORMAL','RULES_ONLY','FALLBACK','SKIPPED')),
    risk_decision           text          CHECK (risk_decision IN ('APPROVE','REVIEW','REJECT')),
    risk_score              numeric(6,5)  CHECK (risk_score BETWEEN 0 AND 1),
    journal_id              uuid UNIQUE,
    reverses_transaction_id uuid REFERENCES transactions (id),
    external_reference      text UNIQUE,
    initiated_by            uuid          NOT NULL,
    correlation_id          uuid          NOT NULL,
    version                 bigint        NOT NULL DEFAULT 1,
    created_at              timestamptz   NOT NULL DEFAULT now(),
    updated_at              timestamptz   NOT NULL DEFAULT now(),
    posted_at               timestamptz,
    completed_at            timestamptz,
    expires_at              timestamptz   NOT NULL,
    CHECK (source_account_id <> destination_account_id),
    CHECK ((type = 'REVERSAL') = (reverses_transaction_id IS NOT NULL)),
    CHECK (status NOT IN ('POSTED','COMPLETED','REVERSED') OR journal_id IS NOT NULL),
    CHECK (status NOT IN ('REJECTED','FAILED','CANCELLED','EXPIRED')
           OR (reason_code IS NOT NULL AND journal_id IS NULL)),
    CHECK (NOT (type = 'REVERSAL' AND status = 'REVERSED'))
);
CREATE INDEX transactions_source_idx ON transactions (source_account_id, id DESC);
CREATE INDEX transactions_destination_idx ON transactions (destination_account_id, id DESC);
CREATE INDEX transactions_open_idx ON transactions (status, expires_at)
    WHERE status IN ('PENDING','VALIDATING','RISK_CHECK','UNDER_REVIEW','PROCESSING','POSTED');
-- At most one live or successful reversal per original transaction
CREATE UNIQUE INDEX transactions_one_reversal_uq ON transactions (reverses_transaction_id)
    WHERE reverses_transaction_id IS NOT NULL
      AND status NOT IN ('REJECTED','FAILED','CANCELLED','EXPIRED');

CREATE TABLE transaction_transitions (
    from_status text NOT NULL,
    to_status   text NOT NULL,
    PRIMARY KEY (from_status, to_status)
);
INSERT INTO transaction_transitions VALUES
    ('PENDING','VALIDATING'), ('PENDING','CANCELLED'), ('PENDING','EXPIRED'),
    ('VALIDATING','RISK_CHECK'), ('VALIDATING','REJECTED'), ('VALIDATING','FAILED'),
    ('RISK_CHECK','PROCESSING'), ('RISK_CHECK','UNDER_REVIEW'),
    ('RISK_CHECK','REJECTED'), ('RISK_CHECK','FAILED'),
    ('UNDER_REVIEW','PROCESSING'), ('UNDER_REVIEW','REJECTED'),
    ('UNDER_REVIEW','CANCELLED'), ('UNDER_REVIEW','EXPIRED'),
    ('PROCESSING','POSTED'), ('PROCESSING','REJECTED'), ('PROCESSING','FAILED'),
    ('POSTED','COMPLETED'),
    ('COMPLETED','REVERSED');

CREATE TABLE transaction_status_history (
    id             bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    transaction_id uuid        NOT NULL REFERENCES transactions (id),
    from_status    text,
    to_status      text        NOT NULL,
    reason_code    text,
    version        bigint      NOT NULL,
    changed_at     timestamptz NOT NULL DEFAULT clock_timestamp(),
    UNIQUE (transaction_id, version)
);

CREATE FUNCTION guard_transaction() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'INSERT' THEN
        IF NEW.status <> 'PENDING' THEN
            RAISE EXCEPTION 'transaction must start as PENDING' USING ERRCODE = 'check_violation';
        END IF;
        RETURN NEW;
    END IF;
    IF (NEW.id, NEW.type, NEW.source_account_id, NEW.destination_account_id, NEW.amount,
        NEW.currency, NEW.initiated_by, NEW.reverses_transaction_id)
       IS DISTINCT FROM
       (OLD.id, OLD.type, OLD.source_account_id, OLD.destination_account_id, OLD.amount,
        OLD.currency, OLD.initiated_by, OLD.reverses_transaction_id) THEN
        RAISE EXCEPTION 'transaction terms are immutable' USING ERRCODE = 'check_violation';
    END IF;
    IF NEW.version <> OLD.version + 1 THEN
        RAISE EXCEPTION 'version must increase by one' USING ERRCODE = 'check_violation';
    END IF;
    IF NEW.status <> OLD.status AND NOT EXISTS (
        SELECT 1 FROM transaction_transitions
        WHERE from_status = OLD.status AND to_status = NEW.status) THEN
        RAISE EXCEPTION 'illegal transition % -> %', OLD.status, NEW.status
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER transactions_guard BEFORE INSERT OR UPDATE ON transactions
    FOR EACH ROW EXECUTE FUNCTION guard_transaction();

CREATE FUNCTION record_transaction_status() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'INSERT' THEN
        INSERT INTO transaction_status_history (transaction_id, from_status, to_status, reason_code, version)
        VALUES (NEW.id, NULL, NEW.status, NEW.reason_code, NEW.version);
    ELSIF NEW.status <> OLD.status THEN
        INSERT INTO transaction_status_history (transaction_id, from_status, to_status, reason_code, version)
        VALUES (NEW.id, OLD.status, NEW.status, NEW.reason_code, NEW.version);
    END IF;
    RETURN NULL;
END $$;
CREATE TRIGGER transactions_history AFTER INSERT OR UPDATE ON transactions
    FOR EACH ROW EXECUTE FUNCTION record_transaction_status();

CREATE TABLE saga_instances (
    id              uuid PRIMARY KEY,
    transaction_id  uuid        NOT NULL UNIQUE REFERENCES transactions (id),
    step            text        NOT NULL
                    CHECK (step IN ('START','VALIDATE','RISK','RESERVE','AWAIT_REVIEW','POST','FINALISE','COMPENSATE','DONE')),
    status          text        NOT NULL
                    CHECK (status IN ('RUNNING','WAITING','COMPENSATING','COMPLETED','COMPENSATED')),
    post_attempted  boolean     NOT NULL DEFAULT false,
    attempts        integer     NOT NULL DEFAULT 0,
    next_attempt_at timestamptz NOT NULL DEFAULT now(),
    locked_by       text,
    locked_until    timestamptz,
    version         bigint      NOT NULL DEFAULT 1,
    context         jsonb       NOT NULL DEFAULT '{}'::jsonb,
    last_error      text,
    created_at      timestamptz NOT NULL DEFAULT now(),
    updated_at      timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX saga_due_idx ON saga_instances (next_attempt_at)
    WHERE status IN ('RUNNING','COMPENSATING');

CREATE TABLE limit_usage (
    kind       text          NOT NULL CHECK (kind IN ('DAILY','RISK_FALLBACK')),
    account_id uuid          NOT NULL,
    usage_date date          NOT NULL,
    used       numeric(20,4) NOT NULL DEFAULT 0 CHECK (used >= 0),
    PRIMARY KEY (kind, account_id, usage_date)
);
CREATE TABLE limit_reservations (
    transaction_id uuid          NOT NULL REFERENCES transactions (id),
    kind           text          NOT NULL CHECK (kind IN ('DAILY','RISK_FALLBACK')),
    account_id     uuid          NOT NULL,
    usage_date     date          NOT NULL,
    amount         numeric(20,4) NOT NULL CHECK (amount > 0),
    released_at    timestamptz,
    PRIMARY KEY (transaction_id, kind)
);

CREATE TABLE approval_requests (
    id             uuid PRIMARY KEY,
    kind           text        NOT NULL CHECK (kind IN ('REVERSAL','ADJUSTMENT','DEPOSIT')),
    payload        jsonb       NOT NULL,
    reason         text        NOT NULL,
    status         text        NOT NULL DEFAULT 'PENDING'
                   CHECK (status IN ('PENDING','APPROVED','REJECTED','EXPIRED')),
    requested_by   uuid        NOT NULL,
    decided_by     uuid,
    decided_at     timestamptz,
    decision_note  text,
    transaction_id uuid UNIQUE REFERENCES transactions (id),
    expires_at     timestamptz NOT NULL,
    created_at     timestamptz NOT NULL DEFAULT now(),
    CHECK (decided_by IS NULL OR decided_by <> requested_by),
    CHECK (status NOT IN ('APPROVED','REJECTED') OR decided_by IS NOT NULL),
    CHECK ((status = 'APPROVED') = (transaction_id IS NOT NULL))
);

CREATE TABLE account_refs (
    account_id uuid PRIMARY KEY,
    owner_id   uuid    NOT NULL,
    status     text    NOT NULL,
    currency   char(3) NOT NULL,
    version    bigint  NOT NULL
);
CREATE INDEX account_refs_owner_idx ON account_refs (owner_id);

GRANT SELECT, INSERT, UPDATE ON transactions, saga_instances, limit_usage, limit_reservations,
    approval_requests, account_refs, idempotency_keys TO transaction_app;
GRANT SELECT ON transaction_transitions TO transaction_app;
GRANT SELECT, INSERT ON transaction_status_history TO transaction_app;
GRANT SELECT, INSERT, UPDATE, DELETE ON outbox_events, inbox_events TO transaction_app;

CREATE SCHEMA recon_v1;
CREATE VIEW recon_v1.transactions AS
    SELECT id, type, status, amount, currency, source_account_id, destination_account_id,
           journal_id, created_at, updated_at
    FROM transactions;
CREATE VIEW recon_v1.sagas AS
    SELECT transaction_id, step, status, attempts, updated_at FROM saga_instances;
GRANT USAGE ON SCHEMA recon_v1 TO recon_reader;
GRANT SELECT ON ALL TABLES IN SCHEMA recon_v1 TO recon_reader;
