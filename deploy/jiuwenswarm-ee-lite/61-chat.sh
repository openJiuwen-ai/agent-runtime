#!/usr/bin/env bash
# 经用户面前端反代发一轮聊天(WS 全链验证)
set -u
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
source "$ROOT/lib/process.sh"
source "$PID_DIR/venvs.env"
[[ -f "$PID_DIR/seed.env" ]] || { echo "[61-chat] 缺 $PID_DIR/seed.env——先跑 60-seed.sh"; exit 1; }
source "$PID_DIR/seed.env"

JID="$SEED_JID"
ORG="$SEED_ORG"
BOT="$SEED_BOT"
# token 保鲜:identity 重启(密钥状态变化)或 token 过期都会让 seed 时的
# 旧 token 401——每次聊天前用 surface=user 重新签发(seed 的实例/授权/组织
# 数据持久在库,无需重播 60-seed)。
TOKEN="$("$VENV_JIUWENCLAW_PY" - "$PORT_IDENTITY" "$USER1_PASSWORD" <<'PY'
import json, sys, urllib.parse, urllib.request
port, pwd = sys.argv[1], sys.argv[2]
req = urllib.request.Request(
    f"http://127.0.0.1:{port}/v1/auth/token",
    data=urllib.parse.urlencode({"username": "user1", "password": pwd}).encode(),
    headers={"X-Jiuwen-Web-Surface": "user"}, method="POST")
print(json.load(urllib.request.urlopen(req))["access_token"])
PY
)"
[[ -n "$TOKEN" ]] || { fail "user1 token 签发失败(identity 未就绪?)"; exit 1; }
# group_id=组织 id(企业准入要求 group ∈ 用户 identity 组织;cookie 仍带 jid)
WS_URL="ws://127.0.0.1:$PORT_USER_WEB/ws?user_id=user1&bot_id=$BOT&group_id=$ORG"

step "WS 全链聊天(user_web :19012 → 后端 :19013 → gateway → pod)"
"$VENV_JIUWENCLAW_PY" "$ROOT/tools/chat_ws.py" \
  --ws-url "$WS_URL" \
  --token "$TOKEN" \
  --jid "$JID" \
  --session-id "sess-shell-$(date +%s)" \
  --req-id "req-shell-$(date +%s)" \
  --content "shell 联调固定台词" \
  --timeout 540
