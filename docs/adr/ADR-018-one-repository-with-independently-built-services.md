# ADR-018: One repository with independently built services

- **Status:** Accepted
- **Date:** 2026-12-23

## Context

One small team, shared contracts, many cross-service changes.

## Alternatives

One repository per service.

## Decision

Monorepo with a `uv` workspace for Python and `pnpm` for the web apps. Each service has its own image and version.

## Trade-offs

CI must detect which services changed.

## Consequences

Contract changes and their consumers can be reviewed together, yet must still be backward compatible because services deploy separately.
