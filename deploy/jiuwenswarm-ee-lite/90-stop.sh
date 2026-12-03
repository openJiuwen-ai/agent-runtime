#!/usr/bin/env bash
# 逆序停止全部服务,并清理 agentserver 残留
set -u
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
source "$ROOT/lib/process.sh"
source "$PID_DIR/venvs.env" 2>/dev/null || true

step "停止用户面"
kill_pidfile user_backend "$PID_DIR/user_backend.pid" "$PORT_USER_BACKEND"
kill_pidfile user_web "$PID_DIR/user_web.pid" "$PORT_USER_WEB"
kill_pidfile manager_web "$PID_DIR/manager_web.pid" "$PORT_MANAGER_WEB"

step "停止核心"
kill_pidfile mock_llm "$PID_DIR/mock_llm.pid" "$PORT_MOCK_LLM"
kill_pidfile gateway "$PID_DIR/gateway.pid" "$PORT_GATEWAY_WEB"
kill_pidfile runtime "$PID_DIR/runtime.pid" "$PORT_RUNTIME"
kill_pidfile manager "$PID_DIR/manager.pid" "$PORT_MANAGER"
kill_pidfile identity "$PID_DIR/identity.pid" "$PORT_IDENTITY"

step "清理 agentserver 残留 pod 进程"
if [[ -x "${VENV_JIUWENCLAW_PY:-}" ]]; then
  "$VENV_JIUWENCLAW_PY" - <<'PY' 2>/dev/null
import psutil
n = 0
for p in psutil.process_iter(['pid', 'cmdline']):
    try:
        cl = ' '.join(p.info['cmdline'] or [])
        if 'jiuwenswarm.server.app_agentserver' in cl and 'psutil' not in cl:
            p.kill(); n += 1
    except Exception:
        pass
print(f'[sweep] 清理 {n} 个')
PY
fi
info "全部已停止"
