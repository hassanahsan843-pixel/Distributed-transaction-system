# Demonstration

Shows the 19 points of the [plan](implementation/IMPLEMENTATION-PLAN.md#6-final-demonstration-checklist) from a clean checkout. The first 17 use the local stack, the last two a Kubernetes cluster on the same computer. You need Docker, and `bash` (on Windows: Git Bash).

Commands that break something are marked with ⚡. Run them only on a stack with nothing in it that you want to keep.

## Prepare (about 15 minutes, mostly building)

```bash
docker compose --profile core build
DTPS_OTLP_ENDPOINT=http://collector:4318 docker compose --profile core --profile obs up -d --wait
docker compose --env-file infrastructure/docker/images.env -f tools/toolchain-check/compose.yaml build check ml
scripts/simulate.sh seed 200
```

Addresses and the administrator's password: [the local stack](runbooks/LOCAL-STACK.md).

## The points

| # | Point | Show it | It is right when | Evidence that needs no demonstration |
|---|---|---|---|---|
| 1 | Users and accounts | Register in the customer application, confirm with the link in the email, open an account | The account becomes `ACTIVE` by itself | `tests/e2e/test_foundation.py` |
| 2 | Transfer | Send money to another account | `COMPLETED`, and both balances changed | `tests/e2e/test_transfers.py` |
| 3 | Double entry | Operations → Ledger, open the journal | One debit and one credit with the same amount | `tests/money/test_model.py`: random operations against a model |
| 4 | Same request twice | `scripts/check.sh tests/money/test_transfers.py` | `test_one_key_has_one_effect` passes | [Retries under load](performance-reports/2026-12-25-load-shapes.md) |
| 5 | Transfers at the same moment | The same command | `test_concurrent_transfers_never_overspend` passes | The same file, with opposite transfers |
| 6 | Events | Look at the emails and at the history after a transfer | Both know about it | `tests/e2e/test_events.py` |
| 7 | A consumer stops | ⚡ `scripts/chaos.sh FS-04` | `FS-04 PASSED` | [Faults](performance-reports/2026-12-25-faults.md) |
| 8 | Outbox and inbox | ⚡ `scripts/e2e.sh recovery test_events.py` | Every event has its effect exactly once | The same report, FS-03 and FS-06 |
| 9 | Compensation | Send 3,000.00, then reject it under Operations → Risk reviews | `REJECTED`, and the whole amount is available again | `tests/e2e/test_control.py` |
| 10 | A wrong balance is found | ⚡ `scripts/drill.sh RB-01` | The comparison finds it, an email arrives, and the balance is corrected | `tests/money/test_reconciliation.py`: every kind of difference |
| 11 | Invented work | `scripts/simulate.sh load mixed 0.02 0.1` | `PASSED` | [The simulator](../tools/simulator/README.md) |
| 12 | Fraud detection | Operations → Risk reviews and Risk models | Score and reasons of each decision, and the models | [Risk model](performance-reports/2026-12-25-risk-model.md), with its limits: the data is invented |
| 13 | Neural network by hand | `scripts/train.sh test` | The gradient check passes | The same report |
| 14 | Load | Look at Grafana → Transactions during point 11 | Rates and times move | [Throughput](performance-reports/2026-12-25-throughput.md), [load shapes](performance-reports/2026-12-25-load-shapes.md) |
| 15 | A service is killed | ⚡ `scripts/chaos.sh FS-01` | `FS-01 PASSED` | [Faults](performance-reports/2026-12-25-faults.md) |
| 16 | One trace through everything | Grafana → Explore → Tempo, search for the service `transaction-service` | Services, Kafka and consumers in one trace. It begins behind the gateway, which makes no spans of its own | `test_one_trace_covers_account_kafka_and_ledger` |
| 17 | Metrics | Grafana → Transactions and Platform | Service levels and their error budgets | `tests/e2e/test_analytics.py` asks every question of both |
| 18 | Kubernetes scales | ⚡ `scripts/cluster-test.sh scale` | More copies under load, and fewer afterwards | The workflow `Cluster` |
| 19 | Release and way back | ⚡ `scripts/cluster-test.sh release`, then `rollback` | A bad version goes back by itself, and nobody notices | The workflows `Cluster` and `Release`, [RB-09](runbooks/RB-09-RELEASE.md) |

`chaos.sh` needs about 12 minutes for each fault, and `drill.sh` about 10.

## Points 18 and 19

Stop the local stack first, because both together need more memory than most computers have. The cluster needs about 10 GB.

```bash
docker compose --profile core --profile obs down
scripts/cluster-tools.sh             # kind and helm with checked sums. Skip it if you have both
VALUES=tests/performance/cluster.yaml scripts/cluster.sh up staging
scripts/cluster-test.sh scale
scripts/cluster-test.sh release
scripts/cluster-test.sh rollback
scripts/cluster.sh down
```

## Proof from a clean checkout

The workflow `Demonstration` runs points 1 to 17 on a new machine of GitHub with the commands of this page, one after the other on one system. A browser takes the place of the person who looks at the pages. On 2026-12-25 all 17 passed in one run of 45 minutes ([the run](https://github.com/hassanahsan843-pixel/Distributed-transaction-system/actions/runs/51778516141)). `Cluster` does the same for points 18 and 19, with a cluster for each.

## What this does not show

- 500 transfers per second. One machine completes about 40, and the report says why.
- Fraud detection on real payments. The data is invented, so the quality of the model on it says nothing about real customers.
- A cloud. Everything runs on one computer, and so do the backups.
