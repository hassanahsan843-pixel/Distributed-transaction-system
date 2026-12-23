# ADR-001: PostgreSQL is the authoritative financial database

- **Status:** Accepted
- **Date:** 2026-12-23

## Context

The ledger needs atomic multi-row writes, strict constraints and exact decimals.

## Alternatives

MySQL; MongoDB; a distributed SQL database (CockroachDB, YugabyteDB); a purpose-built ledger (TigerBeetle).

## Decision

PostgreSQL, one database per service.

## Trade-offs

Mature, with deferred constraint triggers and `NUMERIC`. Write throughput is limited by one primary.

## Consequences

Invariants are enforced in the database. Horizontal write scaling would need sharding by account, which is an extension.
