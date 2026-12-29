#!/usr/bin/env bash
# 播种实例链:登录→实例→模板发布→资源绑定→集群发布下发,输出供 61-chat.sh 使用的 env 文件
# set -e:种子脚本任何一步失败必须终止 smoke/绑定流程——半播种状态的
# 实例链(缺语言行/缺授权)会让 e2e 在别处报出难以定位的错。
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
source "$ROOT/lib/process.sh"
source "$PID_DIR/venvs.env"

step "播种实例链(manager API)"
"$VENV_JIUWENSWARM_PY" "$ROOT/tools/seed_instance.py" \
  --manager "http://127.0.0.1:$PORT_MANAGER" \
  --identity "http://127.0.0.1:$PORT_IDENTITY" \
  --admin-password "$ADMIN_PASSWORD" \
  --user user1 --user-password "$USER1_PASSWORD" \
  --gateway "http://127.0.0.1:$PORT_GATEWAY_WEB" \
  --runtime "http://127.0.0.1:$PORT_RUNTIME" \
  --user-web "http://127.0.0.1:$PORT_USER_WEB" \
  --user-backend "http://127.0.0.1:$PORT_USER_BACKEND" \
  --pod-compat "$POD_SHIM_DIR" \
  --gateway-db "$GATEWAY_DB_FILE" \
  --out-env "$PID_DIR/seed.env"

info "播种完成,env: $PID_DIR/seed.env"
