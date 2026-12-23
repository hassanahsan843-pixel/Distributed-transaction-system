# ADR-013: Audit store inside the Reporting Service

- **Status:** Accepted
- **Date:** 2026-12-23

## Context

The brief lists `audit_logs` and an "Audit consumer" without assigning a service.

## Alternatives

A ninth service; audit tables in each service only.

## Decision

All services send audit events through their outbox. A separate schema and database role in Reporting stores them, append-only, chained by hash.

## Trade-offs

Audit shares a deployment with reporting, but not permissions.

## Consequences

Audit records arrive slightly late and are never lost, because they share the business transaction's outbox.
