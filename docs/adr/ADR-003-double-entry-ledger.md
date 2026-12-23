# ADR-003: Double-entry ledger

- **Status:** Accepted
- **Date:** 2026-12-23

## Context

A single balance column cannot explain itself or prove that money was not created.

## Alternatives

Balance column with a history table; single-entry log.

## Decision

Append-only journals with balanced debit and credit entries.

## Trade-offs

More rows and more discipline, in return for self-checking records.

## Consequences

Every flow needs two sides, so system accounts such as cash clearing exist. Corrections are new journals.
