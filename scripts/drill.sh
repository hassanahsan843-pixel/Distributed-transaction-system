#!/usr/bin/env bash
# Carries out the runbooks that no other test carries out: makes the problem, does what the book says, and checks what the
# book promises. Needs a stack that nobody else uses, with scripts/simulate.sh seed. It changes a balance with SQL!
#   scripts/drill.sh RB-01 | RB-02 | RB-03 | RB-07
set -euo pipefail
cd "$(dirname "$0")/.."
export MSYS_NO_PATHCONV=1
book=${1:?name a runbook, like RB-01}
say() { echo "[$(date -u +%T)] $*"; }
fail() { say "$*"; echo "$book NOT PASSED"; exit 1; }
root() { docker compose exec -T postgres sh -c 'PGPASSWORD="$(cat /run/secrets/postgres/password)" exec psql -X -At -v ON_ERROR_STOP=1 -U postgres -d "$1_db"' root "$1" <<<"$2"; }
# The n-th SQL question of the book, exactly as it is written there
question() { awk -v n="$1" '/^```sql/ { i++; on = (i == n); next } /^```/ { on = 0 } on' docs/runbooks/"$book"-*.md; }
asked() { scripts/look.sh "$1" "$(question "$2")"; }
ask() { docker compose exec -T reporting python -c "
import json, sys, urllib.parse as p, urllib.request as r
found = json.load(r.urlopen('http://prometheus:9090/api/v1/query?' + p.urlencode({'query': sys.argv[1]})))['data']['result']
print(int(max([float(x['value'][1]) for x in found] or [0])))" "$1"; }
until_() { # seconds, what, command...
  local end=$((SECONDS + $1)) what=$2; shift 2
  until "$@" >/dev/null 2>&1; do [ $SECONDS -lt $end ] || fail "not in time: $what"; sleep 2; done; say "$what"
}
fires() { [ "$(ask "count(ALERTS{alertname=\"$1\",alertstate=\"firing\"})")" -gt 0 ]; }
quiet() { [ "$(ask "count(ALERTS{alertname=\"$1\",alertstate=\"firing\"})")" = 0 ]; }
idle() { [ "$(root transaction "SELECT count(*) FROM saga_instances WHERE status IN ('RUNNING','COMPENSATING')")" = 0 ]; }
moves() { # transfers complete now
  local a b; a=$(root transaction "SELECT count(*) FROM transactions WHERE status = 'COMPLETED'"); sleep 5
  b=$(root transaction "SELECT count(*) FROM transactions WHERE status = 'COMPLETED'"); [ "$b" -gt "$a" ]
}

image=$(sed -n 's/^K6_IMAGE=//p' infrastructure/docker/images.env)
log=$(mktemp)
scripts/simulate.sh load constant 0.02 0.9 >"$log" 2>&1 & load=$!
until [ -n "$(docker ps -q --filter "ancestor=$image")" ]; do kill -0 $load 2>/dev/null || { cat "$log"; exit 1; }; sleep 1; done
until_ 60 "people send money" moves

case $book in
  RB-01)
    # Without new transfers, or a transfer of this account would note the wrong balance in an entry for ever (VERSION_GAP)
    docker compose stop transaction >/dev/null 2>&1; say "no new transfers"
    until_ 60 "nothing is on its way" idle
    account=$(root ledger "SELECT ledger_account_id FROM balance_projections WHERE posted > 100 ORDER BY 1 LIMIT 1")
    root ledger "UPDATE balance_projections SET posted = posted + 1000 WHERE ledger_account_id = '$account'" >/dev/null; say "somebody changed a balance"
    found=$(scripts/simulate.sh compare); echo "$found" | cut -c1-400
    grep -q "BALANCE_MISMATCH" <<<"$found" || fail "the comparison did not find it"
    until_ 120 "the alert fires" fires LedgerInvariantBroken
    [ "$(asked ledger 1 | wc -l)" -gt 5 ] || fail "the entries are not shown"
    docker compose run --rm --no-deps ledger recalculate | tee "$log.done"
    grep -q "^1 balances differed" "$log.done" || fail "one balance should be corrected"
    docker compose start transaction >/dev/null 2>&1
    until_ 90 "people send money again" moves
    scripts/simulate.sh compare | grep "status: PASSED" >/dev/null || fail "the comparison still finds something"
    say "the comparison passes"
    [ "$(root reporting "SELECT count(*) FROM audit.audit_logs WHERE action = 'balance.recalculate'")" = 1 ] || fail "nothing in the audit log"
    ;;
  RB-02)
    docker compose stop transaction-background >/dev/null 2>&1; say "nobody works on the workflows"
    until_ 240 "the alert fires" fires SagaStuck
    asked transaction 1; asked transaction 2 >/dev/null
    docker compose up -d --no-build --no-deps --wait transaction-background >/dev/null 2>&1; say "started again"
    until_ 60 "transfers complete" moves
    until_ 240 "the alert ends" quiet SagaStuck
    ;;
  RB-03)
    docker compose kill transaction >/dev/null 2>&1; say "the Transaction Service is gone"
    until_ 180 "the alert fires" fires ServiceDown
    docker compose ps -a --format '{{.Service}} {{.State}}' | grep -v running || fail "the book's first question shows nothing"
    [ "$(docker inspect -f '{{.State.OOMKilled}}' dtps-transaction-1)" = false ] || fail "out of memory"
    docker compose restart transaction >/dev/null 2>&1; say "restarted"
    until_ 60 "transfers complete" moves
    until_ 180 "the alert ends" quiet ServiceDown
    ;;
  RB-07)
    root ledger "BEGIN; LOCK TABLE holds IN ACCESS EXCLUSIVE MODE; SELECT pg_sleep(600)" >/dev/null 2>&1 & sleep 5
    say "one session holds a lock that all transfers need"
    asked transaction 1; asked transaction 2
    holder=$(root ledger "SELECT DISTINCT p FROM pg_stat_activity a, unnest(pg_blocking_pids(a.pid)) p JOIN pg_stat_activity h ON h.pid = p WHERE h.query LIKE '%pg_sleep%' AND h.pid <> pg_backend_pid()")
    [[ $holder =~ ^[0-9]+$ ]] || fail "not one session to blame: $holder"
    ! moves || fail "transfers went on, so the lock proves nothing"
    root ledger "SELECT pg_terminate_backend($holder)" >/dev/null; say "ended session $holder"
    until_ 90 "transfers complete" moves
    ;;
  *) sed -n '2,4p' "$0"; exit 2 ;;
esac

wait $load || { tail -20 "$log"; fail "the money is not right afterwards"; }
grep -E "accepted|completed|invariant|analytics|PASSED" "$log" | cut -c1-300 || true
echo "$book PASSED"
