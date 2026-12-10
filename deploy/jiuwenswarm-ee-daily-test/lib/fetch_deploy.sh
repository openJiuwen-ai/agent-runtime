#!/usr/bin/env bash
# 步骤 3,4：获取部署工具 → 部署
#   部署工具来源二选一：
#   A. conf/config.env 配置了 DEPLOY_DIR（预置解压目录）→ 直接使用，跳过下载解压
#   B. 默认：按 VERSION+ARCH 下载 zip → 解压到 runs/<TS>/deploy-tool/
set -uo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."
source ./conf/config.env

c_info() { printf "\033[36m[INFO]\033[0m %s\n" "$*"; }
c_ok()   { printf "\033[32m[ OK ]\033[0m %s\n" "$*"; }
c_err()  { printf "\033[31m[ERR ]\033[0m %s\n" "$*" >&2; }
c_step() { printf "\n\033[1;35m==== %s ====\033[0m\n" "$*"; }

if [ -n "${DEPLOY_DIR:-}" ]; then
  # ---------- 路径 A：使用预置部署工具目录 ----------
  c_step "3,4. 使用预置部署工具目录（跳过下载与解压）"
  DEPLOY_DIR="$DEPLOY_DIR"
  [ -d "$DEPLOY_DIR" ] || { c_err "预置目录不存在：$DEPLOY_DIR"; exit 1; }
  [ -x "$DEPLOY_DIR/deploy.sh" ] || { c_err "预置目录里没有可执行 deploy.sh：$DEPLOY_DIR/deploy.sh"; exit 1; }
  c_ok "预置部署工具目录就绪: $DEPLOY_DIR"
  # 记录到本次运行目录，供 prefetch.sh 读取 .env.custom
  [ -n "${RUN_DIR:-}" ] && printf '%s\n' "$DEPLOY_DIR" > "${RUN_DIR}/.deploy_dir"
else
  # ---------- 路径 B：下载 zip → 解压 ----------
  DEPLOY_DIR="${DEPLOY_ROOT}/${DEPLOY_DIR_NAME}"

  c_step "3. 下载安装包"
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

  c_step "4. 解压并部署"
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

# 自动开启 CLUSTER_TYPE=k8s（幂等；zip 包内默认注释，缺它部署报缺 oc 依赖）
ENV_CUSTOM="$DEPLOY_DIR/.env.custom"
if [ -f "$ENV_CUSTOM" ]; then
  if grep -q '^#\s*CLUSTER_TYPE=k8s\s*$' "$ENV_CUSTOM"; then
    c_info "启用 CLUSTER_TYPE=k8s（解压默认注释，避免缺 oc 依赖）"
    sed -i 's/^#\s*CLUSTER_TYPE=k8s\s*$/CLUSTER_TYPE=k8s/' "$ENV_CUSTOM"
  fi
  grep -q '^CLUSTER_TYPE=k8s' "$ENV_CUSTOM" || c_warn "CLUSTER_TYPE=k8s 未在 $ENV_CUSTOM 中找到，可能部署仍报缺 oc"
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
