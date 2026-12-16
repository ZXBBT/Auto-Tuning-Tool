#!/usr/bin/env bash
# GH_TOKEN must have Contents: read on the private model repository.
set -euo pipefail

if [[ $# != 4 || ! $1 =~ ^[a-zA-Z0-9-]+/[a-zA-Z0-9_.-]+$ ||
      ! $2 =~ ^[1-9][0-9]*$ || ! $3 =~ ^[a-f0-9]{64}$ ]]; then
  echo "Expected OWNER/REPO, release asset ID, lowercase SHA-256, and destination" >&2
  exit 2
fi
repository=$1
asset_id=$2
sha256=$3
destination=$4

if [[ $(gh api --hostname github.com "repos/$repository" --jq '.private') != true ]]; then
  echo 'The model repository must be private' >&2
  exit 1
fi

download=$(mktemp -- "${destination}.XXXXXX")
trap 'rm -f -- "$download"' EXIT
gh api --hostname github.com -H 'Accept: application/octet-stream' \
  "repos/$repository/releases/assets/$asset_id" > "$download"
printf '%s  %s\n' "$sha256" "$download" | sha256sum --check --strict --status
mv -- "$download" "$destination"
