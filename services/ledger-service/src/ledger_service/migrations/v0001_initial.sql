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
CREATE TABLE ledger_accounts (
    id             uuid PRIMARY KEY,
    kind           text        NOT NULL CHECK (kind IN ('CUSTOMER','SYSTEM')),
    code           text        NOT NULL UNIQUE,
    owner_id       uuid,
    normal_side    text        NOT NULL CHECK (normal_side IN ('DEBIT','CREDIT')),
    currency       char(3)     NOT NULL CHECK (currency ~ '^[A-Z]{3}$'),
    status         text        NOT NULL DEFAULT 'ACTIVE'
                   CHECK (status IN ('ACTIVE','SUSPENDED','CLOSED')),
    source_version bigint      NOT NULL DEFAULT 0,
    created_at     timestamptz NOT NULL DEFAULT now(),
    UNIQUE (id, currency),
    CHECK (kind = 'SYSTEM' OR (owner_id IS NOT NULL AND normal_side = 'CREDIT'))
);
INSERT INTO ledger_accounts (id, kind, code, normal_side, currency) VALUES
    ('00000000-0000-7000-8000-000000000001','SYSTEM','CASH_CLEARING_USD','DEBIT','USD'),
    ('00000000-0000-7000-8000-000000000002','SYSTEM','ADJUSTMENTS_USD','DEBIT','USD');

CREATE TABLE journal_transactions (
    id                  uuid PRIMARY KEY,
    transaction_id      uuid        NOT NULL UNIQUE,
    journal_type        text        NOT NULL
                        CHECK (journal_type IN ('TRANSFER','DEPOSIT','REVERSAL','ADJUSTMENT')),
    currency            char(3)     NOT NULL,
    reverses_journal_id uuid UNIQUE REFERENCES journal_transactions (id),
    correlation_id      uuid        NOT NULL,
    description         text,
    posted_at           timestamptz NOT NULL DEFAULT now(),
    created_xid         xid8        NOT NULL DEFAULT pg_current_xact_id(),
    UNIQUE (id, currency),
    CHECK ((journal_type = 'REVERSAL') = (reverses_journal_id IS NOT NULL))
);

CREATE TABLE journal_entries (
    id                bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    journal_id        uuid          NOT NULL,
    line_no           smallint      NOT NULL CHECK (line_no > 0),
    ledger_account_id uuid          NOT NULL,
    side              text          NOT NULL CHECK (side IN ('DEBIT','CREDIT')),
    amount            numeric(20,4) NOT NULL CHECK (amount > 0),
    currency          char(3)       NOT NULL,
    balance_after     numeric(20,4),
    account_version   bigint,
    created_at        timestamptz   NOT NULL DEFAULT now(),
    UNIQUE (journal_id, line_no),
    UNIQUE (ledger_account_id, account_version),
    -- Composite keys make a mixed-currency journal impossible
    FOREIGN KEY (journal_id, currency) REFERENCES journal_transactions (id, currency),
    FOREIGN KEY (ledger_account_id, currency) REFERENCES ledger_accounts (id, currency)
);
CREATE INDEX journal_entries_account_idx ON journal_entries (ledger_account_id, id);

-- Customer accounts only. System accounts have no row, so they are never a lock hotspot
CREATE TABLE balance_projections (
    ledger_account_id uuid PRIMARY KEY REFERENCES ledger_accounts (id),
    posted            numeric(20,4) NOT NULL DEFAULT 0,
    held              numeric(20,4) NOT NULL DEFAULT 0 CHECK (held >= 0),
    available         numeric(20,4) GENERATED ALWAYS AS (posted - held) STORED,
    version           bigint        NOT NULL DEFAULT 0,
    updated_at        timestamptz   NOT NULL DEFAULT now(),
    CONSTRAINT no_overspend CHECK (posted - held >= 0)
);

CREATE TABLE holds (
    id                uuid PRIMARY KEY,
    transaction_id    uuid          NOT NULL UNIQUE,
    ledger_account_id uuid          NOT NULL REFERENCES ledger_accounts (id),
    amount            numeric(20,4) NOT NULL CHECK (amount > 0),
    status            text          NOT NULL
                      CHECK (status IN ('ACTIVE','CAPTURED','RELEASED','EXPIRED')),
    expires_at        timestamptz   NOT NULL,
    created_at        timestamptz   NOT NULL DEFAULT now(),
    updated_at        timestamptz   NOT NULL DEFAULT now()
);
CREATE INDEX holds_active_idx ON holds (expires_at) WHERE status = 'ACTIVE';
CREATE INDEX holds_account_idx ON holds (ledger_account_id) WHERE status = 'ACTIVE';

-- 1. Entries can be added only in the database transaction that created their journal
CREATE FUNCTION guard_entry_insert() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM journal_transactions
                   WHERE id = NEW.journal_id AND created_xid = pg_current_xact_id()) THEN
        RAISE EXCEPTION 'journal % is closed or missing', NEW.journal_id
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER journal_entries_same_tx BEFORE INSERT ON journal_entries
    FOR EACH ROW EXECUTE FUNCTION guard_entry_insert();

CREATE FUNCTION guard_journal_insert() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    NEW.created_xid := pg_current_xact_id();
    RETURN NEW;
END $$;
CREATE TRIGGER journal_transactions_xid BEFORE INSERT ON journal_transactions
    FOR EACH ROW EXECUTE FUNCTION guard_journal_insert();

-- 2. Balance is checked at commit, when all entries are present
CREATE FUNCTION assert_journal_balanced(p_journal uuid) RETURNS void LANGUAGE plpgsql AS $$
DECLARE
    v_debits numeric; v_credits numeric; v_lines integer;
BEGIN
    SELECT coalesce(sum(amount) FILTER (WHERE side = 'DEBIT'), 0),
           coalesce(sum(amount) FILTER (WHERE side = 'CREDIT'), 0),
           count(*)
      INTO v_debits, v_credits, v_lines
      FROM journal_entries WHERE journal_id = p_journal;
    IF v_lines < 2 OR v_debits <> v_credits THEN
        RAISE EXCEPTION 'unbalanced journal %: debits %, credits %, lines %',
            p_journal, v_debits, v_credits, v_lines USING ERRCODE = 'check_violation';
    END IF;
END $$;
CREATE FUNCTION check_journal_header() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN PERFORM assert_journal_balanced(NEW.id); RETURN NULL; END $$;
CREATE FUNCTION check_journal_entry() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN PERFORM assert_journal_balanced(NEW.journal_id); RETURN NULL; END $$;
CREATE CONSTRAINT TRIGGER journal_balanced_header AFTER INSERT ON journal_transactions
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION check_journal_header();
CREATE CONSTRAINT TRIGGER journal_balanced_entry AFTER INSERT ON journal_entries
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION check_journal_entry();

-- 3. Append only
CREATE FUNCTION refuse_change() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION '% on % is not allowed: table is append-only', TG_OP, TG_TABLE_NAME
        USING ERRCODE = 'insufficient_privilege';
END $$;
CREATE TRIGGER journal_transactions_immutable BEFORE UPDATE OR DELETE ON journal_transactions
    FOR EACH ROW EXECUTE FUNCTION refuse_change();
CREATE TRIGGER journal_entries_immutable BEFORE UPDATE OR DELETE ON journal_entries
    FOR EACH ROW EXECUTE FUNCTION refuse_change();
CREATE TRIGGER journal_transactions_no_truncate BEFORE TRUNCATE ON journal_transactions
    FOR EACH STATEMENT EXECUTE FUNCTION refuse_change();
CREATE TRIGGER journal_entries_no_truncate BEFORE TRUNCATE ON journal_entries
    FOR EACH STATEMENT EXECUTE FUNCTION refuse_change();

GRANT SELECT, INSERT ON journal_transactions, journal_entries TO ledger_app;
GRANT SELECT, INSERT, UPDATE ON ledger_accounts, balance_projections, holds TO ledger_app;
GRANT SELECT, INSERT, UPDATE, DELETE ON outbox_events, inbox_events TO ledger_app;

CREATE SCHEMA recon_v1;
CREATE VIEW recon_v1.balances AS
    SELECT ledger_account_id, posted, held, version FROM balance_projections;
CREATE VIEW recon_v1.entries AS
    SELECT e.id, e.journal_id, e.ledger_account_id, e.side, e.amount, e.currency, e.balance_after,
           e.account_version, a.kind, a.normal_side
    FROM journal_entries e JOIN ledger_accounts a ON a.id = e.ledger_account_id;
CREATE VIEW recon_v1.journals AS
    SELECT id, transaction_id, journal_type, currency, reverses_journal_id, posted_at
    FROM journal_transactions;
CREATE VIEW recon_v1.holds AS
    SELECT id, transaction_id, ledger_account_id, amount, status, expires_at, updated_at FROM holds;
GRANT USAGE ON SCHEMA recon_v1 TO recon_reader;
GRANT SELECT ON ALL TABLES IN SCHEMA recon_v1 TO recon_reader;
