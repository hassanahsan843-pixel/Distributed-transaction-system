# RB-07: the database cannot keep up

**Alert:** `DbPoolSaturated`

## Impact

Requests wait for a connection, so everything of this service becomes slow. After a few seconds without a connection, a request ends with 503. It has changed nothing and can be repeated.

## First checks

1. One service or all? One service: a slow question or a held lock. All: the server itself.

```promql
db_connections_used / db_connections_limit
```

2. Why does work fail? `no_free_connection` means that the pool is too small or its connections are held too long, `timeout` a slow question, `lost_race` a fight for the same rows, and `connection` that the server is away.

```promql
sum by (instance, kind) (rate(db_errors_total[5m]))
```

3. What do the connections do? Many `idle in transaction` mean that the program waits while it holds a transaction, which is a defect. `Lock` means that they wait for each other.

```sql
-- transaction
SELECT datname, state, wait_event_type, count(*) AS connections, max(now() - xact_start) AS longest
  FROM pg_stat_activity WHERE datname LIKE '%\_db' GROUP BY 1, 2, 3 ORDER BY 4 DESC;
```

4. Who holds the lock that others wait for?

```sql
-- transaction
SELECT a.pid AS waiting, a.datname, unnest(pg_blocking_pids(a.pid)) AS held_by, now() - a.query_start AS since, left(a.query, 80) AS question
  FROM pg_stat_activity a WHERE cardinality(pg_blocking_pids(a.pid)) > 0;
```

5. Is the disk full? `docker compose exec postgres df -h /var/lib/postgresql /archive`. If `/archive` fills up, the backup does not take the segments away: [RB-06](RB-06-RESTORE.md) and the log of `backup`.

## Actions

| Situation | Do |
|---|---|
| One session blocks many others for more than a minute | `SELECT pg_terminate_backend(PID)` as administrator of the server. Its transaction is rolled back, and the program repeats it. Safe for every session of our services |
| A question is slow since the data has grown | `EXPLAIN` it, and add the missing index in a migration. `ANALYZE` the table if the planner is far off |
| The server has no processor time left | Less load, or a larger machine. A larger pool makes it worse |
| All connections are used, but the server is idle | Raise `DTPS_POOL_SIZE` of this service. All pools together must stay below `max_connections`, which is 200 |

## Verification

The share of used connections is below 90%, and `LatencyHigh` does not fire.
