#!/usr/bin/env bash
# Usage: bash scripts/build_release_api.sh /path/to/surrogate.pt SHA256 api-image:tag
set -euo pipefail

if [[ $# != 3 || ! $2 =~ ^[a-f0-9]{64}$ ]]; then
  echo "Expected a model path, lowercase SHA-256, and image reference" >&2
  exit 2
fi
model_path=$1
model_sha256=$2
image_ref=$3
repo_root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
model_context=$(mktemp -d)
trap 'rm -f -- "$model_context/surrogate.pt"; rmdir -- "$model_context"' EXIT

cp -- "$model_path" "$model_context/surrogate.pt"
chmod 0644 "$model_context/surrogate.pt"
printf '%s  %s\n' "$model_sha256" "$model_context/surrogate.pt" | sha256sum --check --strict --status

# Use the default Docker builder so the release build can see the local runtime image.
# The runtime target precedes the demo training stage and has no dependency on it.
runtime_ref="dynamis-api-runtime:$(basename "$model_context" | tr '[:upper:]' '[:lower:]')"
docker build --target runtime --tag "$runtime_ref" --file "$repo_root/deploy/api.Dockerfile" "$repo_root"
docker build --build-arg "RUNTIME_IMAGE=$runtime_ref" --build-arg "MODEL_SHA256=$model_sha256" \
  --tag "$image_ref" --file "$repo_root/deploy/api.release.Dockerfile" "$model_context"
