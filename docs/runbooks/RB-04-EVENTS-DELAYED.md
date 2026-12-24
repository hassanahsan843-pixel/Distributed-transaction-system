# RB-04: events are late

**Alerts:** `OutboxBacklog`, `OutboxParked`, `ConsumerLagHigh`

## Impact

Transfers do not need Kafka and go on. What follows from them is late: history pages, emails, analytics, risk profiles and the audit copy. New accounts stay `PENDING_ACTIVATION`, and a decision about a review waits. No event is lost: each one stays in the database of its service until Kafka has confirmed it.

## First checks

1. `docker compose ps kafka`. Without Kafka both alerts are only a result of that.
2. Outbox: which service has events that are not sent?

```promql
max by (instance) (outbox_oldest_seconds)
```

3. Consumers: who is behind, and does the number fall?

```promql
max by (consumer) (consumer_lag)
```

4. For a service with waiting events, here the Transaction Service:

```sql
-- transaction
SELECT topic, event_type, count(*) AS waiting, min(created_at) AS oldest, max(attempts) AS attempts, max(last_error) AS error
  FROM outbox_events WHERE published_at IS NULL GROUP BY topic, event_type ORDER BY oldest;
```

## Actions

| Situation | Do |
|---|---|
| Kafka is down or hangs | `docker compose restart kafka`. All processes connect again by themselves |
| Kafka runs, but one service does not send | `docker compose restart SERVICE-background`. If there are several, another one takes over |
| A consumer is behind, and the number falls | Wait. It catches up |
| A consumer is behind, and the number grows | It is too slow for the load. Start another instance of the background process, at most one for each partition |
| A consumer stands still at one event | It keeps the order on purpose and does not skip an event about money. Its log says which event and why. Correct the cause |
| `OutboxParked` | The broker refuses the event for good, usually because it is too large. This is a defect. The event is still in the table with `parked_at` and `last_error` |

After the cause of a parked event is corrected, a second person checks this command before you run it with the owner role of that database: `UPDATE outbox_events SET parked_at = NULL WHERE id = …`. It is the only change with SQL in these runbooks. It moves no money, and consumers ignore an event that they know.

## Verification

- `outbox_oldest_seconds` is below 5 and `consumer_lag` near 0.
- `docker compose run --rm --no-deps reporting check` says that the analytics agree.
