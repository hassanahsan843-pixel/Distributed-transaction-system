# RB-05: events that a consumer could not process

**Alerts:** `DlqNotEmpty`, `DlqNotEmptyForMoneyOrAudit`

## Impact

One consumer has given up on one event, after several attempts. Everything else goes on. Until it is sent again, that consumer does not know about it: a line is missing in a history page, or an email was not sent.

## First checks

1. **Operations → Failed events** as OPERATOR, or:

```sql
-- reporting
SELECT consumer, event_type, error, count(*) AS events, min(failed_at) AS first, max(failed_at) AS last
  FROM dead_letters WHERE status = 'NEW' GROUP BY consumer, event_type, error ORDER BY last DESC;
```

2. The same error for many events means that the consumer or a service it needs has a problem. One event alone means that the event is unusual.
3. Is the event genuine? An event that no service has written has no line in the outbox of the service it claims to come from. Then somebody has access to Kafka: treat it as a security incident, and do not send it again.

## Actions

1. Correct the cause first. Sending an event again before that only fails again.
2. **Send again** with a reason, or `POST /api/v1/ops/dlq/{id}/replay`. Only the consumer that failed gets the event, and it does nothing if it has processed it already. The reason goes to the audit log.
3. An event that can never be processed stays in the list. Write down why.

## Verification

- The letter has the status `REPLAYED`, and no new one follows for the same event.
- For Reporting: `docker compose run --rm --no-deps reporting check`.
- For the audit log: `docker compose run --rm --no-deps reporting verify-audit`.

## Follow-up

Write a test with this event, so that the consumer can handle it in the future.
