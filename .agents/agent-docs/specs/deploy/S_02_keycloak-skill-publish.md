---
id: S_02_keycloak-skill-publish
title: 企业版 Keycloak Skill 发布配置渲染规约
type: S
author: yandong1109
author_email: yandong@huawei.com
modules: [deploy, manager]
files:
  - deploy/jiuwenswarm-ee/var_handler.sh
  - deploy/jiuwenswarm-ee/template_handler.sh
  - applications/manager/manager_server/src/manager_server/core/deployment/env_builder.py
---

# 企业版 Keycloak Skill 发布配置渲染规约

企业版部署工具从 CLI 的 `.env.custom` 或 Manager 部署任务接收参数。未指定 `TEAM_SKILLS_HUB_AUTH_MODE` 时沿用镜像默认值。显式选择 `gitcode` 时两端使用该模式。以下约束适用于 `keycloak`。

- `TEAM_SKILLS_HUB_BASE_URL` 指向企业 SkillHub 的 HTTPS 基地址。Gateway 和 AgentServer 各自引用的 ConfigMap 均包含该地址和发布模式。
- `TEAM_SKILLS_HUB_PUBLISH_CREDENTIAL_REF` 是产品命名空间内预建的专用 Secret 名称。该 Secret 仅含非空的 `JIUWENSWARM_GATEWAY_INTERNAL_TOKEN`。管理面接收引用名，令牌值仅保存在 Secret 中。离线渲染校验名称，实际部署相关组件前读取并校验键集合。
- Gateway 默认使用管理面 Identity Service，支持通过 `GATEWAY_IDENTITY_CENTER_URL` 覆盖。非回环 HTTP 必须显式允许 `GATEWAY_IDENTITY_CENTER_ALLOW_INSECURE_HTTP=true`，否则渲染失败。HTTPS、localhost、127.0.0.1 和 ::1 回环地址均省略该许可。Manager 覆盖目标地址时须重新指定所需的 HTTP 许可。

| 部署模式 | 引用同一发布 Secret 的主容器 |
| --- | --- |
| full | Gateway、`agentserver.json` 中的 `c-agentserver` |
| routing | Gateway、AgentServer StatefulSet 和 `agentserver.json` 中的 `c-agentserver` |
| off | Gateway、AgentServer StatefulSet |

检查生成结果时按容器的 `envFrom` 解析引用，每个目标仅引用一次。运行会话编排服务的容器不使用发布凭据。回归入口为 `test_deploy_tool_programmatic.py`。
