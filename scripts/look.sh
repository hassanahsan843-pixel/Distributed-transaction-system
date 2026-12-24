#!/usr/bin/env bash
# Asks one database a question. It cannot change anything: the session is read-only.
# Usage: scripts/look.sh transaction "SELECT count(*) FROM transactions"
set -euo pipefail
cd "$(dirname "$0")/.."
service=${1:?name a service, for example ledger} question=${2:?give an SQL question}
[[ $service =~ ^[a-z]+$ ]] || { echo "not the name of a service: $service"; exit 2; }
# The question arrives on standard input, so no shell inside the container reads it
MSYS_NO_PATHCONV=1 docker compose exec -T postgres sh -c '
  export PGPASSWORD="$(cat /run/secrets/postgres/password)" PGOPTIONS="-cdefault_transaction_read_only=on -cstatement_timeout=30s"
  exec psql -X -v ON_ERROR_STOP=1 -U postgres -d "$1_db"' look "$service" <<<"$question"
