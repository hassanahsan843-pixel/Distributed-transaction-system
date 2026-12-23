# ADR-015: S3-compatible object storage

- **Status:** Accepted
- **Date:** 2026-12-23

## Context

Statements, datasets, models and backups need object storage locally and in a cloud.

## Alternatives

MinIO; local disk; Garage.

## Decision

Code uses only the S3 API. SeaweedFS runs locally.

## Trade-offs

SeaweedFS is less widely known than MinIO. MinIO's community edition has been cut back and is no longer a safe default.

## Consequences

The local store can be swapped by configuration.
