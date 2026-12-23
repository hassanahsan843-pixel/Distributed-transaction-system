# ADR-016: Token strategy

- **Status:** Accepted
- **Date:** 2026-12-23

## Context

Browser clients need secure sessions, and services need stateless checks.

## Alternatives

Server sessions only; long-lived JWT; an external provider such as Keycloak.

## Decision

10-minute EdDSA access tokens held in memory; opaque rotating refresh tokens in an `HttpOnly`, `Secure`, `SameSite=Strict` cookie; a session deny-list in Redis for quick revocation.

## Trade-offs

Building identity teaches the subject but carries risk. Interfaces follow OIDC conventions so Keycloak could replace it.

## Consequences

If Redis is down, money-moving and staff endpoints check the session with Identity instead; if that also fails, they refuse.
