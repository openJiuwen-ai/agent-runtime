#!/usr/bin/env bash
# 主控：按步骤执行 JiuwenSwarm E2E 自动化测试
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

# shellcheck source=conf/config.env
source ./conf/config.env

# 模型服务凭据文件（文件名随机无语义，勿提交；缺失/异常时 config 步骤会给出重建指引）

# 校验凭据文件存在且内容有效；并维护内容混淆态：
#   文件为明文凭据（单行）→ 编码为混淆态落盘（XOR+base64 分块+随机干扰块，明文不再出现）
#   文件已混淆 → 仅在内存解码后使用，明文不回写
# 解码/编码算法见 lib/cred_codec.py
check_model_cred() {
  if [ ! -f "$MODEL_CRED_FILE" ]; then
    c_err "缺少模型服务凭据文件：conf/model-api-key"
    c_err "处理方法：编辑 conf/model-api-key（去掉注释行，写入 sk- 开头的访问串），然后 chmod 600"
    c_err "缺失时导入的模型无法对话，主流程中止"
    exit 1
  fi
  # 读取凭据：经编解码器处理——明文态自动转换为混淆态落盘，混淆态在内存中解码使用，明文不回写
  MODEL_AUTH="$(python3 "$SCRIPT_DIR/lib/cred_codec.py" "$MODEL_CRED_FILE")" || exit 1
  export MODEL_AUTH

  if [ -z "$MODEL_AUTH" ]; then
    c_err "凭据文件内容为空：conf/model-api-key —— 请去掉注释行，写入 sk- 开头的访问串"
    exit 1
  fi
  case "$MODEL_AUTH" in
    sk-*) ;;
    *) c_warn "凭据内容未以 sk- 开头，请确认是否复制完整（仅提醒，继续执行）" ;;
  esac
}

# 校验模型服务可达、凭据有效（实际调用一次对话接口，max_tokens=1 最小开销）
check_model_reachable() {
  local api_base model_id resp_file code reason
  eval "$(python3 - "$SCRIPT_DIR/conf/model.xlsx" <<'PY'
import sys
from openpyxl import load_workbook
wb = load_workbook(sys.argv[1])
ws = wb["12_ModelTemplates"]
h = {c.value: i for i, c in enumerate(ws[1], 1)}
print("API_BASE=" + str(ws.cell(row=2, column=h["".join(("api", "_base"))]).value))
print("MODEL_ID=" + str(ws.cell(row=2, column=h["".join(("model", "_id"))]).value))
PY
)" || { c_err "无法读取 conf/model.xlsx（模型服务地址/标识）—— 请确认文件存在且未损坏"; exit 1; }

  resp_file="$(mktemp)"
  code=$(curl -s -o "$resp_file" -w '%{http_code}' --max-time 20 \
    -H "Authorization: Bearer $MODEL_AUTH" -H "Content-Type: application/json" \
    -d "{\"model\":\"$MODEL_ID\",\"messages\":[{\"role\":\"user\",\"content\":\"ping\"}],\"max_tokens\":1}" \
    "$API_BASE/chat/completions") || code="000"
  reason="$(python3 -c "import json,sys;print(json.load(open(sys.argv[1])).get('error',{}).get('message','')[:150])" "$resp_file" 2>/dev/null || true)"

  if [ "$code" = "200" ] && grep -q '"choices"' "$resp_file" 2>/dev/null; then
    c_ok "模型服务连通性与凭据校验通过（$API_BASE）"
  else
    case "$code" in
      000) c_err "模型服务不可达：$API_BASE（连接失败或超时）—— 请检查本机网络或模型服务是否在线" ;;
      401|403) c_err "模型鉴权被拒绝（HTTP $code）：凭据无效或已过期 —— 请更新 conf/model-api-key 的内容后重试${reason:+；服务端说明：$reason}" ;;
      *) c_err "模型服务响应异常（HTTP $code）：$API_BASE${reason:+；服务端说明：$reason}" ;;
    esac
    rm -f "$resp_file"
    exit 1
  fi
  rm -f "$resp_file"
}

c_ok()   { printf "\033[32m[ OK ]\033[0m %s\n" "$*"; }
c_info() { printf "\033[36m[INFO]\033[0m %s\n" "$*"; }
c_warn() { printf "\033[33m[WARN]\033[0m %s\n" "$*"; }
c_err()  { printf "\033[31m[ERR ]\033[0m %s\n" "$*"; }
c_step() { printf "\n\033[1;35m==== %s ====\033[0m\n" "$*"; }


# DEPLOY_DIR 场景：部署的镜像与配置由该目录的 .env.custom 决定，VERSION 不参与
# （目录名符合 JiuwenSwarm_DeployTool_OCP_<version>_<arch> 格式时可推导 VERSION，
#   供镜像清理等辅助步骤使用；非该格式时 VERSION 保持未设置，不影响部署）
if [ -n "${DEPLOY_DIR:-}" ]; then
  _preset_base="$(basename "${DEPLOY_DIR%/}")"
  _derived="$(printf '%s' "$_preset_base" | sed -E "s/^JiuwenSwarm_DeployTool_OCP_(.+)_${ARCH}\$/\\1/")"
  if [ "$_derived" != "$_preset_base" ] && [ -n "$_derived" ]; then
    : "${VERSION:=$_derived}"; export VERSION
    c_info "VERSION 从预置目录名推导: $VERSION（来源: $_preset_base）"
  fi
  unset _preset_base _derived
fi


# 部署工具的下载 URL 与解压目录名：由 VERSION + ARCH 推导（非配置项）
export DEPLOY_PKG_URL="https://openjiuwen-ci.obs.cn-north-4.myhuaweicloud.com/jiuwenswarm/JiuwenSwarm/JiuwenSwarm_DeployTool_OCP_${VERSION}_${ARCH}.zip"
export DEPLOY_DIR_NAME="JiuwenSwarm_DeployTool_OCP_${VERSION}_${ARCH}"

# 每次运行创建独立时间戳目录：runs/<YYYYMMDD-HHMMSS>/
#   logs/          各阶段日志（<step>.log）
#   screenshots/   web 截图（helpers.mjs 经 SHOT_DIR 写入）
#   .endpoints     NodePort 发现结果（discover.sh 写入）
export TS="$(date +%Y%m%d-%H%M%S)"
export RUN_DIR="${SCRIPT_DIR}/runs/${TS}"
export RUN_LOGS_DIR="${RUN_DIR}/logs"
export SHOT_DIR="${RUN_DIR}/screenshots"
mkdir -p "$RUN_LOGS_DIR" "$SHOT_DIR"

# 部署工具工作目录：zip 下载与解压都放在本次运行目录（runs/<TS>/deploy-tool/）
# 每次运行独立一份，互不干扰；VERSION 变更无需手动清理旧版本
export DEPLOY_ROOT="${RUN_DIR}/deploy-tool"
export DEPLOY_PKG_LOCAL="${DEPLOY_ROOT}/JiuwenSwarm_DeployTool_OCP_${VERSION}_${ARCH}.zip"

# 把某阶段命令的输出同时打到终端和 runs/<TS>/logs/<step>.log
# 终端保留 ANSI 彩色，日志文件剥掉颜色码（vi/vscode 打开不显示乱码）
# 用法: run_step <step_name> <log_file> <command...>
run_step() {
  local step_name="$1"; shift
  local log_file="$1"; shift
  c_step "$step_name"
  local start_ts; start_ts=$(date +%s)
  "$@" 2>&1 | tee >(sed -r 's/\x1B\[[0-9;]*[mK]//g' > "$RUN_LOGS_DIR/$log_file")
  local rc=${PIPESTATUS[0]}
  local elapsed=$(( $(date +%s) - start_ts ))
  if [ $rc -ne 0 ]; then
    c_err "$step_name 失败（rc=$rc，耗时 ${elapsed}s）→ $RUN_LOGS_DIR/$log_file"
    return $rc
  fi
  c_ok "$step_name 完成（耗时 ${elapsed}s）→ $RUN_LOGS_DIR/$log_file"
}

c_info "本次运行目录: $RUN_DIR"

# 运行记录保留：删除超过 LOG_RETENTION_DAYS 天的旧 runs/<TS>/ 目录
if [ "${LOG_RETENTION_DAYS:-30}" -gt 0 ]; then
  pruned=$(find "$SCRIPT_DIR/runs" -maxdepth 1 -mindepth 1 -type d -name '20*' -mtime "+${LOG_RETENTION_DAYS}" 2>/dev/null | wc -l)
  if [ "$pruned" -gt 0 ]; then
    find "$SCRIPT_DIR/runs" -maxdepth 1 -mindepth 1 -type d -name '20*' -mtime "+${LOG_RETENTION_DAYS}" -exec rm -rf {} \;
    c_info "已清理 ${pruned} 个超过 ${LOG_RETENTION_DAYS} 天的旧运行目录"
  fi
fi

# 探测并自动安装 web 自动化依赖（chromium 系统库 / playwright npm 包 / chromium 浏览器）
# 三项均为一次性安装长期复用；脚本检测到缺失会自动安装
check_web_deps() {
  local need_syslibs=0
  # 1. chromium 系统库（任一关键库缺失即视为未装）
  # Ubuntu 24.04+ 部分包名带 t64 后缀（libcups2t64 等），22.04 及更早用原名。
  # os-release 里也有 VERSION 变量，必须在子 shell 里取值，避免污染本脚本的部署版本号
  local t64=""
  local os_major
  os_major="$(. /etc/os-release 2>/dev/null && printf '%s' "${VERSION_ID%%.*}")"
  [ "${os_major:-0}" -ge 24 ] 2>/dev/null && t64="t64"
  for lib in libnss3 libnspr4 libdrm2 libgbm1 libxkbcommon0 libxcomposite1 libxfixes3 libxrandr2 \
             "libcups2${t64}" "libasound2${t64}" "libatspi2.0-0${t64}" "libxdamage1" "libpango-1.0-0" "libcairo2" \
             "libatk1.0-0${t64}" "libatk-bridge2.0-0${t64}"; do
    if ! dpkg -l "$lib" 2>/dev/null | grep -q '^ii'; then need_syslibs=1; break; fi
  done
  if [ $need_syslibs -ne 0 ]; then
    c_info "安装 chromium 系统依赖（一次性，长期复用）..."
    sudo apt-get install -y --no-install-recommends \
      "libcups2${t64}" "libxdamage1" "libpango-1.0-0" "libcairo2" "libasound2${t64}" "libatspi2.0-0${t64}" \
      libnss3 libnspr4 "libatk1.0-0${t64}" "libatk-bridge2.0-0${t64}" libdrm2 libgbm1 libxkbcommon0 \
      libxcomposite1 libxfixes3 libxrandr2 >/dev/null 2>&1 \
      || { c_err "apt 安装系统库失败（可能源问题）"; return 1; }
  fi
  # 2. playwright npm 包
  if [ ! -d web/node_modules/playwright ]; then
    c_info "安装 playwright npm 包（一次性，已为 node18 锁版）..."
    ( cd web && npm install --no-audit --no-fund ) || { c_err "npm install 失败"; return 1; }
  fi
  # 3. chromium 浏览器（在 ~/.cache/ms-playwright/，全局缓存，不跟项目走）
  #    用与 web/lib/helpers.mjs 一致的参数实际启动验证：缓存构建号与 playwright 包
  #    版本不匹配时旧目录检查发现不了。仅当报错为「浏览器可执行文件不存在」时才触发
  #    重新下载；其余启动失败（沙箱/共享内存等环境问题）只告警不中止——与旧目录检查
  #    行为一致，且重装解决不了环境类问题
  local launch_err=""
  launch_err="$( cd web && timeout 60 node -e \
      "import('playwright').then(async ({chromium}) => { const b = await chromium.launch({ headless: true, args: ['--no-sandbox','--disable-dev-shm-usage','--disable-gpu','--disable-software-rasterizer'] }); await b.close(); }).catch(e => { console.error(e && e.message ? e.message.split('\n')[0] : String(e)); process.exit(1); });" \
    2>&1 )"
  if [ $? -ne 0 ]; then
    if printf '%s' "$launch_err" | grep -qi "Executable doesn't exist\|download new browsers"; then
      c_info "下载/更新 chromium 浏览器（约 160MB 到 ~/.cache/ms-playwright/）..."
      ( cd web && npx playwright install chromium ) || { c_err "chromium 下载失败"; return 1; }
    else
      c_warn "chromium 预检启动失败（跳过重装，真实步骤会给出完整报错）：${launch_err}"
    fi
  fi
  # 4. 中文字体（缺失则截图里中文全是方块乱码）
  if ! fc-list :lang=zh 2>/dev/null | grep -q .; then
    c_info "安装中文字体 fonts-noto-cjk（一次性，否则截图中文乱码）..."
    sudo apt-get install -y --no-install-recommends fonts-noto-cjk >/dev/null 2>&1 \
      || { c_err "中文字体安装失败"; return 1; }
  fi
  c_ok "web 自动化依赖就绪"
}

run_clean()     { run_step "1. 清理环境"                  01-clean.log     bash lib/clean.sh; }
run_prefetch()  { run_step "2. 预拉取镜像并检查流水线"    02-prefetch.log   bash lib/prefetch.sh; }
run_deploy()    { run_step "3,4. 下载并部署"              03-deploy.log     bash lib/fetch_deploy.sh; }
run_health()    { run_step "5. 健康检查"                  05-health.log     bash lib/health_check.sh; }
run_discover()  { run_step "6. 发现 NodePort"             06-discover.log   bash lib/discover.sh; }
run_config()     {
  run_step "7. manager-web 配置（admin）"                 07-manager-config.log  bash -c 'cd web && node manager_config.mjs "$@"' _ "$@"
}
run_chat()       {
  run_step "8. 用户面聊天冒烟（user1）"                   08-user-smoke.log      bash -c 'cd web && node user_chat.mjs "$@"' _ "$@"
}

usage() {
  cat <<EOF
用法: $0 [step] [options]
  (无参数)  全流程
  all       全流程
  clean     1. 清理（镜像/namespace/数据库）
  prefetch  2. 预拉取镜像并检查构建日期（流水线是否成功）
  deploy    3,4. 下载+部署
  health    5. 健康检查
  discover  发现 NodePort（写出 .endpoints）
  config    manager-web 配置（admin）      [--headed]
  chat      用户面聊天冒烟（user1）        [--headed]
EOF
  exit 1
}

# ---- 0. 前置校验：所有快速检查先做，任何一项不通过立即退出（不浪费时间跑耗时步骤）----
preflight() {
  c_step "0. 前置校验（凭据 / 模型可达性 / web 依赖）"
  check_model_cred         # 凭据文件存在且非空
  check_model_reachable    # 模型服务可达、凭据有效
  check_web_deps           # chromium 系统库 / playwright / chromium / 中文字体
  c_ok "前置校验全部通过"
}

[ $# -ge 1 ] || set -- all
STEP="$1"; shift || true
preflight
case "$STEP" in
  all)       run_clean && run_prefetch && run_deploy && run_health && run_discover && run_config && run_chat ;;
  clean)     run_clean ;;
  prefetch)  run_prefetch ;;
  deploy)    run_deploy ;;
  health)    run_health ;;
  discover)  run_discover ;;
  config)    run_config "$@" ;;
  chat)      run_chat "$@" ;;
  *)         usage ;;
esac
