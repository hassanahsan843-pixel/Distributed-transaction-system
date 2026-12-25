#!/usr/bin/env bash
# Changes or breaks the cluster while people send money (Tasks 9.4 and 9.5). Needs scripts/cluster.sh up staging, for itself.
#   scripts/cluster-test.sh e2e        the end-to-end tests of the Compose stack, and what each service must not reach
#   scripts/cluster-test.sh release    a new version is rolled out, and nobody may notice
#   scripts/cluster-test.sh rollback   a broken version is rolled out. It goes back by itself, and nobody may notice
#   scripts/cluster-test.sh scale      more people come, and Kubernetes starts more copies
#   scripts/cluster-test.sh pods       pods are ended one after another, some without a warning (FS-09)
#   scripts/cluster-test.sh broker     each of the three Kafka servers dies once
set -euo pipefail
cd "$(dirname "$0")/.."
export MSYS_NO_PATHCONV=1
what=${1:?name a test}
export VALUES=tests/performance/cluster.yaml
services=(identity account ledger transaction notification reporting risk reconciliation)
k() { scripts/cluster.sh kubectl -n dtps-app "$@"; }
inside() { k exec tester -c tester -- sh -c "cd /source && $1"; }
say() { echo "[$(date -u +%T)] $*"; }
scripts/cluster.sh tester; say "the tester is inside"

if [ "$what" = e2e ]; then
  inside "python tests/kubernetes/access.py"
  # The pod is behind the ingress, and the gateway believes the ingress. So one test is made from outside instead, below
  inside "DTPS_TEMPO=http://tempo:3200 DTPS_GATEWAYS=2 pytest -p no:cacheprovider -q --tb=short -m e2e tests/e2e --deselect tests/e2e/test_foundation.py::test_client_cannot_choose_its_address"
  sleep 61 # the limit of sign-ins counts for a minute
  codes=$(for i in 1 2 3 4 5 6 7; do
    curl -sk -o /dev/null -w '%{http_code} ' -H "X-Client-IP: 9.9.9.$i" -H "X-Forwarded-For: 8.8.8.$i" -H 'Content-Type: application/json' \
      -d '{"email":"nobody@example.com","password":"xxxxxxxxxxxx"}' https://localhost:8443/api/v1/auth/login
  done)
  [ "$codes" = "401 401 401 401 401 429 429 " ] || { echo "a client could choose its address: $codes"; exit 1; }
  say "a client cannot choose its address: $codes"
  exit
fi

people=${PEOPLE:-300}
docker run --rm -i -m 1g dtps-ml:local sh -c "cat > /tmp/generate.py && python /tmp/generate.py --live --out /tmp/world.json --users $people --accounts $people >&2 && cat /tmp/world.json" <tools/simulator/generate.py |
  k exec -i tester -c tester -- sh -c 'cat > /work/world.json'
inside "python -u tools/simulator/live.py seed"
inside "python tools/simulator/live.py rules off && python tools/simulator/live.py tokens 300"
k exec -i tester -c k6 -- sh -c 'cat > /work/workload.js' <tools/simulator/workload.js
label="$what-$(date +%m%d%H%M%S)"
rate=0.03; [ "$what" != scale ] || rate=0.06 # of 500 per second
k exec tester -c k6 -- k6 run --quiet -e PROFILE=constant -e SCALE=$rate -e TIME=0.8 -e LABEL="$label" /work/workload.js & load=$!
sleep 45
ok=1
running() { k get pods -l "app=$1" --field-selector=status.phase=Running -o jsonpath='{.items[0].metadata.name}'; }
end_pod() { k delete pod "$1" --wait=false "${@:2}" >/dev/null 2>&1; }
ready() { k rollout status "deployment/$1" --timeout=180s >/dev/null; }
version() { k get deployment transaction -o jsonpath='{.spec.template.spec.containers[0].image}'; }
case $what in
  release)
    for s in "${services[@]}" web; do docker tag "dtps-$s:local" "dtps-$s:next"; done
    scripts/cluster.sh deploy next || ok=0
    case $(version) in *:next) ;; *) ok=0; echo "the new version does not run" ;; esac
    ;;
  rollback)
    for s in "${services[@]}" web; do docker tag "dtps-$s:local" "dtps-$s:broken"; done
    # It starts, but never reaches its database. Its migration has an address of its own and works
    printf 'FROM dtps-transaction:local\nENV DTPS_DATABASE_URL=postgresql+psycopg://nobody:nothing@postgres:5432/transaction_db\n' | docker build -q -t dtps-transaction:broken - >/dev/null
    if PATIENCE=100s scripts/cluster.sh deploy broken; then ok=0; echo "the broken release was accepted"; fi
    case $(version) in *:local) ;; *) ok=0; echo "the broken version is still wanted" ;; esac
    ;;
  scale)
    most=0
    for _ in $(seq 26); do
      now=$(k get deployment transaction -o jsonpath='{.status.readyReplicas}')
      [ "${now:-0}" -le $most ] || { most=$now; say "$most copies of the transaction service"; }
      sleep 10
    done
    k get hpa
    [ $most -ge 3 ] || { ok=0; echo "there were never more than $most copies"; }
    ;;
  pods)
    for s in identity account ledger transaction risk notification; do
      end_pod "$(running $s)"; say "$s: a pod ends after a warning"; sleep 3; ready $s
      end_pod "$(running $s)" --grace-period=0 --force; say "$s: a pod ends without a warning"; sleep 3; ready $s
    done
    for s in transaction-background ledger-background; do end_pod "$(running $s)" --grace-period=0 --force; say "$s ends"; sleep 5; ready $s; done
    ;;
  broker)
    for n in 0 1 2; do
      scripts/cluster.sh kubectl -n dtps-data delete pod "kafka-$n" --grace-period=0 --force >/dev/null 2>&1; say "kafka-$n dies"
      sleep 5; scripts/cluster.sh kubectl -n dtps-data rollout status statefulset/kafka --timeout=180s >/dev/null; say "kafka-$n is back"; sleep 20
    done
    ;;
  *) echo "there is no test $what"; exit 2 ;;
esac
kill -0 $load 2>/dev/null || { ok=0; echo "INVALID: the load had ended before"; }
wait $load || { ok=0; echo "the load ended with an error"; }
inside "python tools/simulator/live.py settle $label" | tee .cluster/settle || ok=0
# The SLO allows one failed request in a thousand. Pods that end without a warning also break the requests inside them
read -r lost all < <(sed -n 's/^answers: //p' .cluster/settle | tr ',' '\n' | awk -F': *' '{ all += $2; if ($1 + 0 != 202) bad += $2 } END { printf "%d %d\n", bad, all }')
echo "answers other than 202: $lost of $all"
allowed=$((all / 1000)); [ "$what" != pods ] || allowed=$((all / 200))
[ "$all" -gt 1000 ] && [ "$lost" -le $allowed ] || { ok=0; echo "people noticed it"; }
if [ $ok = 1 ]; then echo "$what PASSED"; else echo "$what NOT PASSED"; exit 1; fi
