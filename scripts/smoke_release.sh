#!/usr/bin/env bash
# Run only in a disposable environment, with a dedicated Compose project and port.
set -euo pipefail
: "${COMPOSE_PROJECT_NAME:?set a dedicated Compose project name}"
: "${DYNAMIS_HTTP_PORT:?set a dedicated host port}"
case "$COMPOSE_PROJECT_NAME" in
  dynamis-release-ci*) ;;
  *) echo 'Expected a dedicated dynamis-release-ci project' >&2; exit 2 ;;
esac

compose=(docker compose -f compose.release.yaml)
cleanup() {
  if [[ $1 != 0 ]]; then
    "${compose[@]}" ps -a
    "${compose[@]}" logs --no-color --tail 80
  fi
  "${compose[@]}" down --volumes
}
trap 'cleanup "$?"' EXIT

"${compose[@]}" up -d --no-build --pull never --wait --wait-timeout 180
curl -fsS --max-time 5 --retry 10 --retry-delay 1 --retry-all-errors \
  "http://127.0.0.1:$DYNAMIS_HTTP_PORT/api/health" |
  python3 -c 'import json,sys; assert json.load(sys.stdin)["model_loaded"]'
"${compose[@]}" exec -T api python -u - < scripts/smoke_test.py
