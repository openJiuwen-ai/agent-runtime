# jiuwenswarm-ee-lite-shell 公共函数

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
# shellcheck source=../config/env.sh
source "$ROOT/config/env.sh"

LOG_DIR="$LOG_DIR"; PID_DIR="$PID_DIR"; DATA_DIR="$DATA_DIR"
mkdir -p "$LOG_DIR" "$PID_DIR" "$DATA_DIR"

# ---- 日志 ----
info()  { printf '\033[32m[info]\033[0m  %s\n' "$*"; }
warn()  { printf '\033[33m[warn]\033[0m  %s\n' "$*"; }
fail()  { printf '\033[31m[fail]\033[0m  %s\n' "$*"; }
step()  { printf '\033[36m[step]\033[0m  %s\n' "$*"; }

# ---- 并行任务:par_run <name> <logfile> <cmd...>;par_wait 汇总结果 ----
_PAR_PIDS=(); _PAR_NAMES=(); _PAR_LOGS=(); PAR_FAILED=()

par_run() {
  local name="$1" log="$2"; shift 2
  (
    "$@" >>"$log" 2>&1
    rc=$?
    echo "$rc" > "$log.exit"
    exit "$rc"   # 子 shell 必须带原退出码退出——否则 par_wait 永远把失败当成功
  ) &
  _PAR_PIDS+=($!); _PAR_NAMES+=("$name"); _PAR_LOGS+=("$log")
}

par_wait() {
  local rc=0 i
  for i in "${!_PAR_PIDS[@]}"; do
    local pid="${_PAR_PIDS[$i]}" name="${_PAR_NAMES[$i]}" log="${_PAR_LOGS[$i]}"
    if wait "$pid"; then
      info "[$name] 完成"
    else
      local ec; ec=$(cat "$log.exit" 2>/dev/null || echo '?')
      fail "[$name] 失败 exit=$ec (日志: $log)"; PAR_FAILED+=("$name"); rc=1
    fi
  done
  _PAR_PIDS=(); _PAR_NAMES=(); _PAR_LOGS=()
  return $rc
}

par_has_failed() { ((${#PAR_FAILED[@]} > 0)); }

# ---- 服务进程:spawn <name> <pidfile> <logfile> <cmd...> ----
spawn() {
  local name="$1" pidfile="$2" log="$3"; shift 3
  (
    "$@" >>"$log" 2>&1
  ) &
  echo $! > "$pidfile"
  info "[$name] 已拉起 pid=$(cat "$pidfile") 日志=$log"
}

# ---- 就绪等待:wait_http <url> <timeout_sec> <name> ----
wait_http() {
  local url="$1" timeout="$2" name="${3:-$url}" i
  for i in $(seq 1 "$timeout"); do
    local code
    code=$(curl -s -o /dev/null -w '%{http_code}' --max-time 3 "$url" 2>/dev/null)
    if [[ "$code" =~ ^[23] ]]; then
      info "[$name] 就绪 ($url → $code)"
      return 0
    fi
    sleep 1
  done
  fail "[$name] 就绪超时 ${timeout}s: $url"
  return 1
}

# ---- 按服务名停进程(读 pidfile;可选端口列表做原生进程树杀) ----
# pidfile 记录的是 MSYS pid(包装层)。MSYS kill 只对包装层生效,原生
# python 子进程会存活并继续占端口(MSYS kill 语义)——所以每个服务把
# 自己的监听端口传进来:先按端口找到真实 WINPID,taskkill //T //F 把
# 该服务整棵进程树(runtime 连同它 spawn 的 pod、mock 等)杀干净,再补
# 一刀 MSYS pid。
kill_pidfile() {
  local name="$1" pidfile="$2"; shift 2
  local port wpid
  for port in "$@"; do
    wpid=$(netstat -ano 2>/dev/null | awk -v p=":$port" '$2 ~ p"$" && $4=="LISTENING" {print $NF; exit}')
    if [[ -n "$wpid" ]]; then
      if taskkill //PID "$wpid" //T //F >/dev/null 2>&1; then
        info "[$name] 已树杀原生进程 WINPID=$wpid(端口 $port 及其子树)"
      fi
    fi
  done
  local pid
  pid=$(cat "$pidfile" 2>/dev/null) || return 0
  [[ -z "$pid" ]] && return 0
  if kill "$pid" 2>/dev/null; then
    info "[$name] 已停止 pid=$pid"
  fi
  rm -f "$pidfile"
}
