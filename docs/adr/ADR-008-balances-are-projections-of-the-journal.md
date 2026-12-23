# ADR-008: Balances are projections of the journal

- **Status:** Accepted
- **Date:** 2026-12-23

## Context

Summing all entries for each check is too slow. A free-standing balance can drift from the journal.

## Alternatives

Calculate on every read; asynchronous projection only.

## Decision

`balance_projections` lives in `ledger_db` and is updated **in the same database transaction** as the entries. It is derived and can be rebuilt, yet always current. Reporting keeps a separate, delayed copy for display.

## Trade-offs

The row lock serialises activity per account.

## Consequences

Overspending is prevented by a lock and a check constraint on this row. A busy customer account has a throughput ceiling, which is measured. System accounts keep no synchronous row, so they are not a bottleneck.
