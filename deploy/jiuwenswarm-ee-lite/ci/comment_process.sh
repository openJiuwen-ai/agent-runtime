#!/usr/bin/env bash
# comment_process.sh —— 从 PR 评论中解析门禁重跑参数(三仓 URL/BRANCH)并导出。
#
# 评论格式(评论区中部,ci-pipeline 触发词后的 HTML 注释块):
#   ci-pipeline
#   <!--
#   RUNTIME_URL=https://gitcode.com/openJiuwen/agent-runtime.git
#   RUNTIME_BRANCH=feature/xxx
#   GATEWAY_URL=...
#   GATEWAY_BRANCH=...
#   JIUWENCLAW_URL=...
#   JIUWENCLAW_BRANCH=...
#   -->
# 解析规则:
#   - 只认上述六个键,块内其他行忽略
#   - 键缺失或值为空 → 不设置(回落 .env.custom/环境变量/默认组合)
#   - 没有 ci-pipeline 段或格式不完整 → 不设置任何变量,正常退出(默认组合)
#
# 用法:
#   用法1(source): source ci/comment_process.sh
#       —— 变量导出到当前 shell,后续脚本(如 runtime.sh)直接可用
#   用法2(exec):   bash ci/comment_process.sh <命令...>
#       —— 导出后执行 <命令...>(如 bash ci/runtime.sh)
# 评论来源:环境变量 ${COMMENT}(CI 平台把 PR 评论原文注入该变量)。
# 注意:本脚本常被 source(变量导出到调用方),故不使用 set -u/-e——
# shell 选项会随 source 泄漏进调用方,未设置变量的引用会把 CI 步骤炸掉。
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

_KEYS=(RUNTIME_URL RUNTIME_BRANCH GATEWAY_URL GATEWAY_BRANCH JIUWENCLAW_URL JIUWENCLAW_BRANCH)
_SET_COUNT=0

_trim() {
  local s="$1"
  s="${s#"${s%%[![:space:]]*}"}"
  printf '%s' "${s%"${s##*[![:space:]]}"}"
}

# ---- 评论来源:环境变量 ${COMMENT} ----
_body="${COMMENT:-}"
if [[ -z "$_body" ]]; then
  echo "[comment] 环境变量 COMMENT 为空——未解析到重跑参数,其余两仓使用默认组合"
fi
echo $_body

# ---- 两段式状态机:找 ci-pipeline → 找 <!-- 块 → 收集 KEY=VALUE ----
_state=0
RUNTIME_URL="" RUNTIME_BRANCH="" GATEWAY_URL="" GATEWAY_BRANCH="" JIUWENCLAW_URL="" JIUWENCLAW_BRANCH=""
_parsed=0
while IFS= read -r _line; do
  _line="$(_trim "${_line%$'\r'}")"
  case "$_state" in
    0) [[ "$_line" == *ci-pipeline* ]] && _state=1 ;;
    1) [[ "$_line" == *"<!--"* ]] && _state=2 ;;
    2)
      [[ "$_line" == *"-->"* ]] && break
      [[ "$_line" == *=* ]] || continue
      _key="$(_trim "${_line%%=*}")"
      _val="$(_trim "${_line#*=}")"
      _ok=""
      for k in "${_KEYS[@]}"; do [[ "$_key" == "$k" ]] && _ok=1; done
      [[ -n "$_ok" ]] || continue            # 块内其他键忽略
      [[ -n "$_val" ]] || continue           # 空值视为未提供
      printf -v "$_key" '%s' "$_val"         # 写入对应变量(结尾统一 export)
      _parsed=$((_parsed + 1))
      echo "[comment] 解析到 $_key=$_val"
      ;;
  esac
done <<< "$_body"

# ---- 六个变量统一 export 到对应环境变量 ----
for k in "${_KEYS[@]}"; do
  _v="${!k:-}"
  if [[ -n "$_v" ]]; then
    export "$k=$_v"
    echo "[comment] export $k=$_v"
  else
    export "$k="
    echo "[comment] export $k=(空,评论未提供——回落 .env.custom/环境变量/默认值)"
  fi
done
echo "[comment] 解析完成:评论提供 $_parsed/6 个参数"

# ---- 收尾:source 时交还调用方;exec 时执行后续命令 ----
unset _state _line _key _val _ok _body _parsed _v _SET_COUNT _KEYS _trim
if [[ "${BASH_SOURCE[0]}" != "$0" ]]; then
  return 0
fi
if (( $# )); then
  echo "[comment] 执行: $*"
  exec "$@"
fi
exit 0
