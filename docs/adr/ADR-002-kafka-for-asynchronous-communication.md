# ADR-002: Kafka for asynchronous communication

- **Status:** Accepted
- **Date:** 2026-12-23

## Context

Several consumers need the same events, in order per transaction, and must be able to replay.

## Alternatives

RabbitMQ; Redis Streams; NATS JetStream; polling over HTTP.

## Decision

Apache Kafka in KRaft mode.

## Trade-offs

Retained, replayable, partitioned log. Heavier to run, and retry and DLQ must be built.

## Consequences

Consumers must be idempotent. Kafka is not on the path that moves money.
