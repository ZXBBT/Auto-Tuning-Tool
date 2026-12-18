#!/usr/bin/env bash
# Docker integration checks, run on the disposable GitHub-hosted runner.
set -euo pipefail
: "${DYNAMIS_API_IMAGE:?build the API test image first}"
: "${DYNAMIS_WEB_IMAGE:?build the Web test image first}"
: "${RUNNER_TEMP:?run this check in CI}"

project="dynamis-fresh-ci-$$"
temp_dir=$(mktemp -d "$RUNNER_TEMP/dynamis-compose.XXXXXXXX")
mkdir "$temp_dir/tests"
cp compose.yaml compose.cloud.yaml compose.direct.yaml .env.example "$temp_dir/"
cp tests/compose.ci.yaml tests/model_stub.py "$temp_dir/tests/"

# The fresh directory must work with the documented env file alone.
clean_env=(env -u DYNAMIS_API_IMAGE -u DYNAMIS_WEB_IMAGE -u DYNAMIS_HTTP_PORT
  -u DOMAIN_DIRECT -u COMPOSE_PROFILES -u TUNNEL_TOKEN -u CF_API_TOKEN)
base=( "${clean_env[@]}" docker compose --project-directory "$temp_dir" -p "$project" )
compose=( "${base[@]}" --env-file "$temp_dir/.env" -f "$temp_dir/compose.yaml"
  -f "$temp_dir/tests/compose.ci.yaml" )
cleanup() {
  local status=$?
  if [[ $status != 0 ]]; then
    "${compose[@]}" ps -a || true
    "${compose[@]}" logs --no-color --tail 100 || true
  fi
  "${compose[@]}" down --volumes || true
  rm -rf -- "$temp_dir"
  return "$status"
}
trap cleanup EXIT

if "${base[@]}" --env-file "$temp_dir/.env.example" -f "$temp_dir/compose.yaml" config -q \
     > "$temp_dir/config-error" 2>&1; then
  echo 'Missing image variables should fail validation' >&2
  exit 1
fi
grep -F DYNAMIS_API_IMAGE "$temp_dir/config-error"
grep -F .env.example "$temp_dir/config-error"

grep -q '^DYNAMIS_API_IMAGE=' "$temp_dir/.env.example"
grep -q '^DYNAMIS_WEB_IMAGE=' "$temp_dir/.env.example"
sed -e "s|^DYNAMIS_API_IMAGE=.*|DYNAMIS_API_IMAGE=$DYNAMIS_API_IMAGE|" \
    -e "s|^DYNAMIS_WEB_IMAGE=.*|DYNAMIS_WEB_IMAGE=$DYNAMIS_WEB_IMAGE|" \
    "$temp_dir/.env.example" > "$temp_dir/.env"

# Verify that an explicitly isolated release invocation ignores a local env file
# enabling optional services, even if one happens to exist in this directory.
printf '\nCOMPOSE_PROFILES=tunnel\nTUNNEL_TOKEN=unused-placeholder\n' >> "$temp_dir/.env"
services=$(cd "$temp_dir" && env -u COMPOSE_PROFILES docker compose --env-file /dev/null \
  -f compose.yaml config --services | sort)
test "$services" = $'api\nweb'
sed -i '/^COMPOSE_PROFILES=tunnel$/d; /^TUNNEL_TOKEN=unused-placeholder$/d' "$temp_dir/.env"

"${compose[@]}" config -q
"${compose[@]}" up -d --no-build --pull never --wait --wait-timeout 180
curl -fsS --max-time 5 --retry 10 --retry-all-errors --retry-delay 1 \
  http://127.0.0.1:8080/api/health |
  python3 -c 'import json, sys; assert json.load(sys.stdin)["model_loaded"]'
echo "Fresh configuration starts successfully"

for service in api web; do
  docker inspect --format '{{json .HostConfig.LogConfig}}' "$("${compose[@]}" ps -q "$service")" |
    python3 -c 'import json,sys; log=json.load(sys.stdin); assert log["Type"]=="json-file"; assert log["Config"]["max-size"]=="10m"; assert log["Config"]["max-file"]=="3"'
done
"${base[@]}" --env-file "$temp_dir/.env" -f "$temp_dir/compose.yaml" \
  -f "$temp_dir/compose.direct.yaml" --profile tunnel config --format json |
  python3 -c '
import json, sys
services = json.load(sys.stdin)["services"]
for name in ("api", "web", "cloudflared", "ddns"):
    logging = services[name]["logging"]
    assert logging["driver"] == "json-file", name
    assert logging["options"] == {"max-size": "10m", "max-file": "3"}, name
'

# Verify orphan removal rather than just checking the configured init flag.
"${compose[@]}" exec -T api python - <<'PYTHON'
import os
import time

orphan_pids = []
for _ in range(3):
    read_fd, write_fd = os.pipe()
    parent = os.fork()
    if parent == 0:
        os.close(read_fd)
        orphan = os.fork()
        if orphan == 0:
            os.close(write_fd)
            time.sleep(0.25)
            os._exit(0)
        os.write(write_fd, str(orphan).encode())
        os._exit(0)
    os.close(write_fd)
    orphan_pids.append(int(os.read(read_fd, 64)))
    os.close(read_fd)
    os.waitpid(parent, 0)

deadline = time.monotonic() + 5
while any(os.path.exists(f"/proc/{pid}") for pid in orphan_pids) and time.monotonic() < deadline:
    time.sleep(0.05)
assert not any(os.path.exists(f"/proc/{pid}") for pid in orphan_pids), "orphaned process was not reaped"
print("Three orphan processes reaped")
PYTHON

# Override only the test stack's health check, then recreate the services.
cat > "$temp_dir/unhealthy.yaml" <<'YAML'
services:
  api:
    healthcheck:
      test: ["CMD", "false"]
      interval: 1s
      timeout: 1s
      retries: 1
      # Docker inherits the image's start period when the override is zero.
      start_period: 1s
YAML
if "${compose[@]}" -f "$temp_dir/unhealthy.yaml" up -d --force-recreate --no-build \
     --pull never --wait --wait-timeout 30; then
  echo 'Expected up --wait to report the unhealthy API' >&2
  exit 1
fi
test "$(docker inspect --format '{{.State.Health.Status}}' "$("${compose[@]}" ps -q api)")" = unhealthy
test "$(docker inspect --format '{{.State.Running}}' "$("${compose[@]}" ps -q web)")" = true
curl -fsS --max-time 5 --retry 5 --retry-all-errors --retry-delay 1 http://127.0.0.1:8080/ > /dev/null
echo "Frontend remains available while API health check fails"
