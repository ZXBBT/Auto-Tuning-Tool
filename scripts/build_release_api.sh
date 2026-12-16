#!/usr/bin/env bash
# Usage: bash scripts/build_release_api.sh CHECKPOINT MODEL_SHA256 RUNTIME_WHEEL WHEEL_SHA256 IMAGE
set -euo pipefail

if [[ $# != 5 || ! $2 =~ ^[a-f0-9]{64}$ || ! $4 =~ ^[a-f0-9]{64}$ ]]; then
  echo "Expected checkpoint, SHA-256, inference wheel, SHA-256, and image reference" >&2
  exit 2
fi
model_sha256=$2
wheel_sha256=$4
image_ref=$5
wheel_name=$(basename -- "$3")
if [[ ! $wheel_name =~ ^dynamis_model-[a-zA-Z0-9._]+-py3-none-any\.whl$ ]]; then
  echo "Expected a dynamis-model inference wheel" >&2
  exit 2
fi
repo_root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
artifact_context=$(mktemp -d)
cleanup() {
  rm -f -- "$artifact_context/surrogate.pt" "$artifact_context/wheel/$wheel_name"
  rmdir -- "$artifact_context/wheel" "$artifact_context"
}
trap cleanup EXIT
mkdir -- "$artifact_context/wheel"
cp -- "$1" "$artifact_context/surrogate.pt"
cp -- "$3" "$artifact_context/wheel/$wheel_name"
chmod 0644 "$artifact_context/surrogate.pt" "$artifact_context/wheel/$wheel_name"
printf '%s  %s\n' "$model_sha256" "$artifact_context/surrogate.pt" | sha256sum --check --strict --status
printf '%s  %s\n' "$wheel_sha256" "$artifact_context/wheel/$wheel_name" | sha256sum --check --strict --status

# The release build uses the runtime image from the local Docker builder.
runtime_ref="dynamis-api-runtime:$(basename "$artifact_context" | tr '[:upper:]' '[:lower:]')"
docker build --target runtime --tag "$runtime_ref" --file "$repo_root/deploy/api.Dockerfile" "$repo_root"
docker build --build-arg "RUNTIME_IMAGE=$runtime_ref" --build-arg "MODEL_SHA256=$model_sha256" \
  --build-arg "WHEEL_SHA256=$wheel_sha256" --tag "$image_ref" \
  --file "$repo_root/deploy/api.release.Dockerfile" "$artifact_context"
