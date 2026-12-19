#!/usr/bin/env bash
# 主控：按步骤执行 JiuwenSwarm E2E 自动化测试
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

# ---- 耗时统计：各阶段耗时记录在 STAGE_*，脚本退出（成功/失败）时统一汇总 ----
TOTAL_START_TS="$(date +%s)"
declare -a STAGE_NAMES=() STAGE_SECS=()
record_stage() { STAGE_NAMES+=("$1"); STAGE_SECS+=("$2"); }
FAILED_STAGE=""   # 第一个失败阶段名（run_step 失败时记录；通知/状态文件据此展示结果）
_FINISHED=0       # finish_run 重入防护（EXIT trap 内再次 exit 不重复落盘）

# 运行结果落盘 runs/<TS>/status.json（飞书战报 lib/notify.sh 的数据源）：
# 状态、第一个失败阶段、版本/架构、各阶段耗时、总耗时。数组经 tab 分隔环境变量传给 python 组 JSON
write_status() {
  local total="$1" status="$2" rc="$3" joined="" i
  for i in "${!STAGE_NAMES[@]}"; do
    joined+="${STAGE_NAMES[$i]}"$'\t'"${STAGE_SECS[$i]}"$'\n'
  done
  STATUS_JSON_STATUS="$status" STATUS_JSON_TOTAL="$total" STATUS_JSON_EXIT="$rc" \
  STATUS_JSON_FAILED="$FAILED_STAGE" STATUS_JSON_STAGES="$joined" \
  STATUS_JSON_VERSION="${VERSION:-}" STATUS_JSON_ARCH="${ARCH:-}" \
  python3 - "$RUN_DIR/status.json" <<'PY'
import json, os, sys
from datetime import datetime

path = sys.argv[1]
stages = {}
for line in os.environ.get("STATUS_JSON_STAGES", "").splitlines():
    if "\t" in line:
        name, secs = line.split("\t", 1)
        stages[name] = int(secs) if secs.isdigit() else secs
finished = datetime.now()
total = int(os.environ["STATUS_JSON_TOTAL"])
d = {
    "status": os.environ["STATUS_JSON_STATUS"],
    "exit_code": int(os.environ["STATUS_JSON_EXIT"]),
    "failed_stage": os.environ["STATUS_JSON_FAILED"] or None,
    "started_at": finished.timestamp() - total,
    "finished_at": finished.isoformat(timespec="seconds"),
    "total_secs": total,
    "version": os.environ["STATUS_JSON_VERSION"] or None,
    "arch": os.environ["STATUS_JSON_ARCH"] or None,
    "date": os.path.basename(os.path.dirname(path))[:8],
    "stages": stages,
}
with open(path, "w", encoding="utf-8") as fh:
    json.dump(d, fh, ensure_ascii=False, indent=2)
PY
}

finish_run() {   # 唯一退出出口（兼 EXIT trap）：耗时汇总 → 状态判定 → 落盘 status.json → 飞书战报 → exit
  local rc="${1:-$?}"   # 显式调用取 $1；作为 EXIT trap 无参调用时取触发退出的退出码
  [ "$_FINISHED" = 0 ] || exit "$rc"   # EXIT trap 重入防护：已收尾则仅保证退出码
  _FINISHED=1
  local total=$(( $(date +%s) - TOTAL_START_TS ))
  [ "${#STAGE_NAMES[@]}" -gt 0 ] || exit "$rc"   # usage/极早退出：无阶段不留痕不打汇总
  printf "\n\033[1;35m==== 耗时汇总 ====\033[0m\n"
  local i
  for i in "${!STAGE_NAMES[@]}"; do
    printf "  %s: %ss\n" "${STAGE_NAMES[$i]}" "${STAGE_SECS[$i]}"
  done
  printf "  \033[1;35m总耗时 %ss（约 %d 分 %d 秒）\033[0m\n" "$total" $((total/60)) $((total%60))
  # 状态判定：有失败阶段 → failed；跑满预期阶段数且退出码 0 → success；其余 → incomplete（未完成）
  local status
  if [ -n "$FAILED_STAGE" ]; then status="failed"
  elif [ "$rc" -eq 0 ] && [ "${#STAGE_NAMES[@]}" -ge "${EXPECTED_STAGE_COUNT:-999}" ]; then status="success"
  else status="incomplete"
  fi
  write_status "$total" "$status" "$rc" && bash lib/notify.sh "$RUN_DIR" || true   # best-effort，不影响退出码
  exit "$rc"
}
trap finish_run EXIT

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
    return 1
  fi
  # 读取凭据：经编解码器处理——明文态自动转换为混淆态落盘，混淆态在内存中解码使用，明文不回写
  MODEL_AUTH="$(python3 "$SCRIPT_DIR/lib/cred_codec.py" "$MODEL_CRED_FILE")" || return 1
  export MODEL_AUTH

  if [ -z "$MODEL_AUTH" ]; then
    c_err "凭据文件内容为空：conf/model-api-key —— 请去掉注释行，写入 sk- 开头的访问串"
    return 1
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
)" || { c_err "无法读取 conf/model.xlsx（模型服务地址/标识）—— 请确认文件存在且未损坏"; return 1; }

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
    return 1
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
    VERSION="$_derived"; export VERSION   # 显式赋值：config.env 已置默认 0.0.1，若用 := 会空操作导致目录名推导失效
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
  record_stage "$step_name" "$elapsed"
  if [ $rc -ne 0 ]; then
    [ -n "$FAILED_STAGE" ] || FAILED_STAGE="$step_name"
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

# 部署工具运行依赖按集群形态区分（与部署工具 DEPS_K8S/DEPS_OPENSHIFT 一致）：
#   k8s: yq kubectl；openshift: curl yq jq，且未提供 TOKEN 时另需 oc
#  （数据面纯 curl，TOKEN 在手时运行期零 oc 调用，故 oc 可免）
check_deploy_deps() {
  source ./lib/common.sh
  local cmd kind_rc=0
  is_openshift || kind_rc=$?
  if [ "$kind_rc" -eq 2 ]; then
    c_err "无法判定集群形态（kubectl api-resources 探测为空）—— 请检查 kubeconfig/kubectl 是否可用（或集群连通性）"
    return 1
  elif [ "$kind_rc" -eq 1 ]; then
    for cmd in yq kubectl; do
      command -v "$cmd" >/dev/null 2>&1 || { c_err "k8s 集群缺少部署依赖: $cmd"; return 1; }
    done
    c_ok "k8s 集群部署依赖就绪（yq/kubectl）"
  else
    for cmd in curl yq jq; do
      command -v "$cmd" >/dev/null 2>&1 || { c_err "OCP 集群缺少部署依赖: $cmd"; return 1; }
    done
    if [ -z "${TOKEN:-}" ] && ! command -v oc >/dev/null 2>&1; then
      c_err "OCP 集群缺少部署依赖: oc（装 oc 并 oc login，或 TOKEN=<token> 传入后可免 oc）"
      return 1
    fi
    c_ok "OCP 集群部署依赖就绪（curl/yq/jq + oc 或 TOKEN）"
  fi
}

# 探测并自动安装 web 自动化依赖（chromium 系统库 / playwright npm 包 / chromium 浏览器）
# 三项均为一次性安装长期复用；脚本检测到缺失会自动安装
check_web_deps() {
  local need_syslibs=0
  # 包管理器探测：Debian/Ubuntu 用 apt，openEuler/RHEL 用 dnf（RPM 包名与 deb 不同）
  local pm=""
  if command -v apt-get >/dev/null 2>&1; then pm=apt
  elif command -v dnf >/dev/null 2>&1 || command -v yum >/dev/null 2>&1; then pm=dnf
  fi
  # 1. chromium 系统库（任一关键库缺失即视为未装）
  # Ubuntu 24.04+ 部分包名带 t64 后缀（libcups2t64 等），22.04 及更早用原名。
  # os-release 里也有 VERSION 变量，必须在子 shell 里取值，避免污染本脚本的部署版本号
  local t64=""
  local os_major
  os_major="$(. /etc/os-release 2>/dev/null && printf '%s' "${VERSION_ID%%.*}")"
  [ "${os_major:-0}" -ge 24 ] 2>/dev/null && t64="t64"
  # deb 包名 → RPM 包名映射（openEuler/RHEL 检测与安装均用 RPM 名）
  local -A rpm_map=(
    [libnss3]=nss [libnspr4]=nspr [libdrm2]=libdrm [libgbm1]=mesa-libgbm
    [libxkbcommon0]=libxkbcommon [libxcomposite1]=libXcomposite [libxfixes3]=libXfixes
    [libxrandr2]=libXrandr [libcups2]=cups-libs [libasound2]=alsa-lib
    [libatspi2.0-0]=at-spi2-core [libxdamage1]=libXdamage [libpango-1.0-0]=pango
    [libcairo2]=cairo [libatk1.0-0]=atk [libatk-bridge2.0-0]=at-spi2-atk
    [libcups2t64]=cups-libs [libasound2t64]=alsa-lib [libatspi2.0-0t64]=at-spi2-core
    [libatk1.0-0t64]=atk [libatk-bridge2.0-0t64]=at-spi2-atk
  )
  for lib in libnss3 libnspr4 libdrm2 libgbm1 libxkbcommon0 libxcomposite1 libxfixes3 libxrandr2 \
             "libcups2${t64}" "libasound2${t64}" "libatspi2.0-0${t64}" "libxdamage1" "libpango-1.0-0" "libcairo2" \
             "libatk1.0-0${t64}" "libatk-bridge2.0-0${t64}"; do
    if [ "$pm" = apt ]; then
      if ! dpkg -l "$lib" 2>/dev/null | grep -q '^ii'; then need_syslibs=1; break; fi
    elif [ "$pm" = dnf ]; then
      if ! rpm -q "${rpm_map[$lib]}" >/dev/null 2>&1; then need_syslibs=1; break; fi
    fi
  done
  if [ $need_syslibs -ne 0 ]; then
    if [ "$pm" = apt ]; then
      c_info "安装 chromium 系统依赖（一次性，长期复用）..."
      sudo apt-get install -y --no-install-recommends \
        "libcups2${t64}" "libxdamage1" "libpango-1.0-0" "libcairo2" "libasound2${t64}" "libatspi2.0-0${t64}" \
        libnss3 libnspr4 "libatk1.0-0${t64}" "libatk-bridge2.0-0${t64}" libdrm2 libgbm1 libxkbcommon0 \
        libxcomposite1 libxfixes3 libxrandr2 >/dev/null 2>&1 \
        || { c_err "apt 安装系统库失败（可能源问题）"; return 1; }
    elif [ "$pm" = dnf ]; then
      c_info "安装 chromium 系统依赖（dnf，一次性，长期复用）..."
      sudo dnf install -y \
        cups-libs libXdamage pango cairo alsa-lib at-spi2-core \
        nss nspr atk at-spi2-atk libdrm mesa-libgbm libxkbcommon \
        libXcomposite libXfixes libXrandr >/dev/null 2>&1 \
        || { c_err "dnf 安装系统库失败（可能源问题）"; return 1; }
    else
      c_err "未识别的包管理器（无 apt-get/dnf/yum），请手动安装 chromium 系统依赖"; return 1
    fi
  fi
  # 2. playwright npm 包
  if [ ! -d web/node_modules/playwright ]; then
    c_info "安装 playwright npm 包（一次性，已为 node18 锁版）..."
    # npm 默认走 registry.npmjs.org 国内很慢，默认用华为云镜像（已导出 NPM_CONFIG_REGISTRY 时不覆盖）
    ( cd web && NPM_CONFIG_REGISTRY="${NPM_CONFIG_REGISTRY:-https://repo.huaweicloud.com/repository/npm/}" \
        npm install --no-audit --no-fund ) || { c_err "npm install 失败"; return 1; }
  fi
  # 3. chromium 浏览器（在 ~/.cache/ms-playwright/，全局缓存，不跟项目走）
  #    用与 web/lib/helpers.mjs 一致的参数实际启动验证：缓存构建号与 playwright 包
  #    版本不匹配时旧目录检查发现不了。仅当报错为「浏览器可执行文件不存在」时才触发
  #    重新下载；其余启动失败（沙箱/共享内存等环境问题）只告警不中止——与旧目录检查
  #    行为一致，且重装解决不了环境类问题
  local launch_err=""
  # set -e 下普通赋值会因命令替换失败直接退出，必须放进 if ! 中才能被捕获
  if ! launch_err="$( cd web && timeout 60 node -e \
      "import('playwright').then(async ({chromium}) => { const b = await chromium.launch({ headless: true, args: ['--no-sandbox','--disable-dev-shm-usage','--disable-gpu','--disable-software-rasterizer'] }); await b.close(); }).catch(e => { console.error(e && e.message ? e.message.split('\n')[0] : String(e)); process.exit(1); });" \
    2>&1 )"; then
    if printf '%s' "$launch_err" | grep -qi "Executable doesn't exist\|download new browsers"; then
      c_info "下载/更新 chromium 浏览器（约 160MB 到 ~/.cache/ms-playwright/）..."
      # 官方 CDN（azureedge.net）国内慢且默认 30s 连接超时会掐断大文件下载：
      # 默认走 npmmirror 镜像 + 10min 连接超时（已导出同名变量时不覆盖）；
      # npmmirror 偶缺个别包（如 chromium-headless-shell 1148 为 404）时回退官方 CDN 补下，
      # 已下好的包有完成标记自动跳过
      local _pw_host="${PLAYWRIGHT_DOWNLOAD_HOST:-https://cdn.npmmirror.com/binaries/playwright}"
      local _pw_tmo="${PLAYWRIGHT_DOWNLOAD_CONNECTION_TIMEOUT:-600000}"
      ( cd web && \
        PLAYWRIGHT_DOWNLOAD_HOST="$_pw_host" \
        PLAYWRIGHT_DOWNLOAD_CONNECTION_TIMEOUT="$_pw_tmo" \
        npx playwright install chromium ) \
      || ( cd web && \
           c_warn "npmmirror 缺包/下载失败，回退官方 CDN 补下（已下好的自动跳过）..." \
           && PLAYWRIGHT_DOWNLOAD_HOST="https://playwright.azureedge.net" \
              PLAYWRIGHT_DOWNLOAD_CONNECTION_TIMEOUT="$_pw_tmo" \
              npx playwright install chromium ) \
      || { c_err "chromium 下载失败（镜像与官方 CDN 均失败）"; return 1; }
    else
      c_warn "chromium 预检启动失败（跳过重装，真实步骤会给出完整报错）：${launch_err}"
    fi
  fi
  # 4. 中文字体（缺失则截图里中文全是方块乱码）
  if ! fc-list :lang=zh 2>/dev/null | grep -q .; then
    if [ "$pm" = dnf ]; then
      c_info "安装中文字体 google-noto-cjk-fonts（一次性，否则截图中文乱码）..."
      sudo dnf install -y google-noto-cjk-fonts >/dev/null 2>&1 \
        || { c_err "中文字体安装失败"; return 1; }
    else
      c_info "安装中文字体 fonts-noto-cjk（一次性，否则截图中文乱码）..."
      sudo apt-get install -y --no-install-recommends fonts-noto-cjk >/dev/null 2>&1 \
        || { c_err "中文字体安装失败"; return 1; }
    fi
  fi
  c_ok "web 自动化依赖就绪"
}

run_clean()     { run_step "1. 清理环境"                  01-clean.log     bash lib/clean.sh; }
run_prefetch()  { run_step "2. 预拉取镜像并检查流水线"    02-prefetch.log   bash lib/prefetch.sh; }
run_deploy()    { run_step "3. 下载并部署"                03-deploy.log     bash lib/fetch_deploy.sh; }
run_health()    { run_step "4. 健康检查"                  04-health.log     bash lib/health_check.sh; }
run_discover()  {
  # 步骤标题按集群形态输出（lib/common.sh 探测；能到这里说明 preflight 已成功判定形态）
  source ./lib/common.sh
  local kind_name="NodePort"
  is_openshift && kind_name="Route"
  run_step "5. 发现 ${kind_name}" 05-discover.log  bash lib/discover.sh
}
run_config()     {
  run_step "6. manager-web 配置（admin）"                 06-manager-config.log  bash -c 'cd web && node manager_config.mjs "$@"' _ "$@"
}
run_chat()       {
  run_step "7. 用户面聊天冒烟（user1）"                   07-user-smoke.log      bash -c 'cd web && node user_chat.mjs "$@"' _ "$@"
}

usage() {
  cat <<EOF
用法: $0 [step] [options]
  (无参数)  全流程
  all       全流程
  clean     1. 清理（镜像/namespace/数据库）
  prefetch  2. 预拉取镜像并检查构建日期（流水线是否成功）
  deploy    3. 下载+部署
  health    4. 健康检查
  discover  发现 web 暴露地址（openshift→Route / k8s→NodePort，写出 .endpoints）
  config    manager-web 配置（admin）      [--headed]
  chat      用户面聊天冒烟（user1）        [--headed]
EOF
  exit 1
}

# ---- 0. 前置校验：所有快速检查先做，任何一项不通过立即退出（不浪费时间跑耗时步骤）----
preflight() {
  c_step "0. 前置校验（凭据 / 模型可达性 / 部署依赖 / web 依赖）"
  check_model_cred || return 1         # 凭据文件存在且非空
  check_model_reachable || return 1    # 模型服务可达、凭据有效
  check_deploy_deps || return 1        # 部署工具依赖按集群形态校验（k8s: yq/kubectl；OCP: curl/yq/jq + oc 或 TOKEN）；探测失败无法判定形态时直接报错
  check_web_deps || return 1           # chromium 系统库 / playwright / chromium / 中文字体
  c_ok "前置校验全部通过"
}

[ $# -ge 1 ] || set -- all
STEP="$1"; shift || true
_preflight_t0="$(date +%s)"
if ! preflight; then
  # 前置校验失败也要落盘并报战报：否则凭据过期/模型不可达这类常见失败在群里无声
  [ -n "$FAILED_STAGE" ] || FAILED_STAGE="0. 前置校验"
  record_stage "0. 前置校验" $(( $(date +%s) - _preflight_t0 ))
  finish_run 1   # 统一出口：落盘 status.json（failed）→ 飞书战报 → 退出
fi
record_stage "0. 前置校验" $(( $(date +%s) - _preflight_t0 ))
# 本次调用的预期阶段数（含 0. 前置校验）：print_summary 据此判定阶段是否全部跑完，
# 未跑完且无失败阶段 → incomplete（未完成，不冒充成功/失败）
case "$STEP" in
  all)                                               EXPECTED_STAGE_COUNT=8 ;;
  clean|prefetch|deploy|health|discover|config|chat) EXPECTED_STAGE_COUNT=2 ;;
esac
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
finish_run 0   # 全部阶段完成 → 统一出口（正常退出：落盘 status.json + 飞书战报）
