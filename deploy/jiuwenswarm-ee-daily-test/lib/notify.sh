#!/usr/bin/env bash
# notify.sh —— 飞书群 Daily 战报（run.sh 退出时由 print_summary 调用）
# 用法: bash lib/notify.sh <RUN_DIR>
# 行为: 读取 <RUN_DIR>/status.json + 阶段日志 → 组装卡片消息 → POST 到 FEISHU_WEBHOOK
#   FEISHU_NOTIFY=off（默认，不发）| on（每次运行结束发战报）；webhook 来自 conf/feishu-webhook 或环境变量
#   无 status.json（usage 极早退出）静默跳过；发送失败仅告警，绝不影响运行结果
set -uo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."
source ./conf/config.env

c_warn() { printf "\033[33m[WARN]\033[0m %s\n" "$*" >&2; }

RUN_DIR="${1:-}"
# 总开关：off（默认）不发；on 每次运行结束都发。非法值按 off 处理
case "${FEISHU_NOTIFY:-off}" in
  on) ;;
  *) exit 0 ;;
esac
# webhook 来源：环境变量 FEISHU_WEBHOOK > 本地 conf/feishu-webhook（不入库）；皆空 = 不发
if [ -z "${FEISHU_WEBHOOK:-}" ] && [ -f "conf/feishu-webhook" ]; then
  FEISHU_WEBHOOK="$(head -n1 conf/feishu-webhook | tr -d '[:space:]')"
fi
[ -n "${FEISHU_WEBHOOK:-}" ] || exit 0
[ -n "$RUN_DIR" ] && [ -f "$RUN_DIR/status.json" ] || exit 0


CARD="$(python3 - "$RUN_DIR/status.json" "$RUN_DIR" <<'PY'
import json, os, re, sys
from datetime import datetime

d = json.load(open(sys.argv[1], encoding="utf-8"))
run_dir = sys.argv[2]
st = d.get("status")
fail = d.get("failed_stage")

# 卡片只展示关键阶段并重新编号（前置校验/清理环境/发现不在展示范围）
STAGE_MAP = [
    (2, "流水线检查", "02-prefetch.log"),
    (3, "安装部署", "03-deploy.log"),
    (4, "健康检查（部署结果）", "04-health.log"),
    (6, "管理配置", "06-manager-config.log"),
    (7, "用户面冒烟", "07-user-smoke.log"),
]
MILESTONE_RE = re.compile(r"^\[ OK \] ✓ (.+)$")   # 管理配置/用户面冒烟日志的子阶段里程碑

def secs(s):
    s = int(s)
    return f"{s}s" if s < 60 else f"{s // 60}分{s % 60:02d}秒"

stage_secs = d.get("stages") or {}
lines, new_fail = [], None
for idx, (no, disp, logname) in enumerate(STAGE_MAP, 1):   # 展示用重新编号 1-5
    orig = next((k for k in stage_secs if k.split(".", 1)[0] == str(no)), None)
    if orig is None:
        lines.append(f"**{idx}. {disp}**：未运行")
        continue
    mark = ""
    if orig == fail:
        mark = " 🔴"
        new_fail = f"{idx}. {disp}"   # 失败阶段在展示列表内 → 用新编号
    lines.append(f"**{idx}. {disp}**：{secs(stage_secs[orig])}{mark}")
    if no in (6, 7):   # 管理配置/用户面冒烟：展开全部子阶段
        lf = os.path.join(run_dir, "logs", logname)
        if os.path.isfile(lf):
            for line in open(lf, errors="ignore"):
                m = MILESTONE_RE.match(line.strip())
                if m:
                    lines.append(f"　✓ {m.group(1)}")

if st == "failed" and new_fail is None and fail:
    lines.append(f"🔴 失败阶段：{fail}")   # 失败阶段不在关键阶段展示列表（如清理/前置校验）时，补一行失败标记
st_label = {"success": "全部通过", "failed": f"失败（{new_fail or fail or '未知阶段'}）",   # 不在展示列表的阶段（如前置校验/清理）回退原名
            "incomplete": "未完成"}.get(st, "未知")
tmpl = {"success": "green", "failed": "red", "incomplete": "grey"}.get(st, "grey")
emoji = {"success": "✅", "failed": "❌", "incomplete": "⏸️"}.get(st, "❔")
date = ""
try:
    date = datetime.strptime(d.get("date") or "", "%Y%m%d").strftime("%Y-%m-%d")
except ValueError:
    pass
total = secs(d["total_secs"]) if d.get("total_secs") is not None else "-"
title = f"{emoji} JiuwenSwarm Daily 战报 · {st_label}" + (f" · {date}" if date else "") + f" · 总耗时 {total}"

card = {
    "msg_type": "interactive",
    "card": {
        "config": {"wide_screen_mode": True},
        "header": {"template": tmpl,
                   "title": {"tag": "plain_text", "content": title}},
        "elements": [
            {"tag": "div", "text": {"tag": "lark_md", "content": "\n".join(lines) or "-"}},
            {"tag": "note", "elements": [{"tag": "lark_md",
                "content": "战报小记者 · 来自前线的第一手报告"}]},
        ],
    },
}
print(json.dumps(card, ensure_ascii=False))
PY
)" || exit 0
[ -n "$CARD" ] || exit 0   # python 静默退出 → 空 CARD 直接跳过

resp="$(curl -sS -m 10 -H 'Content-Type: application/json' -d "$CARD" "$FEISHU_WEBHOOK" 2>&1)" \
  || { c_warn "飞书通知发送失败: $resp"; exit 0; }
printf '%s' "$resp" | grep -q '"StatusCode":0' \
  || c_warn "飞书通知响应异常: $resp"
