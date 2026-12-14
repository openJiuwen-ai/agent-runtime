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

# 国内镜像加速(清华源为主)+ 官方源补充:镜像缺全新包(如 openai-codex)
# 或版本滞后时跨源回落。unsafe-best-match = 解析时跨所有源取最优版本
# (ee-lite 时代验证过的同款解法)。uv.lock 带哈希校验,不影响完整性。
: "${UV_DEFAULT_INDEX:=https://pypi.tuna.tsinghua.edu.cn/simple}"
: "${UV_INDEX_URL:=https://pypi.tuna.tsinghua.edu.cn/simple}"
: "${UV_INDEX:=https://pypi.org/simple}"
: "${UV_INDEX_STRATEGY:=unsafe-best-match}"
export UV_DEFAULT_INDEX UV_INDEX_URL UV_INDEX UV_INDEX_STRATEGY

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
  step "并行 uv sync(每服务独立 venv,各用各的锁;dev 检出跳过)"
fi

# dev 模式(.env.custom)下的仓跳过 uv sync——依赖由开发者在自己的检出里
# uv sync 到可拉起状态(identity/manager 是 monorepo 侧,不受 dev 开关影响)。
# sync 失败自动重试一次(网络/解析偶发瞬断;持续失败由 par_wait 汇报)。
sync_repo() {
  local name="$1" dir="$2" dev="$3" extra="${4:-}"
  local log="$LOG_DIR/sync-$name.log"
  if (( dev )); then
    info "[$name] dev 模式:使用开发检出 venv(跳过 uv sync)"
    if [[ -z "$(venv_python "$dir" 2>/dev/null)" || ! -f "$(venv_python "$dir")" ]]; then
      warn "[$name] dev 检出还没有 .venv(python 不存在)——请先手动 uv sync,否则拉起会失败"
    fi
    return 0
  fi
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

sync_repo runtime    "$VENV_RUNTIME_DIR"  "$REPO_DEV_RUNTIME"
sync_repo gateway    "$REPO_GATEWAY"      "$REPO_DEV_GATEWAY"  "--extra enterprise --extra a2a"
#   gateway extras:enterprise → openjiuwen-runtime-foundation==0.1.2b1
#   (自带 redis/pymysql/sqlalchemy 等全部 DB 驱动声明);a2a →
#   a2a-sdk[http-server]==1.0.0(manager_config 挂载链需要,缺了会静默
#   跳过 /api/health 挂载,manager 建实例探活即 404)。dev 检出需自备。

sync_repo workswarm  "$REPO_JIUWENCLAW"   "$REPO_DEV_JIUWENCLAW"

par_wait || true
par_has_failed && fail "存在失败的 venv 同步" && exit 1

# runtime venv 补装 tzdata:Windows 无系统时区库,zoneinfo 解析
# Asia/Shanghai(session_manager 默认周期刷新时区)必需——上游 pyproject
# 未按 win32 marker 声明。uv sync 会还原,每次 sync 后幂等补装。
if ! "$UV" pip install --python "$(venv_python "$VENV_RUNTIME_DIR/.venv")" \
    tzdata >>"$LOG_DIR/sync-runtime.log" 2>&1; then
  fail "runtime venv 补装 tzdata 失败(见 $LOG_DIR/sync-runtime.log)"
  exit 1
fi
info "runtime venv 已补装 tzdata"

# jiuwenswarm venv 顶升 agent-gateway(pod 内 sdk 与运行面 gateway 代码对齐):
# jiuwenswarm 的 uv.lock 钉的 agent-gateway 落后于其 develop tip 对 sdk 的
# 字段预期(ConnectorSourceConfig.allow_insecure_http 等),pod 内扩展工厂
# 读新字段即 AttributeError → profile_prewarm 失败 → 聊天 chat.error。
# --no-deps 避免依赖雪崩;uv sync 会还原锁定版本,故每次 sync 后幂等顶升。
# dev 模式:jiuwenswarm 是开发检出时完全跳过(开发者的 venv 自己管);
# 仅 gateway 是开发检出时,改为 editable 安装开发检出(pod sdk 实时跟随)。
if (( REPO_DEV_JIUWENCLAW )); then
  info "[jiuwenswarm] dev 模式:跳过 agent-gateway 顶升(venv 由开发者管理)"
elif (( REPO_DEV_GATEWAY )); then
  if ! "$UV" pip install --python "$(venv_python "$REPO_JIUWENCLAW/.venv")" \
      --no-deps -e "$REPO_GATEWAY" >>"$LOG_DIR/sync-workswarm.log" 2>&1; then
    fail "jiuwenswarm venv editable 挂载 dev gateway 失败(见 $LOG_DIR/sync-workswarm.log)"
    exit 1
  fi
  info "jiuwenswarm venv agent-gateway 已 editable 挂向 dev 检出 ($REPO_GATEWAY)"
else
  JGW_TIP="$(git -C "$REPO_GATEWAY" rev-parse HEAD 2>/dev/null || echo '')"
  if [[ -z "$JGW_TIP" ]]; then
    fail "无法解析 gateway clone tip(git rev-parse 失败)"
    exit 1
  fi
  if ! "$UV" pip install --python "$(venv_python "$REPO_JIUWENCLAW/.venv")" \
      --no-deps "agent-gateway @ git+https://gitcode.com/openJiuwen/agent-gateway.git@$JGW_TIP" \
      >>"$LOG_DIR/sync-workswarm.log" 2>&1; then
    fail "jiuwenswarm venv 顶升 agent-gateway 失败(见 $LOG_DIR/sync-workswarm.log)"
    exit 1
  fi
  info "jiuwenswarm venv agent-gateway 已顶至 gateway clone tip ($JGW_TIP)"
fi

# jiuwenswarm venv 顶升 foundation 到 0.1.2b3(同样 skew 类:tip 代码 import
# openjiuwen_runtime.foundation.db.schema_migration,b1 里没有 → gateway 配置
# 读取层(memory/model 等 reload_from_gateway)静默失败 → 聊天 model_not_
# configured。PyPI b3 含该模块;uv sync 会还原 b1,每次 sync 后幂等顶升。
# dev 模式(jiuwenswarm dev)跳过,理由同上。
if ! (( REPO_DEV_JIUWENCLAW )); then
  if ! "$UV" pip install --python "$(venv_python "$REPO_JIUWENCLAW/.venv")" \
      --no-deps "openjiuwen-runtime-foundation==0.1.2b3" \
      >>"$LOG_DIR/sync-workswarm.log" 2>&1; then
    fail "jiuwenswarm venv 顶升 foundation 0.1.2b3 失败(见 $LOG_DIR/sync-workswarm.log)"
    exit 1
  fi
  info "jiuwenswarm venv foundation 已顶至 0.1.2b3"
fi

# venv python 路径写盘,供后续脚本取用
cat > "$PID_DIR/venvs.env" <<EOF
VENV_IDENTITY_PY="$(venv_python "$VENV_IDENTITY_DIR/.venv")"
VENV_MANAGER_PY="$(venv_python "$VENV_MANAGER_DIR/.venv")"
VENV_RUNTIME_PY="$(venv_python "$VENV_RUNTIME_DIR/.venv")"
VENV_GATEWAY_PY="$(venv_python "$REPO_GATEWAY/.venv")"
VENV_JIUWENCLAW_PY="$(venv_python "$REPO_JIUWENCLAW/.venv")"
EOF
info "五个 venv 同步完成(python 路径见 pids/venvs.env)"
