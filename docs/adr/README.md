# Architecture decision records

These files are the current record of each decision. [C4-ARCHITECTURE.md](../architecture/C4-ARCHITECTURE.md#12-architecture-decision-records) keeps the version approved on 2026-12-23 as an overview.

**To change a decision,** add a new ADR that supersedes the old one, and set the old status to `Superseded by ADR-NNN`. Do not rewrite an accepted ADR.

Each ADR has: Status, Date, Context, Alternatives, Decision, Trade-offs, Consequences.

| ADR | Title | Status |
|---|---|---|
| [ADR-001](ADR-001-postgresql-is-the-authoritative-financial-database.md) | PostgreSQL is the authoritative financial database | Accepted |
| [ADR-002](ADR-002-kafka-for-asynchronous-communication.md) | Kafka for asynchronous communication | Accepted |
| [ADR-003](ADR-003-double-entry-ledger.md) | Double-entry ledger | Accepted |
| [ADR-004](ADR-004-services-own-their-data.md) | Services own their data | Accepted |
| [ADR-005](ADR-005-mandatory-idempotency-keys.md) | Mandatory idempotency keys | Accepted |
| [ADR-006](ADR-006-transactional-outbox.md) | Transactional outbox | Accepted |
| [ADR-007](ADR-007-orchestrated-saga.md) | Orchestrated saga | Accepted |
| [ADR-008](ADR-008-balances-are-projections-of-the-journal.md) | Balances are projections of the journal | Accepted |
| [ADR-009](ADR-009-risk-informs-and-never-owns-financial-correctness.md) | Risk informs, and never owns, financial correctness | Accepted |
| [ADR-010](ADR-010-rest-for-commands-kafka-for-facts.md) | REST for commands, Kafka for facts | Accepted |
| [ADR-011](ADR-011-envoy-as-api-gateway.md) | Envoy as API gateway | Accepted |
| [ADR-012](ADR-012-reconciliation-reads-published-database-views.md) | Reconciliation reads published database views | Accepted |
| [ADR-013](ADR-013-audit-store-inside-the-reporting-service.md) | Audit store inside the Reporting Service | Accepted |
| [ADR-014](ADR-014-analytics-in-postgresql-first.md) | Analytics in PostgreSQL first | Accepted |
| [ADR-015](ADR-015-s3-compatible-object-storage.md) | S3-compatible object storage | Accepted |
| [ADR-016](ADR-016-token-strategy.md) | Token strategy | Accepted |
| [ADR-017](ADR-017-json-schema-contracts-kept-in-the-repository.md) | JSON Schema contracts kept in the repository | Accepted |
| [ADR-018](ADR-018-one-repository-with-independently-built-services.md) | One repository with independently built services | Accepted |
