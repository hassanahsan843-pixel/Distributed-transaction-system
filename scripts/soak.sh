#!/usr/bin/env bash
# The long proof behind gate G2, for nightly runs: concurrency tests 20 times and 10,000 random operation sequences.
# Takes about half an hour. Run nothing else meanwhile. Results: soak-*.log in the folder given as the first argument.
set -uo pipefail
cd "$(dirname "$0")"
out=${1:-$(mktemp -d)}
races='tests/money/test_transfers.py -k "one_key or concurren or opposite or cancel"'
ledger='services/ledger-service/tests/test_postings.py'
failed=0
# Once, before the lanes. Two that start the same servers at the same moment disturb each other
docker compose --env-file ../infrastructure/docker/images.env -f ../tools/toolchain-check/compose.yaml up -d --wait postgres kafka redis || exit 1
# Four lanes at a time. More would only measure how the test database behaves without memory
CPUS=2 REPEAT=10 ./check.sh "$races" "$races" >"$out/soak-races.log" 2>&1 & races_id=$!
CPUS=1 REPEAT=20 ./check.sh "$ledger" 'tests/money/test_crashes.py -k "two_workers or unreliable"' >"$out/soak-workers.log" 2>&1 & workers_id=$!
for id in $races_id $workers_id; do wait "$id" || failed=1; done
model=tests/money/test_model.py
CPUS=1 DTPS_SEQUENCES=2500 ./check.sh "$model" "$model" "$model" "$model" >"$out/soak-model.log" 2>&1 || failed=1
grep -hE "^== |passed|failed|^FAILED|did not start|[Ee]rror" "$out"/soak-*.log
exit $failed
