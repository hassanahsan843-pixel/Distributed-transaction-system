#!/usr/bin/env bash
# Changes keys and passwords of the local stack: docs/runbooks/RB-10-ROTATION.md
#   scripts/rotate.sh signing-key             nobody is signed out
#   scripts/rotate.sh signing-key --leaked    tokens of the old key end at once
#   scripts/rotate.sh passwords               all services, database roles and storage users. Closes the system for some minutes
set -euo pipefail
cd "$(dirname "$0")/.."
export MSYS_NO_PATHCONV=1
stack=(docker compose --profile core)
change() { "${stack[@]}" run --rm --no-deps --entrypoint python secrets -m dtps_kit.local_secrets rotate /secrets "$@"; }

case "${1:-} ${2:-}" in
  "signing-key ")
    change signing-key publish
    "${stack[@]}" restart identity
    # The gateway fetches the public keys every minute. Tokens of a key that it does not know would be refused
    echo "the next key is published, and used in 75 seconds"; sleep 75
    change signing-key switch
    "${stack[@]}" restart identity identity-background
    ;;
  "signing-key --leaked")
    change signing-key leaked
    # Identity first. The others remember public keys for some minutes, which is too long now
    "${stack[@]}" restart identity identity-background
    # shellcheck disable=SC2046
    "${stack[@]}" restart gateway $("${stack[@]}" ps --services | grep -E '^(account|ledger|transaction|notification|reporting|risk|reconciliation)(-background)?$')
    ;;
  "passwords ")
    # Services with an old password would only fail, so they stop first. Data stays in its volumes
    "${stack[@]}" stop gateway $("${stack[@]}" ps --services | grep -E '^(identity|account|ledger|transaction|notification|reporting|risk|reconciliation|backup|storage)(-background)?$')
    change passwords
    "${stack[@]}" up -d --no-build --force-recreate
    ;;
  *) sed -n '2,5p' "$0"; exit 2 ;;
esac
"${stack[@]}" up -d --no-build --wait
