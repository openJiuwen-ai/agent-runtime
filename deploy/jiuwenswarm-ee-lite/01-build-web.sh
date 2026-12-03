#!/usr/bin/env bash
# 并行构建两个前端 dist(已存在则跳过,FORCE_BUILD=1 强制重建)
set -u
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
source "$ROOT/lib/process.sh"

: "${FORCE_BUILD:=0}"

step "并行构建前端 dist"
# manager_web(React,monorepo 内)
if [[ -d "$MANAGER_WEB_DIST" && "$FORCE_BUILD" != 1 ]]; then
  info "[manager_web] dist 已存在,跳过"
else
  par_run "build:manager_web" "$LOG_DIR/build-manager_web.log" \
    bash -c "cd '$REPO_RUNTIME/applications/manager/manager_web' && npm install --no-audit --no-fund && npm run build"
fi

# user_web(jiuwenswarm 克隆内的前端)
if [[ -d "$USER_WEB_DIST" && "$FORCE_BUILD" != 1 ]]; then
  info "[user_web] dist 已存在,跳过"
else
  par_run "build:user_web" "$LOG_DIR/build-user_web.log" \
    bash -c "cd '$USER_WEB_FRONTEND_DIR' && npm install --no-audit --no-fund && npm run build"
fi

par_wait || PAR_FAILED_BUILDS=1
if par_has_failed; then
  fail "前端构建失败"
  exit 1
fi
info "前端 dist 就绪(manager_web / user_web)"
