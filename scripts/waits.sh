#!/usr/bin/env bash
# Asks PostgreSQL ten times a second for some time what its connections do, and prints how many did what on average.
# Usage: scripts/waits.sh [seconds]
set -euo pipefail
cd "$(dirname "$0")/.."
export MSYS_NO_PATHCONV=1
docker compose exec -T postgres sh -c 'PGPASSWORD=$(cat /run/secrets/postgres/password) exec psql -XqAt -F " | " -h 127.0.0.1 -U postgres' <<SQL
CREATE TEMP TABLE seen (datname text, what text);
CREATE TEMP TABLE before AS SELECT datname, xact_commit AS commits FROM pg_stat_database;
CREATE TEMP TABLE wal_before AS SELECT sum(fsyncs) AS fsyncs FROM pg_stat_io WHERE object = 'wal';
DO \$\$ BEGIN
  FOR i IN 1..${1:-20} * 10 LOOP
    PERFORM pg_stat_clear_snapshot();
    INSERT INTO seen SELECT datname, CASE WHEN state = 'active' AND wait_event IS NULL THEN 'working' WHEN state = 'active' THEN wait_event_type || ' ' || wait_event ELSE state || ', waits for the service' END
      FROM pg_stat_activity WHERE pid <> pg_backend_pid() AND datname <> 'postgres' AND state <> 'idle';
    PERFORM pg_sleep(0.1);
  END LOOP;
END \$\$;
SELECT round(count(*) / (${1:-20} * 10.0), 2) AS connections, datname, what FROM seen GROUP BY 2, 3 ORDER BY 1 DESC LIMIT 25;
SELECT 'commits per second', d.datname, round((xact_commit - commits) / ${1:-20}.0, 1) FROM pg_stat_database d JOIN before USING (datname) WHERE xact_commit > commits ORDER BY 3 DESC;
SELECT 'wal', round((sum(io.fsyncs) - max(b.fsyncs)) / ${1:-20}.0) || ' fsyncs per second' FROM pg_stat_io io, wal_before b WHERE object = 'wal';
SQL
