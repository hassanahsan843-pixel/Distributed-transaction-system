#!/usr/bin/env bash
# Checks that every image in a list was signed by our workflow, and prepares those that a cluster needs before it starts.
#   REGISTRY=ghcr.io/owner/repository/ scripts/verify-images.sh out/images.yaml        writes .images for scripts/cluster.sh
set -euo pipefail
cd "$(dirname "$0")/.."
list=${1:?name the list of images}
repository=$(echo "${REGISTRY:?}" | cut -d/ -f2,3)
count=0
while read -r name digest; do
  cosign verify "${REGISTRY}dtps-$name@$digest" --certificate-oidc-issuer https://token.actions.githubusercontent.com \
    --certificate-identity-regexp "^https://github.com/$repository/\.github/workflows/main\.yml@refs/heads/(main|delivery/.+)$" >/dev/null 2>&1 ||
    { echo "dtps-$name has no signature of ours"; exit 1; }
  count=$((count + 1))
  [ "$name" != backup ] || { docker pull --quiet "${REGISTRY}dtps-backup@$digest" >/dev/null; docker tag "${REGISTRY}dtps-backup@$digest" dtps-backup:local; }
  [ "$name" != identity ] || echo "IDENTITY_IMAGE=${REGISTRY}dtps-identity@$digest" > .images
done < <(sed -n 's/^ *\([a-z]*\): "\(sha256:[0-9a-f]*\)".*/\1 \2/p' "$list")
[ $count = 10 ] || { echo "there are $count images instead of 10"; exit 1; }
echo "$count images have our signature"
