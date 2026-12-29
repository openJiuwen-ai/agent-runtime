# jiuwenswarm-ee-lite 运行时配置(全部可被外部环境变量覆盖)

# ---- 运行产物层(全部可再生成,整体入 .gitignore) ----
# run/ 聚合四类运行产物:repos(三仓克隆)、data(库/工作区/pod)、
# logs、pids。工程本身(config/lib/tools/*.sh)不在其中;整层删掉后
# 00-repos → 10-sync → 30-start 可完整重建。
: "${RUN_DIR:=$ROOT/run}"

# ---- 服务监听地址(单机默认回环;容器内设 0.0.0.0 才能被 docker -p 发布) ----
: "${BIND_HOST:=127.0.0.1}"

# ---- 仓库路径(服务代码所在目录) ----
# 四类服务全部取 agent-runtime / agent-gateway / jiuwenswarm 三仓:00-repos.sh
# 从 git 仓 clone 到 run/repos/ 下(缺则克隆、在则更新),venv/构建产物
# 均落在各自仓内;dev 模式(.env.custom)可把整仓定向到宿主机检出。
# identity/manager/manager_web 与 runtime 同属 agent-runtime 仓,一并走 clone。
: "${REPO_GATEWAY:=$RUN_DIR/repos/agent-gateway}"
: "${REPO_JIUWENSWARM:=$RUN_DIR/repos/jiuwenswarm}"
: "${REPO_RUNTIME:=$RUN_DIR/repos/agent-runtime}"

# ---- 运行配置(默认值层) ----
# 优先级从高到低:.env.custom 中打开注释的赋值 > 进程环境变量(export) >
# 此处默认值。.env.custom 全部默认注释——注释关闭时 export 即可生效,
# 打开注释则无条件覆盖(见该文件头部说明)。
: "${MODE:=product}"
: "${RUNTIME_CODE_PATH:=}"
: "${GATEWAY_CODE_PATH:=}"
: "${SWARM_CODE_PATH:=}"

# ---- dev 模式规则(.env.custom 或环境变量任一可配) ----
# MODE=dev 且设置了对应 *_CODE_PATH 的仓:代码定向到宿主机开发检出,
# 00-repos.sh 跳过克隆/更新;10-sync.sh 照常 uv sync(幂等增量,各仓用
# 各自 uv.lock);未设置/留空的仓仍走 repos/ 克隆+同步。
ENV_CUSTOM_FILE="$ROOT/.env.custom"
[[ -f "$ENV_CUSTOM_FILE" ]] && source "$ENV_CUSTOM_FILE"

case "$(printf '%s' "${MODE:-product}" | tr '[:upper:]' '[:lower:]')" in
  dev)     _DEV_MODE=1 ;;
  product) _DEV_MODE=0 ;;
  *) _DEV_MODE=0
     echo "[config] .env.custom 的 MODE='${MODE:-}' 无法识别(支持 dev/product),按 product 处理" >&2 ;;
esac

REPO_DEV_RUNTIME=0 REPO_DEV_GATEWAY=0 REPO_DEV_JIUWENSWARM=0
if (( _DEV_MODE )); then
  if [[ -n "${RUNTIME_CODE_PATH:-}" ]]; then
    REPO_RUNTIME="$RUNTIME_CODE_PATH";  REPO_DEV_RUNTIME=1
  fi
  if [[ -n "${GATEWAY_CODE_PATH:-}" ]]; then
    REPO_GATEWAY="$GATEWAY_CODE_PATH";  REPO_DEV_GATEWAY=1
  fi
  if [[ -n "${SWARM_CODE_PATH:-}" ]]; then
    REPO_JIUWENSWARM="$SWARM_CODE_PATH"; REPO_DEV_JIUWENSWARM=1
  fi
fi
unset _DEV_MODE ENV_CUSTOM_FILE

# CODE_PATH 允许相对路径(按本 lite 目录解析)——统一先转绝对:下游
# venvs.env、spawn 的 cd 与 env <python>、PYTHONPATH 片段都拿它拼路径。
# 若保持相对,spawn 先 cd 进服务目录、env 里的相对 python 路径仍按 deploy
# 目录拼就基准漂移——三层深的服务目录(applications/manager/identity_center)
# 会拼出 applications/applications/... 导致 env: No such file。目录不存在时
# 保留原值,交给 _check_dev_checkout 报错。
_lite_abs_dir() {
  local d="$1" a
  case "$d" in
    /*) printf '%s' "$d"; return 0 ;;
  esac
  a="$(cd -- "$ROOT/$d" 2>/dev/null && pwd)" \
    && printf '%s' "$a" || printf '%s' "$d"
}
REPO_RUNTIME=$(_lite_abs_dir "$REPO_RUNTIME")
REPO_GATEWAY=$(_lite_abs_dir "$REPO_GATEWAY")
REPO_JIUWENSWARM=$(_lite_abs_dir "$REPO_JIUWENSWARM")
unset -f _lite_abs_dir

# dev 检出有效性校验(目录+git 仓;不通过立即报错,避免半路莫名其妙)
_check_dev_checkout() {
  local name="$1" dir="$2" dev="$3"
  (( dev )) || return 0
  if [[ ! -d "$dir/.git" ]]; then
    echo "[config] dev 模式:$name 的 CODE_PATH 不是 git 检出目录: $dir" >&2
    exit 1
  fi
}
_check_dev_checkout runtime     "$REPO_RUNTIME"    "$REPO_DEV_RUNTIME"
_check_dev_checkout gateway     "$REPO_GATEWAY"    "$REPO_DEV_GATEWAY"
_check_dev_checkout jiuwenswarm "$REPO_JIUWENSWARM" "$REPO_DEV_JIUWENSWARM"
unset -f _check_dev_checkout

# uv 包源(所有 uv 操作统一走它;默认值兜底,通常由 .env.custom 提供)
: "${UV_PYPI_INDEX:=https://repo.huaweicloud.com/repository/pypi/simple}"

# ---- 端口 ----
: "${PORT_IDENTITY:=8770}"
: "${PORT_MANAGER:=8765}"
: "${PORT_RUNTIME:=8091}"
: "${PORT_GATEWAY_WEB:=19000}"
: "${PORT_GATEWAY_TUI:=19001}"
: "${PORT_USERWEB_STUB:=19002}"
: "${PORT_MANAGER_WEB:=19003}"
: "${PORT_USER_WEB:=19012}"
: "${PORT_USER_BACKEND:=19013}"
# mock LLM(OpenAI 兼容假端点;seed 模型模板 api_base 指向这里,验证 pod→LLM 链)
: "${PORT_MOCK_LLM:=65501}"

# ---- 数据与运行目录 ----
: "${DATA_DIR:=$RUN_DIR/data}"
: "${LOG_DIR:=$RUN_DIR/logs}"
: "${PID_DIR:=$RUN_DIR/pids}"

# ---- 播种账号 ----
: "${ADMIN_PASSWORD:=admin}"
: "${USER1_PASSWORD:=user1}"

# ---- 用户面后端(sqlite 模式) ----
MANAGER_DB_FILE="$DATA_DIR/manager.db"
GATEWAY_DB_FILE="$DATA_DIR/gateway.db"
# 注意:正斜杠。enterprise_backend 的 URL.create 遇反斜杠会百分号编码导致打不开库
USER_BACKEND_SQLITE_PATH="$MANAGER_DB_FILE"

# ---- 用户面只读账号(与全量版同一启动契约:manager 启动经
#      initialize_user_access 创建视图;sqlite 无账号/授权体系,该账号
#      在 sqlite 下不产生实际授权,仅保证与其他方言走同一创建路径) ----
: "${WEB_SERVER_DB_USER:=user_web_reader}"
: "${WEB_SERVER_DB_PASSWORD:=user_web_reader}"

# ---- pod 兼容垫片(sqlite 企业组合的 checkpointer/team_store 补丁) ----
: "${POD_SHIM_DIR:=$ROOT/pod_shim}"

# ---- git 分支(克隆/更新用) ----
: "${GATEWAY_BRANCH:=develop}"
: "${JIUWENSWARM_BRANCH:=develop}"
: "${RUNTIME_BRANCH:=develop}"
: "${GATEWAY_URL:=https://gitcode.com/openJiuwen/agent-gateway.git}"
: "${JIUWENSWARM_URL:=https://gitcode.com/openJiuwen/jiuwenswarm.git}"
: "${RUNTIME_URL:=https://gitcode.com/openJiuwen/agent-runtime.git}"

# ---- 用户面前端(在 jiuwenswarm 仓内) ----
USER_WEB_FRONTEND_DIR="$REPO_JIUWENSWARM/jiuwenswarm/channels/web/frontend"
USER_WEB_DIST="$USER_WEB_FRONTEND_DIR/dist"

# ---- 管理面(identity/manager/manager_web)—— 与 runtime 同属 agent-runtime 仓 ----
# 跟随 REPO_RUNTIME(clone 或 dev 检出),不单独设 dev 开关
IDENTITY_CENTER_DIR="$REPO_RUNTIME/applications/manager/identity_center"
MANAGER_SERVER_DIR="$REPO_RUNTIME/applications/manager/manager_server"
MANAGER_WEB_DIST="$REPO_RUNTIME/applications/manager/manager_web/dist"
