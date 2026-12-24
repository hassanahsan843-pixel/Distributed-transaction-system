#!/usr/bin/env bash
# Fills the running stack with invented people and puts load on it. The stack must run: docker compose --profile core up -d --wait
#   scripts/simulate.sh seed [people] [accounts]      10000 people with 20000 accounts by default. Continues where it stopped
#   scripts/simulate.sh load PROFILE [SCALE] [TIME]    constant ramp spike burst soak retry hot mixed (Blueprint 9.3)
#       SCALE changes all rates and TIME the duration: "load constant 0.1 0.5" is 50 per second for 5 minutes
#   SENDERS=n   how many people send (default 1000)
# After a load, everything must have ended, and invariants, analytics and reconciliation must agree. Otherwise it ends with 1.
set -euo pipefail
cd "$(dirname "$0")/.."
export MSYS_NO_PATHCONV=1
volume=dtps_simulation
docker volume create "$volume" >/dev/null
docker run --rm -u 0 -v "$volume:/work" --entrypoint chmod dtps-dev:local 777 /work

live() {
  local name=dtps-simulator-$$
  docker create --name "$name" --network dtps_internal -m 700m -v dtps_secrets:/secrets:ro -v "$volume:/work" \
    -e PYTHONPATH=/workspace/tests:/workspace/tools/invariant-checker -w /workspace dtps-dev:local python -u tools/simulator/live.py "$@" >/dev/null
  # Copied, because a Windows folder mounted in Docker can fail when memory is short
  tar -cf - tests/e2e/client.py tools/simulator/live.py tools/invariant-checker | docker cp -q - "$name:/workspace"
  docker network connect dtps_edge "$name"
  local code=0; docker start -a "$name" || code=$?
  docker rm -f "$name" >/dev/null; return $code
}

case ${1:-} in
  seed)
    people=${2:-10000} accounts=${3:-$((${2:-10000} * 2))}
    # The people come from the generator, so the same seed gives the same people. Another number starts a new world
    if ! docker run --rm -v "$volume:/work" dtps-dev:local python -c "import json,sys; p=json.load(open('/work/world.json'))['parameters']; sys.exit((p['users'],p['accounts'])!=($people,$accounts))" 2>/dev/null; then
      docker run --rm -v "$volume:/work" --entrypoint sh dtps-dev:local -c 'rm -f /work/*.json /work/*.jsonl'
      docker run --rm -i -m 1g -v "$volume:/work" dtps-ml:local sh -c "cat > /tmp/generate.py && python /tmp/generate.py --live --out /work/world.json --users $people --accounts $accounts" <tools/simulator/generate.py
    fi
    live seed
    ;;
  load)
    profile=${2:?name a profile} scale=${3:-1} time=${4:-1}
    label="$profile-$(date +%m%d%H%M%S)"
    normal=(docker compose --profile core)
    trap 'live rules on || echo "the risk rules about frequency are still off"; "${normal[@]}" up -d --no-build --no-deps --wait transaction >/dev/null 2>&1' EXIT
    # A thousand people do the work of many more, so the limits for one person are out of the way
    "${normal[@]}" -f docker-compose.yml -f tests/performance/compose.yaml up -d --no-build --no-deps --wait transaction >/dev/null 2>&1
    live rules off
    live tokens "${SENDERS:-1000}"
    image=$(sed -n 's/^K6_IMAGE=//p' infrastructure/docker/images.env)
    k6=$(docker create --network dtps_edge -m 1500m -v "$volume:/work" -e PROFILE="$profile" -e SCALE="$scale" -e TIME="$time" -e LABEL="$label" \
      -e USERS="${USERS:-400}" "$image" run --quiet /tmp/workload.js)
    docker cp -q tools/simulator/workload.js "$k6:/tmp/workload.js"
    docker start -a "$k6" || echo "k6 ended with an error"
    docker rm -f "$k6" >/dev/null
    live settle "$label"
    ;;
  *) sed -n '2,8p' "$0"; exit 2 ;;
esac
