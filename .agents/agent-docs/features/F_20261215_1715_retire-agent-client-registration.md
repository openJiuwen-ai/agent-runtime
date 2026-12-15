---
id: F_20261215_1715_retire-agent-client-registration
title: 移除 Manager 的 Keycloak Agent 注册与凭据下发
type: F
author: u010240195
author_email: whqxbs@163.com
modules: [manager, deploy/jiuwenswarm-ee]
files:
  - applications/manager/.env.example
  - applications/manager/config/keycloak-agent-registration.example.json
  - applications/manager/manager_server/src/manager_server/core/agent_definition/keycloak_client.py
  - applications/manager/manager_server/src/manager_server/core/agent_definition/service.py
  - applications/manager/manager_server/src/manager_server/core/import_export/cluster.py
  - applications/manager/manager_server/src/manager_server/core/instance_resource/instance_service_resource_service.py
  - applications/manager/manager_server/src/manager_server/core/template/agent_template.py
  - applications/manager/manager_server/src/manager_server/core/template/push_template_to_gateway.py
  - applications/manager/manager_server/src/manager_server/infrastructure/config.py
  - applications/manager/manager_server/src/manager_server/integrations/__init__.py
  - applications/manager/manager_server/src/manager_server/integrations/keycloak/__init__.py
  - applications/manager/manager_server/src/manager_server/integrations/keycloak/agent_clients.py
  - applications/manager/manager_server/src/manager_server/routers/agent_client_registration_routers.py
  - applications/manager/manager_server/src/manager_server/routers/agent_definition_routers.py
  - applications/manager/manager_server/src/manager_server/routers/register.py
  - applications/manager/manager_server/src/manager_server/routers/template_routers.py
  - applications/manager/manager_server/src/manager_server/schemas/template_schemas.py
  - applications/manager/manager_server/tests/unit_tests/manager/test_cluster_role_import_export.py
  - applications/manager/manager_server/tests/unit_tests/manager/test_instance_service_resource.py
  - applications/manager/manager_server/tests/unit_tests/manager/test_keycloak_agent_registration.py
  - applications/manager/manager_web/src/i18n/locales/en.json
  - applications/manager/manager_web/src/i18n/locales/zh.json
  - applications/manager/manager_web/src/pages/templates/AgentDefinitionsPage.tsx
  - applications/manager/manager_web/src/pages/templates/AgentKeycloakModal.tsx
  - applications/manager/manager_web/src/services/api.ts
  - deploy/jiuwenswarm-ee/.env.example
  - deploy/jiuwenswarm-ee/global_vars.sh
  - deploy/jiuwenswarm-ee/templates/manager-server.template.yaml
  - applications/manager/manager_server/tests/unit_tests/manager/test_agent_template_dispatch.py
designs: []
design_note: 按已确认的分步回退要求执行，保留 MCP 用户令牌，未单独立项设计。
---

# 移除 Manager 的 Keycloak Agent 注册与凭据下发

## 行为与边界

移除 Agent ID 页面上的 Keycloak 注册、状态与注销操作、对应服务端接口、注册配置和部署挂载。模板下发不再装配 Agent 凭据，公开响应和导出继续过滤历史托管字段。集群工作簿不再导入导出 `26_AgentDefinitions` 及其依赖。保留 Agent ID 管理、现有数据列与用户登录配置。

不执行存量 Keycloak 客户端删除或数据库清理。先更新支持仅使用用户令牌的 Swarm，并确认目标网关接受该鉴权方式，再移除 Manager 下发能力。

Manager no longer registers Keycloak clients for agents or distributes their credentials. Existing clients and database rows are left untouched. Cluster workbooks no longer transfer Agent ID definitions. Enterprise user sign-in is unchanged.

## 验证

- 本地浏览器登录、列表、编辑、刷新和删除确认通过。注册接口返回 404，Agent ID 创建、重复校验、删除及重建正常。
- 模板下发、Agent ID 管理、集群导入导出定向测试 25 项通过。Manager 前端构建通过，部署渲染测试 12 项通过。
- Manager 后端 855 项通过，前端 212 项通过。专家包导出、模板引用槽位和 initContainer 标记往返三项失败均在未修改的同版 develop 中复现。
