# ADR-009: Risk informs, and never owns, financial correctness

- **Status:** Accepted
- **Date:** 2026-12-23

## Context

Models can be wrong, slow or unavailable.

## Alternatives

Risk inside the ledger; asynchronous scoring only after posting.

## Decision

Risk returns a decision before funds are reserved, with an explicit fallback policy.

## Trade-offs

Adds latency; some fallback transfers wait for people.

## Consequences

Ledger invariants hold whatever the model returns.
