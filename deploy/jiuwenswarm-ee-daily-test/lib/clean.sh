#!/usr/bin/env bash
# 步骤 1：清理环境
#   1.1 删除集群所有节点上 tag=<VERSION> 的镜像（VERSION 来自 config.env）
#   1.2 删除命名空间 jiuwenswarmtest
#   1.3 删除数据库里所有库名含 jiuwenswarmtest 的库
set -uo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."
source ./conf/config.env
source ./lib/common.sh

LOCAL_IPS="$(hostname -I 2>/dev/null)"
NODE_LIST="$(kubectl get nodes -o jsonpath='{range .items[*]}{.metadata.name}{","}{.status.addresses[?(@.type=="InternalIP")].address}{"\n"}{end}' 2>/dev/null)"

c_info() { printf "\033[36m[INFO]\033[0m %s\n" "$*"; }
c_ok()   { printf "\033[32m[ OK ]\033[0m %s\n" "$*"; }
c_warn() { printf "\033[33m[WARN]\033[0m %s\n" "$*" >&2; }
c_err()  { printf "\033[31m[ERR ]\033[0m %s\n" "$*" >&2; }

# ---------- 1.1 清理镜像 ----------
# 精确匹配 tag 为 :<VERSION> 的镜像（repo:<VERSION> 或 repo:<VERSION>@sha256:...）
# 由 config.env 的 VERSION 推导（如 0.0.1 → ':0\.0\.1($|@)'），只删点号需转义
IMG_VERSION_RE="$(printf '%s' "${VERSION:-0.0.1}" | sed 's/[.]/\\./g')"
IMG_PATTERN=":${IMG_VERSION_RE}(\$|@)"

# 节点内执行的清理脚本正文（POSIX sh；IMG_PATTERN 由调用方内嵌）
NODE_CLEAN_BODY='
sock=""
for s in /run/crio/crio.sock /run/containerd/containerd.sock; do
  [ -S "$s" ] && sock="$s" && break
done
[ -n "$sock" ] || { echo "未找到 CRI socket"; exit 1; }
case "$sock" in
  *crio.sock)
    command -v crictl >/dev/null 2>&1 || { echo "未找到 crictl"; exit 1; }
    refs=$(crictl -r "unix://$sock" images | awk '"'"'NR>1 {print $1":"$2}'"'"' | grep -E "$IMG_PATTERN") ;;
  *containerd.sock)
    command -v ctr >/dev/null 2>&1 || { echo "未找到 ctr"; exit 1; }
    refs=$(ctr -n k8s.io images ls -q | grep -E "$IMG_PATTERN") ;;
esac
if [ -z "$refs" ]; then
  echo "无匹配镜像"
  exit 0
fi
echo "$refs" | while IFS= read -r ref; do
  if case "$sock" in *crio.sock) crictl -r "unix://$sock" rmi "$ref";; *) ctr -n k8s.io images rm "$ref";; esac >/dev/null 2>&1; then
    echo "已删除: $ref"
  else
    echo "跳过（使用中或失败）: $ref"
  fi
done
'


# 清理通道：纯 kubectl——在目标节点起一次性特权 Pod（hostPath 挂节点根目录，
# chroot 进节点清理：containerd 用 ctr（随 containerd 自带），CRI-O 用 crictl），
# k8s / OpenShift 通用，无需 oc 命令、SSH 密钥或节点预装 crictl。
# Pod 清单模板：conf/imgclean-pod.template.yaml（<<VAR>> 占位符，渲染后 kubectl create -f -）
# 调试用镜像需含 chroot（busybox/alpine 均可）；可用 DEBUG_IMAGE 覆盖。
case "${ARCH:-}" in
  arm64) DEBUG_IMAGE="${DEBUG_IMAGE:-swr.cn-north-4.myhuaweicloud.com/openjiuwen/redis-arm64:7-alpine}" ;;
  *)     DEBUG_IMAGE="${DEBUG_IMAGE:-swr.cn-north-4.myhuaweicloud.com/openjiuwen/redis-amd64:7-alpine}" ;;
esac

USE_KUBECTL_NODE=0
if command -v kubectl >/dev/null 2>&1 \
  && kubectl auth can-i create pods -n default >/dev/null 2>&1; then
  USE_KUBECTL_NODE=1
fi

clean_images_node_pod() { # $1=节点名 → 一次性特权 Pod 进节点清理；失败 return 1 走 ssh 回退
  local node="$1" b64 safe pod tpl phase logs i
  safe="$(printf '%s' "$node" | tr 'A-Z' 'a-z' | tr -c 'a-z0-9-' '-' | sed 's/-\+$//')"
  pod="imgclean-${safe}-$(date +%s)"
  b64="$(printf 'IMG_PATTERN=%s\n%s' "'$IMG_PATTERN'" "$NODE_CLEAN_BODY" | base64 -w0)"
  c_info "[kubectl pod $node] 清理 tag=:${CLEAN_PATTERN_VERSION} 镜像"
  tpl="conf/imgclean-pod.template.yaml"
  [ -f "$tpl" ] || { c_warn "[$node] 缺少 Pod 模板 $tpl"; return 1; }
  local -A tpl_vars=(
    [POD_NAME]="$pod" [NODE_NAME]="$node" [IMAGE]="$DEBUG_IMAGE" [SCRIPT_B64]="$b64"
  )
  render_tpl "$tpl" tpl_vars \
    | kubectl create -f - >/dev/null 2>&1 \
    || { c_warn "[$node] 清理 Pod 创建失败（RBAC/PSC？）"; return 1; }
  phase=""
  for i in $(seq 1 50); do
    phase="$(kubectl get pod "$pod" -n default -o jsonpath='{.status.phase}' 2>/dev/null || true)"
    case "$phase" in Succeeded|Failed) break;; esac
    sleep 3
  done
  logs="$(kubectl logs "$pod" -n default 2>/dev/null || true)"
  kubectl delete pod "$pod" -n default --force --grace-period=0 --ignore-not-found >/dev/null 2>&1 || true
  # 未找到(CRI socket/crictl/ctr) 是 NODE_CLEAN_BODY 的失败出口(exit 1)，不算成功：
  # 命中就走 else（warn + return 1）回退 SSH 通道，否则节点缺 CRI 工具时旧镜像
  # 未清理却报成功，且跳过 ssh 回退
  if printf '%s' "$logs" | grep -qE "^(已删除|跳过|无匹配)"; then
    printf '%s\n' "$logs" | while IFS= read -r line; do [ -n "$line" ] && c_info "[$node] $line"; done
    return 0
  fi
  c_warn "[$node] 清理 Pod 未产出结果（phase=${phase:-未知}，镜像拉取或节点调度失败？）"
  printf '%s\n' "$logs" | tail -3 | while IFS= read -r line; do [ -n "$line" ] && c_warn "[$node] $line"; done
  return 1
}

clean_images_on() {
  local ip="$1"
  if echo "$LOCAL_IPS" | grep -qw "$ip"; then
    c_info "[local $ip] 清理 tag=:${VERSION} 镜像"
    ctr -n k8s.io images ls -q | grep -E "$IMG_PATTERN" | xargs -r ctr -n k8s.io images rm 2>&1 | tail -5 || true
  else
    c_info "[remote $ip] 通过 ssh 清理 tag=:${VERSION} 镜像"
    ssh $SSH_OPTS "$ip" "ctr -n k8s.io images ls -q | grep -E '$IMG_PATTERN' | xargs -r ctr -n k8s.io images rm" 2>&1 | tail -5 \
      || c_warn "ssh 到 $ip 失败，跳过该节点"
  fi
}

c_step() { printf "\n\033[1;35m==== %s ====\033[0m\n" "$*"; }

# DEPLOY_DIR 场景（使用预置部署目录）：跳过镜像清理——
# 该场景下镜像很可能正被运行中的环境使用，删除会影响他人；其余清理照常
# 镜像清理模式决策（仅 pattern 按 tag 匹配，杜绝全清单误删）：
#   DEPLOY_DIR + FORCE — 以预置 .env.custom 的 VERSION 字段为准，只清理对应 tag 的镜像
#                        （基础服务等其它 tag 一律不动；未定义 VERSION 字段则跳过）
#   每日构建           — 按 tag=:${VERSION}（DAILY_BUILD_VERSION）匹配清理
#   其余               — 跳过（DEPLOY_DIR 预置 / 非每日构建，未设 FORCE_IMAGE_CLEAN=1）
CLEAN_MODE=""
CLEAN_PATTERN_VERSION=""
if [ "${FORCE_IMAGE_CLEAN:-0}" = "1" ]; then
  if [ -n "${DEPLOY_DIR:-}" ]; then
    CLEAN_PATTERN_VERSION=""
    [ -f "${DEPLOY_DIR}/.env.custom" ] && \
      CLEAN_PATTERN_VERSION="$(grep -E '^VERSION=' "${DEPLOY_DIR}/.env.custom" | head -n1 | sed -E 's/^VERSION="?([^"]*)"?.*/\1/' | tr -d '[:space:]')"
    if [ -n "$CLEAN_PATTERN_VERSION" ]; then
      CLEAN_MODE="pattern"
      IMG_PATTERN=":$(printf '%s' "$CLEAN_PATTERN_VERSION" | sed 's/[.]/\\./g')(\$|@)"
      c_warn "FORCE_IMAGE_CLEAN=1：按预置 .env.custom 的 VERSION=${CLEAN_PATTERN_VERSION} 清理对应 tag 镜像"
    else
      c_warn "FORCE_IMAGE_CLEAN=1：预置 .env.custom 未定义 VERSION 字段（如 VERSION=\"0.0.50s\"），跳过镜像清理"
    fi
  else
    CLEAN_PATTERN_VERSION="${VERSION:-0.0.1}"
    CLEAN_MODE="pattern"
    c_warn "FORCE_IMAGE_CLEAN=1：强制清理镜像（忽略非每日构建限制，使用中镜像仍会被运行时拒绝）"
  fi
elif [ -n "${DEPLOY_DIR:-}" ]; then
  c_ok "DEPLOY_DIR 场景：跳过镜像清理（镜像可能正被使用；FORCE_IMAGE_CLEAN=1 可强制）"
elif [ "${VERSION:-}" != "${DAILY_BUILD_VERSION:-0.0.1}" ]; then
  # 只清理每日构建版本（DAILY_BUILD_VERSION，默认 0.0.1）的镜像；测试发布/beta 版本
  # （如 0.1.0.beta01）时镜像可能是正式产物或他人环境在用，一律不删
  c_ok "非每日构建版本（VERSION=${VERSION} ≠ ${DAILY_BUILD_VERSION}）：跳过镜像清理（FORCE_IMAGE_CLEAN=1 可强制）"
else
  CLEAN_PATTERN_VERSION="${VERSION:-0.0.1}"
  CLEAN_MODE="pattern"
fi

if [ -z "$CLEAN_MODE" ]; then
  c_ok "镜像清理跳过"
else
  c_step "1.1 删除所有节点上 tag=:${CLEAN_PATTERN_VERSION} 的镜像（精确匹配）"
  if [ "$CLEAN_MODE" = "pattern" ] && [ -n "${DEPLOY_DIR:-}" ]; then
    c_info "清理范围：仅 tag=:${CLEAN_PATTERN_VERSION}（来源：预置 .env.custom 的 VERSION 字段）"
  fi
  # NODE_LIST 为空必须先兜底：受限账号（auth can-i create pods 可过但 get nodes 被拒）
  # 或 API 抖动时 NODE_LIST 为空而 USE_KUBECTL_NODE=1，若先走通道分支则循环 0 次、
  # 既不清理也不告警地落到「镜像清理完成」——SSH 通道同样依赖 NODE_LIST 里的 IP，
  # 拿不到节点列表时两种通道都只剩清理本机一条路
  if [ -z "$NODE_LIST" ]; then
    c_warn "无法获取节点列表，仅清理本机"
    clean_images_on "$(hostname -I | awk '{print $1}')"
  elif [ "$USE_KUBECTL_NODE" = 1 ]; then
    c_info "kubectl 一次性特权 Pod 通道（免 SSH/oc，CRI-O/containerd 自动适配）"
    while IFS=, read -r name ip; do
      [ -n "$name" ] || continue
      clean_images_node_pod "$name" && continue
      [ -n "$ip" ] && clean_images_on "$ip"
    done <<< "$NODE_LIST"
  else
    while IFS=, read -r name ip; do
      [ -n "$ip" ] && clean_images_on "$ip"
    done <<< "$NODE_LIST"
  fi
  c_ok "镜像清理完成"
fi

# ---------- 1.2 删除命名空间 ----------
c_step "1.2 删除命名空间 $NAMESPACE"
if kubectl get namespace "$NAMESPACE" >/dev/null 2>&1; then
  # 先删除命名空间内可能残留的 finalizer 卡住资源
  kubectl delete namespace "$NAMESPACE" --ignore-not-found --wait=false >/dev/null 2>&1 || true
  # 等待最多 60s
  for _ in $(seq 1 12); do
    if ! kubectl get namespace "$NAMESPACE" >/dev/null 2>&1; then break; fi
    phase="$(kubectl get namespace "$NAMESPACE" -o jsonpath='{.status.phase}' 2>/dev/null || true)"
    if [ "$phase" = "Terminating" ]; then
      c_warn "namespace 处于 Terminating，尝试 patch 清 finalizer..."
      # 与上面的存在性检查之间存在竞态：恰好删净时 get 为空，直接管道会让
      # python json.load 抛 JSONDecodeError 堆栈——先落变量，非空才 finalize
      ns_json="$(kubectl get namespace "$NAMESPACE" -o json 2>/dev/null || true)"
      if [ -n "$ns_json" ]; then
        printf '%s' "$ns_json" \
          | python3 -c "import sys,json;d=json.load(sys.stdin);d['metadata']['finalizers']=[];json.dump(d,sys.stdout)" \
          | kubectl replace --raw "/api/v1/namespaces/$NAMESPACE/finalize" -f - >/dev/null 2>&1 || true
      fi
    fi
    sleep 5
  done
  if kubectl get namespace "$NAMESPACE" >/dev/null 2>&1; then
    c_warn "namespace 仍未删除，强制删除中"
    kubectl delete namespace "$NAMESPACE" --grace-period=0 --force >/dev/null 2>&1 || true
  fi
  # 强制删除为异步操作：轮询等待命名空间真正消失（最多 15s）再判定成败
  for _ in $(seq 1 5); do
    kubectl get namespace "$NAMESPACE" >/dev/null 2>&1 || break
    sleep 3
  done
  if kubectl get namespace "$NAMESPACE" >/dev/null 2>&1; then
    c_err "命名空间 $NAMESPACE 仍未删除（可能被 finalizer 卡住）——后续部署大概率失败，主流程中止"
    c_err "人工检查：kubectl get namespace \"$NAMESPACE\" -o yaml  # 查看残留 finalizer 与未清理资源"
    exit 1
  fi
  c_ok "命名空间已删除"
else
  c_ok "命名空间不存在，跳过"
fi

# ---------- 1.3 删除数据库（可选，默认开启）----------
c_step "1.3 删除库名含 $NAMESPACE 的数据库"
if [ "${CLEAN_DB:-1}" != "1" ]; then
  c_ok "已跳过数据库清理（CLEAN_DB=${CLEAN_DB:-1}）。保留数据库以测试兼容性"
else
  c_info "CLEAN_DB=1，将删除库名含 $NAMESPACE 的数据库"
  DBS="$(kubectl exec -n "$DB_NS" "$DB_POD" -- mariadb -u"$DB_USER" -p"$DB_PASS" -N -e "SHOW DATABASES LIKE '%${NAMESPACE}%';" 2>/dev/null || true)"
  if [ -z "$DBS" ]; then
    c_ok "无匹配数据库，跳过"
  else
    for db in $DBS; do
      c_info "DROP DATABASE \`$db\`"
      kubectl exec -n "$DB_NS" "$DB_POD" -- mariadb -u"$DB_USER" -p"$DB_PASS" -e "DROP DATABASE \`$db\`;" 2>&1 \
        | grep -v "Using a password" || true
    done
    c_ok "数据库清理完成"
  fi
fi

echo
c_ok "清理步骤全部完成"
