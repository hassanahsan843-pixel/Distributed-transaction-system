# ADR-017: JSON Schema contracts kept in the repository

- **Status:** Accepted
- **Date:** 2026-12-23

## Context

Producers and consumers must agree on event structure.

## Alternatives

Avro or Protobuf with a schema registry.

## Decision

JSON Schema files in `shared/event-schemas`, checked for backward compatibility in CI and validated by producers.

## Trade-offs

Larger messages, easier to read and debug.

## Consequences

A registry becomes worthwhile if services move to separate repositories.
