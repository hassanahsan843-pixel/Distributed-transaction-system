# ADR-006: Transactional outbox

- **Status:** Accepted
- **Date:** 2026-12-23

## Context

A database commit and a Kafka publish cannot be made atomic.

## Alternatives

Publish after commit (can lose events); publish before commit (can announce things that did not happen); change data capture with Debezium.

## Decision

An outbox table with a polling relay, one active relay per database chosen by advisory lock.

## Trade-offs

Simple and has no extra infrastructure. Adds polling load and tens of milliseconds of delay. One relay per database keeps order but limits throughput, mitigated by batching.

## Consequences

Events may be published twice, so consumers need the inbox. CDC is the upgrade path if the relay becomes a bottleneck.
