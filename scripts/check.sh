#!/usr/bin/env bash
# Runs lint and test groups at the same time. Usage: scripts/check.sh [lint | path...]
# REPEAT=n runs each test group n times and stops at the first failure. DTPS_SEQUENCES sets the size of the model test.
# The source is copied into the containers: a Windows folder mounted in Docker can fail when memory is short.
set -uo pipefail
cd "$(dirname "$0")/.."
export MSYS_NO_PATHCONV=1
compose=(docker compose --env-file infrastructure/docker/images.env -f tools/toolchain-check/compose.yaml)
groups=("$@")
all=$#
[ ${#groups[@]} -gt 0 ] || groups=(lint "services/identity-service" "services/account-service services/ledger-service" services/notification-service services/reporting-service services/risk-service tests/money/test_reconciliation.py tests/money/test_reviews.py tests/money/test_transfers.py tests/money/test_crashes.py "tests/money/test_model.py tests/money/test_approvals.py" "tests/security shared" "tools/spec-check")
[ "${groups[*]}" = lint ] || started=$("${compose[@]}" up -d --wait postgres kafka redis 2>&1) || { echo "the servers of the tests did not start:"; tail -5 <<<"$started"; exit 1; }

logs=$(mktemp -d)
git ls-files -z --cached --others --exclude-standard | xargs -0 ls -d 2>/dev/null | tar -cf "$logs/source.tar" -T -
network=()
[ "${groups[*]}" = lint ] || network=(--network dtps-toolchain-check_default)

run() {
  local command="pytest -p no:cacheprovider -q --tb=short --durations=4 $1"
  [ "${REPEAT:-1}" = 1 ] || command="for n in \$(seq $REPEAT); do $command || exit 1; done"
  [ "$1" != lint ] || command='ruff check --no-cache . && ruff format --no-cache --check . &&
    mypy --cache-dir /tmp/mypy tools/invariant-checker tools/spec-check tools/toolchain-check shared/dtps-kit shared/risk-features services tests infrastructure/backup ml/risk_model ml/train.py &&
    PYTHONPATH=$(printf "%s:" shared/dtps-kit/src shared/risk-features/src services/*/src) lint-imports --no-cache | tail -8'
  docker run --rm -i -m 1200m --cpus "${CPUS:-2}" "${network[@]}" ${DTPS_SEQUENCES:+-e DTPS_SEQUENCES=$DTPS_SEQUENCES} -e HYPOTHESIS_STORAGE_DIRECTORY=/tmp/hypothesis \
    -e DTPS_TEST_POSTGRES_URL=postgresql://postgres:local-check-only@postgres:5432/postgres \
    dtps-dev:local sh -c "mkdir /tmp/source && cd /tmp/source && tar -xf - && $command" <"$logs/source.tar"
}

pids=()
for i in "${!groups[@]}"; do run "${groups[$i]}" >"$logs/$i" 2>&1 & pids+=($!); done
failed=0
for i in "${!pids[@]}"; do
  wait "${pids[$i]}" || failed=1
  echo "== ${groups[$i]}"; grep -vE "^(un)?used route: " "$logs/$i"
done
if [ "$all" = 0 ]; then
  never=$(cat "$logs"/[0-9]* | sed -n 's/^unused route: //p' | sort -u | grep -vxFf <(cat "$logs"/[0-9]* | sed -n 's/^used route: //p' | sort -u))
  echo "== changing routes: $(cat "$logs"/[0-9]* | grep '^used route: ' | sort -u | wc -l) used by the tests"
  [ -z "$never" ] || { failed=1; echo "USED BY NO TEST, so nobody knows whether they write an audit record:"; echo "$never"; }
fi
rm -rf "$logs"
exit $failed
