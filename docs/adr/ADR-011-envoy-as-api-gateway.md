# ADR-011: Envoy as API gateway

- **Status:** Accepted
- **Date:** 2026-12-23

## Context

One entry point is needed for TLS, routing, JWT signature checks and coarse limits.

## Alternatives

A custom FastAPI gateway; Kong; Traefik alone.

## Decision

Envoy with the same configuration in Compose and Kubernetes. In Kubernetes an Ingress resource, served by Traefik, terminates TLS and forwards to Envoy.

## Trade-offs

Configuration is verbose. A custom gateway would be a performance and security liability.

## Consequences

No business logic in the gateway. Per-user limits are enforced by the services.
