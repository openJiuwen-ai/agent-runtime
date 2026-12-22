---
id: B_20261222_1456_keycloak-skill-publish
title: 企业版部署清单遗漏 Keycloak Skill 发布配置
type: B
author: yandong1109
author_email: yandong@huawei.com
modules: [deploy, manager]
files:
  - deploy/jiuwenswarm-ee/var_handler.sh
  - deploy/jiuwenswarm-ee/template_handler.sh
  - deploy/jiuwenswarm-ee/deploy_handler.sh
  - applications/manager/manager_server/src/manager_server/core/deployment/env_builder.py
  - applications/manager/manager_server/src/manager_server/core/deployment/service.py
designs: []
design_note: 依据 agent-runtime issue 254 补齐已有业务配置的传递与校验。
---

# 企业版部署清单遗漏 Keycloak Skill 发布配置

在 develop 基线 `c5a3594e` 和发布分支基线 `6fa31578` 上分别以 OpenShift 和 Kubernetes 的 full 模式运行 `deploy.sh up --render-only` 和 `deploy.sh manager up --render-only`。Manager 部署参数快照中可以找到发布参数，两个业务 ConfigMap 仅有 SkillHub 地址。Gateway 和动态 AgentServer 的清单均缺少发布凭据引用，Gateway 也缺少显式选择的 HTTP 许可。

管理面快照直接读取输入文件。Manager 创建部署任务时还会过滤参数，产品面渲染则依赖各组件模板。修复补齐这两处传递路径。动态容器模板通过 `envFrom` 导入 Secret 中的所有键，因此两端共用专用单键 Secret，部署前检查键名、数量和非空值。Identity 沿用管理面服务发现，HTTP 例外由管理员针对目标地址显式选择。

按[配置渲染规约](../../specs/deploy/S_02_keycloak-skill-publish.md)复验。两种平台在 full、routing、off 模式下均通过对应的容器引用检查。Manager 部署任务覆盖、跨命名空间地址派生、重复渲染、切回 GitCode、缺少 HTTP 许可和错误参数均有回归用例。Secret 预检使用模拟响应。测试入口为 Manager Server 的 `test_deploy_tool_programmatic.py`、`test_deployment_env_builder.py` 和 `test_deployment_routers.py`。

发布分支还验证了两种平台的 routing 模式同时启用 Agent Memory 与 Keycloak 发布的场景。预部署和动态 AgentServer 各引用一次记忆服务 Secret 和一次发布 Secret。Gateway 引用发布 Secret，未引用记忆服务 Secret。

已有部署需比较生成结果与现有 ConfigMap、工作负载及 Manager 容器模板。集群对象更新、Pod 重建和 SkillHub 发布结果属于独立的集成验证。
