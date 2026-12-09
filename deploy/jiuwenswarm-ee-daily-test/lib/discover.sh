#!/usr/bin/env bash
# 发现 NodePort，写出 .endpoints（供 web 脚本读取）
set -uo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."
source ./conf/config.env

c_info() { printf "\033[36m[INFO]\033[0m %s\n" "$*"; }
c_ok()   { printf "\033[32m[ OK ]\033[0m %s\n" "$*"; }
c_err()  { printf "\033[31m[ERR ]\033[0m %s\n" "$*" >&2; }

ENDPOINTS_FILE="${RUN_DIR:-.}/.endpoints"

# 取某 svc 的 NodePort（取第一个端口）
get_nodeport() {
  kubectl get svc -n "$NAMESPACE" "$1" -o jsonpath='{.spec.ports[0].nodePort}' 2>/dev/null
}

# 自动定位带某后缀的 svc
# 注意：`web-nodeport` 须排除 `manager-web-nodeport`（后者含前者子串）
# 用精确正则锚定：用户面 = jiuwenswarm-web-nodeport（前缀固定，非 manager-）
find_svc() {
  local suffix="$1"
  case "$suffix" in
    manager-web-nodeport) kubectl get svc -n "$NAMESPACE" -o name 2>/dev/null | sed 's#service/##' | grep -xE 'jiuwenswarm-manager-web-nodeport' | head -1 ;;
    web-nodeport)         kubectl get svc -n "$NAMESPACE" -o name 2>/dev/null | sed 's#service/##' | grep -xE 'jiuwenswarm-web-nodeport' | head -1 ;;
    *)                    kubectl get svc -n "$NAMESPACE" -o name 2>/dev/null | sed 's#service/##' | grep -E "${suffix}$" | head -1 ;;
  esac
}

# 选一个节点 IP（优先本机，否则取第一个节点）
pick_node_ip() {
  local local_ip; local_ip="$(hostname -I 2>/dev/null | awk '{print $1}')"
  local node_ips; node_ips="$(kubectl get nodes -o jsonpath='{range .items[*]}{.status.addresses[?(@.type=="InternalIP")].address}{" "}{end}' 2>/dev/null)"
  for ip in $node_ips; do
    if [ "$ip" = "$local_ip" ]; then echo "$ip"; return; fi
  done
  echo "$node_ips" | awk '{print $1}'
}

c_step() { printf "\n\033[1;35m==== %s ====\033[0m\n" "$*"; }
c_step "发现 NodePort"

# Web 访问 IP：PUBLIC_IP（conf/config.env）优先，留空则自动取节点内网 IP
NODE_IP="${PUBLIC_IP:-$(pick_node_ip)}"
[ -n "$NODE_IP" ] || { c_err "无法获取节点 IP"; exit 1; }

MGR_SVC="$(find_svc 'manager-web-nodeport')"
USR_SVC="$(find_svc 'web-nodeport')"
MGR_NP="$(get_nodeport "$MGR_SVC")"
USR_NP="$(get_nodeport "$USR_SVC")"

{
  echo "MANAGER_WEB_URL=http://${NODE_IP}:${MGR_NP}"
  echo "USER_WEB_URL=http://${NODE_IP}:${USR_NP}"
  echo "MANAGER_WEB_SVC=${MGR_SVC}"
  echo "USER_WEB_SVC=${USR_SVC}"
  echo "NODE_IP=${NODE_IP}"
} > "$ENDPOINTS_FILE"

c_info "节点 IP: $NODE_IP"
c_info "管理面 (admin): http://${NODE_IP}:${MGR_NP}  [svc=${MGR_SVC}]"
c_info "用户面 (user1): http://${NODE_IP}:${USR_NP}  [svc=${USR_SVC}]"

if [ -z "$MGR_NP" ] || [ -z "$USR_NP" ]; then
  c_err "未能发现 NodePort（管理面或用户面为空）"
  c_err "请确认部署完成且服务已暴露：kubectl get svc -n $NAMESPACE"
  cat "$ENDPOINTS_FILE"
  exit 1
fi

c_ok "已写入 $ENDPOINTS_FILE"
cat "$ENDPOINTS_FILE"
