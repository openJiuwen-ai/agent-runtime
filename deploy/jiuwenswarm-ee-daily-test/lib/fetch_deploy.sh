#!/usr/bin/env bash
# 步骤 3：获取部署工具 → 部署
#   部署工具来源二选一：
#   A. conf/config.env 配置了 DEPLOY_DIR（预置解压目录）→ 直接使用，跳过下载解压
#   B. 默认：按 VERSION+ARCH 下载 zip → 解压到 runs/<TS>/deploy-tool/
set -uo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."
source ./conf/config.env
source ./lib/common.sh

c_info() { printf "\033[36m[INFO]\033[0m %s\n" "$*"; }
c_ok()   { printf "\033[32m[ OK ]\033[0m %s\n" "$*"; }
c_err()  { printf "\033[31m[ERR ]\033[0m %s\n" "$*" >&2; }
c_step() { printf "\n\033[1;35m==== %s ====\033[0m\n" "$*"; }

if [ -n "${DEPLOY_DIR:-}" ]; then
  # ---------- 路径 A：使用预置部署工具目录 ----------
  c_step "3. 使用预置部署工具目录（跳过下载与解压）"
  DEPLOY_DIR="$DEPLOY_DIR"
  [ -d "$DEPLOY_DIR" ] || { c_err "预置目录不存在：$DEPLOY_DIR"; exit 1; }
  [ -x "$DEPLOY_DIR/deploy.sh" ] || { c_err "预置目录里没有可执行 deploy.sh：$DEPLOY_DIR/deploy.sh"; exit 1; }
  c_ok "预置部署工具目录就绪: $DEPLOY_DIR"
  # 记录到本次运行目录，供 prefetch.sh 读取 .env.custom
  [ -n "${RUN_DIR:-}" ] && printf '%s\n' "$DEPLOY_DIR" > "${RUN_DIR}/.deploy_dir"
else
  # ---------- 路径 B：下载 zip → 解压 ----------
  DEPLOY_DIR="${DEPLOY_ROOT}/${DEPLOY_DIR_NAME}"

  c_step "3.1. 下载安装包"
  mkdir -p "$DEPLOY_ROOT"
  if [ -f "$DEPLOY_PKG_LOCAL" ] && [ "${FORCE_DOWNLOAD:-0}" != "1" ]; then
    c_ok "已存在 $DEPLOY_PKG_LOCAL，跳过下载（FORCE_DOWNLOAD=1 可强制重下）"
  else
    c_info "下载 $DEPLOY_PKG_URL"
    if command -v wget >/dev/null 2>&1; then
      wget -q --show-progress -O "$DEPLOY_PKG_LOCAL" "$DEPLOY_PKG_URL" || { c_err "下载失败"; exit 1; }
    else
      curl -fL --progress-bar -o "$DEPLOY_PKG_LOCAL" "$DEPLOY_PKG_URL" || { c_err "下载失败"; exit 1; }
    fi
    c_ok "下载完成"
  fi

  c_step "3.2. 解压并部署"
  if [ -d "$DEPLOY_DIR" ] && [ "${FORCE_UNZIP:-0}" != "1" ]; then
    c_info "解压目录已存在：$DEPLOY_DIR（FORCE_UNZIP=1 可强制重新解压）"
  else
    c_info "解压到 $DEPLOY_ROOT"
    rm -rf "$DEPLOY_DIR"
    unzip -q -o "$DEPLOY_PKG_LOCAL" -d "$DEPLOY_ROOT" || { c_err "解压失败"; exit 1; }
    c_ok "解压完成"
  fi

  # 定位 deploy.sh（若 zip 内层目录名与 DEPLOY_DIR_NAME 不一致，自动搜索 DEPLOY_ROOT）
  # 优先找目录名含当前 VERSION 的（避免误用旧版本残留的部署工具目录）
  if [ ! -x "$DEPLOY_DIR/deploy.sh" ]; then
    c_warn "$DEPLOY_DIR/deploy.sh 不存在，在 $DEPLOY_ROOT 下自动定位（优先匹配 ${VERSION}）..."
    found="$(find "$DEPLOY_ROOT" -maxdepth 2 -type f -name deploy.sh -path "*${VERSION}*" 2>/dev/null | head -1)"
    [ -z "$found" ] && found="$(find "$DEPLOY_ROOT" -maxdepth 2 -type f -name deploy.sh 2>/dev/null | head -1)"
    if [ -n "$found" ]; then
      DEPLOY_DIR="$(cd "$(dirname "$found")" && pwd)"
      c_ok "定位到部署工具: $DEPLOY_DIR"
      # 记录到本次运行目录，供 prefetch.sh 读取 .env.custom（zip 目录名与预期不一致时）
      [ -n "${RUN_DIR:-}" ] && printf '%s\n' "$DEPLOY_DIR" > "${RUN_DIR}/.deploy_dir"
    fi
  fi
  [ -x "$DEPLOY_DIR/deploy.sh" ] || { c_err "未找到可执行 deploy.sh（搜索过 $DEPLOY_ROOT 两层目录）"; exit 1; }
fi

# CLUSTER_TYPE 与集群实测提前对齐：部署工具虽有自动判断（探测 config.openshift.io API），
# 但 check_dependency 先于该判断执行——纯 k8s 且未装 oc 时会先被"缺少依赖: oc"拦住。
# 这里用 is_openshift（lib/common.sh，探测 config.openshift.io/route.openshift.io 并缓存）
# 确认集群形态：纯 k8s 时把 .env.custom 的 CLUSTER_TYPE 对齐为 k8s，依赖检查即走 k8s 分支
#（yq/kubectl）；工具后续的实测探测会得到同样结论。
# 实测为 openshift 时不写入——OCP 需要 oc，且误标 k8s 会注入固定 uid
# 被 restricted-v2 SCC 拒绝（ReplicaSet FailedCreate: runAsUser must be in ranges）。
# 探测失败（无 kubectl/kubeconfig/API 不可达，TOKEN 免 oc 部署正是此场景）→ 报警退出：
# 形态未判定时绝不能改写 .env.custom——误写 k8s 会让 OCP 部署走 kubectl 通道必败
ENV_CUSTOM="$DEPLOY_DIR/.env.custom"
_op_rc=0; is_openshift || _op_rc=$?
if [ "$_op_rc" -eq 2 ]; then
  c_err "无法判定集群形态（kubectl api-resources 探测为空）—— 不改写 $ENV_CUSTOM，请检查 kubeconfig/kubectl 是否可用（或集群连通性）"
  exit 1
elif [ "$_op_rc" -eq 1 ]; then
  if [ -f "$ENV_CUSTOM" ] && grep -qE '^[[:space:]]*CLUSTER_TYPE=openshift' "$ENV_CUSTOM"; then
    c_warn "$ENV_CUSTOM 配置为 openshift，但集群实测为 k8s，自动改为 k8s（与工具实测覆盖一致）"
    sed -i -E 's/^([[:space:]]*)CLUSTER_TYPE=openshift/\1CLUSTER_TYPE=k8s/' "$ENV_CUSTOM" \
      || c_warn "改写 $ENV_CUSTOM 失败，若机器未装 oc，deploy.sh 依赖检查仍会失败"
  elif [ -f "$ENV_CUSTOM" ] && grep -qE '^[[:space:]]*CLUSTER_TYPE=k8s' "$ENV_CUSTOM"; then
    c_ok "$ENV_CUSTOM 已显式设置 CLUSTER_TYPE=k8s"
  else
    c_info "集群实测为 k8s（无 config.openshift.io API）：$ENV_CUSTOM 写入 CLUSTER_TYPE=k8s（依赖检查免 oc）"
    printf '\n# jiuwenswarm-ee-daily-test：集群实测为 k8s，CLUSTER_TYPE 对齐实测（依赖检查免 oc）\nCLUSTER_TYPE=k8s\n' \
      >> "$ENV_CUSTOM" || c_warn "写入 $ENV_CUSTOM 失败，若机器未装 oc，deploy.sh 依赖检查仍会失败"
  fi
elif [ -f "$ENV_CUSTOM" ] && grep -qE '^[[:space:]]*CLUSTER_TYPE=k8s' "$ENV_CUSTOM"; then
  c_warn "$ENV_CUSTOM 显式设置了 CLUSTER_TYPE=k8s：部署工具将按集群实测自动覆盖，建议注释掉该行"
fi

c_info "执行：./deploy.sh up -n $NAMESPACE"
( cd "$DEPLOY_DIR" && ./deploy.sh up -n "$NAMESPACE" ) || { c_err "deploy.sh up 失败"; exit 1; }
c_ok "up 完成"

# 语法为 `manager up`（manager 在 up 之前），见 deploy.sh --help 示例
c_info "执行：./deploy.sh manager up -n $NAMESPACE"
( cd "$DEPLOY_DIR" && ./deploy.sh manager up -n "$NAMESPACE" ) || { c_err "deploy.sh manager up 失败"; exit 1; }
c_ok "manager up 完成"

echo
c_ok "部署步骤完成"
