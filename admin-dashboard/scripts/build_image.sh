#!/usr/bin/env bash
# Build and push the admin dashboard image. Usage: build_image.sh [--force] [--local]
set -euo pipefail

IMAGE=ttlequals0/minuspod-admin-dashboard
DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
VERSION="$(tr -d '[:space:]' < "$DIR/VERSION")"
force=0
local_build=0
for arg in "$@"; do
  case "$arg" in
    --force) force=1 ;;
    --local) local_build=1 ;;
    *) echo "unknown argument: $arg" >&2; exit 2 ;;
  esac
done

if [[ $local_build -eq 0 && $force -eq 0 ]] && docker manifest inspect "$IMAGE:$VERSION" >/dev/null 2>&1; then
  echo "$IMAGE:$VERSION already exists; bump VERSION or pass --force" >&2
  exit 1
fi

if [[ $local_build -eq 1 ]]; then
  platform=linux/amd64
  output=--load
else
  platform=linux/amd64,linux/arm64
  output=--push
fi

docker buildx build --platform "$platform" \
  --build-arg "DASHBOARD_VERSION=$VERSION" \
  -t "$IMAGE:$VERSION" -t "$IMAGE:latest" \
  "$output" "$DIR"
