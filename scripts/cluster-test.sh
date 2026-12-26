#!/usr/bin/env bash
# Changes or breaks the cluster while people send money (Tasks 9.4 and 9.5). Needs scripts/cluster.sh up staging, for itself.
#   scripts/cluster-test.sh e2e        the end-to-end tests of the Compose stack, and what each service must not reach
#   scripts/cluster-test.sh release    a new version is rolled out, and nobody may notice
#   scripts/cluster-test.sh rollback   a broken version is rolled out. It goes back by itself, and nobody may notice
#   scripts/cluster-test.sh scale      more people come, and Kubernetes starts more copies
#   scripts/cluster-test.sh pods       pods are ended one after another, some without a warning (FS-09)
#   scripts/cluster-test.sh broker     each of the three Kafka servers dies once
#   scripts/cluster-test.sh strict     what production-like must refuse. Needs scripts/cluster.sh up production-like
set -euo pipefail
cd "$(dirname "$0")/.."
export MSYS_NO_PATHCONV=1
what=${1:?name a test}
export VALUES=tests/performance/cluster.yaml
services=(identity account ledger transaction notification reporting risk reconciliation)
k() { scripts/cluster.sh kubectl -n dtps-app "$@"; }
inside() { k exec tester -c tester -- sh -c "cd /source && $1"; }
say() { echo "[$(date -u +%T)] $*"; }

if [ "$what" = strict ]; then
  bad() { echo "$*"; echo "strict NOT PASSED"; exit 1; }
  ! scripts/cluster.sh tester || bad "the test pod may enter"
  for s in identity account ledger transaction notification reporting risk reconciliation; do
    [ "$(k get deployment "$s" -o jsonpath='{.status.readyReplicas}')" -ge 2 ] || bad "$s has only one copy"
  done; say "two or more copies of each API"
  pod() { # name, security context, command
    printf '{"apiVersion":"v1","kind":"Pod","metadata":{"name":"%s"},"spec":{"restartPolicy":"Never","automountServiceAccountToken":false,"containers":[{"name":"c","image":"dtps-identity:local","command":["python","-c","%s"],"securityContext":%s}]}}' "$1" "$3" "$2"
  }
  why=$(pod root '{"privileged":true}' pass | k apply -f - 2>&1) && bad "a privileged pod may run"
  grep -q "violates PodSecurity" <<<"$why" || bad "refused for another reason: $why"
  say "a privileged pod is refused"
  try="import socket; socket.create_connection((\\\"postgres.dtps-data.svc.cluster.local\\\", 5432), 8)"
  pod stranger '{"allowPrivilegeEscalation":false,"runAsNonRoot":true,"runAsUser":10001,"capabilities":{"drop":["ALL"]},"seccompProfile":{"type":"RuntimeDefault"}}' "$try" | k apply -f - >/dev/null
  k wait --for=jsonpath='{.status.phase}'=Failed pod/stranger --timeout=90s >/dev/null || bad "a pod without a role reached the database"
  k logs stranger | grep -Ei "timed out|Timeout|resolution|refused" | tail -1 || bad "it failed for another reason: $(k logs stranger | tail -3)"
  k delete pod stranger --wait=false >/dev/null; say "a pod without a role cannot reach the database"
  k set env deployment/ledger DTPS_FAILPOINT=anything >/dev/null
  ! k rollout status deployment/ledger --timeout=60s >/dev/null 2>&1 || bad "a service starts with a fault switched on"
  newest=$(k get pods -l app=ledger --sort-by=.metadata.creationTimestamp -o jsonpath='{.items[-1:].metadata.name}')
  said=$(k logs "$newest" --tail 60 2>&1 || true; k logs "$newest" --previous --tail 60 2>&1 || true)
  grep -m1 "failpoints are not allowed" <<<"$said" || bad "it did not start for another reason"
  scripts/cluster.sh smoke || bad "people noticed the bad pod"
  k rollout undo deployment/ledger >/dev/null; k rollout status deployment/ledger --timeout=180s >/dev/null
  say "a service with a fault switched on does not start, and nobody notices"
  echo "strict PASSED"; exit
fi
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

# The images come before the load. Copying them keeps the disk busy that the database of this small cluster also uses,
# and in a real cluster they come over the network
new=; case $what in release) new=next ;; rollback) new=broken ;; esac
if [ -n "$new" ]; then
  for s in "${services[@]}" web; do docker tag "dtps-$s:local" "dtps-$s:$new"; done
  # It starts, but never reaches its database. Its migration has an address of its own and works
  [ $new = next ] || printf 'FROM dtps-transaction:local\nENV DTPS_DATABASE_URL=postgresql+psycopg://nobody:nothing@postgres:5432/transaction_db\n' | docker build -q -t dtps-transaction:broken - >/dev/null
  printf "dtps-%s:$new\n" "${services[@]}" web | xargs kind load docker-image --name "${CLUSTER:-dtps}" >/dev/null 2>&1
  export LOADED=1; say "the images of the version $new are in the cluster"
fi

people=${PEOPLE:-300}
docker run --rm -i -m 1g dtps-ml:local sh -c "cat > /tmp/generate.py && python /tmp/generate.py --live --out /tmp/world.json --users $people --accounts $people >&2 && cat /tmp/world.json" <tools/simulator/generate.py |
  k exec -i tester -c tester -- sh -c 'cat > /work/world.json'
inside "python -u tools/simulator/live.py seed"
inside "python tools/simulator/live.py rules off && python tools/simulator/live.py tokens 300"
k exec -i tester -c k6 -- sh -c 'cat > /work/workload.js' <tools/simulator/workload.js
label="$what-$(date +%m%d%H%M%S)"
time=0.8; [ -z "$new" ] || time=2 # of 10 minutes
[ "$what" != rollback ] || time=2.6 # on a slow machine, the way there and back took 20 minutes
# Of 500 per second. 20 per second is enough to need more copies. At 30, the queue of one machine with 4 processors
# grows until requests are refused, whatever the number of copies is: that is a test of overload. SCALE_RATE=0.06 runs it
rate=0.03; [ "$what" != scale ] || rate=${SCALE_RATE:-0.04}
k exec tester -c k6 -- k6 run --quiet -e PROFILE=constant -e SCALE=$rate -e TIME=$time -e LABEL="$label" /work/workload.js & load=$!
# Pods that go take their logs with them, so this looks while they exist: connections of the database, and what failed
watching() {
  while kill -0 $load 2>/dev/null; do
    printf '%s ' "$(date -u +%H:%M:%S)"
    scripts/cluster.sh kubectl -n dtps-data exec postgres-0 -c postgres -- sh -c 'PGPASSWORD=$(cat /run/secrets/postgres/password) psql -U postgres -Atc "SELECT sum(n), string_agg(usename || chr(61) || n, chr(32) ORDER BY n DESC) FROM (SELECT usename, count(*) AS n FROM pg_stat_activity WHERE backend_type = \$\$client backend\$\$ GROUP BY 1) u"' 2>/dev/null || echo "0|no answer"
    echo "memory: $(scripts/cluster.sh kubectl -n dtps-data exec postgres-0 -c postgres -- sh -c 'awk "/^(anon|shmem) /{s+=\$2} END{printf \"%d\", s/1048576}" /sys/fs/cgroup/memory.stat' 2>/dev/null)"
    k logs -l "dtps/service in (transaction, identity, ledger, account)" --prefix --since=6s --tail=-1 --max-log-requests=40 2>/dev/null |
      grep -E "dependency unavailable|session list is unavailable" | sed -E 's/^\[pod\/([a-z]+(-background)?)[^]]*\].*"error_type": "([^"]*)".*/failed: \1 \3/' | cut -c1-200 || true
    sleep 5
  done
}
watching >.cluster/watched & watcher=$!
sleep 45
ok=1
running() { k get pods -l "app=$1" --field-selector=status.phase=Running -o jsonpath='{.items[0].metadata.name}'; }
end_pod() { k delete pod "$1" --wait=false "${@:2}" >/dev/null 2>&1; }
ready() { k rollout status "deployment/$1" --timeout=180s >/dev/null; }
version() { k get deployment transaction -o jsonpath='{.spec.template.spec.containers[0].image}'; }
case $what in
  release)
    scripts/cluster.sh deploy next || ok=0
    case $(version) in *:next) ;; *) ok=0; echo "the new version does not run" ;; esac
    ;;
  rollback)
    # Long enough for the migrations of the first stage on a slow machine, or the broken stage is never reached
    if PATIENCE=240s scripts/cluster.sh deploy broken; then ok=0; echo "the broken release was accepted"; fi
    case $(version) in *:local) ;; *) ok=0; echo "the broken version is still wanted" ;; esac
    k get replicasets -l app=transaction -o jsonpath='{.items[*].spec.template.spec.containers[0].image}' | grep ":broken" >/dev/null || { ok=0; echo "INVALID: the broken version was never started"; }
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
wait $load && ended=0 || ended=1
wait $watcher || true
echo "most connections of the database: $(grep -vE '^(failed|memory)' .cluster/watched | sed 's/ /|/' | sort -t'|' -k2,2n | tail -1)"
echo "most memory of the database, without files that it can read again: $(sed -n 's/^memory: //p' .cluster/watched | sort -n | tail -1) MB"
echo "refused by the database for lack of connections: $(scripts/cluster.sh kubectl -n dtps-data logs postgres-0 -c postgres --since=40m | grep -cE 'too many clients|remaining connection slots' || true)"
grep '^failed' .cluster/watched | sort | uniq -c | sort -rn | head -12 || true
[ $ended = 0 ] || { ok=0; echo "the load ended with an error"; }
inside "python tools/simulator/live.py settle $label" | tee .cluster/settle || ok=0
if [ "$what" = scale ]; then
  for _ in $(seq 36); do now=$(k get deployment transaction -o jsonpath='{.spec.replicas}'); [ "$now" -gt 2 ] || break; sleep 10; done
  say "$now copies when the work is done"; [ "$now" -le 2 ] || { ok=0; echo "the copies stay"; }
fi
echo "warnings and errors of the pods that still exist:"
k logs -l dtps/service --tail=-1 --max-log-requests=80 2>/dev/null |
  sed -nE 's/.*"level": "(WARNING|ERROR|CRITICAL)".*"service": "([^"]+)".*"event": "([^"]*)"(.*"(error_type|code)": "([^"]*)")?.*/\1 \2: \3 \6/p' | sort | uniq -c | sort -rn | head -20 || true
# A server that the kernel ends comes back by itself, and nobody would hear of it
ended_by_kernel=$(scripts/cluster.sh kubectl get pods -A -o jsonpath='{range .items[*]}{.metadata.name}{" "}{.status.containerStatuses[*].lastState.terminated.reason}{"\n"}{end}' | grep OOMKilled || true)
[ -z "$ended_by_kernel" ] || { ok=0; echo "WITHOUT ENOUGH MEMORY: $ended_by_kernel"; }
# The SLO allows one failed request in a thousand. Pods that end without a warning also break the requests inside them
read -r lost all < <(sed -n 's/^answers: //p' .cluster/settle | tr ',' '\n' | awk -F': *' '$1 != " renewed" && $1 != "renewed" { all += $2; if ($1 + 0 != 202) bad += $2 } END { printf "%d %d\n", bad, all }')
echo "answers other than 202: $lost of $all"
allowed=$((all / 1000)); [ "$what" != pods ] || allowed=$((all / 200))
[ "$all" -gt 1000 ] && [ "$lost" -le $allowed ] || { ok=0; echo "people noticed it"; }
if [ $ok = 1 ]; then echo "$what PASSED"; else echo "$what NOT PASSED"; exit 1; fi
