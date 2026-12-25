# RB-02: stuck or failing transactions

**Alerts:** `SagaStuck`, `TransactionFailureRateHigh`

Never set the status of a transaction with SQL, and never delete a hold. A timeout means that the result is unknown, not that nothing happened. Every step can be repeated safely, and the workflow repeats it by itself.

## Impact

Customers see `PROCESSING` for longer than usual, and their money is reserved but not lost. Transfers that wait for a person are not stuck: a review may take 24 hours.

## First checks

1. **Grafana → Platform:** is a service down? If it is `transaction-background`, nobody works on the workflows: start it, see below.
   Another one? Then go to [RB-03](RB-03-API-PROBLEMS.md) first. Stuck workflows go on by themselves once it is back.
2. Which step waits, and why?

```sql
-- transaction
SELECT step, status, last_error, count(*) AS workflows, min(created_at) AS oldest, max(attempts) AS attempts
  FROM saga_instances WHERE status IN ('RUNNING','COMPENSATING') GROUP BY step, status, last_error ORDER BY oldest;
```

| Step | Waits for |
|---|---|
| `VALIDATE` | Account Service |
| `RISK` | Risk Service. After a short time the fallback decides, see [RB-08](RB-08-RISK-MODEL.md) |
| `RESERVE`, `POST`, `COMPENSATE` | Ledger Service |
| `FINALISE` | Only the Transaction Service itself |

3. `TransactionFailureRateHigh`: why did they fail? A rejection, for example for missing money, is not a failure and does not count.

```sql
-- transaction
SELECT reason_code, count(*) AS transactions, max(updated_at) AS latest
  FROM transactions WHERE status = 'FAILED' AND updated_at > now() - interval '1 hour' GROUP BY reason_code ORDER BY 2 DESC;
```

## Actions

| Situation | Do |
|---|---|
| The service that a step needs is down or slow | [RB-03](RB-03-API-PROBLEMS.md) |
| Nobody works on the workflows, `attempts` stays the same | `docker compose restart transaction-background`. Another process takes over after at most 30 seconds, and nothing is done twice |
| One transaction fails again and again with the same error | Look for its identifier in Loki or with `docker compose logs transaction-background`. It is a defect: keep the transaction as it is, it goes on after the correction |
| Failures started with a release | Go back to the release before |

Find out what happened to one transaction: `{service_name=~".+"} |= "IDENTIFIER"` in Grafana with Loki, or its trace in Tempo.

## Verification

- `max(saga_oldest_open_seconds)` in Prometheus falls below 120.
- A reconciliation run passes. It finds transactions that are stuck, and reserved money without a transaction.

## Follow-up

If money stayed reserved for more than an hour, tell the customers.
