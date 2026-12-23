# ADR-014: Analytics in PostgreSQL first

- **Status:** Accepted
- **Date:** 2026-12-23

## Context

The expected volume is millions of rows, not billions.

## Alternatives

ClickHouse; Flink or Spark.

## Decision

Partitioned fact tables and incremental rollups in `reporting_db`.

## Trade-offs

Not suited to very large scans.

## Consequences

Fewer parts to run. Move to ClickHouse when a dashboard query exceeds 2 s at p95 on the reference dataset.
