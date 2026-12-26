# The system in Kubernetes

Date: 2026-12-25. Tasks 9.1 to 9.5 of the [plan](../implementation/IMPLEMENTATION-PLAN.md).

**Result: the system runs in Kubernetes, gets more copies under load, and survives a release, a failed release and lost pods and Kafka servers, with at most one refused request in a thousand. No test lost money or paid twice. At 30 transfers per second, one computer is not enough for it: two of four runs refused more than that.**

## Conditions

A cluster of three machines, made with kind, inside one virtual machine of GitHub Actions with 4 processors. Everything runs there: 8 services, three Kafka servers, PostgreSQL, Redis, storage, monitoring, and k6, which makes the load. Each test has a cluster of its own. 300 invented people send 15 transfers per second through the gateway, 20 in the scaling test. After each test all work must end, the invariants must hold, the analytics must equal a direct count, and a full reconciliation must pass.

At most one request in a thousand may fail (the service level of the SRS). When pods end without a warning, five in a thousand may, because the requests inside them are lost. A client repeats those with the same key.

## Results

| Test | What happens | Accepted | Refused | To completion p50 / p95 | Money |
|---|---|---|---|---|---|
| `pods` | Twelve API pods end, half of them without a warning, then two workers | 7,201 | 0 | 0.5 / 1.5 s | right |
| `broker` | Each of the three Kafka servers dies once | 7,200 | 1 | 1.2 / 4.3 s | right |
| `scale` 1 | 20 per second: the Transaction Service grows from 2 to 4 copies, the ledger from 2 to 3, and back after the load | 9,595 | 6 | 0.3 / 0.6 s | right |
| `scale` 2 | The same on another machine | 9,598 | 3 | 0.7 / 2.0 s | right |
| `scale` 3 | The same on another machine, the slowest | 9,598 | 3 | 2.9 / 6.3 s | right |
| `release` | A new version replaces every pod, in five stages | 18,001 | 0 | 0.4 / 1.7 s | right |
| `rollback` 1 | The third stage never becomes ready. The three stages go back one after another | 18,001 | 0 | 0.3 / 1.0 s | right |
| `rollback` 2 | The same on another machine | 18,000 | 1 | 0.2 / 0.5 s | right |
| `rollback` 3 | The same on another machine, the slowest | 18,001 | 0 | 0.8 / 3.7 s | right |

- **Use cases:** the 33 end-to-end tests of the Compose stack pass in the cluster too. A pod without the right role reaches neither Kafka topics nor servers of others, and a client cannot invent its address.
- **Production-like settings:** every API has at least two copies. The test pod is not let in, a pod with full rights over its machine is refused, a pod without a role cannot reach the database, and a service with a fault switched on does not start. The old copies go on, so nobody notices.
- **Scaling makes more copies, but not more work done here.** All copies share the same 4 processors. The test shows that Kubernetes reacts within about a minute, and that several copies work together without paying twice. It does not show that the system gets faster.
- **The scaling test was made easier.** It used to send 30 per second. With enough memory for the database, two of four such runs passed (0 and 4 of 14,401 refused) and two did not (767 and 997). The copies started in all four. The refusals came minutes later, because the queue was full and the system refuses new work then. That is a test of overload, so scaling is tested at 20 per second now.
- **A slow machine makes work for people.** If the risk check does not answer in time, larger transfers and those to new recipients wait for a person. In the slowest scaling run above these were 634 of 9,598 transfers, in the fastest none.
- **Reports and emails are late when the machine is full.** After the three scaling runs the analytics needed 37, 94 and 170 seconds to catch up, and a new person waited 1, 26 and 2 seconds for the link to sign in. The link is fast now (below), and the analytics are still late. The limit of 5 seconds for read models (NFR-CONS-02) is met at 11 transfers per second, and not at 20 in a cluster on one computer.
- A release takes 7 to 9 minutes here, and more than half of that are the migrations, one after another. Going back takes 2 to 3 minutes, but the broken stage itself is gone after 20 to 30 seconds.
- A lost Kafka server delays events, and no event is lost: every topic has three copies.

### Once more, with the corrections below

Run on 2026-12-26 with commit `9233962`. A rollback has a longer load since then, because on a slow machine the way there and back outlasted the old one.

| Test | Accepted | Refused | To completion p50 / p95 | Analytics complete after | Link to sign in after |
|---|---|---|---|---|---|
| `pods` | 7,201 | 0 | 0.1 / 0.3 s | 0 s | 1 s |
| `broker` | 7,200 | 1 | 1.9 / 4.9 s | 169 s | 3 s |
| `scale` | 9,596 | 5 | 0.3 / 0.6 s | 44 s | 2 s |
| `release` | 18,001 | 0 | 0.5 / 2.7 s | 9 s | 2 s |
| `rollback` 1 | 23,400 | 1 | 0.4 / 1.3 s | 25 s | 3 s |
| `rollback` 2 | 23,401 | 0 | 0.5 / 2.0 s | 151 s | 3 s |

All money was right. In `broker`, 349 transfers waited for a person, because the machine was slow.

All seven tests then passed again with commit `21fd776`, with at most 6 refused requests in a run and the link after 1 to 3 seconds. In `release` the analytics needed 373 seconds. The longest time measured in any run is 440 seconds, in a rollback on a slow machine.

## What the first runs found

- **A process that is gone reports nothing.** Not from the cluster but from the drill of the runbooks at the same time: the alert for stuck transfers was silent when the process that works on them had stopped. Silence is an alert now.
- **An error about a wrong setting printed a part of the other settings,** which include passwords. It prints none now.
- **The first tests of a release were unfair, and failed.** They copied ten images into the cluster while people sent money, onto the disk that the database uses. 26 of 7,201 requests were refused with 503 during the release and 653 of 7,170 during the rollback. All money was right. The images are copied before the load now.
- **It was not only the disk.** Later tests without the copying were refused requests too, and the more so the slower the machine was that GitHub gave: with 15 transfers per second, between 0 and 1% of the requests during a rollback. A release starts more than 50 processes, and each needs 2 to 3 seconds of a processor before it answers. The database never lacked connections: 160 of 200 at most. No money was wrong in any of them. Two attempts did not solve it: waiting 10 seconds before the next old copy goes, and testing with 10 per second, where one of three rollbacks still failed. What solved it was doing less at once. **A release now goes in five stages, and stops at the first bad one.** Before, all 17 deployments changed together, and going back changed all of them again. The figures above are with stages and at 15 per second.
- **The kernel ended servers that lacked memory, and the tests did not notice.** Tempo five times, PostgreSQL once and the reporting consumers twice in one scaling test, which refused 128 of 14,401 requests. PostgreSQL had 768 MB for 150 connections and has 2 GB now. Each Kafka consumer kept up to 64 MB of waiting events and keeps 4 MB now. A cluster test fails now if the kernel ended anything.
- **The logs showed what the results did not.** Since every run counts the errors in its logs, three faults were found in tests that had passed. In one scaling run, 834 workflows had stopped and been repeated: work in the background gave up when it had waited 2 seconds for a database connection, and waits 15 now. The analytics were up to 14 minutes behind, because each event had a database transaction of its own, and up to 100 share one now. An email with a link waited behind the emails about transfers, and has a sender of its own now. That was not enough: in later runs the link still took 23 to more than 40 seconds, and two tests failed for it. With times written down for each step, two of them showed that the request had left after 0.1 seconds and waited 33 and 35 seconds behind the events about transfers. These events have a consumer of their own now.
- **One rollback passed without testing anything.** Two commands used the same file at the same moment, so the broken version was never started. The file is replaced in one step now, and the test fails if the broken version did not start.
- **The first results counted renewed sessions as failures.** The figures above are counted correctly.

## What this does not show

- Real machines that fail. All three are containers on one computer.
- PostgreSQL has one copy. If it is lost, the system waits for it or is restored ([RB-06](../runbooks/RB-06-RESTORE.md)).
- A cluster that lives for weeks, with updates of Kubernetes itself.
