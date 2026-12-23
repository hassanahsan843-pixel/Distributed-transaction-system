# ADR-007: Orchestrated saga

- **Status:** Accepted
- **Date:** 2026-12-23

## Context

A transfer spans Account, Risk and Ledger, which have separate databases.

## Alternatives

Two-phase commit; choreography through events only; a workflow engine such as Temporal.

## Decision

The Transaction Service orchestrates, with persisted state, leases and compensations. Ledger posting is the pivot: before it the saga can compensate, after it the saga only goes forward.

## Trade-offs

The flow is visible in one place. We maintain the engine ourselves, which is part of what the project demonstrates; Temporal would be a reasonable commercial choice.

## Consequences

Every participant command must be idempotent, and a release must be safe even if it arrives before its hold.
