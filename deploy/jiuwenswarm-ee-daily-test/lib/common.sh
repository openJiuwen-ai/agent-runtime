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

# ---------- 模板渲染（对齐部署工具 template_handler.sh 的 <<VAR>> 模式） ----------
# 提取模板中的 <<VAR>> 占位符（去重排序）
extract_placeholders() { # $1=模板文件 → stdout: 占位符列表
  grep -oE '<<[^>]+>>' "$1" | sort -u
}

# 渲染 <<VAR>> 占位符模板到 stdout：render_tpl <模板文件> <关联数组名>
# 占位符从模板自提取，值按同名键取自传入的关联数组（nameref，同部署工具 DEPLOY_VARS 用法）；
# 缺键报错 return 1；值转义 \ & |（sed 替换串与分隔符保留字符）后逐个替换
render_tpl() {
  local tpl="$1" ph var val
  local -n vars="$2"
  [ -f "$tpl" ] || return 1
  local -a seds=()
  for ph in $(extract_placeholders "$tpl"); do
    var="${ph#<<}"; var="${var%>>}"
    val="${vars[$var]:-}"
    [ -n "$val" ] || { printf '[ERR] render_tpl: 变量未设置: %s\n' "$var" >&2; return 1; }
    val="${val//\\/\\\\}"
    val="${val//&/\\&}"
    val="${val//|/\\|}"
    seds+=(-e "s|<<$var>>|$val|g")
  done
  sed "${seds[@]}" "$tpl"
}
