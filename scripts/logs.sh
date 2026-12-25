#!/usr/bin/env bash
# Counts the warnings and errors of the whole stack since its containers were made. A passed test does not show them.
#   scripts/logs.sh                  a report
#   scripts/logs.sh strict [REGEX]   nothing was broken on purpose, so an error, an end for lack of memory or a restart
#                                    by itself is a failure. REGEX names the errors that a test causes, as "service: event"
set -euo pipefail
cd "$(dirname "$0")/.."
export MSYS_NO_PATHCONV=1
stack=(docker compose --profile core --profile obs)
all=$(mktemp); trap 'rm -f "$all"' EXIT
"${stack[@]}" logs --no-color >"$all" 2>&1

echo "== lines: $(wc -l <"$all"), of the services: $(grep -c '"level": "' "$all" || true)"
found=$(sed -nE 's/.*"level": "(WARNING|ERROR|CRITICAL)".*"service": "([^"]+)".*"event": "([^"]*)".*/\1 \2: \3/p' "$all" | sort | uniq -c | sort -rn)
echo "== warnings and errors of the services"; echo "${found:-none}"
echo "== the reason of each error, without what differs"
grep -E '"level": "(ERROR|CRITICAL)"' "$all" | grep -oE '"(error_type|code|step|consumer|exception)": "[^"]{1,2000}' | sed -E 's/.*\\n([^\\]+)(\\n)?$/\1/; s/[0-9a-f]{8}-[0-9a-f-]{27}|[a-z]{3}_[0-9a-f]{32}|[0-9]+/N/g' | cut -c1-200 | sort | uniq -c | sort -rn | head -25 || true
echo "== crashes outside the log format"
grep -E "\| *(Traceback|panic:|fatal error)" "$all" | cut -c1-160 | sort | uniq -c | head -10 || true
echo "== messages of PostgreSQL"
grep -E "postgres-1 .* (ERROR|FATAL|PANIC): " "$all" | sed -E 's/.* (ERROR|FATAL|PANIC): +/\1 /; s/"[^"]*"/".."/g; s/[0-9]+/N/g' | cut -c1-150 | sort | uniq -c | sort -rn | head -15 || true

ended=$("${stack[@]}" ps -aq | xargs docker inspect -f '{{.Name}} restarts={{.RestartCount}} oom={{.State.OOMKilled}} exit={{.State.ExitCode}}' | grep -vE 'restarts=0 oom=false' || true)
echo "== ended by the kernel or started again by Docker"; echo "${ended:-none}"

if [ "${1:-}" = strict ]; then
  bad=$(grep -E "ERROR|CRITICAL" <<<"$found" | grep -vE "${2:-^nothing is expected$}" || true)
  [ "$(grep -c '"level": "' "$all" || true)" -gt 0 ] || { echo "NOT PASSED: the services wrote no log, so this proves nothing"; exit 1; }
  [ -z "$bad$ended" ] || { echo "NOT PASSED: nothing was broken on purpose, but this happened:"; echo "$bad"; echo "$ended"; exit 1; }
  echo "PASSED: no unexpected error"
fi
