#!/usr/bin/env bash
# Measures accepted and completed transfers per second on the running stack.
# Usage: scripts/benchmark.sh ledger                          the ledger alone, on its own database server
#        scripts/benchmark.sh [rates] [seconds for each rate]      e.g. scripts/benchmark.sh 10,20,40 15
set -euo pipefail
cd "$(dirname "$0")/.."
export MSYS_NO_PATHCONV=1
here=$(pwd -W 2>/dev/null || pwd)
image=$(sed -n 's/^K6_IMAGE=//p' infrastructure/docker/images.env)
if [ "${1:-}" = ledger ]; then
  server=dtps-benchmark-postgres
  trap 'docker rm -fv "$server" >/dev/null 2>&1 || true; docker network rm "$server" >/dev/null 2>&1 || true' EXIT
  docker network create "$server" >/dev/null
  docker run -d --name "$server" --network "$server" -m 512m -e POSTGRES_PASSWORD=local-check-only \
    "$(sed -n 's/^POSTGRES_IMAGE=//p' infrastructure/docker/images.env)" >/dev/null
  until docker exec "$server" pg_isready -h 127.0.0.1 -U postgres >/dev/null 2>&1; do sleep 0.5; done
  docker run --rm --network "$server" -m 512m -v "$here:/workspace:ro" \
    -e PYTHONPATH=/workspace/tests:/workspace/tools/invariant-checker:/workspace/services/ledger-service/src:/workspace/services/identity-service/src:/workspace/shared/dtps-kit/src \
    -e DTPS_TEST_POSTGRES_URL="postgresql://postgres:local-check-only@$server:5432/postgres" \
    dtps-dev:local python tests/performance/ledger.py
  exit
fi
volume=dtps_benchmark
normal=(docker compose --profile core)
trap 'python_step rules || echo "the risk rules about frequency are still off"; docker volume rm -f "$volume" >/dev/null 2>&1 || true; "${normal[@]}" up -d --no-build --no-deps transaction >/dev/null 2>&1' EXIT

"${normal[@]}" -f docker-compose.yml -f tests/performance/compose.yaml up -d --no-build --no-deps --wait transaction >/dev/null 2>&1
docker volume create "$volume" >/dev/null
docker run --rm -u 0 -v "$volume:/work" --entrypoint chmod dtps-dev:local 777 /work
python_step() {
  name=dtps-benchmark-$$
  docker create --rm --name "$name" --network dtps_internal -m 384m -v "$here:/workspace" -v dtps_secrets:/secrets:ro -v "$volume:/work" \
    -e PYTHONPATH=/workspace/tests:/workspace/tools/invariant-checker dtps-dev:local python tests/performance/benchmark.py "$1" >/dev/null
  docker network connect dtps_edge "$name"
  docker start -a "$name"
}
python_step prepare
docker run --rm --network dtps_internal -m 512m -v "$volume:/work" -v "$here/tests/performance:/scripts:ro" \
  -e RATES="${1:-10,20,40}" -e SECONDS="${2:-12}" "$image" run --quiet /scripts/transfers.js
python_step report
