# ADR-004: Services own their data

- **Status:** Accepted
- **Date:** 2026-12-23

## Context

Shared tables tie services together and bypass business rules.

## Alternatives

One shared database; one schema per service with cross-schema queries.

## Decision

One logical database and separate credentials per service. All run on one PostgreSQL server locally.

## Trade-offs

No cross-service joins or transactions.

## Consequences

Sagas, events and reconciliation are required. Any service's database can later move to its own server.
