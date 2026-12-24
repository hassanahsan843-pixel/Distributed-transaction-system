# RB-06: Restore the databases to a point in time

**Alert:** `BackupStale`. Nothing is lost yet: go to [the backup is too old](#the-backup-is-too-old)

**Targets:** at most 5 minutes of data lost (RPO), open again within 30 minutes (RTO).

## Symptoms

- The PostgreSQL server or its volume is lost or damaged.
- A mistake or an attack changed data, and the state before it is needed.

A single wrong booking is not a reason for a restore. Reverse it (UC-07). For a discrepancy, first find its cause.

## Impact

All eight databases go back to one time T. Requests accepted after T are unknown to the platform. The API is closed while the restore runs.

## First checks

1. Is the server really lost? `docker compose ps postgres` and `docker compose logs --tail 50 postgres`. A restart is quicker than a restore and loses nothing.
2. Which backups exist? `docker compose run --rm --no-deps backup list`
3. If data was changed by mistake: when exactly? T must be before that time, and after the end of a base backup.

## Actions

| Situation | Command |
|---|---|
| The server is lost | `scripts/restore.sh full` |
| Back to a time | `scripts/restore.sh full 2026-12-23T18:00:00+00:00` |

The script does the following, and stops at the first step that fails:

1. Stops the gateway, all APIs and all background processes.
2. Saves the last WAL if the old server still runs, and stops it.
3. Loads the base backup and the WAL into a **new** volume, and records its name in `.env`. The old volume stays as it is.
4. Lets PostgreSQL replay the WAL up to T.
5. Runs the invariant checker and a `RECOVERY` reconciliation. The system stays closed if they find anything.
6. Moves all Kafka consumers to the end of their topics, because events from after T are about transactions that no longer exist.
7. Marks the events of the hour before T as unpublished, so consumers get what they had not processed. They skip what they know.
8. Opens the system. The backup job makes a new base backup at once.

## Verification

- The script prints the restored time and the seconds it took. Write both into the incident report.
- `GET /api/v1/ledger/trial-balance` as FINANCE shows `balanced: true`.
- `scripts/restore.sh check` succeeds with the new base backup.

## Follow-up

- Tell customers to repeat requests they are unsure about. The original idempotency key makes that safe: what is known is not done twice, and what was lost is done once.
- Emails about transfers from after T were sent, but the transfers are gone. Support needs the list from the mail server.
- Do not run `reporting rebuild` for data from before the restore. Kafka still holds events from after T, and a rebuild would read them.
- Audit entries from after T are gone from the database. The daily copies of the chain heads in the bucket `dtps-audit` show how far the log had reached, so `verify-audit` reports a difference when a copy is newer than T. That is correct. Record it in the incident report.
- Delete the old volume only when the incident is closed: `docker volume ls --filter name=dtps_postgres`.

## If it fails

| Message | Meaning |
|---|---|
| `there is no base backup from before this time` | T is too early. The first possible time is the end of the oldest base backup |
| `recovery ended before configured recovery target was reached` | T is after the last archived WAL. Leave the time out |
| `requested timeline … is not a child of this server's history` | The base backup is from a history that an earlier restore gave up. Name a time before that restore |
| `Look at the discrepancies before you open the system` | See `reconciliation_discrepancies` in `reconciliation_db`. The system is closed, and the old data is unchanged |

## Limits

- Backups are in the storage of the same computer. That protects against a lost database, not against a lost computer. A real deployment needs a copy in another place.
- Secrets are not in the backup. Without the volume `dtps_secrets`, the restored databases cannot be opened by the services.

## The backup is too old

Every hour in this state is an hour of transfers that a restore could not bring back.

1. `docker compose logs --tail 50 backup`: why does it fail? Usually the storage does not answer or is full.
2. `docker compose ps storage backup`, and restart what is not healthy. The segments wait in the volume `wal` until they are copied.
3. `docker compose run --rm --no-deps backup list` shows a new base backup or segment after about a minute.
4. `scripts/restore.sh check` proves that it can be used.
