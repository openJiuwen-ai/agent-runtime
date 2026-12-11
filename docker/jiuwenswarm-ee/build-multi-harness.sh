#!/usr/bin/env bash
# multi-harness 镜像构建/推送。
#
# 用法：
#   ./build-multi-harness.sh [tag] [--base <基础镜像>] [--offline <CLI 包目录>] [--build-arg K=V] [--push]
#   ./build-multi-harness.sh swr.cn-north-4.myhuaweicloud.com/openjiuwen/jiuwenswarm-multi-harness-ocp-amd64:0.0.12g --push
#
# 构建上下文必须是仓库根（Dockerfile 内 COPY 整仓），脚本按自身位置推算，在哪个目录调用都行。
# 基础镜像默认 jiuwenswarm-base:local，即本机按 docker/jiuwenswarm-ee/base/Dockerfile.base 构建的产物。
# --offline 对应 Dockerfile 的 CLI_VENDOR_DIR：包目录要放在仓库里，这里给相对仓库根的路径。
# 其余构建参数（CLI_PACKAGE、CLI_VERSION、NPM_REGISTRY 等）用 --build-arg 原样透传。
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/../.." && pwd)"

usage() {
    echo "usage: $(basename "$0") [tag] [--base <image>] [--offline <dir>] [--build-arg K=V] [--push]" >&2
}

TAG="jiuwenswarm-multi-harness:dev"
BASE_IMAGE="jiuwenswarm-base:local"
CLI_VENDOR_DIR=""
PUSH=0
BUILD_ARGS=()
TAG_GIVEN=0
while [[ $# -gt 0 ]]; do
    case "$1" in
        --base) BASE_IMAGE="${2:?--base needs an image}"; shift 2 ;;
        --offline) CLI_VENDOR_DIR="${2:?--offline needs a directory}"; shift 2 ;;
        --build-arg) BUILD_ARGS+=("${2:?--build-arg needs K=V}"); shift 2 ;;
        --push) PUSH=1; shift ;;
        -h|--help) usage; exit 0 ;;
        -*) echo "unknown option: $1" >&2; usage; exit 2 ;;
        *)
            if [[ ${TAG_GIVEN} -eq 1 ]]; then
                echo "unexpected argument: $1" >&2
                usage
                exit 2
            fi
            TAG="$1"
            TAG_GIVEN=1
            shift
            ;;
    esac
done

command -v docker >/dev/null || { echo "docker not found" >&2; exit 2; }
if [[ -n "${CLI_VENDOR_DIR}" && ! -d "${REPO_ROOT}/${CLI_VENDOR_DIR}" ]]; then
    echo "CLI package dir not found in repo: ${CLI_VENDOR_DIR}" >&2
    exit 2
fi

build_args=(--build-arg "BASE_IMAGE=${BASE_IMAGE}" -t "${TAG}")
if [[ -n "${CLI_VENDOR_DIR}" ]]; then
    build_args+=(--build-arg "CLI_VENDOR_DIR=${CLI_VENDOR_DIR}")
fi
for arg in "${BUILD_ARGS[@]}"; do
    build_args+=(--build-arg "${arg}")
done

echo "[build] context=${REPO_ROOT} tag=${TAG}"
docker build -f "${SCRIPT_DIR}/Dockerfile.multi-harness" "${build_args[@]}" "${REPO_ROOT}"

if [[ ${PUSH} -eq 1 ]]; then
    echo "[push] ${TAG}"
    docker push "${TAG}"
fi
echo "[build] done: ${TAG}"
