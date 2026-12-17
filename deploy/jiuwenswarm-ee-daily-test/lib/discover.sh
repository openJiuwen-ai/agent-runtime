#!/usr/bin/env bash
# 发现 web 暴露地址，写出 .endpoints（供 web 脚本读取）
#   OpenShift（探测到 route.openshift.io）→ Route：https://<host>；查不到报错
#   k8s → NodePort svc：http://<节点IP>:<port>；查不到报错
set -uo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."
source ./conf/config.env

c_info() { printf "\033[36m[INFO]\033[0m %s\n" "$*"; }
c_ok()   { printf "\033[32m[ OK ]\033[0m %s\n" "$*"; }
c_err()  { printf "\033[31m[ERR ]\033[0m %s\n" "$*" >&2; }
c_step() { printf "\n\033[1;35m==== %s ====\033[0m\n" "$*"; }

ENDPOINTS_FILE="${RUN_DIR:-.}/.endpoints"
source ./lib/common.sh

# 探测失败（无 kubectl/kubeconfig/API 不可达，TOKEN 免 oc 部署正是此场景）→ 报警退出：
# 形态未判定时不猜分支（误走 NodePort 会以误导性的「未发现 NodePort」报错收场）
_op_rc=0; is_openshift || _op_rc=$?
if [ "$_op_rc" -eq 2 ]; then
  c_err "无法判定集群形态（kubectl api-resources 探测为空）—— 请检查 kubeconfig/kubectl 是否可用（或集群连通性）"
  exit 1
fi

if [ "$_op_rc" -eq 0 ]; then
  c_step "发现 Route（OpenShift 形态）"
  MGR_HOST="$(kubectl get route jiuwenswarm-manager-web -n "$NAMESPACE" -o jsonpath='{.spec.host}' 2>/dev/null)"
  USR_HOST="$(kubectl get route jiuwenswarm-web -n "$NAMESPACE" -o jsonpath='{.spec.host}' 2>/dev/null)"
  if [ -z "$MGR_HOST" ] || [ -z "$USR_HOST" ]; then
    c_err "未发现 Route（管理面或用户面为空）：kubectl get route -n $NAMESPACE"
    exit 1
  fi
  MGR_URL="https://${MGR_HOST}"
  USR_URL="https://${USR_HOST}"
  MGR_SVC="route/jiuwenswarm-manager-web"
  USR_SVC="route/jiuwenswarm-web"
else
  c_step "发现 NodePort"
  NODE_IP="${PUBLIC_IP:-$(hostname -I 2>/dev/null | awk '{print $1}')}"
  [ -n "$NODE_IP" ] || NODE_IP="$(kubectl get nodes -o jsonpath='{.items[0].status.addresses[?(@.type=="InternalIP")].address}' 2>/dev/null)"
  # 两个来源均为空时不校验会拼出 http://:port 写进 .endpoints，错误拖到 web 步骤才暴露
  [ -n "$NODE_IP" ] || { c_err "无法获取节点 IP（hostname -I 与 kubectl get nodes InternalIP 均为空）—— 可在 conf/config.env 设 PUBLIC_IP 后重试"; exit 1; }
  MGR_NP="$(kubectl get svc jiuwenswarm-manager-web-nodeport -n "$NAMESPACE" -o jsonpath='{.spec.ports[0].nodePort}' 2>/dev/null)"
  USR_NP="$(kubectl get svc jiuwenswarm-web-nodeport -n "$NAMESPACE" -o jsonpath='{.spec.ports[0].nodePort}' 2>/dev/null)"
  if [ -z "$MGR_NP" ] || [ -z "$USR_NP" ]; then
    c_err "未发现 NodePort（管理面或用户面为空）：kubectl get svc -n $NAMESPACE"
    exit 1
  fi
  MGR_URL="http://${NODE_IP}:${MGR_NP}"
  USR_URL="http://${NODE_IP}:${USR_NP}"
  MGR_SVC="jiuwenswarm-manager-web-nodeport"
  USR_SVC="jiuwenswarm-web-nodeport"
fi

{
  echo "MANAGER_WEB_URL=${MGR_URL}"
  echo "USER_WEB_URL=${USR_URL}"
  echo "MANAGER_WEB_SVC=${MGR_SVC}"
  echo "USER_WEB_SVC=${USR_SVC}"
  # NODE_IP 仅 k8s/NodePort 形态有意义；Route 域名访问时不输出
  [ -n "${NODE_IP:-}" ] && echo "NODE_IP=${NODE_IP}"
} > "$ENDPOINTS_FILE"

c_info "管理面 (admin): ${MGR_URL}  [${MGR_SVC}]"
c_info "用户面 (user1): ${USR_URL}  [${USR_SVC}]"
if [ -z "${NODE_IP:-}" ] && ! getent hosts "${MGR_URL#https://}" >/dev/null 2>&1; then
  c_info "提示：Route 域名本机解析不了时，把「<ingress节点IP> ${MGR_URL#https://}」写入 /etc/hosts"
fi
c_ok "已写入 $ENDPOINTS_FILE"
cat "$ENDPOINTS_FILE"
