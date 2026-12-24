#!/usr/bin/env bash
# The risk model: scripts/train.sh test | data | train. The result is written to ml/models (see ml/README.md).
set -euo pipefail
cd "$(dirname "$0")/.."
export MSYS_NO_PATHCONV=1
here=$(pwd -W 2>/dev/null || pwd)
paths=$(for p in ml shared/risk-features/src shared/dtps-kit/src services/risk-service/src; do printf '/workspace/%s:' "$p"; done)
run() { docker run --rm --network none -m 6g -v "$here:/workspace" -w /workspace -e PYTHONPATH="${paths%:}" -e COMMIT="$(git rev-parse --short HEAD)" -e GIT_PYTHON_REFRESH=quiet -e HOME=/tmp dtps-ml:local "$@"; }

case "${1:-}" in
  test) run python -m pytest -q -s -p no:cacheprovider --durations=5 ml/tests ;;
  data) run python tools/simulator/generate.py --out data/synthetic-datasets/offline ;;
  train) run python ml/train.py --data data/synthetic-datasets/offline --out ml/models ;;
  *) echo "usage: scripts/train.sh test | data | train" >&2; exit 2 ;;
esac
