#!/usr/bin/env bash
# 步骤 2：提前拉取并检查所有组件镜像的构建日期
#   - 从 .env.custom 提取所有 *_IMAGE 镜像清单
#   - 逐个 crictl pull
#   - crictl inspecti -o json 拿 imageSpec.created
#   - 转本地时区与今天比对；非今天视为流水线未出今日新版本
#
# 退出码：
#   0 = 全部今天构建（流水线成功）；DEPLOY_DIR 预置部署场景下拉取成功即 0（不做日期判定）
#   1 = 任一拉取失败或 created 时间解析失败（无法判断流水线状态）
#   2 = 全部拉到但有非今天的镜像（流水线失败）—— 是否中止主流程由 PREFETCH_STRICT 决定
#   仅对 DAILY_BUILD_VERSION（默认 0.0.1）生效；其他 VERSION 直接跳过；
#   显式指定 DEPLOY_DIR（预置部署场景）跳过日期检查、仅预拉取
set -uo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."
source ./conf/config.env

c_info() { printf "\033[36m[INFO]\033[0m %s\n" "$*"; }
c_ok()   { printf "\033[32m[ OK ]\033[0m %s\n" "$*"; }
c_warn() { printf "\033[33m[WARN]\033[0m %s\n" "$*" >&2; }
c_err()  { printf "\033[31m[ERR ]\033[0m %s\n" "$*" >&2; }
c_step() { printf "\n\033[1;35m==== %s ====\033[0m\n" "$*"; }

# 是否在镜像非今天时硬中止主流程（默认 1=硬中止；0=仅警告继续）
: "${PREFETCH_STRICT:=1}"; export PREFETCH_STRICT

# 拉取单镜像（带 3 次重试），返回镜像 ref（成功）或空（失败）
pull_one() {
  local img="$1" i
  for i in 1 2 3; do
    if crictl pull "$img" >/dev/null 2>&1; then echo "$img"; return 0; fi
    c_warn "拉取失败 [第 $i/3 次]: $img"
    sleep 5
  done
  return 1
}

# 拿镜像 created 时间（ISO8601 UTC），失败返回空
# 小数秒截断到 6 位：containerd 常产出纳秒精度（如 .71724288），
# Python <3.11 的 fromisoformat 拒绝 >6 位小数，先归一化保证下游可解析
created_of() {
  crictl inspecti -o json "$1" 2>/dev/null \
    | python3 -c "import sys,json,re; d=json.load(sys.stdin); s=(d.get('info',{}).get('imageSpec',{}).get('created') or ''); print(re.sub(r'\.(\d{6})\d+', r'.\1', s))" 2>/dev/null
}

# 判断 ISO 时间转本地时区后是否为今天（0=今天；1=非今天；2=解析失败）
is_today() {
  local iso="$1"
  python3 - "$iso" <<'PY'
import sys
from datetime import datetime
iso = sys.argv[1].strip()
if not iso:
    sys.exit(2)
try:
    dt = datetime.fromisoformat(iso.replace('Z', '+00:00'))
except ValueError:
    sys.exit(2)
local = dt.astimezone()
today = datetime.now().astimezone().date()
sys.exit(0 if local.date() == today else 1)
PY
}

# 流水线检查仅对每日构建版本生效（DAILY_BUILD_VERSION，默认 0.0.1）：
# 其他版本（如临时测试的 0.0.18g）镜像本就不是每日产出，直接跳过检查
: "${DAILY_BUILD_VERSION:=0.0.1}"; export DAILY_BUILD_VERSION
if [ "$VERSION" != "$DAILY_BUILD_VERSION" ]; then
  c_ok "VERSION=$VERSION 非每日构建版本（$DAILY_BUILD_VERSION），跳过流水线日期检查"
  exit 0
fi

c_step "2. 预拉取并检查组件镜像构建日期（流水线成功判定）"

# 解析 .env.custom 里所有 *_IMAGE="..."
# 部署工具目录定位优先级：DEPLOY_DIR（预置目录）> .deploy_dir（自动定位）> 按 DEPLOY_DIR_NAME 推导
if [ -n "${DEPLOY_DIR:-}" ]; then
  DEPLOY_DIR_RESOLVED="$DEPLOY_DIR"
elif [ -n "${RUN_DIR:-}" ] && [ -f "${RUN_DIR}/.deploy_dir" ]; then
  DEPLOY_DIR_RESOLVED="$(cat "${RUN_DIR}/.deploy_dir")"
  c_info "使用自动定位的部署工具目录: $DEPLOY_DIR_RESOLVED"
else
  DEPLOY_DIR_RESOLVED="${DEPLOY_ROOT}/${DEPLOY_DIR_NAME}"
fi
ENV_CUSTOM="${DEPLOY_DIR_RESOLVED}/.env.custom"
if [ ! -f "$ENV_CUSTOM" ]; then
  c_warn "未找到 .env.custom: $ENV_CUSTOM，回退到按 VERSION 推导的组件清单"
  IMG_BASE="swr.cn-north-4.myhuaweicloud.com/openjiuwen"
  IMAGES=(
    "${IMG_BASE}/jiuwenswarm-agentserver-ocp-${ARCH}:${VERSION}"
    "${IMG_BASE}/jiuwenswarm-gateway-ocp-${ARCH}:${VERSION}"
    "${IMG_BASE}/jiuwenswarm-web-ocp-${ARCH}:${VERSION}"
    "${IMG_BASE}/jiuwenswarm-webserver-ocp-${ARCH}:${VERSION}"
    "${IMG_BASE}/jiuwenswarm-sandbox-${ARCH}:${VERSION}"
    "${IMG_BASE}/jiuwenswarm-identity-ocp-${ARCH}:${VERSION}"
    "${IMG_BASE}/jiuwenswarm-agent-runtime-ocp-${ARCH}:${VERSION}"
    "${IMG_BASE}/jiuwenswarm-manager-server-ocp-${ARCH}:${VERSION}"
    "${IMG_BASE}/jiuwenswarm-manager-web-ocp-${ARCH}:${VERSION}"
    "${IMG_BASE}/jiuwenswarm-memory-ocp-${ARCH}:${VERSION}"
  )
else
  # 只检查 jiuwenswarm 自家组件镜像（基础设施如 mariadb/redis/nfs 等第三方镜像本就不每天重建，不纳入流水线检查）
  mapfile -t IMAGES < <(grep -E '^[A-Z0-9_]+_IMAGE="' "$ENV_CUSTOM" \
    | sed -E 's/^[A-Z0-9_]+_IMAGE="([^"]+)".*/\1/' \
    | grep -E '/jiuwenswarm-' \
    | sort -u)
fi

[ ${#IMAGES[@]} -gt 0 ] || { c_err "镜像清单为空"; exit 1; }

# 预置部署场景（显式指定 DEPLOY_DIR）：镜像为预置产物而非当日流水线产出
# （与 clean.sh 的"DEPLOY_DIR 场景跳过镜像清理"同理），跳过"今日构建"检查，仅预拉取
PREFETCH_DATE_CHECK=1
if [ -n "${DEPLOY_DIR:-}" ]; then
  PREFETCH_DATE_CHECK=0
  c_ok "DEPLOY_DIR 预置部署场景：镜像为预置产物（tag 以 .env.custom 为准），跳过流水线日期检查"
fi

c_info "共 ${#IMAGES[@]} 个组件镜像待检查"
TODAY="$(date +%Y-%m-%d)"
c_info "本地时区今天: $TODAY"

fail_pull=0; fail_parse=0; fail_today=0; pass=0
printf "%-78s %-10s %-25s %s\n" "IMAGE" "RESULT" "CREATED(local)" "STATUS"
printf "%.0s-" {1..130}; echo

for img in "${IMAGES[@]}"; do
  short="$(echo "$img" | sed 's#swr.cn-north-4.myhuaweicloud.com/openjiuwen/##')"
  if ! pull_one "$img" >/dev/null; then
    printf "%-78s %-10s %-25s %s\n" "$short" "PULL_FAIL" "-" "-"
    fail_pull=$((fail_pull+1)); continue
  fi
  iso="$(created_of "$img")"
  [ -n "$iso" ] || { c_err "无法拿到 created: $img"; fail_pull=$((fail_pull+1)); continue; }
  local_dt="$(python3 -c "
from datetime import datetime
dt=datetime.fromisoformat('$iso'.replace('Z','+00:00')).astimezone()
print(dt.strftime('%Y-%m-%d %H:%M:%S'))
" 2>/dev/null || echo '?')"
  # 预置部署场景：不做日期判定，拉取成功即计入通过
  if [ "$PREFETCH_DATE_CHECK" = "0" ]; then
    printf "%-78s %-10s %-25s %s\n" "$short" "PULL_OK" "$local_dt" "预置镜像"
    pass=$((pass+1)); continue
  fi
  is_today "$iso"; rc=$?
  if [ $rc -eq 2 ]; then
    # 解析失败 ≠ 非今天：无法判断流水线状态，按 fail_parse 走 exit 1，不落"流水线失败"判定
    printf "%-78s %-10s %-25s %s\n" "$short" "PARSE_FAIL" "$local_dt" "无法解析"
    fail_parse=$((fail_parse+1))
  elif [ $rc -eq 0 ]; then
    printf "%-78s %-10s %-25s %s\n" "$short" "PULL_OK" "$local_dt" "今天"
    pass=$((pass+1))
  else
    printf "%-78s %-10s %-25s %s\n" "$short" "PULL_OK" "$local_dt" "非今天"
    fail_today=$((fail_today+1))
  fi
done

echo
c_info "汇总：成功 ${pass}/${#IMAGES[@]}，拉取失败 ${fail_pull}，时间解析失败 ${fail_parse}，非今天构建 ${fail_today}"

if [ $fail_pull -gt 0 ] || [ $fail_parse -gt 0 ]; then
  c_err "存在镜像拉取失败或 created 时间解析失败，无法判断流水线状态"
  exit 1
fi

if [ $fail_today -gt 0 ]; then
  c_err "流水线失败：有 ${fail_today} 个镜像非今天构建（流水线可能未触发或未成功）"
  if [ "${PREFETCH_STRICT}" = "1" ]; then
    c_err "PREFETCH_STRICT=1，中止（设 PREFETCH_STRICT=0 可仅警告后继续）"
    exit 2
  else
    c_warn "PREFETCH_STRICT=0，仅警告，继续后续步骤"
  fi
else
  if [ "$PREFETCH_DATE_CHECK" = "1" ]; then
    c_ok "流水线成功：全部 ${pass} 个镜像均为今天构建"
  else
    c_ok "预置部署场景：全部 ${pass} 个镜像拉取成功（预置产物，不做构建日期判定）"
  fi
fi
