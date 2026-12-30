---
id: B_20261230_1833_render-only-cluster-lookups
title: Web 离线渲染受当前集群 Service 和 DNS 影响
type: B
author: sapeurs
author_email: chuan_hui_w@163.com
modules: [deploy]
files:
  - deploy/jiuwenswarm-ee/k8s_handler.sh
  - deploy/jiuwenswarm-ee/var_handler.sh
  - deploy/jiuwenswarm-ee/tests/test_render_only_cluster.py
designs: []
design_note: 按既有离线渲染约定修复 agent-runtime Issue 275。
---

# Web 离线渲染受当前集群 Service 和 DNS 影响

在 `ee16aae90a81` 上执行 `bash deploy.sh up web --render-only`。测试环境为 GNU Bash 5.3.20 与 yq 4.55.1 的 WebAssembly 版本。用模拟的 kubectl 返回其他命名空间占用 30411、本命名空间的 Web Service 持有 32123。配置固定端口 30411 时渲染报冲突，留空且范围为 30411 至 30420 时生成的清单却使用 32123。两次都查询了集群 DNS 和 Service。

离线分支在 `check_vars` 之后执行，DNS 探测发生在此前。模板渲染后的 `apply_k8s_extras` 又调用 `ensure_node_port` 查询 Service。两处均需在查询前检查 `RENDER_ONLY`。离线时仍检查本机监听和本次已分配的端口，保留显式配置及本机 DNS 回退。实际部署在未指定端口时仍优先复用同一命名空间的同名服务端口。

修复后两次渲染均生成端口为 30411 的 Web Service，模拟 kubectl 的调用记录为空。`test_render_only_cluster.py` 同时检查实际部署模式的跨命名空间冲突、同名服务端口复用和 DNS 取值。实际部署模式仅测试分配和解析函数，不创建集群资源。
