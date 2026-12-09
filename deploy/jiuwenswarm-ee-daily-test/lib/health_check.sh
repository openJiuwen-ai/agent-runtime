#!/usr/bin/env bash
# 步骤 5：检查所有组件是否启动成功（所有 pod Running 且 Ready）
set -uo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."
source ./conf/config.env

c_info() { printf "\033[36m[INFO]\033[0m %s\n" "$*"; }
c_ok()   { printf "\033[32m[ OK ]\033[0m %s\n" "$*"; }
c_err()  { printf "\033[31m[ERR ]\033[0m %s\n" "$*" >&2; }

# 返回未就绪 pod 列表（每行：podname ready状态 运行状态）
not_ready_pods() {
  kubectl get pods -n "$NAMESPACE" --no-headers 2>/dev/null | awk '
    {
      pod=$1; ready=$2; status=$3;
      n=split(ready,a,"/");
      if (status!="Running" || a[1]!=a[2]) printf "%s\t%s\t%s\n", pod, ready, status;
    }'
}

c_step() { printf "\n\033[1;35m==== %s ====\033[0m\n" "$*"; }
c_step "5. 健康检查：等待 $NAMESPACE 下所有 pod Running+Ready（最多 ${HEALTH_TIMEOUT}s）"

deadline=$(( SECONDS + HEALTH_TIMEOUT ))
last_bad=""
spin='|/-\'; i=0
while [ $SECONDS -lt $deadline ]; do
  total="$(kubectl get pods -n "$NAMESPACE" --no-headers 2>/dev/null | wc -l)"
  if [ "$total" -eq 0 ]; then
    printf "\r\033[36m[INFO]\033[0m 等待 pod 创建... %s   " "${spin:i%4:1}"; i=$((i+1))
    sleep 3; continue
  fi
  bad="$(not_ready_pods)"
  if [ -z "$bad" ]; then
    printf "\r\033[K"; c_ok "所有 $total 个 pod 已就绪"
    kubectl get pods -n "$NAMESPACE" -o wide 2>/dev/null
    exit 0
  fi
  if [ "$bad" != "$last_bad" ]; then
    printf "\n\033[36m[INFO]\033[0m 未就绪 pod:\n%s\n" "$bad" | sed 's/^/    /'
    last_bad="$bad"
  else
    printf "\r\033[36m[INFO]\033[0m 等待就绪... %s   " "${spin:i%4:1}"; i=$((i+1))
  fi
  # 若出现不可恢复状态直接失败
  if echo "$bad" | grep -qiE 'ImagePullBackOff|ErrImagePull|InvalidImageName'; then
    c_err "存在镜像拉取失败，无法通过健康检查："; echo "$bad" | sed 's/^/    /'
    exit 2
  fi
  sleep 5
done

c_err "超时：以下 pod 仍未就绪："; echo "$last_bad" | sed 's/^/    /'
kubectl get pods -n "$NAMESPACE" -o wide 2>/dev/null
exit 1
