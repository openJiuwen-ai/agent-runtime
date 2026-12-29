#!/usr/bin/env bash
# 端到端校验执行器。suite 参数:$1 = full(默认)|basic
#   full  —— 全部用例(deploy.sh smoke 使用)
#   basic —— 仅基础 chat 链路用例(准入握手/全链聊天/pod 拉起;verify 等快速校验使用)
set -u
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
source "$ROOT/lib/process.sh"
source "$PID_DIR/venvs.env" 2>/dev/null || true

SUITE="${1:-full}"

[[ -n "${VENV_JIUWENSWARM_PY:-}" && -f "$PID_DIR/seed.env" ]] || {
  fail "需要已同步的 venv 与 seed.env —— 先跑 init/bind(60-seed)"
  exit 1
}

"$VENV_JIUWENSWARM_PY" "$ROOT/tools/e2e_check.py" \
  --suite "$SUITE" \
  --manager "http://127.0.0.1:$PORT_MANAGER" \
  --identity "http://127.0.0.1:$PORT_IDENTITY" \
  --gateway "http://127.0.0.1:$PORT_GATEWAY_WEB" \
  --runtime "http://127.0.0.1:$PORT_RUNTIME" \
  --user-backend "http://127.0.0.1:$PORT_USER_BACKEND" \
  --user-web "http://127.0.0.1:$PORT_USER_WEB" \
  --user-web-port "$PORT_USER_WEB" \
  --manager-web "http://127.0.0.1:$PORT_MANAGER_WEB" \
  --mock "http://127.0.0.1:$PORT_MOCK_LLM" \
  --gateway-db "$GATEWAY_DB_FILE" \
  --manager-db "$MANAGER_DB_FILE" \
  --seed-env "$PID_DIR/seed.env" \
  --user user1 --user-password "$USER1_PASSWORD" \
  --admin-password "$ADMIN_PASSWORD"
