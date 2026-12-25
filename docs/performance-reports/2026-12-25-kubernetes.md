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
| `broker` | Each of the three Kafka servers dies once | 7,198 | 3 | 1.8 / 5.8 s | right |
| `scale` | 30 per second: the Transaction Service grows from 2 to 4 copies, the ledger from 2 to 3 | 14,401 | 0 | 14 / 41 s | right |
RELEASES

- **Use cases:** the 33 end-to-end tests of the Compose stack pass in the cluster too. A pod without the right role reaches neither Kafka topics nor servers of others, and a client cannot invent its address.
- **Production-like settings:** every API has at least two copies. The test pod is not let in, a pod with full rights over its machine is refused, a pod without a role cannot reach the database, and a service with a fault switched on does not start. The old copies go on, so nobody notices.
- **Scaling makes more copies, but not more work done here.** All copies share the same 4 processors, so waiting times grew instead. The test shows that Kubernetes reacts within about a minute, and that several copies work together without paying twice. It does not show that the system gets faster.
- A lost Kafka server delays events, and no event is lost: every topic has three copies.

## What the first runs found

FOUND

## What this does not show

- Real machines that fail. All three are containers on one computer.
- PostgreSQL has one copy. If it is lost, the system waits for it or is restored ([RB-06](../runbooks/RB-06-RESTORE.md)).
- A cluster that lives for weeks, with updates of Kubernetes itself.
