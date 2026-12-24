-- Source: docs/implementation/TECHNICAL-BLUEPRINT.md section 3. A test compares the two.
-- Marks are only added and taken away, never changed. Events of one minute would otherwise wait for each other
ALTER TABLE rollup_dirty DROP CONSTRAINT rollup_dirty_pkey;
CREATE INDEX rollup_dirty_bucket_idx ON rollup_dirty (bucket);

CREATE TABLE fact_assessments (
    transaction_id uuid        NOT NULL,
    kind           text        NOT NULL CHECK (kind IN ('INLINE','RESCORE')),
    decision       text        NOT NULL CHECK (decision IN ('APPROVE','REVIEW','REJECT')),
    score          numeric(6,5),
    reasons        text[]      NOT NULL DEFAULT '{}',
    occurred_at    timestamptz NOT NULL,
    PRIMARY KEY (transaction_id, kind)
);
CREATE INDEX fact_assessments_time_idx ON fact_assessments (occurred_at);
CREATE TABLE fact_discrepancies (
    discrepancy_id uuid PRIMARY KEY,
    type           text        NOT NULL,
    severity       text        NOT NULL,
    occurred_at    timestamptz NOT NULL
);
CREATE INDEX fact_discrepancies_time_idx ON fact_discrepancies (occurred_at);

CREATE TABLE quality_checks (
    name       text PRIMARY KEY,
    problems   bigint      NOT NULL,
    checked_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE rebuild.fact_assessments (LIKE public.fact_assessments INCLUDING ALL);
CREATE TABLE rebuild.fact_discrepancies (LIKE public.fact_discrepancies INCLUDING ALL);
GRANT SELECT, INSERT, UPDATE, DELETE ON rebuild.fact_assessments, rebuild.fact_discrepancies TO reporting_app;
