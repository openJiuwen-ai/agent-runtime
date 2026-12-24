#!/usr/bin/env bash
# 并行构建两个前端 dist。重建判定(默认增量,不再"存在即跳过"):
#   dist 缺 index.html / 含 smoke 占位标记 / 源码比 dist 新 / FORCE_BUILD=1
set -u
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
source "$ROOT/lib/process.sh"

: "${FORCE_BUILD:=0}"
# vite/rollup 构建大前端要吃数 GB 堆:amd64 构建机(或受限的 docker build)
# 内存比 arm 机器小时,V8 默认堆上限触发 abort(exit=134,日志特征
# "heap out of memory")——与 CPU 架构无关,是内存。可用环境变量调整。
: "${LITE_NODE_MAX_OLD_SPACE:=4096}"
export NODE_OPTIONS="${NODE_OPTIONS:+$NODE_OPTIONS }--max-old-space-size=$LITE_NODE_MAX_OLD_SPACE"

# 重建判定:返回 0 = 需要构建
_dist_stale() {
  local front="$1" dist="$2" f
  [[ -f "$dist/index.html" ]] || return 0                          # 从未构建
  [[ -f "$dist/.lite-smoke-placeholder" ]] && return 0             # smoke 占位页,非真构建
  # 源码树里存在比 dist/index.html 新的文件 → 过期(git 更新检出会刷新
  # 被改文件的 mtime,故 pull 后必触发重建;刚构建完则 dist 更新 → 跳过)
  for f in "$front/src" "$front/public" "$front/index.html" \
           "$front/package.json" "$front/package-lock.json" \
           "$front"/vite.config.* "$front"/tsconfig*.json; do
    [[ -e "$f" ]] || continue
    [[ -n "$(find "$f" -type f -newer "$dist/index.html" -print -quit 2>/dev/null)" ]] && return 0
  done
  return 1
}

should_build() {
  local name="$1" dist="$2" front="$3"
  if (( FORCE_BUILD )); then info "[$name] FORCE_BUILD=1,强制重建"; return 0; fi
  if ! _dist_stale "$front" "$dist"; then
    info "[$name] dist 已是最新,跳过"
    return 1
  fi
  info "[$name] 重建前端 dist"
  return 0
}

step "并行构建前端 dist"
# manager_web(React,monorepo 内)
if should_build manager_web "$MANAGER_WEB_DIST" "$REPO_RUNTIME/applications/manager/manager_web"; then
  par_run "build:manager_web" "$LOG_DIR/build-manager_web.log" \
    bash -c "cd '$REPO_RUNTIME/applications/manager/manager_web' && npm install --no-audit --no-fund && npm run build"
fi

# user_web(jiuwenswarm 克隆内的前端)
if should_build user_web "$USER_WEB_DIST" "$USER_WEB_FRONTEND_DIR"; then
  par_run "build:user_web" "$LOG_DIR/build-user_web.log" \
    bash -c "cd '$USER_WEB_FRONTEND_DIR' && npm install --no-audit --no-fund && npm run build"
fi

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
