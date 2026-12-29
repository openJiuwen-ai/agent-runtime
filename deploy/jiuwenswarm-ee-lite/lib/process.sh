# jiuwenswarm-ee-lite-shell 公共函数

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
# shellcheck source=../config/env.sh
source "$ROOT/config/env.sh"

# 宿主环境检测(MSYS/Git Bash = Windows 侧;Linux 容器直接 POSIX 路径)
case "$(uname -s)" in
  MINGW*|MSYS*|CYGWIN*) _SHELL_WINDOWS=1 ;;
  *) _SHELL_WINDOWS=0 ;;
esac
# 路径转原生格式(Windows 下转混合斜杠,Linux 原样)
_to_native() {
  if (( _SHELL_WINDOWS )); then cygpath -m "$1"; else printf '%s' "$1"; fi
}

# venv 解释器路径:Windows venv 布局 = Scripts/python.exe,Linux = bin/python。
# 以实际存在优先(卷跨平台复用时自适应),都没有则按平台缺省(供"不存在"报错)。
venv_python() {
  local dir="$1" p
  for p in "$dir/bin/python" "$dir/Scripts/python.exe"; do
    [[ -f "$p" ]] && { printf '%s' "$p"; return 0; }
  done
  if (( _SHELL_WINDOWS )); then printf '%s/Scripts/python.exe' "$dir"; else printf '%s/bin/python' "$dir"; fi
}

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

# 打印任务日志尾部(CI/容器里 stdout 是唯一可见出口,失败必须带出内容)
_dump_task_log() {
  local f="$1" lines="${2:-40}"
  echo "----- 任务日志尾部($f 最后 $lines 行)-----"
  tail -n "$lines" "$f" 2>/dev/null || echo "(无日志文件)"
  echo
}

par_wait() {
  local rc=0 i
  for i in "${!_PAR_PIDS[@]}"; do
    local pid="${_PAR_PIDS[$i]}" name="${_PAR_NAMES[$i]}" log="${_PAR_LOGS[$i]}"
    if wait "$pid"; then
      info "[$name] 完成"
    else
      local ec; ec=$(cat "$log.exit" 2>/dev/null || echo '?')
      fail "[$name] 失败 exit=$ec (日志: $log)"
      _dump_task_log "$log"
      PAR_FAILED+=("$name"); rc=1
    fi
  done
  _PAR_PIDS=(); _PAR_NAMES=(); _PAR_LOGS=()
  return $rc
}

# 串行执行变体(与 par_run 同签名):立即执行并汇报,失败计入 PAR_FAILED
run_sync() {
  local name="$1" log="$2"; shift 2
  if "$@" >>"$log" 2>&1; then
    info "[$name] 完成"
  else
    fail "[$name] 失败 (日志: $log)"; PAR_FAILED+=("$name")
  fi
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

# ---- 按服务名停进程(读 pidfile + 按命令行签名树杀) ----
# pidfile 记录的是 MSYS/包装层 pid,对原生 python 进程不可靠(Windows 上
# kill 只达包装层,Linux 上也无树杀语义)——统一走 psutil 树杀
# (tools/kill_tree.py,按命令行签名匹配服务进程,连同子孙一起终止,
# Windows Git Bash 与 Linux 容器通用),再补一刀 pidfile 清理。
# 第 3 参数 = 该服务的命令行签名(见 tools/status_data.py SIGS 表)。
kill_pidfile() {
  local name="$1" pidfile="$2" sig="$3"
  if [[ -n "${sig:-}" && -n "${VENV_JIUWENSWARM_PY:-}" && -f "${VENV_JIUWENSWARM_PY}" \
        && -f "$ROOT/tools/kill_tree.py" ]]; then
    "$VENV_JIUWENSWARM_PY" "$ROOT/tools/kill_tree.py" "$sig" \
      | while IFS= read -r line; do info "[$name] $line"; done
  else
    warn "[$name] psutil 树杀不可用(venv 未同步),仅清 pidfile——如有原生残留请手动处理"
  fi
  local pid
  pid=$(cat "$pidfile" 2>/dev/null) || return 0
  [[ -z "$pid" ]] && return 0
  if kill "$pid" 2>/dev/null; then
    info "[$name] 已停止 pid=$pid"
  fi
  rm -f "$pidfile"
}
