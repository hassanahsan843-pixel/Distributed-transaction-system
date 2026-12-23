# ADR-010: REST for commands, Kafka for facts

- **Status:** Accepted
- **Date:** 2026-12-23

## Context

Saga steps need a definite answer; other services only need to know the outcome.

## Alternatives

Command and reply topics on Kafka; gRPC.

## Decision

Saga steps use REST. Outcomes are published as events.

## Trade-offs

The saga needs its participants to be up at that moment, handled by retry. gRPC would be faster but adds tooling; it can replace internal REST later.

## Consequences

Money movement continues while Kafka is down.
