#!/usr/bin/env bash
# Restores the databases from object storage. Runbook: docs/runbooks/RB-06-RESTORE.md
#   scripts/restore.sh check           restores into a throwaway server and checks all invariants. The system keeps running
#   scripts/restore.sh full [TIME]     replaces the running database. TIME like 2026-12-23T18:00:00+00:00, default: the newest
# The old data is never deleted.
set -euo pipefail
cd "$(dirname "$0")/.."
export MSYS_NO_PATHCONV=1
mode=${1:?check or full}; at=${2:-}
# shellcheck disable=SC1091
. infrastructure/docker/images.env
data=/var/lib/postgresql/18/docker
volume=dtps_postgres_$(date -u +%Y%m%d%H%M%S)
begun=$(date +%s)
step() { echo "[$(($(date +%s) - begun)) s] $*"; }
compose=(docker compose --profile core)

load() {
  docker volume create "$volume" >/dev/null
  docker run --rm --network dtps_internal -v "$volume:/var/lib/postgresql" \
    --mount type=volume,src=dtps_secrets,dst=/run/secrets/dtps,volume-subpath=backup,readonly \
    dtps-backup:local restore ${at:+--at "$at"} "$data"
}
sql() { docker exec -i "$1" sh -c 'PGPASSWORD=$(cat /run/secrets/postgres/password) psql -XAtq -v ON_ERROR_STOP=1 -h 127.0.0.1 -U postgres -d "$0"' "$2"; }
recovered() {
  for _ in $(seq 600); do
    [ "$(echo 'SELECT pg_is_in_recovery()' | sql "$1" postgres 2>/dev/null || true)" = f ] && return
    [ "$(docker inspect -f '{{.State.Running}}' "$1")" = true ] || { docker logs --tail 20 "$1"; exit 1; }
    sleep 1
  done
  echo "the recovery did not end"; exit 1
}
# Only those with an outbox: a backup can be older than a service
databases() {
  for db in $(echo "SELECT datname FROM pg_database WHERE datname LIKE '%_db'" | sql "$1" postgres); do
    [ -z "$(echo "SELECT to_regclass('outbox_events')" | sql "$1" "$db")" ] || echo "$db"
  done
}
# The newest event that any service wrote is the time that was really restored
newest() {
  for db in $(databases "$1"); do
    echo "SELECT coalesce(max(created_at) AT TIME ZONE 'UTC', '-infinity') FROM outbox_events" | sql "$1" "$db"
  done | grep -v infinity | sort | tail -1
}
invariants() {
  docker run --rm -m 512m --network "$2" -v dtps_secrets:/s:ro -i dtps-dev:local sh -c '
    cat > /tmp/invariants.py;
    p=$(cat /s/postgres/password); u=postgresql://postgres:$p@'"$1"':5432
    python /tmp/invariants.py $u/ledger_db $u/transaction_db --running' < tools/invariant-checker/invariants.py
}

if [ "$mode" = check ]; then
  server=dtps-restore-check-$$
  trap 'docker rm -f "$server" >/dev/null 2>&1; docker volume rm "$volume" >/dev/null 2>&1 || true' EXIT
  load; step "loaded"
  docker run -d --name "$server" --network dtps_internal -m 512m --shm-size 128m -v "$volume:/var/lib/postgresql" \
    --mount type=volume,src=dtps_secrets,dst=/run/secrets/postgres,volume-subpath=postgres,readonly \
    "$POSTGRES_IMAGE" postgres -c archive_mode=off -c max_connections=200 >/dev/null
  recovered "$server"; step "replayed up to $(newest "$server") UTC"
  invariants "$server" dtps_internal
  step "the backup can be restored"
  exit
fi

apps=()
for s in identity account ledger transaction notification reporting risk reconciliation; do apps+=("$s" "$s-background"); done
step "closing the system"
"${compose[@]}" stop -t 10 gateway >/dev/null 2>&1
"${compose[@]}" stop -t 10 "${apps[@]}" >/dev/null 2>&1
if [ "$(docker inspect -f '{{.State.Running}}' dtps-postgres-1 2>/dev/null)" = true ]; then
  # The server is alive, so its last segment can still be saved
  echo 'SELECT pg_switch_wal()' | sql dtps-postgres-1 postgres >/dev/null; sleep 15
fi
"${compose[@]}" stop -t 30 backup postgres >/dev/null 2>&1
load; step "loaded into the new volume $volume"
touch .env; grep -v '^DTPS_POSTGRES_VOLUME=' .env > .env.new || true
echo "DTPS_POSTGRES_VOLUME=$volume" >> .env.new; mv .env.new .env
"${compose[@]}" up -d --no-build --no-deps --force-recreate postgres >/dev/null 2>&1
recovered dtps-postgres-1
docker exec dtps-postgres-1 rm -rf /var/lib/postgresql/restored_wal
restored=$(newest dtps-postgres-1); step "replayed up to $restored UTC"
invariants postgres dtps_internal
"${compose[@]}" run --rm --no-deps -T reconciliation recover || { echo "Look at the discrepancies before you open the system"; exit 1; }
step "the records agree"
# Kafka still has events from after that time, about transactions that no longer exist. Nobody may read them
docker exec dtps-kafka-1 /opt/kafka/bin/kafka-consumer-groups.sh --bootstrap-server localhost:9092 \
  --all-groups --all-topics --reset-offsets --to-latest --execute | awk 'NF && $1 != "GROUP" {n++} END {print n+0, "positions moved to the end"}'
# What was published shortly before may not have been processed at that time. Consumers skip what they know
for db in $(databases dtps-postgres-1); do
  echo "UPDATE outbox_events SET published_at = NULL
         WHERE published_at IS NOT NULL AND created_at > timestamptz '$restored+00' - interval '1 hour'" | sql dtps-postgres-1 "$db"
done
"${compose[@]}" up -d --no-build --wait >/dev/null 2>&1
step "open again. Restored up to $restored UTC. The old data is still in its volume"
