#!/usr/bin/env bash
# Uses the web applications of the running stack in a real browser. Usage: scripts/browser.sh [part of a test name]
set -euo pipefail
cd "$(dirname "$0")/.."
export MSYS_NO_PATHCONV=1
image=$(sed -n 's/^PLAYWRIGHT_IMAGE=//p' infrastructure/docker/images.env)
name=dtps-browser-$$
work=$(mktemp -d)
trap 'docker rm -f "$name" "$name-people" >/dev/null 2>&1 || true; rm -rf "$work"' EXIT

docker create --name "$name-people" --network dtps_internal -m 384m -v dtps_secrets:/secrets:ro -e PYTHONPATH=/workspace/tests:/workspace/tools/invariant-checker dtps-dev:local python tests/browser/prepare.py >/dev/null
git ls-files -z --cached --others --exclude-standard tests tools/invariant-checker | xargs -0 tar -cf - | docker cp -q - "$name-people:/workspace"
docker network connect dtps_edge "$name-people"
docker start -a "$name-people" > "$work/people.json"

# It shares the network of the gateway, so `localhost:8080` and its subdomains are the gateway, as they are for people
gateway=$(docker compose --profile core ps -q gateway)
docker create --name "$name" --network "container:$gateway" -m 3g --cpus 4 --shm-size 1g -v dtps_web_modules:/node_modules:ro \
  -w /run "$image" sh -c "ln -s /node_modules /run/node_modules; node node_modules/@playwright/test/cli.js test ${1:+-g '$1'}" >/dev/null
tar -cf - -C "$PWD/apps" playwright.config.ts journeys package.json -C "$work" people.json | docker cp -q - "$name:/run"
code=0; docker start -a "$name" || code=$?
# What the pages looked like, for people. The folder is not in git
rm -rf apps/dist/pages; mkdir -p apps/dist
docker cp -q "$name:/tmp/pages" - 2>/dev/null | tar -xf - -C apps/dist || true
exit $code
