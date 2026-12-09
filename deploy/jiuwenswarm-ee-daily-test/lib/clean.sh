#!/usr/bin/env bash
# 步骤 1：清理环境
#   1.1 删除集群所有节点上 tag=<VERSION> 的镜像（VERSION 来自 config.env）
#   1.2 删除命名空间 jiuwenswarmtest
#   1.3 删除数据库里所有库名含 jiuwenswarmtest 的库
set -uo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."
source ./conf/config.env

LOCAL_IPS="$(hostname -I 2>/dev/null)"
NODE_LIST="$(kubectl get nodes -o jsonpath='{range .items[*]}{.metadata.name}{","}{.status.addresses[?(@.type=="InternalIP")].address}{"\n"}{end}' 2>/dev/null)"

c_info() { printf "\033[36m[INFO]\033[0m %s\n" "$*"; }
c_ok()   { printf "\033[32m[ OK ]\033[0m %s\n" "$*"; }
c_warn() { printf "\033[33m[WARN]\033[0m %s\n" "$*" >&2; }

# ---------- 1.1 清理镜像 ----------
# 精确匹配 tag 为 :<VERSION> 的镜像（repo:<VERSION> 或 repo:<VERSION>@sha256:...）
# 由 config.env 的 VERSION 推导（如 0.0.1 → ':0\.0\.1($|@)'），只删点号需转义
IMG_VERSION_RE="$(printf '%s' "${VERSION:-0.0.1}" | sed 's/[.]/\\./g')"
IMG_PATTERN=":${IMG_VERSION_RE}(\$|@)"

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
if [ -n "${DEPLOY_DIR:-}" ]; then
  c_ok "DEPLOY_DIR 场景：跳过镜像清理（镜像可能正被使用）"
else
  c_step "1.1 删除所有节点上 tag=:${VERSION} 的镜像（精确匹配）"
  if [ -z "$NODE_LIST" ]; then
    c_warn "无法获取节点列表，仅清理本机"
    clean_images_on "$(hostname -I | awk '{print $1}')"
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
      kubectl get namespace "$NAMESPACE" -o json \
        | python3 -c "import sys,json;d=json.load(sys.stdin);d['metadata']['finalizers']=[];json.dump(d,sys.stdout)" \
        | kubectl replace --raw "/api/v1/namespaces/$NAMESPACE/finalize" -f - >/dev/null 2>&1 || true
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
