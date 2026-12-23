# First measurement: ledger and transfers (gate G2)

Date: 2026-12-23. Code: commit `b9cffe8`.

**Result: the target of 500 transfers per second (NFR-PERF-01) is not met or demonstrated. This machine completes about 15 per second. No money was lost, created or moved twice in any run.**

## Conditions

One Windows 11 computer with 12 CPU threads and Docker Desktop. It also ran about 12 GB of unrelated containers, with a load average between 23 and 60. The numbers are therefore a lower limit for this design and not a statement about a server. The load was sent directly to the Transaction Service, because the gateway allows 100 requests per second from one address. The limits for each user were raised for the test only.

## Whole transfers, 10 seconds for each rate

| Offered/s | Not sent | Accepted | Completed | Completed/s | Accept p95 / p99 ms | Completion p50 / p95 s |
|---|---|---|---|---|---|---|
| 10 | 0 | 101 | 101 | 9.7 | 351 / 392 | 0.72 / 1.05 |
| 20 | 0 | 201 | 201 | 15.3 | 840 / 1133 | 2.09 / 3.37 |
| 40 | 32 | 317 | 317 | 9.1 | 2275 / 2650 | 6.43 / 10.33 |

Every accepted transfer was completed. Above about 15 per second the queue grows and throughput falls.

## The ledger alone, 8 seconds each

One process, 12 workers, its own PostgreSQL with 512 MB that writes every commit to disk.

| Accounts | Hold and posting per second | p50 / p95 ms |
|---|---|---|
| 50 accounts | 46 | 257 / 395 |
| One popular recipient | 39 | 214 / 855 |

## What limits it

- A transfer needs about 12 commits, and most are small steps of the workflow. The ledger needs only 2 of them.
- Postings to one account wait for each other. This is required for a correct balance, and it shows in the p95 of the popular recipient.
- The ledger alone is about three times as fast as the whole transfer, so the workflow is the first thing to improve.

## Decision about NFR-PERF-01

The target **stays at 500 per second, for a cluster of a stated size**, and is marked as not demonstrated. Phase 6 reduces the commits for each transfer and the time that locks are held, then measures again. Phase 8 publishes the final number, whatever it is. If it is still below the target, the requirement is restated and not the measurement.

## Correctness runs for gate G2

| Check | Result |
|---|---|
| Concurrency tests of transfers | 20 of 20 rounds passed, in 2 parallel lanes |
| Ledger postings under concurrency | 20 of 20 rounds passed |
| Two workers, unreliable network | 20 of 20 rounds passed |
| Random operation sequences against a model | 10,000 passed, as 4 runs of 2,500 with independent random seeds |
| 100 transfers during 8 rounds of kills, including PostgreSQL | All 100 completed, no invariant violated. See the correction below |

**Correction.** The first version of this report, in commit `5440215`, already claimed the result with the kills. That was wrong. The signal that starts the kills was hidden by pytest, so all 8 rounds came after the test had ended and proved nothing. The test now works until every round is reported to it, and the script fails if a test ends too early. The result above is from the corrected test, run on the Phase 3 code.

Earlier attempts did not all pass:

- One concurrency round exceeded the 40 seconds that the test waits for transfers between three popular accounts. No balance was wrong. The test now waits 150 seconds, so this is a performance finding and is listed above.
- A single run of 10,000 sequences stopped after 24 minutes, because PostgreSQL ended a connection that had been idle in a transaction for 10 seconds. Images were being built on the same machine at that moment. A paused test process is the likely cause, but this is not proven. The run was split into four parts and repeated in full.
- One round was lost when the test database ran out of memory at 512 MB. It has 1 GB now. The investigation also showed that `synchronous_commit=off`, used only by the test server, loses confirmed commits in a crash. The setting was removed. The product never used it.

## Repeat it

`scripts/soak.sh`, `scripts/benchmark.sh ledger`, `scripts/benchmark.sh 10,20,40 10`
