---
title: 故障修复 B索引
author: sync_documents.py
generated: true
---

# 故障修复 B索引

由 sync_documents.py 从文档 frontmatter 自动生成；请修改源文档后重新生成，不手工维护。

按模块分组；跨模块文档在各相关分组展示。

## 模块导航

| 模块 |
|---|
| [applications/agent_runtime](#module-applications-agent_runtime) |
| [applications/manager](#module-applications-manager) |
| [applications/manager/identity_center](#module-applications-manager-identity_center) |
| [deploy](#module-deploy) |
| [deploy/jiuwenswarm-ee](#module-deploy-jiuwenswarm-ee) |
| [deploy/jiuwenswarm-ee-daily-test](#module-deploy-jiuwenswarm-ee-daily-test) |
| [manager](#module-manager) |

<a id="module-applications-agent_runtime"></a>

## applications/agent_runtime

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261224_1737_memory-config-release](agent_runtime/B_20261224_1737_memory-config-release.md) | B | 企业版 Memory 配置的部署隔离、发布拒绝与工作负载切换 | robin1217 | [D-20261223-1018-pod-level-config-delivery](../designs/active/D-20261223-1018-pod-level-config-delivery/design.md) |

<a id="module-applications-manager"></a>

## applications/manager

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261224_1737_memory-config-release](agent_runtime/B_20261224_1737_memory-config-release.md) | B | 企业版 Memory 配置的部署隔离、发布拒绝与工作负载切换 | robin1217 | [D-20261223-1018-pod-level-config-delivery](../designs/active/D-20261223-1018-pod-level-config-delivery/design.md) |

<a id="module-applications-manager-identity_center"></a>

## applications/manager/identity_center

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261216_1808_oidc_login_surface](identity_center/B_20261216_1808_oidc_login_surface.md) | B | 修复 OIDC 登录回调丢失发起入口和切换入口时的账号连续性问题 | zhangmeiliang | 无独立 D：依据工单 246 的复现结果和已有联合身份映射契约修复，未另建仓内设计。 |

<a id="module-deploy"></a>

## deploy

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261222_1456_keycloak-skill-publish](deploy/B_20261222_1456_keycloak-skill-publish.md) | B | 企业版部署清单遗漏 Keycloak Skill 发布配置 | yandong1109 | 无独立 D：依据 agent-runtime issue 254 补齐已有业务配置的传递与校验。 |
| [B_20261230_1833_render-only-cluster-lookups](deploy/B_20261230_1833_render-only-cluster-lookups.md) | B | Web 离线渲染受当前集群 Service 和 DNS 影响 | sapeurs | 无独立 D：按既有离线渲染约定修复 agent-runtime Issue 275。 |

<a id="module-deploy-jiuwenswarm-ee"></a>

## deploy/jiuwenswarm-ee

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261208_2145_gateway-user-plane-env](deploy/B_20261208_2145_gateway-user-plane-env.md) | B | 部署模板缺少 Gateway 企业版用户面认证所需的环境变量 | yechenzhen | 无独立 D：部署侧补齐配置，没有独立设计；行为来自 agent-gateway 仓库的设计 D-20261205-1646-enterprise-user-plane-auth（企业版用户面认证与准入收进 Gateway）。 |
| [B_20261224_1117_agent-rpc-auth](deploy/B_20261224_1117_agent-rpc-auth.md) | B | 企业版 AgentServer HTTP 服务凭据自动配置 | zhangfuzhi | 无独立 D：用户已确认以独立 Secret 修复默认 HTTP 部署，沿用部署工具的凭据生命周期。 |
| [B_20261224_1737_memory-config-release](agent_runtime/B_20261224_1737_memory-config-release.md) | B | 企业版 Memory 配置的部署隔离、发布拒绝与工作负载切换 | robin1217 | [D-20261223-1018-pod-level-config-delivery](../designs/active/D-20261223-1018-pod-level-config-delivery/design.md) |

<a id="module-deploy-jiuwenswarm-ee-daily-test"></a>

## deploy/jiuwenswarm-ee-daily-test

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261229_1728_daily-managed-memory-health](deploy/B_20261229_1728_daily-managed-memory-health.md) | B | 每日测试在受管 Memory 首次发布前等待业务就绪而超时 | robin1217 | [D-20261223-1018-pod-level-config-delivery](../designs/active/D-20261223-1018-pod-level-config-delivery/design.md) |

<a id="module-manager"></a>

## manager

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261222_1456_keycloak-skill-publish](deploy/B_20261222_1456_keycloak-skill-publish.md) | B | 企业版部署清单遗漏 Keycloak Skill 发布配置 | yandong1109 | 无独立 D：依据 agent-runtime issue 254 补齐已有业务配置的传递与校验。 |
