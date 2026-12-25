# RB-03: errors, slow answers or an outage of the API

**Alerts:** `ServiceDown`, `ApiErrorRateHigh`, `ErrorBudgetBurnsFast`, `LatencyHigh`

## Impact

| Down | Effect |
|---|---|
| Transaction | No new transfers. Accepted ones finish, because the background process is separate |
| Ledger | No balances. Transfers are accepted and wait |
| Risk | Small transfers pass, others wait for a person ([RB-08](RB-08-RISK-MODEL.md)) |
| Account | No new accounts. New transfers from known accounts are accepted and wait for the check |
| Identity | No sign-in. A token that exists works for up to 10 minutes |
| Reporting, notification, reconciliation | Money is not affected. Pages, emails and checks are late |
| Redis | Each process limits requests by itself, more strictly. Transfers and staff pages ask Identity about each session, so they need Identity too |

A client may repeat any request with its original idempotency key. Tell customers so: it never pays twice.

## First checks

1. `docker compose ps` and **Operations → Monitoring**: what is not healthy, and what does it depend on? Begin with PostgreSQL, then Kafka and Redis, then the services.
2. `docker compose logs --since 10m SERVICE`. Errors have `"level": "ERROR"` with `error_type` and `error_at`.
3. Which route? In Prometheus:

```promql
topk(5, sum by (instance, route, status) (rate(http_requests_total{status=~"5.."}[5m])))
```

```promql
topk(5, histogram_quantile(0.95, sum by (le, route) (rate(http_request_duration_seconds_bucket[5m]))))
```

4. Did it start with a release, or with more traffic than usual?

## Actions

| Situation | Do |
|---|---|
| One process hangs or ended | `docker compose restart SERVICE`. Killing any process at any time is safe, the recovery tests do it all the time |
| It is killed again and again | `docker inspect -f '{{.State.OOMKilled}}' dtps-SERVICE-1`. If `true`, it needs more memory than `mem_limit` allows. Find out why before you raise it |
| Everything is slow and the processors are busy | The load is above what the machine can do. The [measurements](../performance-reports/2026-12-25-throughput.md) say how much that is. Start more instances or a larger machine |
| Slow, but the processors are idle | Something waits: the database ([RB-07](RB-07-DATABASE-SATURATION.md)) or another service. A trace in Tempo shows which one |
| It started with a release | Go back to the release before |

## Verification

The alert ends, and a transfer in the customer application completes.

## Follow-up

Workflows that waited go on by themselves. Check after some minutes that `SagaStuck` does not fire.
