#!/usr/bin/env bash
# Runs the web tools in the pinned Node image. Only `install` needs the network.
# Usage: apps/run.sh install             after a change of package.json
#        apps/run.sh check               everything
#        apps/run.sh types test …        these scripts, at the same time
set -euo pipefail
cd "$(dirname "$0")/.."
export MSYS_NO_PATHCONV=1
image=$(sed -n 's/^NODE_IMAGE=//p' infrastructure/docker/images.env)
stamp='cat package.json pnpm-lock.yaml | sha256sum'
if [ "${1:-check}" = install ]; then
  frozen=--no-frozen-lockfile; [ -z "${CI:-}" ] || frozen=--frozen-lockfile
  # On GitHub, a lockfile that does not match is an error and is not corrected
  command="npm install --global --silent pnpm@12.30.1 && pnpm install $frozen --store-dir /pnpm-store && $stamp > node_modules/.stamp"
else
  command="[ \"\$($stamp)\" = \"\$(cat node_modules/.stamp 2>/dev/null)\" ] || { echo 'The packages do not match pnpm-lock.yaml. Run apps/run.sh install'; exit 1; }
    pids=; for s in ${*:-check}; do npm run --silent \$s & pids=\"\$pids \$!\"; done
    failed=0; for p in \$pids; do wait \$p || failed=1; done; exit \$failed"
fi
docker run --rm -m 2g --cpus 3 -e CI=true -e OUT=/tmp/dist -v "$(pwd -W 2>/dev/null || pwd):/workspace" -v dtps_web_modules:/workspace/apps/node_modules -v dtps_pnpm_store:/pnpm-store \
  -w /workspace/apps "$image" sh -c "$command"
