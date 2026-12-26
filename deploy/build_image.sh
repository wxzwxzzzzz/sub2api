#!/usr/bin/env bash
# 本地构建 GutsAi Core 镜像的脚本。
#
# 该脚本故意固定传入 GUTSAI_PROFILE=core，避免把默认原版面板误打进二开镜像。
# 镜像仓库名和 tag 仍可显式覆盖，便于给候选版本打独立 tag 并快速回滚。

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"
IMAGE_REPOSITORY="${SUB2API_IMAGE_REPOSITORY:-sub2api}"
IMAGE_TAG="${SUB2API_IMAGE_TAG:-core}"

usage() {
    cat <<'EOF'
Usage: deploy/build_image.sh [options]

Build the GutsAi Core image without starting containers.

Options:
  --image-repository NAME  Image repository/name (default: sub2api)
  --tag TAG                Image tag (default: core)
  -h, --help               Show this help

The same values can be supplied with SUB2API_IMAGE_REPOSITORY and
SUB2API_IMAGE_TAG. The build always passes GUTSAI_PROFILE=core.
EOF
}

while [ "$#" -gt 0 ]; do
    case "$1" in
        --image|--image-repository)
            [ "$#" -ge 2 ] || { echo "missing value for $1" >&2; exit 2; }
            IMAGE_REPOSITORY="$2"
            shift 2
            ;;
        --tag)
            [ "$#" -ge 2 ] || { echo "missing value for --tag" >&2; exit 2; }
            IMAGE_TAG="$2"
            shift 2
            ;;
        -h|--help)
            usage
            exit 0
            ;;
        *)
            echo "unknown option: $1" >&2
            usage >&2
            exit 2
            ;;
    esac
done

[ -n "${IMAGE_REPOSITORY}" ] || { echo "image repository must not be empty" >&2; exit 2; }
[ -n "${IMAGE_TAG}" ] || { echo "image tag must not be empty" >&2; exit 2; }

IMAGE_REF="${IMAGE_REPOSITORY}:${IMAGE_TAG}"

printf 'Building Core image: %s\n' "${IMAGE_REF}"

docker build -t "${IMAGE_REF}" \
    --build-arg GUTSAI_PROFILE=core \
    --build-arg GOPROXY=https://goproxy.cn,direct \
    --build-arg GOSUMDB=sum.golang.google.cn \
    -f "${REPO_ROOT}/Dockerfile" \
    "${REPO_ROOT}"
