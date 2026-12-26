#!/bin/sh
set -eu

repo_root=$(CDPATH= cd -- "$(dirname -- "$0")/../.." && pwd)
cd "$repo_root"

bash -n deploy/build_image.sh

if ! grep -Fq -- '--build-arg GUTSAI_PROFILE=core' deploy/build_image.sh; then
  printf 'deploy/build_image.sh must pass GUTSAI_PROFILE=core to Docker\n' >&2
  exit 1
fi

if ! grep -Fq 'IMAGE_REPOSITORY="${SUB2API_IMAGE_REPOSITORY:-sub2api}"' deploy/build_image.sh; then
  printf 'deploy/build_image.sh must keep an explicit image repository parameter\n' >&2
  exit 1
fi

if ! grep -Fq 'IMAGE_TAG="${SUB2API_IMAGE_TAG:-core}"' deploy/build_image.sh; then
  printf 'deploy/build_image.sh must keep an explicit image tag parameter\n' >&2
  exit 1
fi

help_output=$(deploy/build_image.sh --help)
printf '%s\n' "$help_output" | grep -Fq -- '--tag TAG'

printf 'Core image build script test passed\n'
