#!/usr/bin/env bash
# common.sh —— lib/* 脚本公共探测函数（各 lib 脚本独立进程，按需 source）

# 是否 OpenShift 集群：探测集群 API——存在 config.openshift.io / route.openshift.io
# → 是（返回 0）；能连集群但无上述 API → 非（返回 1，确认 k8s）；
# kubectl api-resources 探测为空（kubectl 缺失/无 kubeconfig/连不上）→ 不判定（返回 2），
# 不缓存结论，交调用方处理（preflight 直接报错；与 var_handler.sh「探测失败保持原值兜底
# 默认 openshift」契约一致——误判 k8s 会把 OCP 的 CLUSTER_TYPE 改写掉，见 fetch_deploy.sh）。
# 结果进程内缓存（IS_OPENSHIFT），重复调用不重复探测
is_openshift() {
  if [ -z "${IS_OPENSHIFT:-}" ]; then
    local res
    res="$(kubectl api-resources 2>/dev/null || true)"
    if [[ "$res" == *config.openshift.io* || "$res" == *route.openshift.io* ]]; then
      IS_OPENSHIFT=1
      export IS_OPENSHIFT
    elif [ -n "$res" ]; then
      IS_OPENSHIFT=0
      export IS_OPENSHIFT
    else
      return 2    # 探测失败：不判定、不缓存，避免把「未知」当「k8s」传播
    fi
  fi
  [ "$IS_OPENSHIFT" = 1 ]
}
