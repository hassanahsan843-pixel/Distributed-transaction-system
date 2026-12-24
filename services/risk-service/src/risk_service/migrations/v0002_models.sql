-- Source: docs/implementation/TECHNICAL-BLUEPRINT.md section 3. A test compares the two.
ALTER TABLE risk_assessments ADD COLUMN vector double precision[];
ALTER TABLE risk_assessments ADD COLUMN explanation jsonb NOT NULL DEFAULT '[]'::jsonb;
CREATE INDEX risk_assessments_time_idx ON risk_assessments (created_at);

-- What a model on trial would have said. It never changes a decision
CREATE TABLE risk_shadow_scores (
    transaction_id uuid         NOT NULL,
    model_version  text         NOT NULL REFERENCES model_deployments (model_version),
    score          numeric(6,5) NOT NULL CHECK (score BETWEEN 0 AND 1),
    decision       text         NOT NULL CHECK (decision IN ('APPROVE','REVIEW','REJECT')),
    created_at     timestamptz  NOT NULL DEFAULT now(),
    PRIMARY KEY (transaction_id, model_version)
);
CREATE INDEX risk_shadow_scores_time_idx ON risk_shadow_scores (model_version, created_at);

-- Population stability index of each feature and of the score, against the training
CREATE TABLE risk_drift (
    model_version text             NOT NULL REFERENCES model_deployments (model_version),
    name          text             NOT NULL,
    psi           double precision NOT NULL,
    samples       integer          NOT NULL,
    checked_at    timestamptz      NOT NULL DEFAULT now(),
    PRIMARY KEY (model_version, name)
);
