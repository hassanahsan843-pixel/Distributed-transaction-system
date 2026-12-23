# ADR-012: Reconciliation reads published database views

- **Status:** Accepted
- **Date:** 2026-12-23

## Context

Reconciliation must compare large sets inside one consistent snapshot and must not rely on the code it checks.

## Alternatives

Ledger exposes a verification API; rebuild from events.

## Decision

Ledger and Transaction publish read-only `recon_v1` views; a dedicated role has `SELECT` on them only.

## Trade-offs

The views are a contract that needs versioning. This is the only cross-database read.

## Consequences

Checks are independent of ledger application code. Contract tests cover the views.
