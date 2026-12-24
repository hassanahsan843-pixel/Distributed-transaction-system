#!/usr/bin/env bash
# Attacks the APIs of the running stack with ZAP, as a person who has every role. Leaves a lot of nonsense in the data,
# so use a stack that nobody needs. Needs about 40 minutes. Reports go to ./reports
set -euo pipefail
cd "$(dirname "$0")/.."
export MSYS_NO_PATHCONV=1
ZAP=ghcr.io/zaproxy/zaproxy:stable@sha256:d0fa70b1d435b883ed66ab97f8b50a5406dc75e9fbaeef80a8884293c8f9437c
services=(identity account ledger transaction notification reporting risk reconciliation)
folder=$PWD/reports; mkdir -p "$folder/api"; cp shared/api-contracts/*.yaml "$folder/api"; chmod -R 777 "$folder"

sed 's/max_tokens: 200, tokens_per_fill: 100,/max_tokens: 100000, tokens_per_fill: 100000,/; s/max_tokens: 2000, tokens_per_fill: 2000,/max_tokens: 100000, tokens_per_fill: 100000,/' \
  infrastructure/envoy/envoy.yaml > infrastructure/envoy/attack.yaml
trap 'rm -f infrastructure/envoy/attack.yaml "$folder/header"' EXIT
docker compose --profile core -f docker-compose.yml -f tests/security/compose.yaml up -d --no-build --wait >/dev/null

numbers() {
  for s in "${services[@]}"; do
    docker compose exec -T "$s" python -c "import urllib.request as r; print(r.urlopen('http://127.0.0.1:8000/metrics').read().decode())" | grep '^http_requests_total' || true
  done
}
numbers > "$folder/before.txt"
# Runs one of the scripts in tests/security inside both networks
inside() {
  docker run -d --name dtps-attack --network dtps_internal -m 400m -v dtps_secrets:/secrets:ro -v "$PWD:/workspace:ro" -v "$folder:/out" \
    --entrypoint sleep -u 0 dtps-dev:local 600 >/dev/null
  docker network connect dtps_edge dtps-attack
  local code=0
  docker exec -w /workspace -e PYTHONPATH=tests:tools/invariant-checker:shared/dtps-kit/src dtps-attack python "$@" || code=$?
  docker rm -f dtps-attack >/dev/null; return $code
}
for s in "${services[@]}"; do
  # A token lives 10 minutes, so each part of the scan gets a new one
  inside tests/security/prepare_attack.py /out
  code=0
  docker run --rm --network dtps_edge -m 3g -v "$folder:/zap/wrk" -e ZAP_AUTH_HEADER=Authorization -e ZAP_AUTH_HEADER_VALUE="$(cat "$folder/header")" \
    "$ZAP" zap-api-scan.py -t "/zap/wrk/api/$s.yaml" -f openapi -O http://gateway:8080 -J "$s.json" -T 9 >"$folder/$s.log" 2>&1 || code=$?
  # 1 and 2 mean findings, which are judged below
  [ $code -le 2 ] && [ -s "$folder/$s.json" ] || { tail -30 "$folder/$s.log"; echo "the scan of $s did not run"; exit 1; }
  echo "$s: $(grep -c . "$folder/$s.log") lines, $(tail -1 "$folder/$s.log")"
done
docker run --rm --network dtps_edge -m 2g -v "$folder:/zap/wrk" "$ZAP" zap-baseline.py -t http://gateway:8080/ -J web.json >"$folder/web.log" 2>&1 || [ $? -le 2 ]
numbers > "$folder/after.txt"
inside tests/security/after_attack.py
docker run --rm -v "$folder:/out:ro" -v "$PWD/tests/security:/s:ro" dtps-dev:local python /s/judge_attack.py /out /s/accepted-findings.yaml
