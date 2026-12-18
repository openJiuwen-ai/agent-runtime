---
id: F_20261217_1154_ee-agent-memory-deploy
title: JiuwenSwarm 企业版随产品部署 Agent Memory
type: F
author: xy3pe
author_email: xy3.peng@icloud.com
modules: [deploy, manager, applications/agent_runtime/session_manager]
files:
  - applications/agent_runtime/src/agent_runtime/session_manager/handlers.py
  - applications/agent_runtime/tests/integration/test_route_flow.py
  - deploy/jiuwenswarm-ee/.env.example
  - deploy/jiuwenswarm-ee/args_handler.sh
  - deploy/jiuwenswarm-ee/component_handler.sh
  - deploy/jiuwenswarm-ee/deploy.sh
  - deploy/jiuwenswarm-ee/deploy_handler.sh
  - deploy/jiuwenswarm-ee/global_vars.sh
  - deploy/jiuwenswarm-ee/k8s_handler.sh
  - deploy/jiuwenswarm-ee/template_handler.sh
  - deploy/jiuwenswarm-ee/templates/agent-memory.template.yaml
  - applications/manager/manager_server/src/manager_server/core/deployment/env_builder.py
  - applications/manager/manager_server/tests/unit_tests/manager/test_deploy_tool_programmatic.py
designs: []
design_note: 按已确认的单副本方案复用产品面组件编排和 Manager 部署参数传递机制，不引入新的调度协议、配置表或页面。
created: 2026-12-17
---

# JiuwenSwarm 企业版随产品部署 Agent Memory

## 范围与取舍

- 以产品命名空间为部署边界，每个业务集群使用独立命名空间。指定 `AGENT_MEMORY_IMAGE` 时，默认产品部署先创建内部 Service 和单副本 StatefulSet，等待就绪后再启动 Runtime 或 AgentServer。镜像留空兼容存量部署。部署管理套件不会额外创建记忆服务。
- 配置镜像后，单独部署 Runtime 或 AgentServer 时按目标命名空间探测记忆服务的 StatefulSet、Service、NetworkPolicy 和网关 Secret。四者齐全则复用，返回 404 时将 Agent Memory 排在调用方之前部署，其他异常中止部署。离线渲染直接包含记忆服务清单。
- 单写实例使用独立 RWO PVC 挂载到 `/app/agent-memory/data`，卸载保留 PVC。Kubernetes 复用工作负载权限注入，开发模式也使用 UID/GID 和 `fsGroup` 1000。OpenShift 由 SCC 分配身份。修正 kubectl 失败分支移动临时文件覆盖响应目标的问题，保证探测失败不会替换 `/dev/null`。
- Manager 只透传镜像和数据卷大小。部署工具为 AgentServer 设置开关和服务地址。首次部署生成一把服务密钥，用命名空间内的 `jiuwenswarm-memory-gateway` Secret 向记忆服务和 AgentServer 主容器注入 `JIUWEN_MEMORY_API_KEY`。重复部署和单独卸载记忆服务时保留密钥。完整卸载只回收工具创建的 Secret。
- StatefulSet 只读挂载节点的 `/tmp/agent-memory-config.yml`。镜像启动脚本把非空配置原样复制到容器内 `/app/agent-memory/config/config.yml`，文件缺失时由 `FileOrCreate` 创建空文件并使用默认配置。配置不写入数据卷，部署工具不需要向 Pod 传输文件。
- 该方案替代原先通过初始化容器向 PVC 写入配置的做法。节点间不再自动共享配置，调度到其他节点时使用该节点的文件。同一节点上的多个实例共享此路径。集群需允许该只读 hostPath，文件更新后须重建 Pod。
- 内网入口只接收来自同一命名空间的 AgentServer Pod 的 TCP 8137 请求。集群须强制执行 NetworkPolicy，
  并限制 Pod 标签和其他入站放行策略。Pod 内的容器共享网络，沙箱需单独限制出站。不得对外暴露服务。
- Runtime 路由不再接触记忆凭据。AgentServer 以请求上下文中的组织、Bot 和用户构造 Scope。
  Agent Memory 使用企业版受信内网入口，必须与新版 AgentServer 一起部署。更新旧 StatefulSet 时需保留
  数据 PVC 并重新创建 StatefulSet，原密钥 PVC 不再挂载，也不由部署脚本自动删除。

## 验证与限制

在 ARM64 K3s 上以 0.1.0.beta01 为底包，用部署工具渲染并应用新清单。保留原数据 PVC，确认服务就绪、AgentServer 可访问 8137、Runtime Pod 无法直连。旧密钥 PVC 已解除挂载，升级不自动销毁旧卷。若节点已有非空配置文件，须选择 `trusted`。网关密钥通过 Secret 注入，不写入节点配置。

配套 AgentServer 和 Agent Memory 完成 Work Agent 与 Cluster 的显式跨会话写入、检索。默认 echo 后端的团队自动抽取返回 503，未验证多节点和 OpenShift。
