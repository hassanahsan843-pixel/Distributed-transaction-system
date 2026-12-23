#!/usr/bin/env bash
# Runs test groups at the same time against shared PostgreSQL, Kafka and Redis. Usage: scripts/check.sh [path...]
set -uo pipefail
cd "$(dirname "$0")/.."
export MSYS_NO_PATHCONV=1
compose=(docker compose --env-file infrastructure/docker/images.env -f tools/toolchain-check/compose.yaml)
groups=("$@")
[ ${#groups[@]} -gt 0 ] || groups=("services/identity-service" "services/account-service services/ledger-service" "tests/security shared" "tools/spec-check")
"${compose[@]}" up -d --wait postgres kafka redis >/dev/null 2>&1 || exit 1
logs=$(mktemp -d); pids=()
for i in "${!groups[@]}"; do
  # shellcheck disable=SC2086  # a group may name several folders
  "${compose[@]}" run --rm --no-deps -T check pytest -p no:cacheprovider -q --tb=short --durations=3 ${groups[$i]} >"$logs/$i" 2>&1 &
  pids+=($!)
done
failed=0
for i in "${!pids[@]}"; do
  wait "${pids[$i]}" || failed=1
  echo "== ${groups[$i]}"; grep -v 'Container ' "$logs/$i"
done
rm -rf "$logs"
exit $failed
