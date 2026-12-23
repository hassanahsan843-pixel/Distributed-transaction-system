#!/usr/bin/env bash
# Tests the running Compose stack. Usage: scripts/e2e.sh [e2e|recovery]
#   docker compose --profile core --profile obs up -d --wait     (with DTPS_OTLP_ENDPOINT=http://collector:4318)
set -euo pipefail
cd "$(dirname "$0")/.."
export MSYS_NO_PATHCONV=1
here=$(pwd -W 2>/dev/null || pwd)

case ${1:-e2e} in
  e2e)
    tempo=(); [ -z "$(docker compose ps -q tempo 2>/dev/null)" ] || tempo=(-e DTPS_TEMPO=http://tempo:3200)
    # The gateway is not part of the internal network, so the tests join both
    name=dtps-e2e-$$
    trap 'docker rm -f "$name" >/dev/null 2>&1 || true' EXIT
    docker create --name "$name" --network dtps_internal -m 512m -v "$here:/workspace" -v dtps_secrets:/secrets:ro \
      "${tempo[@]}" dtps-dev:local pytest -p no:cacheprovider -q --tb=short -m e2e tests/e2e >/dev/null
    docker network connect dtps_edge "$name"
    docker start -a "$name"
    ;;
  recovery)
    name=dtps-recovery-$$
    trap 'docker rm -f "$name" >/dev/null 2>&1 || true; docker compose --profile core up -d --no-build >/dev/null 2>&1' EXIT
    docker create --name "$name" --network dtps_internal -m 512m -v "$here:/workspace" -v dtps_secrets:/secrets:ro \
      dtps-dev:local pytest -p no:cacheprovider -q --tb=short -m recovery tests/recovery >/dev/null
    docker network connect dtps_edge "$name"
    docker start "$name" >/dev/null
    until docker exec dtps-postgres-1 psql -U postgres -d account_db -tAc \
      "SELECT count(*) > 4 FROM accounts WHERE created_at > now() - interval '30 s'" 2>/dev/null | grep -q t; do sleep 0.5; done
    for round in 1 2 3; do
      for victims in "account-relay ledger-consumer" "ledger-relay account-consumer"; do
        # shellcheck disable=SC2086
        names=$(printf 'dtps-%s-1 ' $victims)
        docker kill -s KILL $names >/dev/null; docker start $names >/dev/null
        echo "round $round: killed $victims"
      done
    done
    code=$(docker wait "$name"); docker logs "$name"; exit "$code"
    ;;
esac
