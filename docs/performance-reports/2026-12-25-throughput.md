# Throughput of whole transfers

Date: 2026-12-25. Code: commit `9f83578`, compared with `eb0e075`.

**Result: one machine with 4 processors completes 30 transfers per second with a median of 0.20 s, and about 40 per second at most. The target of 500 per second (NFR-PERF-01) is not met on one machine. The cause is processor time, and it is not the database.** No run lost, created or moved money twice.

## Conditions

Virtual machines of GitHub Actions with 4 processors. The whole system runs on one of them: 8 services with their background processes, PostgreSQL, Kafka, Redis and the gateway, and also k6, which makes the load. Each transfer comes from one of 300 invented customers, goes through the gateway and passes risk rules, ledger, email and reporting. Every run ends with a full reconciliation (R1 to R10) and a check of the invariants. All of them passed.

The machines differ from each other. Two versions are therefore only compared when both ran on the same one.

## Rising load, one minute for each rate

| Offered/s | Accepted | Refused (503) | Completed/s | Accept p95 / p99 ms | To completion p50 / p95 s |
|---|---|---|---|---|---|
| 20 | 601 | 0 | 20.0 | 26 / 38 | 0.04 / 0.12 |
| 30 | 1801 | 0 | 30.0 | 141 / 195 | 0.20 / 0.46 |
| 45 | 2700 | 0 | 41.3 | 363 / 519 | 3.42 / 5.46 |
| 60 | 3601 | 0 | 40.3 | 579 / 874 | 18.18 / 27.39 |
| 90 | 5112 | 275 | 39.0 | 2079 / 2141 | 45.49 / 64.05 |

- Up to 30 per second, acceptance and completion are inside their targets (NFR-PERF-02 and 03).
- Above 40 per second a queue grows. Throughput stays at its maximum. The first version fell to 5 to 8 per second here.
- "Completed" leaves out transfers that waited for a person or were refused by a rule. "To completion" covers completed ones only.

## Before and after, on the same machine

25 transfers per second for one minute, on a slower machine than in the table above:

| | `eb0e075` | `9f83578` |
|---|---|---|
| Completed per second | 17.8 | 23.3 |
| To completion p50 / p95 s | 16.88 / 24.46 | 2.07 / 4.78 |
| Accept p50 / p95 ms | 484 / 962 | 301 / 667 |
| Processor time for one transfer, all containers | 296 ms | 231 ms |

What changed: the first two and the last two steps of a transfer are saved together, and compiled code does the event loop, the HTTP parsing and the checks of events against their schemas.

One comparison on one pair of runs shows the direction and the rough size, not an exact factor.

## What limits it

| Observation at 60 offered per second | Value |
|---|---|
| Processor time for one transfer, all containers | 131 ms |
| Database connections of the Transaction Service that wait for the service | 8.4 |
| … that execute a statement | 1.0 |
| … that wait for the log on the disk | 0.5 |
| Commits / flushes to the disk per second | 1643 / 449 |

At 131 ms for each transfer, four processors are full at about 30 to 40 transfers per second. The database connections mostly wait for a service that waits for a processor. A faster disk or more connections would change little. More processors would.

**What 500 per second would need,** as a calculation and not a measurement: 500 × 131 ms is about 66 processors, if nothing else becomes the limit first. The single PostgreSQL server, where each service has its own database, would probably be next. Phase 8 decides how the requirement is stated.

## One hour of ordinary use (G6)

10,000 people with 20,000 accounts, 11 transfers and 11 questions about balances and history per second, on one machine of GitHub with 4 processors ([the run](https://github.com/hassanahsan843-pixel/Distributed-transaction-system/actions/runs/51777252057)):

| | |
|---|---|
| Transfers accepted / refused for lack of capacity | 41,283 / 0 |
| Completed, refused for lack of money, waiting for a review | 40,623 / 656 / 4 |
| Answer to a transfer, p50 / p95 / p99 | 8 / 18 / 26 ms |
| From acceptance to completion, p50 / p95 / p99 | 0.04 / 0.08 / 0.11 s |
| Violated invariants, differences in the reconciliation | 0 / 0 |
| Analytics against a direct count | equal |

About 2,000 of the people sent something. This is a third of what the machine can do for a short time, not its limit.

## A mistake that was found on the way

Earlier measurements used realistic amounts. The invented customers ran out of money during the longer runs, and a refusal is less work than a transfer. Later runs looked faster in processor time than they were, while "completed per second" looked like a collapse. Speed tests now send about one dollar. All numbers above are from after the correction.

## Repeat it

Push a branch `measure/anything-<commit to compare with>`, or run `scripts/simulate.sh seed 400` and `scripts/simulate.sh load constant 0.06 0.1`. The workflow is [measure.yml](../../.github/workflows/measure.yml).
