# Test strategy

**Status:** living document. **Based on:** [Blueprint section 12](../implementation/TECHNICAL-BLUEPRINT.md#12-testing), which defines the test levels, the invariants (INV-1 to INV-10), the concurrency scenarios (CC-01 to CC-12) and the exit criteria.

This document explains how tests are written and run day to day.

## 1. Priorities

1. Money is never created, lost or moved twice.
2. Every transaction reaches a definite end after any failure.
3. Nobody sees or does what they are not allowed to.
4. Everything else.

Effort follows this order. A missing test in group 1 blocks a merge.

## 2. Where tests live

| Kind | Location |
|---|---|
| Unit and integration tests of one service | `services/<service>/tests/` |
| Contract tests of one service | `services/<service>/tests/contract/` |
| Tests across services | `tests/{e2e,concurrency,load,chaos,security,recovery}/` |
| Specification and contract consistency | `tools/spec-check/` |
| Library and image compatibility | `tools/toolchain-check/` |

## 3. Rules

- Use real PostgreSQL, Kafka and Redis. Mocks are allowed only for the simulated external providers and to force a fault that cannot be produced otherwise.
- Test the database rule with direct SQL as well as through the application.
- Wait for a condition with a time limit. Never use a fixed sleep to wait for a result.
- Each test creates its own users and accounts, so tests can run in parallel and in any order.
- Random tests print their seed.
- Money in assertions is `Decimal` or a string.
- A test name states the behaviour: `test_second_transfer_is_refused_when_funds_are_reserved`.
- A defect gets a failing test before its fix.
- A flaky test is a defect: fixed, or removed with a recorded reason. It is never repeated until it passes.
- Every test that moves money ends with the invariant checker.

## 4. How to prove a concurrency property

1. Prepare the starting state.
2. Release all requests together from a barrier.
3. Wait until all transactions are final.
4. Check the exact result, for example 50 of 100 completed and a balance of 0.
5. Run the invariant checker.
6. Repeat 20 times before accepting the feature.

Then remove the protection (lock, constraint or condition) in a local copy and confirm that the test fails. A test that cannot fail proves nothing.

## 5. When tests run

| Trigger | Content |
|---|---|
| Every push | Lint, types, unit, short property tests, specification checks |
| Pull request | Also integration, contract, small concurrency, security scans |
| Merge | Also end-to-end on a temporary cluster |
| Nightly | Full concurrency, crash matrix, chaos, long property tests |
| Before a release | Also load, stress, spike and soak |

## 6. Evidence

Performance and recovery results are stored in `docs/performance-reports/` with commit, hardware, configuration and raw output, as described in Blueprint section 16.3. A result without this information is not quoted anywhere.
