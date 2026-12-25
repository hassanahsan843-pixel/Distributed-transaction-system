#!/usr/bin/env bash
# Tests the running Compose stack. Usage: scripts/e2e.sh [e2e | recovery [file]]
#   docker compose --profile core --profile obs up -d --wait     (with DTPS_OTLP_ENDPOINT=http://collector:4318)
set -euo pipefail
cd "$(dirname "$0")/.."
export MSYS_NO_PATHCONV=1
# Copied, because a Windows folder mounted in Docker can fail when memory is short
copy_source() {
  git ls-files -z --cached --others --exclude-standard | xargs -0 ls -d 2>/dev/null | tar -cf - -T - | docker cp -q - "$1:/workspace"
}

case ${1:-e2e} in
  e2e)
    tempo=(); [ -z "$(docker compose ps -q tempo 2>/dev/null)" ] || tempo=(-e DTPS_TEMPO=http://tempo:3200)
    # The gateway is not part of the internal network, so the tests join both
    name=dtps-e2e-$$
    trap 'docker rm -f "$name" >/dev/null 2>&1 || true' EXIT
    docker create --name "$name" --network dtps_internal -m 512m -v dtps_secrets:/secrets:ro \
      "${tempo[@]}" dtps-dev:local pytest -p no:cacheprovider -q --tb=short -m e2e tests/e2e >/dev/null
    copy_source "$name"
    docker network connect dtps_edge "$name"
    docker start -a "$name"
    # The tool of the runbooks reads, and never writes
    scripts/look.sh ledger "SELECT count(*) AS journals FROM journal_transactions"
    if scripts/look.sh ledger "CREATE TABLE never (id int)" 2>/dev/null; then echo "look.sh has changed a database"; exit 1; fi
    ;;
  recovery)
    # Kills parts of the system while tests use it. Needs a stack that nobody else uses
    name=dtps-recovery-$$
    trap 'docker rm -f "$name" >/dev/null 2>&1 || true; docker compose --profile core up -d --no-build >/dev/null 2>&1' EXIT
    docker create --name "$name" --network dtps_internal -m 512m -v dtps_secrets:/secrets:ro \
      dtps-dev:local pytest -p no:cacheprovider -q --tb=short -m recovery "tests/recovery/${2:-}" >/dev/null
    copy_source "$name"
    docker network connect dtps_edge "$name"
    docker start "$name" >/dev/null
    # The test says when its work is under way, and works until every round of kills is reported to it.
    # Without this, kills could come after the end of the test and prove nothing
    alive() { [ "$(docker inspect -f '{{.State.Running}}' "$name")" = true ]; }
    report() { docker exec "$name" sh -c 'echo x >> /tmp/killed' || early=1; }
    early=0
    until docker exec "$name" test -f /tmp/kill-now 2>/dev/null || ! alive; do sleep 0.5; done
    if [ "${2:-}" = test_risk.py ]; then
      victims_all=()
      docker kill -s KILL dtps-risk-1 >/dev/null; echo "stopped risk"; report
      sleep 25
      docker start dtps-risk-1 >/dev/null; echo "started risk"; report
    elif [ "${2:-}" = test_alerts.py ]; then
      victims_all=()
      docker kill -s KILL dtps-risk-1 dtps-ledger-1 dtps-kafka-1 >/dev/null; echo "stopped risk, ledger and kafka"; report
      # The slowest alert needs 4 minutes: transfers without risk checks for 2 minutes, for another 2 minutes
      sleep 300
      docker start dtps-kafka-1 dtps-ledger-1 dtps-risk-1 >/dev/null; echo "started them again"; report
    elif [ "${2:-}" = test_rotation.py ]; then
      victims_all=()
      step() { until docker exec "$name" test -f "/tmp/ready-$1" 2>/dev/null || ! alive; do sleep 0.5; done; }
      scripts/rotate.sh signing-key; echo "new signing key"; report
      step 2; scripts/rotate.sh signing-key --leaked; echo "new signing key, the old one had leaked"; report
      step 3; scripts/rotate.sh passwords; echo "new passwords"; report
      # Longer than the gateway remembers public keys without asking for them again
      step 4; docker kill -s KILL dtps-identity-1 >/dev/null; echo "stopped identity"; sleep 100; report
      step 5; docker start dtps-identity-1 >/dev/null; report
    elif [ "${2:-}" = test_restore.py ]; then
      victims_all=()
      docker kill -s KILL dtps-postgres-1 >/dev/null; echo "the database server and its data are lost"
      begun=$(date +%s)
      scripts/restore.sh full
      seconds=$(($(date +%s) - begun)); echo "RTO $seconds s (limit 1800 s)"; [ $seconds -le 1800 ]
      report
    elif [ "${2:-}" = test_events.py ]; then
      # No events and no mail for a while, then consumers that die again and again
      docker kill -s KILL dtps-kafka-1 dtps-mail-1 >/dev/null; echo "stopped kafka and mail"; sleep 15
      docker start dtps-kafka-1 dtps-mail-1 >/dev/null; echo "started kafka and mail"
      sleep 10
      # A server that hangs keeps its connections, which is different from one that is gone
      docker pause dtps-kafka-1 >/dev/null; echo "kafka hangs"; sleep 40; docker unpause dtps-kafka-1 >/dev/null; echo "kafka goes on"
      report
      victims_all=("reporting-background" "notification-background" "reporting-background notification-background" "transaction-background reporting-background")
      sleep 6
    else
      victims_all=("transaction" "account-background" "ledger" "ledger-background transaction" "transaction-background"
        "transaction transaction-background account" "postgres" "ledger transaction-background risk risk-background")
    fi
    for victims in "${victims_all[@]}"; do
      # shellcheck disable=SC2086
      names=$(printf 'dtps-%s-1 ' $victims)
      # shellcheck disable=SC2086
      docker kill -s KILL $names >/dev/null; sleep 0.5; docker start $names >/dev/null
      echo "killed $victims"; sleep 1
      report
      [ $early = 0 ] || break
    done
    code=$(docker wait "$name"); docker logs "$name"
    docker cp "$name:/tmp/result" - 2>/dev/null | tar -xO 2>/dev/null || true
    # The restart at the end can replace containers and their logs, so they are read now
    scripts/logs.sh || true
    [ "$code" = 0 ] || docker compose --profile core logs --no-color --since 10m transaction transaction-background ledger risk account \
      | grep -E '"level": "(WARNING|ERROR|CRITICAL)"' | cut -c1-600 | tail -60 || true
    [ $early = 0 ] || { echo "INVALID: the test ended before every process was killed"; exit 1; }
    exit "$code"
    ;;
esac
