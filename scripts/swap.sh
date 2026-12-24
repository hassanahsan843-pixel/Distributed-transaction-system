#!/usr/bin/env bash
# Two services restart and take each other's network address, as Docker does after a crash of both. The gateway still
# knows the old addresses for a moment. No request may get an answer from the wrong service. Needs the running stack.
# Repeats until a request has really reached the wrong service, because otherwise it proves nothing.
set -euo pipefail
ip() { docker inspect -f '{{(index .NetworkSettings.Networks "dtps_internal").IPAddress}}' "dtps-$1-1"; }
url="http://localhost:${DTPS_PORT:-8080}/api/v1/auth/login"
for round in 1 2 3 4 5 6; do
  first=$(ip identity) second=$(ip risk) since=$(date -u +%Y-%m-%dT%H:%M:%SZ)
  # Docker gives out the lowest free address first
  low=$(printf '%s\n%s\n' "$first" "$second" | sort -V | head -1)
  [ "$low" = "$first" ] && order="risk identity" || order="identity risk"
  docker kill -s KILL dtps-identity-1 dtps-risk-1 >/dev/null
  # shellcheck disable=SC2086
  docker start $(printf 'dtps-%s-1 ' $order) >/dev/null
  swapped=no; [ "$(ip identity)" = "$second" ] && swapped=yes
  # 422 is the answer of the right service, 503 asks for a repeat, 000 is no answer
  answers=$(curl -s -m 2 -o /dev/null -w '%{http_code}\n' --rate 20/s -X POST -H 'Content-Type: application/json' -d '{}' "$url?n=[1-240]" || true)
  wrong=$(docker logs --since "$since" dtps-risk-1 2>&1 | grep -c "request for another service" || true)
  echo "round $round: exchanged $swapped, refused by the wrong service: $wrong, answers: $(echo "$answers" | sort | uniq -c | tr -s ' \n' ' ')"
  if echo "$answers" | grep -qvE '^(422|503|000)$'; then echo "FAILED: the wrong service gave a final answer"; exit 1; fi
  [ "$(echo "$answers" | tail -1)" = 422 ] || { echo "FAILED: no recovery"; exit 1; }
  [ "$wrong" = 0 ] || exit 0
done
echo "INVALID: no request reached the wrong service"; exit 2
