#!/usr/bin/env bash
# 分平面部署入口(克隆→同步→构建→拉起一条龙;服务函数在 lib/services.sh)。
#
# 用法:
#   ./deploy.sh up            运行面:mock LLM + runtime + gateway(含 pod python 环境)
#   ./deploy.sh down          停运行面
#   ./deploy.sh manager up    管理面+用户面:identity + manager + manager_web
#                             + user_backend + user_web(identity 是两者的认证底座,随面拉起)
#   ./deploy.sh manager down  停管理面+用户面
#   ./deploy.sh status        全部进程状态一览(平面/PID/端口/HTTP 探活)
#   ./deploy.sh status --watch  同上,每秒刷新持续监视(-w 缩写,Ctrl+C 退出)
#
# 两平面可独立启停;要跑通聊天(61-chat)需两平面同时在线。
set -u
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
source "$ROOT/lib/process.sh"

usage() {
  cat <<'EOF'
用法: ./deploy.sh <命令>
  ./deploy.sh init           一键初始化:清场→克隆→同步→构建→全栈→播种绑定→聊天验证
  ./deploy.sh up             运行面拉起(gateway/runtime;首次自动克隆+同步)
  ./deploy.sh down           运行面停止
  ./deploy.sh manager up     管理面+用户面拉起(identity/manager/manager_web/user_backend/user_web)
  ./deploy.sh manager down   管理面+用户面停止
  ./deploy.sh status         全部进程状态一览
  ./deploy.sh status --watch 状态持续监视(-w 缩写;每秒刷新,Ctrl+C 退出)
EOF
}

plane="${1:-}"
action="${2:-up}"

# 克隆→同步,并加载 venv 路径与服务函数(首次运行会克隆三仓+建五个 venv,较慢)
ensure_built() {
  bash "$ROOT/00-repos.sh" || return 1
  bash "$ROOT/10-sync.sh" || return 1
  # shellcheck source=../pids/venvs.env
  source "$PID_DIR/venvs.env"
  # shellcheck source=../lib/services.sh
  source "$ROOT/lib/services.sh"
  init_service_paths
}

case "$plane" in
  init)
    # 一键初始化:空机器 → 可用状态(全栈 + 管理面绑定运行面集群 + mock 模型)。
    # 幂等:重复执行先清场再重建;播种会清掉上一轮 shell- 实例并重建实例链。
    step "init 1/5:清场"
    bash "$ROOT/90-stop.sh" || true
    step "init 2/5:克隆三仓 + 同步 venv"
    ensure_built || exit 1
    step "init 3/5:构建前端 dist"
    bash "$ROOT/01-build-web.sh" || exit 1
    step "init 4/5:拉起全栈(mock LLM + 核心四服务 + 视图 + 用户面)"
    bash "$ROOT/30-start.sh" || exit 1
    step "init 5/5:播种实例链(管理面绑定运行面集群 + mock 模型 + cluster_identity)"
    bash "$ROOT/60-seed.sh" || exit 1
    step "init 收尾:WS 全链聊天验证(有界重试:gateway 身份缓存 30s 刷新 + pod 冷启动竞态)"
    chat_ok=0
    for i in 1 2 3 4; do
      if bash "$ROOT/61-chat.sh"; then chat_ok=1; break; fi
      warn "聊天验证第 $i 次未通过(常见于 gateway 身份缓存/pod 冷启动窗口),15s 后重试"
      sleep 15
    done
    (( chat_ok )) || { fail "init 完成,但 4 次聊天验证均未通过——栈已拉起,排查 run/logs/"; exit 1; }
    cat <<EOF

init 完成,可用状态:
  管理面前端   http://127.0.0.1:$PORT_MANAGER_WEB  (登录 admin/$ADMIN_PASSWORD)
  用户面前端   http://127.0.0.1:$PORT_USER_WEB     (登录 user1/$USER1_PASSWORD)
  mock LLM     http://127.0.0.1:$PORT_MOCK_LLM
  已绑定实例   $(cat "$PID_DIR/seed.env" 2>/dev/null | grep '^SEED_JID=' | cut -d= -f2)
  停止         ./deploy.sh down && ./deploy.sh manager down
EOF
    ;;

  status)
    # 状态查询:config/env.sh 的端口 + services.sh 渲染函数 + venvs.env 的
    # python 路径(pod 段用它调 runtime /visualization/* 解析 JSON)
    [[ -f "$PID_DIR/venvs.env" ]] && source "$PID_DIR/venvs.env"
    # shellcheck source=../lib/services.sh
    source "$ROOT/lib/services.sh"
    if [[ "${action:-}" == "--watch" || "${action:-}" == "-w" ]]; then
      status_loop
    else
      render_status
    fi
    ;;

  up|down)
    [[ "$plane" == "up" && "$action" != "up" ]] && { usage; exit 1; }
    [[ "$plane" == "down" ]] && action=down
    if [[ "$action" == "down" ]]; then
      step "停运行面(mock_llm/runtime/gateway)"
      kill_pidfile mock_llm "$PID_DIR/mock_llm.pid" "$PORT_MOCK_LLM"
      kill_pidfile runtime "$PID_DIR/runtime.pid" "$PORT_RUNTIME"
      kill_pidfile gateway  "$PID_DIR/gateway.pid" "$PORT_GATEWAY_WEB"
      info "运行面已停止"
      exit 0
    fi
    step "运行面部署:克隆→同步→拉起 runtime + gateway"
    ensure_built || exit 1
    mkdir -p "$DATA_DIR/agentserver_pods" "$DATA_DIR/gateway_workspace"
    start_mock_llm && wait_mock_llm || exit 1
    start_runtime
    start_gateway
    wait_runtime_ready || exit 1
    cat <<EOF

运行面已启动:
  mock LLM     http://127.0.0.1:$PORT_MOCK_LLM
  runtime      http://127.0.0.1:$PORT_RUNTIME
  gateway      http://127.0.0.1:$PORT_GATEWAY_WEB
  (聊天准入/播种要管理面在线:./deploy.sh manager up)
EOF
    ;;

  manager)
    case "$action" in
      down)
        step "停管理面+用户面(identity/manager/manager_web/user_backend/user_web)"
        kill_pidfile identity      "$PID_DIR/identity.pid" "$PORT_IDENTITY"
        kill_pidfile manager       "$PID_DIR/manager.pid" "$PORT_MANAGER"
        kill_pidfile manager_web   "$PID_DIR/manager_web.pid" "$PORT_MANAGER_WEB"
        kill_pidfile user_backend  "$PID_DIR/user_backend.pid" "$PORT_USER_BACKEND"
        kill_pidfile user_web      "$PID_DIR/user_web.pid" "$PORT_USER_WEB"
        info "管理面+用户面已停止"
        ;;
      up)
        step "管理面+用户面部署:克隆→同步→构建→拉起五进程"
        ensure_built || exit 1
        bash "$ROOT/01-build-web.sh" || exit 1
        mkdir -p "$DATA_DIR/user_backend_workspace" "$DATA_DIR/user_web_workspace"
        start_identity
        start_manager
        wait_manager_core_ready || exit 1
        provision_views || exit 1
        start_user_backend
        start_user_web
        start_manager_web
        wait_userplane_ready || exit 1
        cat <<EOF

管理面+用户面已启动:
  管理面前端   http://127.0.0.1:$PORT_MANAGER_WEB  (登录 admin/$ADMIN_PASSWORD)
  用户面前端   http://127.0.0.1:$PORT_USER_WEB     (登录 user1/$USER1_PASSWORD)
  用户面后端   http://127.0.0.1:$PORT_USER_BACKEND
  identity     http://127.0.0.1:$PORT_IDENTITY
  manager      http://127.0.0.1:$PORT_MANAGER
  (数据面要跑聊天还需运行面:./deploy.sh up)
EOF
        ;;
      *)
        usage; exit 1
        ;;
    esac
    ;;

  *)
    usage
    exit 1
    ;;
esac
