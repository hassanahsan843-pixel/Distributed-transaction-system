# The system in Kubernetes

Date: 2026-12-25. Tasks 9.1 to 9.5 of the [plan](../implementation/IMPLEMENTATION-PLAN.md).

RESULT

## Conditions

A cluster of three machines, made with kind, inside one virtual machine of GitHub Actions with 4 processors. Everything runs there: 8 services, three Kafka servers, PostgreSQL, Redis, storage, monitoring, and k6, which makes the load. Each test has a cluster of its own. 300 invented people send 15 transfers per second through the gateway, 30 in the scaling test. After each test all work must end, the invariants must hold, the analytics must equal a direct count, and a full reconciliation must pass.

At most one request in a thousand may fail (the service level of the SRS). When pods end without a warning, five in a thousand may, because the requests inside them are lost. A client repeats those with the same key.

## Results

| Test | What happens | Accepted | Refused | To completion p50 / p95 | Money |
|---|---|---|---|---|---|
| `pods` | Twelve API pods end, half of them without a warning, then two workers | 7,201 | 0 | 0.5 / 1.5 s | right |
| `broker` | Each of the three Kafka servers dies once | 7,200 | 1 | 1.2 / 4.3 s | right |
| `scale` | 30 per second: the Transaction Service grows from 2 to 4 copies, the ledger from 2 to 3 | 14,401 | 0 | 14 / 41 s | right |
| `release` | A new version replaces every pod, in five stages | 18,001 | 0 | 0.4 / 1.7 s | right |
| `rollback` 1 | The third stage never becomes ready. The three stages go back one after another | 18,001 | 0 | 0.3 / 1.0 s | right |
| `rollback` 2 | The same on another machine | 18,000 | 1 | 0.2 / 0.5 s | right |
| `rollback` 3 | The same on another machine, the slowest | 18,001 | 0 | 0.8 / 3.7 s | right |

- **Use cases:** the 33 end-to-end tests of the Compose stack pass in the cluster too. A pod without the right role reaches neither Kafka topics nor servers of others, and a client cannot invent its address.
- **Production-like settings:** every API has at least two copies. The test pod is not let in, a pod with full rights over its machine is refused, a pod without a role cannot reach the database, and a service with a fault switched on does not start. The old copies go on, so nobody notices.
- **Scaling makes more copies, but not more work done here.** All copies share the same 4 processors, so waiting times grew instead. The test shows that Kubernetes reacts within about a minute, and that several copies work together without paying twice. It does not show that the system gets faster.
- A release takes 7 to 9 minutes here, and more than half of that are the migrations, one after another. Going back takes 2 to 3 minutes, but the broken stage itself is gone after 20 to 30 seconds.
- A lost Kafka server delays events, and no event is lost: every topic has three copies.

## What the first runs found

- **A process that is gone reports nothing.** Not from the cluster but from the drill of the runbooks at the same time: the alert for stuck transfers was silent when the process that works on them had stopped. Silence is an alert now.
- **An error about a wrong setting printed a part of the other settings,** which include passwords. It prints none now.
- **The first tests of a release were unfair, and failed.** They copied ten images into the cluster while people sent money, onto the disk that the database uses. 26 of 7,201 requests were refused with 503 during the release and 653 of 7,170 during the rollback. All money was right. The images are copied before the load now.
- **It was not only the disk.** Later tests without the copying were refused requests too, and the more so the slower the machine was that GitHub gave: with 15 transfers per second, between 0 and 1% of the requests during a rollback. A release starts more than 50 processes, and each needs 2 to 3 seconds of a processor before it answers. The database never lacked connections: 160 of 200 at most. No money was wrong in any of them. Two attempts did not solve it: waiting 10 seconds before the next old copy goes, and testing with 10 per second, where one of three rollbacks still failed. What solved it was doing less at once. **A release now goes in five stages, and stops at the first bad one.** Before, all 17 deployments changed together, and going back changed all of them again. The figures above are with stages and at 15 per second.
- **The kernel ended servers that lacked memory, and the tests did not notice.** Tempo five times, PostgreSQL once and the reporting consumers twice in one scaling test, which refused 128 of 14,401 requests. PostgreSQL had 768 MB for 150 connections and has 2 GB now. Each Kafka consumer kept up to 64 MB of waiting events and keeps 4 MB now. A cluster test fails now if the kernel ended anything.
- **One rollback passed without testing anything.** Two commands used the same file at the same moment, so the broken version was never started. The file is replaced in one step now, and the test fails if the broken version did not start.
- **The first results counted renewed sessions as failures.** The figures above are counted correctly.

## What this does not show

- Real machines that fail. All three are containers on one computer.
- PostgreSQL has one copy. If it is lost, the system waits for it or is restored ([RB-06](../runbooks/RB-06-RESTORE.md)).
- A cluster that lives for weeks, with updates of Kubernetes itself.
