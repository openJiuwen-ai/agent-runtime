#!/usr/bin/env bash
# 同步各服务 venv(每服务独立锁;SYNC_SERIAL=1 串行,默认并行)
set -u
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
source "$ROOT/lib/process.sh"

UV="${UV:-uv}"

# 串行/并行开关:SYNC_SERIAL=1 时逐仓 sync——容器内并发 git fetch 会触发
# 内嵌 DNS 丢包(Docker 127.0.0.11 转发不稳),串行规避;Windows 宿主机
# 默认并行。Dockerfile 容器侧已设 SYNC_SERIAL=1,可用外部环境变量覆盖。
: "${SYNC_SERIAL:=0}"

# uv 操作源统一来自 UV_PYPI_INDEX(config/env.sh 提供,.env.custom 可改,
# 默认华为云镜像)。uv.lock 带哈希校验,不影响依赖版本与完整性。
export UV_DEFAULT_INDEX="$UV_PYPI_INDEX"
export UV_INDEX_URL="$UV_PYPI_INDEX"
: "${UV_INDEX_STRATEGY:=unsafe-best-match}"
export UV_INDEX_STRATEGY

# 五个独立 venv:
#   1. identity   ← agent-runtime 仓 clone(applications/manager/identity_center)
#   2. manager    ← agent-runtime 仓 clone(applications/manager/manager_server,含 manager_web 模块)
#   3. runtime    ← repos/agent-runtime clone(git 仓,不走 monorepo 工作区)
#   4. gateway    ← agent-gateway 仓(gateway 服务)
#   5. workswarm  ← jiuwenswarm 仓(agentserver + user_web 前端服务 + user_backend)
VENV_IDENTITY_DIR="$IDENTITY_CENTER_DIR"
VENV_MANAGER_DIR="$MANAGER_SERVER_DIR"
VENV_RUNTIME_DIR="$REPO_RUNTIME/applications/agent_runtime"

if (( SYNC_SERIAL )); then
  step "串行 uv sync(SYNC_SERIAL=1,规避容器并发 git fetch 的 DNS 丢包)"
else
  step "并行 uv sync(每服务独立 venv,各用各的锁)"
fi

# 所有 venv 一律 uv sync——dev 检出也不例外(uv sync 幂等增量,已同步过的
# 检出秒级完成;CI 上 dev 模式必须自给自足,不能依赖开发者手动 sync)。
# sync 失败自动重试一次(网络/解析偶发瞬断;持续失败由 par_wait 汇报)。
sync_repo() {
  local name="$1" dir="$2" extra="${3:-}"
  local log="$LOG_DIR/sync-$name.log"
  local extra_args=""
  [[ -n "$extra" ]] && extra_args=" $extra"
  local runner="par_run"
  (( SYNC_SERIAL )) && runner="run_sync"
  "$runner" "sync:$name" "$log" \
    bash -c "cd '$dir' && GIT_LFS_SKIP_SMUDGE=1 '$UV' sync$extra_args \
      || { sleep 3; cd '$dir' && GIT_LFS_SKIP_SMUDGE=1 '$UV' sync$extra_args; }"
}

_SYNC_R="par_run"; (( SYNC_SERIAL )) && _SYNC_R="run_sync"
"$_SYNC_R" "sync:identity" "$LOG_DIR/sync-identity.log" \
  bash -c "cd '$VENV_IDENTITY_DIR' && '$UV' sync"

"$_SYNC_R" "sync:manager" "$LOG_DIR/sync-manager.log" \
  bash -c "cd '$VENV_MANAGER_DIR' && '$UV' sync"

sync_repo runtime    "$VENV_RUNTIME_DIR"
sync_repo gateway    "$REPO_GATEWAY"      "--extra enterprise --extra a2a"
#   gateway extras:enterprise → openjiuwen-runtime-foundation==0.1.2b1
#   (自带 redis/pymysql/sqlalchemy 等全部 DB 驱动声明);a2a →
#   a2a-sdk[http-server]==1.0.0(manager_config 挂载链需要,缺了会静默
#   跳过 /api/health 挂载,manager 建实例探活即 404)。

sync_repo workswarm  "$REPO_JIUWENSWARM"

par_wait || true
# 设计原则:各仓只用自己 pyproject/uv.lock 定义的依赖,部署工具不做任何
# 跨仓顶升/补偿——上游 tip 代码与自身 lock 不一致(缺模块/缺列)属于上游
# bug,必须在上游仓库修复(升级 lock 或修正 import),本工具只负责把失败
# 信息完整暴露(chat.error/日志转储会带出缺失模块名)。
#
par_has_failed && fail "存在失败的 venv 同步" && exit 1

# venv python 路径先取到 shell 变量(终检要用,10-sync.sh 开头 set -u),
# 再写盘 venvs.env 供后续脚本 source
VENV_IDENTITY_PY="$(venv_python "$VENV_IDENTITY_DIR/.venv")"
VENV_MANAGER_PY="$(venv_python "$VENV_MANAGER_DIR/.venv")"
VENV_RUNTIME_PY="$(venv_python "$VENV_RUNTIME_DIR/.venv")"
VENV_GATEWAY_PY="$(venv_python "$REPO_GATEWAY/.venv")"
VENV_JIUWENSWARM_PY="$(venv_python "$REPO_JIUWENSWARM/.venv")"

cat > "$PID_DIR/venvs.env" <<EOF
VENV_IDENTITY_PY="$VENV_IDENTITY_PY"
VENV_MANAGER_PY="$VENV_MANAGER_PY"
VENV_RUNTIME_PY="$VENV_RUNTIME_PY"
VENV_GATEWAY_PY="$VENV_GATEWAY_PY"
VENV_JIUWENSWARM_PY="$VENV_JIUWENSWARM_PY"
EOF

# venv python 存在性终检——uv sync 声称成功但 .venv 布局异常时,在这里
# 直接报错并打印目录清单,而不是拖到拉起阶段才给出一句裸的 env: No such file
_miss=0
for _pair in "identity:$VENV_IDENTITY_PY" "manager:$VENV_MANAGER_PY" \
             "runtime:$VENV_RUNTIME_PY" "gateway:$VENV_GATEWAY_PY" \
             "workswarm:$VENV_JIUWENSWARM_PY"; do
  _n="${_pair%%:*}"; _p="${_pair#*:}"
  if [[ -f "$_p" ]]; then
    info "[venv-check] $_n python 就绪: $_p"
  else
    fail "[venv-check] $_n python 不存在: $_p (uv sync 日志: $LOG_DIR/sync-$_n.log)"
    _vdir="$(dirname "$_p")/.."
    _vdir="$(cd "$_vdir" 2>/dev/null && pwd)" || _vdir="(venv 目录不存在)"
    echo "----- [$_n] .venv 目录清单($_vdir)-----"
    ls -la "$_vdir" 2>/dev/null | head -15 || echo "(目录打不开)"
    for _b in "$_vdir/bin" "$_vdir/Scripts"; do
      [[ -d "$_b" ]] && { echo "----- [$_n] $_b 清单 -----"; ls -la "$_b" | head -25; }
    done
    _miss=1
  fi
done
unset _pair _n _p _vdir _b
((_miss)) && fail "存在缺失 python 的 venv,中止拉起" && exit 1

info "五个 venv 同步完成(python 路径见 pids/venvs.env)"
