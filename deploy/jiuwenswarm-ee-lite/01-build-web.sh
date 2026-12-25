#!/usr/bin/env bash
# 并行构建两个前端 dist。除 smoke 外,所有触发前端构建的命令(init / manager up)
# 一律执行 npm build:dist 不存在 = 全新构建;已存在 = vite 全量重建并覆盖 dist
# (即更新)——不做"存在即跳过",杜绝源码已更新却沿用旧 dist。
# smoke 不构建前端(无需 nodejs,占位页逻辑见 deploy.sh)。
set -u
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
source "$ROOT/lib/process.sh"

# vite/rollup 构建大前端要吃数 GB 堆:amd64 构建机(或受限的 docker build)
# 内存比 arm 机器小时,V8 默认堆上限触发 abort(exit=134,日志特征
# "heap out of memory")——与 CPU 架构无关,是内存。可用环境变量调整。
: "${LITE_NODE_MAX_OLD_SPACE:=4096}"
export NODE_OPTIONS="${NODE_OPTIONS:+$NODE_OPTIONS }--max-old-space-size=$LITE_NODE_MAX_OLD_SPACE"

step "并行构建前端 dist"
# manager_web(React,monorepo 内)
par_run "build:manager_web" "$LOG_DIR/build-manager_web.log" \
  bash -c "cd '$REPO_RUNTIME/applications/manager/manager_web' && npm install --no-audit --no-fund && npm run build"

# user_web(jiuwenswarm 克隆内的前端)
par_run "build:user_web" "$LOG_DIR/build-user_web.log" \
  bash -c "cd '$USER_WEB_FRONTEND_DIR' && npm install --no-audit --no-fund && npm run build"

par_wait || PAR_FAILED_BUILDS=1
if par_has_failed; then
  # OOM 特征识别,直接给修复方向而不是让人对着半截日志猜
  if grep -q -E "heap out of memory|FATAL ERROR|Killed" "$LOG_DIR"/build-*.log 2>/dev/null; then
    warn "检测到 node 构建内存耗尽(OOM)——vite/rollup 需数 GB 堆,与 CPU 架构无关:"
    warn "本工具已默认 NODE_OPTIONS=--max-old-space-size=$LITE_NODE_MAX_OLD_SPACE,仍崩说明构建机"
    warn "总内存不够——换大内存构建节点,或放开构建容器内存限制(docker build 受 cgroup 约束)"
  fi
  fail "前端构建失败"
  exit 1
fi
info "前端 dist 就绪(manager_web / user_web)"
