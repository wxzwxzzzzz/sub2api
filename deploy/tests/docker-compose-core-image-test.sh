#!/bin/sh
set -eu

repo_root=$(CDPATH= cd -- "$(dirname -- "$0")/../.." && pwd)
cd "$repo_root"

compose_file=deploy/docker-compose.yml
expected_image='    image: "${SUB2API_IMAGE_REPOSITORY:-sub2api}:${SUB2API_IMAGE_TAG:-core}"'

if [ "$(grep -Fxc "$expected_image" "$compose_file" || true)" -ne 1 ]; then
  printf '%s must use the explicit Core image repository/tag parameters exactly once\n' "$compose_file" >&2
  exit 1
fi

if [ "$(grep -Fxc '    pull_policy: never' "$compose_file" || true)" -ne 1 ]; then
  printf '%s must disable implicit image pulls for the application service\n' "$compose_file" >&2
  exit 1
fi

if [ "$(grep -Fxc '      - GUTSAI_PROFILE=core' "$compose_file" || true)" -ne 1 ]; then
  printf '%s must pin the application runtime profile to core\n' "$compose_file" >&2
  exit 1
fi

if grep -Fq 'ghcr.io/ranxi2001/sub2api:latest' "$compose_file"; then
  printf '%s must not silently use the upstream latest image\n' "$compose_file" >&2
  exit 1
fi

printf 'docker compose Core image policy test passed\n'
