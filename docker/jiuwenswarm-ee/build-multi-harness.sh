#!/usr/bin/env bash
# multi-harness 镜像构建/推送。
#
# 用法：
#   ./build-multi-harness.sh [tag] [--provider claudecode|codex|dsh] [--base <基础镜像>] [--offline <CLI 包目录>] [--build-arg K=V] [--push]
#   ./build-multi-harness.sh swr.cn-north-4.myhuaweicloud.com/openjiuwen/jiuwenswarm-multi-harness-ocp-amd64:0.0.12g --push
#   ./build-multi-harness.sh swr.cn-north-4.myhuaweicloud.com/openjiuwen/jiuwenswarm-multi-harness-codex-ocp-amd64:0.0.12g --provider codex --push
#
# 构建上下文必须是仓库根（Dockerfile 内 COPY 整仓），脚本按自身位置推算，在哪个目录调用都行。
# 基础镜像默认 jiuwenswarm-base:local，即本机按 docker/jiuwenswarm-ee/base/Dockerfile.base 构建的产物。
#
# --provider 选厂商 CLI（默认 claudecode）：用 ARG 默认值控制装哪个 CLI，不用分 Dockerfile。
#   claudecode （@anthropic-ai/claude-code，上 2.1.332，CLI 二进制名 claude）
#   codex      （@openai/codex，上 0.175.0，CLI 二进制名 codex）
#   dsh        （固定版本 bundled runtime wheel，自带运行环境）
# 想覆盖 CLI 版本等用 --build-arg K=V 透传（优先级高于 --provider 的默认值）。
#
# --offline 对应 Dockerfile 的 CLI_VENDOR_DIR：包目录要放在仓库里，这里给相对仓库根的路径。
# 其余构建参数（NPM_REGISTRY 等）用 --build-arg 原样透传。
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/../.." && pwd)"

usage() {
    echo "usage: $(basename "$0") [tag] [--provider claudecode|codex|dsh] [--base <image>] [--offline <dir>] [--build-arg K=V] [--push]" >&2
}

TAG="jiuwenswarm-multi-harness:dev"
PROVIDER="claudecode"
BASE_IMAGE="jiuwenswarm-base:local"
CLI_VENDOR_DIR=""
PUSH=0
BUILD_ARGS=()
TAG_GIVEN=0
while [[ $# -gt 0 ]]; do
    case "$1" in
        --provider) PROVIDER="${2:?--provider needs a name}"; shift 2 ;;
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

DOCKERFILE="Dockerfile.multi-harness"
case "${PROVIDER}" in
    claudecode)
        CLI_PACKAGE_DEFAULT="@anthropic-ai/claude-code"
        CLI_VERSION_DEFAULT="2.1.332"
        CLI_BIN_DEFAULT="claude"
        NODE_MAJOR_DEFAULT="22"
        ;;
    codex)
        CLI_PACKAGE_DEFAULT="@openai/codex"
        CLI_VERSION_DEFAULT="0.175.0"
        CLI_BIN_DEFAULT="codex"
        NODE_MAJOR_DEFAULT="22"
        ;;
    dsh)
        # ACP 长驻版：dsh 二进制来自 runtime-bin wheel，不走 npm
        CLI_PACKAGE_DEFAULT=""
        CLI_VERSION_DEFAULT=""
        CLI_BIN_DEFAULT=""
        NODE_MAJOR_DEFAULT="22"
        ;;
    *) echo "unknown provider: ${PROVIDER} (use 'claudecode', 'codex' or 'dsh')" >&2; exit 2 ;;
esac

if [[ "${PROVIDER}" == "dsh" && -n "${CLI_VENDOR_DIR}" ]]; then
    echo "--offline supplies npm packages; DSH uses runtime wheels (configure pip via --build-arg PIP_EXTRA_ARGS=...)" >&2
    exit 2
fi
command -v docker >/dev/null || { echo "docker not found" >&2; exit 2; }
if [[ ! -f "${SCRIPT_DIR}/${DOCKERFILE}" ]]; then
    echo "Dockerfile not found: ${SCRIPT_DIR}/${DOCKERFILE}" >&2
    exit 2
fi
if [[ -n "${CLI_VENDOR_DIR}" && ! -d "${REPO_ROOT}/${CLI_VENDOR_DIR}" ]]; then
    echo "CLI package dir not found in repo: ${CLI_VENDOR_DIR}" >&2
    exit 2
fi

build_args=(--build-arg "BASE_IMAGE=${BASE_IMAGE}" -t "${TAG}")
build_args+=(--build-arg "HARNESS_PROVIDER=${PROVIDER}")
# provider 默认值放前面，用户的 --build-arg 放后面可以覆盖
build_args+=(--build-arg "CLI_PACKAGE=${CLI_PACKAGE_DEFAULT}")
build_args+=(--build-arg "CLI_VERSION=${CLI_VERSION_DEFAULT}")
build_args+=(--build-arg "CLI_BIN=${CLI_BIN_DEFAULT}")
build_args+=(--build-arg "NODE_MAJOR=${NODE_MAJOR_DEFAULT}")
if [[ -n "${CLI_VENDOR_DIR}" ]]; then
    build_args+=(--build-arg "CLI_VENDOR_DIR=${CLI_VENDOR_DIR}")
fi
for arg in "${BUILD_ARGS[@]}"; do
    build_args+=(--build-arg "${arg}")
done

echo "[build] provider=${PROVIDER} dockerfile=${DOCKERFILE} context=${REPO_ROOT} tag=${TAG}"
docker build -f "${SCRIPT_DIR}/${DOCKERFILE}" "${build_args[@]}" "${REPO_ROOT}"

if [[ ${PUSH} -eq 1 ]]; then
    echo "[push] ${TAG}"
    docker push "${TAG}"
fi
echo "[build] done: ${TAG}"
