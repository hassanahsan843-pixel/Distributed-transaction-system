# ADR-005: Mandatory idempotency keys

- **Status:** Accepted
- **Date:** 2026-12-23

## Context

Clients cannot know whether a request that timed out was executed.

## Alternatives

Detect duplicates by similar content and time; optional keys.

## Decision

The key is required on every endpoint with a financial effect, stored in PostgreSQL in the same database transaction as the new record.

## Trade-offs

Clients must manage keys. Heuristic detection would block genuine repeated payments.

## Consequences

No "in progress" state exists: concurrent duplicates wait on the unique index and then read the committed result. Redis is not used for this.
