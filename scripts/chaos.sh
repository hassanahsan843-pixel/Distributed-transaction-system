#!/usr/bin/env bash
# Breaks one part of the running stack while people send money (Task 8.3). Afterwards all money must be right, every
# transaction must have ended, and the measurement that the SRS (section 8) names for this fault must have moved.
#   scripts/chaos.sh FS-01 ... FS-08 | FS-10      Needs a seeded stack that nobody else uses, and about 12 minutes
set -euo pipefail
cd "$(dirname "$0")/.."
export MSYS_NO_PATHCONV=1
fault=${1:?name a fault, like FS-01}
note=$(mktemp -d)
say() { echo "[$(date -u +%T)] $*" | tee -a "$note/log"; }
crash() { # how often, seconds between, names
  local times=$1 pause=$2 names=(); shift 2
  for n in "$@"; do names+=("dtps-$n-1"); done
  for _ in $(seq "$times"); do docker kill -s KILL "${names[@]}" >/dev/null; sleep 0.5; docker start "${names[@]}" >/dev/null; sleep "$pause"; done
  say "killed $* $times times"
}
gone() { # seconds, names
  local seconds=$1 names=(); shift
  for n in "$@"; do names+=("dtps-$n-1"); done
  docker kill -s KILL "${names[@]}" >/dev/null; say "$* gone"; sleep "$seconds"; docker start "${names[@]}" >/dev/null; say "$* back"
}
hang() { docker pause "dtps-$2-1" >/dev/null; say "$2 hangs"; sleep "$1"; docker unpause "dtps-$2-1" >/dev/null; say "$2 goes on"; }

works=0 # 1: transfers must go on during the fault
case $fault in
  FS-01) proof='saga_recovered_total'; break_it() { crash 8 15 transaction transaction-background; } ;;
  FS-02) proof='ledger_command_replayed_total'; break_it() { crash 12 6 ledger; crash 12 6 transaction; } ;;
  FS-03) proof='outbox_pending > 100'; works=1; break_it() { gone 90 kafka; hang 40 kafka; } ;;
  FS-04) proof='inbox_duplicates_total'; break_it() { crash 12 10 reporting-background notification-background risk-background account-background; } ;;
  FS-05) proof='db_errors_total'; break_it() { gone 10 postgres; sleep 40; gone 20 postgres; } ;;
  FS-06) proof='inbox_duplicates_total'; break_it() { crash 15 8 transaction-background ledger-background; } ;;
  FS-07) proof='risk_fallback_total'; works=1; break_it() { hang 60 risk; sleep 20; gone 40 risk; } ;;
  FS-08) proof='notification_failures_total'; works=1; break_it() { gone 60 mail; sleep 15; gone 60 notification-background; } ;;
  FS-10) proof=''; break_it() { scripts/restore.sh full; } ;;
  *) sed -n '2,5p' "$0"; exit 2 ;;
esac

if [ "$fault" = FS-10 ]; then
  for _ in $(seq 60); do scripts/restore.sh check >"$note/check" 2>&1 && break; sleep 5; done
  grep -q "can be restored" "$note/check" || { tail -5 "$note/check"; echo "there is no backup to restore"; exit 1; }
fi
image=$(sed -n 's/^K6_IMAGE=//p' infrastructure/docker/images.env)
scripts/simulate.sh load constant 0.04 0.7 >"$note/load" 2>&1 & load=$!
until [ -n "$(docker ps -q --filter "ancestor=$image")" ]; do kill -0 $load 2>/dev/null || { cat "$note/load"; exit 1; }; sleep 1; done
sleep 60
from=$(date -u +%FT%TZ); say "$fault begins"
ok=1; break_it || { ok=0; say "the fault could not be made"; }
until=$(date -u +%FT%TZ)
[ -n "$(docker ps -q --filter "ancestor=$image")" ] || { ok=0; say "INVALID: the load had ended before the fault did"; }
wait $load || ok=0
grep -vE "Pull|Verif|Download|Extract|exists" "$note/load"

ask() { docker compose exec -T reporting python -c "
import json, sys, urllib.parse as p, urllib.request as r
found = json.load(r.urlopen('http://prometheus:9090/api/v1/query?' + p.urlencode({'query': sys.argv[1]})))['data']['result']
print(sum(float(x['value'][1]) for x in found))" "$1"; }
done_=$(scripts/look.sh transaction "SELECT 'completed:' || count(*) FROM transactions WHERE completed_at BETWEEN '$from' AND '$until' AND status = 'COMPLETED'" | sed -n 's/.*completed:\([0-9]*\).*/\1/p')
echo "completed while it was broken: $done_"
[ $works = 0 ] || [ "$done_" -ge 500 ] || { ok=0; echo "transfers did not go on"; }
if [ -n "$proof" ]; then
  name=${proof%% *}; least=0; case $proof in *'>'*) least=${proof##* } ;; esac
  value=$(ask "sum(max_over_time($name[15m]))"); echo "$name: $value"
  awk -v v="$value" -v l="$least" 'BEGIN { exit !(v > l) }' || { ok=0; echo "$name did not move, so the fault proves nothing"; }
fi
rm -r "$note"
if [ $ok = 1 ]; then echo "$fault PASSED"; else echo "$fault NOT PASSED"; exit 1; fi
