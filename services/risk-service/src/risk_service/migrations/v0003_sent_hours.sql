-- Source: docs/implementation/TECHNICAL-BLUEPRINT.md section 3. A test compares the two.
-- What an account sent in each full hour. Without it, every assessment adds up all transfers of a year one by one
CREATE TABLE risk_sent_hours (
    account_id   uuid        NOT NULL,
    hour         timestamptz NOT NULL,
    sent         bigint      NOT NULL,
    value        numeric     NOT NULL, -- cents of all that were not refused
    paid         bigint      NOT NULL,
    paid_value   numeric     NOT NULL, -- cents
    paid_squares numeric     NOT NULL,
    PRIMARY KEY (account_id, hour)
) WITH (fillfactor = 80);
CREATE INDEX risk_tx_pair_idx ON risk_transactions (source_account_id, destination_account_id, created_at);
-- Everything that an assessment reads from the last hours is in the index, so it reads 40 pages and not 1,500
CREATE INDEX risk_tx_sent_idx ON risk_transactions (source_account_id, created_at DESC)
    INCLUDE (transaction_id, status, amount);
CREATE INDEX risk_tx_received_idx ON risk_transactions (destination_account_id, created_at DESC)
    INCLUDE (transaction_id, source_account_id, status, amount);
DROP INDEX risk_tx_source_idx, risk_tx_destination_idx;
-- An index is enough only for pages that were vacuumed since their last change
ALTER TABLE risk_transactions SET (autovacuum_vacuum_scale_factor = 0.02, autovacuum_vacuum_insert_scale_factor = 0.02);

CREATE FUNCTION count_sent(t risk_transactions, sign integer) RETURNS void LANGUAGE plpgsql AS $$
DECLARE
    cents   numeric := round(t.amount * 100) * sign;
    settled integer := CAST(t.status IN ('POSTED','COMPLETED','REVERSED') AS integer);
BEGIN
    INSERT INTO risk_sent_hours AS h (account_id, hour, sent, value, paid, paid_value, paid_squares)
    VALUES (t.source_account_id, date_trunc('hour', t.created_at, 'UTC'), sign,
            CASE WHEN t.status IN ('REJECTED','FAILED','CANCELLED','EXPIRED') THEN 0 ELSE cents END,
            sign * settled, cents * settled, cents * cents * sign * settled)
    ON CONFLICT (account_id, hour) DO UPDATE
       SET sent = h.sent + excluded.sent, value = h.value + excluded.value, paid = h.paid + excluded.paid,
           paid_value = h.paid_value + excluded.paid_value, paid_squares = h.paid_squares + excluded.paid_squares;
END $$;
CREATE FUNCTION count_sent_change() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP <> 'INSERT' THEN PERFORM count_sent(OLD, -1); END IF;
    IF TG_OP <> 'DELETE' THEN PERFORM count_sent(NEW, 1); END IF;
    RETURN NULL;
END $$;
-- From here on, nobody else writes until the end of the migration
CREATE TRIGGER risk_transactions_sent AFTER INSERT OR DELETE ON risk_transactions
    FOR EACH ROW EXECUTE FUNCTION count_sent_change();
-- Most changes of a status change no sum
CREATE TRIGGER risk_transactions_sent_change AFTER UPDATE ON risk_transactions FOR EACH ROW
    WHEN ((OLD.source_account_id, OLD.created_at, OLD.amount, OLD.status IN ('POSTED','COMPLETED','REVERSED'),
           OLD.status IN ('REJECTED','FAILED','CANCELLED','EXPIRED')) IS DISTINCT FROM
          (NEW.source_account_id, NEW.created_at, NEW.amount, NEW.status IN ('POSTED','COMPLETED','REVERSED'),
           NEW.status IN ('REJECTED','FAILED','CANCELLED','EXPIRED')))
    EXECUTE FUNCTION count_sent_change();
INSERT INTO risk_sent_hours
SELECT source_account_id, date_trunc('hour', created_at, 'UTC'), count(*),
       coalesce(sum(cents) FILTER (WHERE status NOT IN ('REJECTED','FAILED','CANCELLED','EXPIRED')), 0),
       count(*) FILTER (WHERE settled), coalesce(sum(cents) FILTER (WHERE settled), 0),
       coalesce(sum(cents * cents) FILTER (WHERE settled), 0)
  FROM (SELECT *, round(amount * 100) AS cents, status IN ('POSTED','COMPLETED','REVERSED') AS settled
          FROM risk_transactions) AS t
 GROUP BY 1, 2;
