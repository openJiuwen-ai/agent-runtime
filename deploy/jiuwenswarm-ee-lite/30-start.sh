#!/usr/bin/env bash
# 全栈一次拉全(分平面部署请用 deploy.sh):核心四服务并行拉起+就绪等待,
# 然后 sqlite 视图供应 + 用户面三进程拉起。服务函数在 lib/services.sh。
set -u
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
source "$ROOT/lib/process.sh"
source "$PID_DIR/venvs.env"
source "$ROOT/lib/services.sh"
init_service_paths

mkdir -p "$DATA_DIR" "$DATA_DIR/agentserver_pods" "$DATA_DIR/gateway_workspace"

# ---------- 段1:mock LLM + 并行拉起核心四服务 ----------
step "段1:mock LLM + 并行拉起核心四服务"
start_mock_llm && wait_mock_llm || exit 1
start_identity
start_manager
start_runtime
start_gateway
wait_core_ready || exit 1
info "核心四服务全部就绪"

# ---------- 段2:供应只读视图 + 用户面三进程 ----------
step "段2:供应只读视图,拉起用户面后端与前端"
mkdir -p "$DATA_DIR/user_backend_workspace" "$DATA_DIR/user_web_workspace"
provision_views || exit 1
start_user_backend
start_user_web
start_manager_web
wait_userplane_ready || exit 1
info "用户面后端/前端全部就绪"

cat <<EOF

全栈已启动:
  管理面前端   http://127.0.0.1:$PORT_MANAGER_WEB  (登录 admin/$ADMIN_PASSWORD)
  mock LLM     http://127.0.0.1:$PORT_MOCK_LLM
  用户面前端   http://127.0.0.1:$PORT_USER_WEB     (登录 user1/$USER1_PASSWORD)
  用户面后端   http://127.0.0.1:$PORT_USER_BACKEND
  identity     http://127.0.0.1:$PORT_IDENTITY
  manager      http://127.0.0.1:$PORT_MANAGER
  runtime      http://127.0.0.1:$PORT_RUNTIME
  gateway      http://127.0.0.1:$PORT_GATEWAY_WEB
EOF
