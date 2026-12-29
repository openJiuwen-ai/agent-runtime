#!/usr/bin/env bash
# comment_process.sh —— 从 PR 评论(webhook 原文或纯文本)中解析门禁重跑参数
# (三仓 URL/BRANCH)并导出到环境变量。
#
# 评论来源:环境变量 ${COMMENT}。两种形态都支持:
#   ① 纯文本:
#      ci-pipeline
#      <!--
#      JIUWENSWARM_URL=https://gitcode.com/cyz95/jiuwenswarm.git
#      JIUWENSWARM_BRANCH=develop
#      -->
#   ② GitCode webhook JSON(CI 原样注入):自动提取
#      object_attributes.note(缺失回落 merge_request.description)——
#      JSON 里换行是 \n 转义,必须先还原成真实换行再解析。
#
# 解析规则:
#   - 取【最后一个】ci-pipeline 出现位置,解析其后的六个变量
#     (RUNTIME_URL/RUNTIME_BRANCH/GATEWAY_URL/GATEWAY_BRANCH/
#      JIUWENSWARM_URL/JIUWENSWARM_BRANCH)
#   - 后续内容可被 <!-- --> 包裹(取块内);无包裹则解析剩余全文
#   - 只认上述六个键,其他行忽略;键缺失或值为空 → 该变量不设置
#   - 没有 ci-pipeline 段 → 不设置任何变量,正常退出(默认组合)
#
# 用法:
#   用法1(source): source ci/comment_process.sh
#       —— 变量导出到当前 shell,后续脚本(如 runtime.sh)直接可用
#   用法2(exec):   bash ci/comment_process.sh <命令...>
#       —— 导出后执行 <命令...>(如 bash ci/runtime.sh)
# 注意:本脚本常被 source(变量导出到调用方),故不使用 set -u/-e——
# shell 选项会随 source 泄漏进调用方,未设置变量的引用会把 CI 步骤炸掉。
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

_KEYS=(RUNTIME_URL RUNTIME_BRANCH GATEWAY_URL GATEWAY_BRANCH JIUWENSWARM_URL JIUWENSWARM_BRANCH)
_parsed=0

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

# ---- webhook JSON 形态:提取评论正文(object_attributes.note) ----
# JSON 里换行是 \n 转义,必须还原成真实换行,逐行解析才有意义。
# 经临时文件传递 + 显式 utf-8 读取:Windows 原生 python 的 stdin 默认
# GBK/cp936,直接喂 herestring 会把中文/引号转码坏导致 json 解析失败。
if [[ "$_body" == *'"object_attributes"'* ]]; then
  _py=""
  # 候选解释器必须实际可执行——Windows 的 Store 存根 python3 存在但空转
  for _cand in python3 python; do
    if command -v "$_cand" >/dev/null 2>&1 && "$_cand" -c 'print(1)' >/dev/null 2>&1; then
      _py="$_cand"
      break
    fi
  done
  if [[ -n "$_py" ]]; then
    _tmpfile="$(mktemp "${TMPDIR:-/tmp}/comment-body.XXXXXX" 2>/dev/null)" \
      || _tmpfile="$ROOT/run/comment-body.$$"
    [[ -d "$(dirname "$_tmpfile")" ]] || mkdir -p "$(dirname "$_tmpfile")"
    printf '%s' "$_body" > "$_tmpfile"
    _extracted="$("$_py" -c '
import json, sys
p = sys.argv[1]
with open(p, encoding="utf-8") as fh:
    raw = fh.read()
try:
    data = json.loads(raw)
except Exception:
    sys.stdout.buffer.write(raw.encode("utf-8", errors="replace"))
    sys.exit(0)
out = raw
oa = data.get("object_attributes") if isinstance(data, dict) else None
if isinstance(oa, dict) and oa.get("note"):
    out = oa["note"]
else:
    mr = data.get("merge_request") if isinstance(data, dict) else None
    if isinstance(mr, dict) and mr.get("description"):
        out = mr["description"]
sys.stdout.buffer.write(out.encode("utf-8", errors="replace"))
' "$_tmpfile" 2>/dev/null)" && [[ -n "$_extracted" ]] && _body="$_extracted"
    rm -f "$_tmpfile"
    echo "[comment] 检测到 webhook JSON,已提取评论正文"
  else
    echo "[comment] 警告:检测到 JSON 但环境无 python,按原文解析" >&2
  fi
fi

# ---- 取最后一个 ci-pipeline,解析其后内容 ----
# ${##*ci-pipeline}:贪婪截取最后一个 ci-pipeline 之后的全部文本
_rest="${_body##*ci-pipeline}"
if [[ "$_rest" == "$_body" ]]; then
  echo "[comment] 评论中无 ci-pipeline 段——未解析到重跑参数,其余两仓使用默认组合"
else
  # 后续内容可被 <!-- --> 包裹:有则取块内;无 --> 时取到末尾
  if [[ "$_rest" == *"<!--"* ]]; then
    _rest="${_rest#*<!--}"
    _rest="${_rest%%-->*}"
  fi
  while IFS= read -r _line; do
    _line="$(_trim "${_line%$'\r'}")"
    [[ "$_line" == *=* ]] || continue
    _key="$(_trim "${_line%%=*}")"
    _val="$(_trim "${_line#*=}")"
    _ok=""
    for k in "${_KEYS[@]}"; do [[ "$_key" == "$k" ]] && _ok=1; done
    [[ -n "$_ok" ]] || continue            # 其他键忽略
    [[ -n "$_val" ]] || continue           # 空值视为未提供
    printf -v "$_key" '%s' "$_val"         # 写入对应变量(结尾统一 export)
    _parsed=$((_parsed + 1))
    echo "[comment] 解析到 $_key=$_val"
  done <<< "$_rest"
fi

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
unset _state _line _key _val _ok _body _rest _parsed _v _py _extracted _KEYS _trim
if [[ "${BASH_SOURCE[0]}" != "$0" ]]; then
  return 0
fi
if (( $# )); then
  echo "[comment] 执行: $*"
  exec "$@"
fi
exit 0
