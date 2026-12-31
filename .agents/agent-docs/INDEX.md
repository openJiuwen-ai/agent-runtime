---
title: D/F/B/S 文档总索引
author: sync_documents.py
generated: true
---

# D/F/B/S 文档总索引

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
| [evaluation](#module-evaluation) |
| [foundation](#module-foundation) |
| [foundation/openjiuwen_runtime](#module-foundation-openjiuwen_runtime) |
| [foundation/openjiuwen_runtime/foundation/config_contract](#module-foundation-openjiuwen_runtime-foundation-config_contract) |
| [jiuwenswarm/channels/web/enterprise_web_server](#module-jiuwenswarm-channels-web-enterprise_web_server) |
| [manager](#module-manager) |
| [resource_manager](#module-resource_manager) |
| [service/openjiuwen_runtime](#module-service-openjiuwen_runtime) |
| [session_manager](#module-session_manager) |
| [tests](#module-tests) |
| [未分类](#module-unclassified) |

<a id="module-applications-agent_runtime"></a>

## applications/agent_runtime

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [Agent-Runtime-HLD](designs/archive/Agent-Runtime-HLD.md) | D | Agent-Runtime 服务化高层设计(HLD) | wangmingqi | — |
| [D-20261223-1018-pod-level-config-delivery](designs/active/D-20261223-1018-pod-level-config-delivery/design.md) | D | JiuwenSwarm 企业版 Pod 级配置下发设计 | robin1217 | — |
| [D-20261229-1454-memory-deployment-redis-lkg](designs/proposals/D-20261229-1454-memory-deployment-redis-lkg/design.md) | D | 无 PVC Memory Deployment 共享 Redis 集群级 LKG 离线自救设计 | robin1217 | — |
| [http-sse-link-mtls-design](designs/archive/http-sse-link-mtls-design.md) | D | HTTP/SSE 内部链路 mTLS 设计 | u010240195 | — |
| [routing-deploy-mode-design](designs/archive/routing-deploy-mode-design.md) | D | agent-runtime 外部预建 Pod 模式(routing 供给模式)设计 | wangmingqi | — |
| [2026-08-production-observability](features/2026-08-production-observability.md) | F | 生产可观测性:日志体系完善 + /visualization 诊断端点 | wangmingqi | 无独立 D：可观测性补齐，无独立设计 |
| [2026-08-redis-cluster](features/2026-08-redis-cluster.md) | F | Redis Cluster 兼容:键前缀 hash tag 化 + 集群客户端接入 | wangmingqi | [session-manager-design](designs/archive/session-manager-design.md)<br>[resource-manager-design](designs/archive/resource-manager-design.md) |
| [2026-08-scope-based-routing-config-sync](features/2026-08-scope-based-routing-config-sync.md) | F | scope 重构:config_sync 全量下发 + 规则化路由匹配 + 无请求预热 | wangmingqi | [Agent-Runtime-HLD](designs/archive/Agent-Runtime-HLD.md)<br>[session-manager-design](designs/archive/session-manager-design.md) |
| [2026-08-visualization-endpoints-rename](features/2026-08-visualization-endpoints-rename.md) | F | 诊断端点更名:/debug → /visualization(对外名称去敏感化) | wangmingqi | 无独立 D：对外名称去敏感化，行为零变化，无独立设计 |
| [2026-09-agentserver-ns-follow-runtime](features/2026-09-agentserver-ns-follow-runtime.md) | F | AgentServer 默认 namespace 跟随 runtime 自身 ns(POD_NAMESPACE 兜底) | wangmingqi | [Agent-Runtime-HLD](designs/archive/Agent-Runtime-HLD.md) |
| [2026-09-http-sse-link-mtls](features/2026-09-http-sse-link-mtls.md) | F | HTTP/SSE 内部链路 mTLS | u010240195 | [http-sse-link-mtls-design](designs/archive/http-sse-link-mtls-design.md) |
| [2026-09-robustness-hardening](features/2026-09-robustness-hardening.md) | F | 健壮性加固:三路审阅后封堵 14 项系统性短板(孤儿 Pod×2/无事务写库/零超时/故障期 500) | wangmingqi | [Agent-Runtime-HLD](designs/archive/Agent-Runtime-HLD.md) |
| [2026-09-scope-full-fastfail](features/2026-09-scope-full-fastfail.md) | F | 场景 F 快失败:拆除有界等待队列(scope 满 → 立即 503 SCOPE_FULL) | wangmingqi | [session-manager-design](designs/archive/session-manager-design.md) |
| [2026-09-system-self-evaluation](features/2026-09-system-self-evaluation.md) | F | 系统自评估与建议能力(观测补齐 + 规则引擎 + LLM 分析) | wangmingqi | 无独立 D：新子包，方案与被否备选记录在本文，无独立设计 |
| [2026-09-unified-container-canonical](features/2026-09-unified-container-canonical.md) | F | 容器规范形统一——主/sidecar 单一 canonical,加容器字段只改一处 | wangmingqi | [Agent-Runtime-HLD](designs/archive/Agent-Runtime-HLD.md) |
| [2026-10-health-probe-timeout-config](features/2026-10-health-probe-timeout-config.md) | F | 健康探测超时可配(AGENT_RUNTIME_HEALTH_PROBE_TIMEOUT) | wangmingqi | 无独立 D：硬编码超时参数化，无独立设计 |
| [2026-10-redis-no-lua-compat](features/2026-10-redis-no-lua-compat.md) | F | Redis 无 Lua(EVAL 被禁)兼容模式:AGENT_RUNTIME_REDIS_LUA=off 时 WATCH/MULTI/EXEC 全链等价运行 | wangmingqi | [session-manager-design](designs/archive/session-manager-design.md)<br>[resource-manager-design](designs/archive/resource-manager-design.md) |
| [2026-10-routing-deploy-mode](features/2026-10-routing-deploy-mode.md) | F | routing 供给模式:外部预建 Pod 只分配不建删(零 K8s 权限) | wangmingqi | [routing-deploy-mode-design](designs/archive/routing-deploy-mode-design.md) |
| [2026-11-scope-index-no-scan](features/2026-11-scope-index-no-scan.md) | F | RM scope 枚举去全库 SCAN(索引集合)+ tick 租约/开火判据修正 | wangmingqi | 无独立 D：现网事故修复；方案记录在本文，无独立设计 |
| [2026-11-subprocess-deploy-mode](features/2026-11-subprocess-deploy-mode.md) | F | deploy_mode=subprocess:本机进程级拉起 AgentServer(轻量单机形态) | cyz95 | [Agent-Runtime-HLD](designs/archive/Agent-Runtime-HLD.md) |
| [2026-12-runtime-template-init-container](features/2026-12-runtime-template-init-container.md) | F | 运行时模板 initContainer 装配模式 + 容器模板 restartPolicy | taoliankuan123 | 无独立 D：依据外部 spiffe 方案 v2（非本仓 D 资产）；两级分工、指纹兼容与被否方案记录在本文，无独立设计 |
| [F_20261208_1144_csi-volume-source](features/F_20261208_1144_csi-volume-source.md) | F | 运行时模板支持 CSI 卷源（SPIRE workload API 等套接字卷） | taoliankuan123 | 无独立 D：无独立设计——方案在会话中给出（contract 白名单 + 渲染分支两层）并获用户确认后直接开发；改动范围小（契约扩展点单一、渲染沿用既有共享登记簿写法），未命中 jw-design 的多方案取舍条件。 |
| [F_20261223_1907_pod-level-config-delivery](features/F_20261223_1907_pod-level-config-delivery.md) | F | 企业版 Memory Pod 级配置下发 | robin1217 | [D-20261223-1018-pod-level-config-delivery](designs/active/D-20261223-1018-pod-level-config-delivery/design.md) |
| [B_20261224_1737_memory-config-release](bugfix/agent_runtime/B_20261224_1737_memory-config-release.md) | B | 企业版 Memory 配置的部署隔离、发布拒绝与工作负载切换 | robin1217 | [D-20261223-1018-pod-level-config-delivery](designs/active/D-20261223-1018-pod-level-config-delivery/design.md) |
| [README](specs/agent_runtime/README.md) | S | agent_runtime 模块规格（spec）索引与架构速览 | wangmingqi | — |
| [config-plane-api](specs/agent_runtime/config-plane-api.md) | S | agent-runtime 配置面接口文档 | wangmingqi | — |
| [link-mtls](specs/agent_runtime/link-mtls.md) | S | HTTP/SSE 链路 mTLS 实现规格 | u010240195 | — |
| [link-mtls-contract](specs/agent_runtime/link-mtls-contract.md) | S | HTTP/SSE 链路 mTLS 接口契约 | u010240195 | — |
| [service-core](specs/agent_runtime/service-core.md) | S | service-core 规格(组装 / 配置 / 错误码 / 字段分类 / 部署) | wangmingqi | — |

<a id="module-applications-manager"></a>

## applications/manager

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [D-20261223-1018-pod-level-config-delivery](designs/active/D-20261223-1018-pod-level-config-delivery/design.md) | D | JiuwenSwarm 企业版 Pod 级配置下发设计 | robin1217 | — |
| [2026-08-container-table-split](features/2026-08-container-table-split.md) | F | 2026-08 容器表拆分 + config_sync 三段式契约(K8s 原生形态) | wangmingqi | [Agent-Runtime-HLD](designs/archive/Agent-Runtime-HLD.md) |
| [2026-09-data-triad-alignment](features/2026-09-data-triad-alignment.md) | F | data / created_at / updated_at 三元组对齐 | programmegirl | 无独立 D：数据列对齐，无独立设计 |
| [2026-09-drop-enabled-fields](features/2026-09-drop-enabled-fields.md) | F | 删除两级 enabled 字段:禁用 = 删除,生命周期 = 存在性 + expires_at | wangmingqi | [Agent-Runtime-HLD](designs/archive/Agent-Runtime-HLD.md) |
| [2026-09-drop-legacy-inline-template-columns](features/2026-09-drop-legacy-inline-template-columns.md) | F | 删除 service_config_template legacy 内联容器列 | programmegirl | [Agent-Runtime-HLD](designs/archive/Agent-Runtime-HLD.md) |
| [2026-09-http-sse-link-mtls](features/2026-09-http-sse-link-mtls.md) | F | HTTP/SSE 内部链路 mTLS | u010240195 | [http-sse-link-mtls-design](designs/archive/http-sse-link-mtls-design.md) |
| [2026-12-runtime-template-init-container](features/2026-12-runtime-template-init-container.md) | F | 运行时模板 initContainer 装配模式 + 容器模板 restartPolicy | taoliankuan123 | 无独立 D：依据外部 spiffe 方案 v2（非本仓 D 资产）；两级分工、指纹兼容与被否方案记录在本文，无独立设计 |
| [F_20261208_1144_csi-volume-source](features/F_20261208_1144_csi-volume-source.md) | F | 运行时模板支持 CSI 卷源（SPIRE workload API 等套接字卷） | taoliankuan123 | 无独立 D：无独立设计——方案在会话中给出（contract 白名单 + 渲染分支两层）并获用户确认后直接开发；改动范围小（契约扩展点单一、渲染沿用既有共享登记簿写法），未命中 jw-design 的多方案取舍条件。 |
| [F_20261223_1907_pod-level-config-delivery](features/F_20261223_1907_pod-level-config-delivery.md) | F | 企业版 Memory Pod 级配置下发 | robin1217 | [D-20261223-1018-pod-level-config-delivery](designs/active/D-20261223-1018-pod-level-config-delivery/design.md) |
| [B_20261224_1737_memory-config-release](bugfix/agent_runtime/B_20261224_1737_memory-config-release.md) | B | 企业版 Memory 配置的部署隔离、发布拒绝与工作负载切换 | robin1217 | [D-20261223-1018-pod-level-config-delivery](designs/active/D-20261223-1018-pod-level-config-delivery/design.md) |
| [config-plane-api](specs/agent_runtime/config-plane-api.md) | S | agent-runtime 配置面接口文档 | wangmingqi | — |

<a id="module-applications-manager-identity_center"></a>

## applications/manager/identity_center

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261216_1808_oidc_login_surface](bugfix/identity_center/B_20261216_1808_oidc_login_surface.md) | B | 修复 OIDC 登录回调丢失发起入口和切换入口时的账号连续性问题 | zhangmeiliang | 无独立 D：依据工单 246 的复现结果和已有联合身份映射契约修复，未另建仓内设计。 |

<a id="module-deploy"></a>

## deploy

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [D-20261223-1018-pod-level-config-delivery](designs/active/D-20261223-1018-pod-level-config-delivery/design.md) | D | JiuwenSwarm 企业版 Pod 级配置下发设计 | robin1217 | — |
| [2026-08-production-observability](features/2026-08-production-observability.md) | F | 生产可观测性:日志体系完善 + /visualization 诊断端点 | wangmingqi | 无独立 D：可观测性补齐，无独立设计 |
| [2026-09-agentserver-ns-follow-runtime](features/2026-09-agentserver-ns-follow-runtime.md) | F | AgentServer 默认 namespace 跟随 runtime 自身 ns(POD_NAMESPACE 兜底) | wangmingqi | [Agent-Runtime-HLD](designs/archive/Agent-Runtime-HLD.md) |
| [2026-09-http-sse-link-mtls](features/2026-09-http-sse-link-mtls.md) | F | HTTP/SSE 内部链路 mTLS | u010240195 | [http-sse-link-mtls-design](designs/archive/http-sse-link-mtls-design.md) |
| [2026-09-scope-full-fastfail](features/2026-09-scope-full-fastfail.md) | F | 场景 F 快失败:拆除有界等待队列(scope 满 → 立即 503 SCOPE_FULL) | wangmingqi | [session-manager-design](designs/archive/session-manager-design.md) |
| [2026-09-system-self-evaluation](features/2026-09-system-self-evaluation.md) | F | 系统自评估与建议能力(观测补齐 + 规则引擎 + LLM 分析) | wangmingqi | 无独立 D：新子包，方案与被否备选记录在本文，无独立设计 |
| [2026-10-health-probe-timeout-config](features/2026-10-health-probe-timeout-config.md) | F | 健康探测超时可配(AGENT_RUNTIME_HEALTH_PROBE_TIMEOUT) | wangmingqi | 无独立 D：硬编码超时参数化，无独立设计 |
| [2026-10-routing-deploy-mode](features/2026-10-routing-deploy-mode.md) | F | routing 供给模式:外部预建 Pod 只分配不建删(零 K8s 权限) | wangmingqi | [routing-deploy-mode-design](designs/archive/routing-deploy-mode-design.md) |
| [2026-11-subprocess-deploy-mode](features/2026-11-subprocess-deploy-mode.md) | F | deploy_mode=subprocess:本机进程级拉起 AgentServer(轻量单机形态) | cyz95 | [Agent-Runtime-HLD](designs/archive/Agent-Runtime-HLD.md) |
| [2026-12-09-jiuwenswarm-ee-lite-deploy](features/F_20261209_1825_jiuwenswarm-ee-lite-deploy.md) | F | jiuwenswarm 企业版 lite 单机部署:纯 shell 编排 + 三仓克隆 + 一键 init | caoyuzhe | 无独立 D：单机部署编排,无上游设计资产;关键取舍与上游 skew 补偿记录在本文 |
| [F_20261217_1154_ee-agent-memory-deploy](features/F_20261217_1154_ee-agent-memory-deploy.md) | F | JiuwenSwarm 企业版随产品部署 Agent Memory | xy3pe | 无独立 D：按已确认的单副本方案复用产品面组件编排和 Manager 部署参数传递机制，不引入新的调度协议、配置表或页面。 |
| [F_20261223_1907_pod-level-config-delivery](features/F_20261223_1907_pod-level-config-delivery.md) | F | 企业版 Memory Pod 级配置下发 | robin1217 | [D-20261223-1018-pod-level-config-delivery](designs/active/D-20261223-1018-pod-level-config-delivery/design.md) |
| [B_20261222_1456_keycloak-skill-publish](bugfix/deploy/B_20261222_1456_keycloak-skill-publish.md) | B | 企业版部署清单遗漏 Keycloak Skill 发布配置 | yandong1109 | 无独立 D：依据 agent-runtime issue 254 补齐已有业务配置的传递与校验。 |
| [S_01_lite-user-plane-view-contract](specs/deploy/S_01_lite-user-plane-view-contract.md) | S | lite 部署工具与用户面 Catalog 的视图契约(强耦合) | caoyuzhe | — |
| [S_02_keycloak-skill-publish](specs/deploy/S_02_keycloak-skill-publish.md) | S | 企业版 Keycloak Skill 发布配置渲染规约 | yandong1109 | — |

<a id="module-deploy-jiuwenswarm-ee"></a>

## deploy/jiuwenswarm-ee

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261215_1715_retire-agent-client-registration](features/F_20261215_1715_retire-agent-client-registration.md) | F | 移除 Manager 的 Keycloak Agent 注册与凭据下发 | u010240195 | 无独立 D：按已确认的分步回退要求执行，保留 MCP 用户令牌，未单独立项设计。 |
| [B_20261208_2145_gateway-user-plane-env](bugfix/deploy/B_20261208_2145_gateway-user-plane-env.md) | B | 部署模板缺少 Gateway 企业版用户面认证所需的环境变量 | yechenzhen | 无独立 D：部署侧补齐配置，没有独立设计；行为来自 agent-gateway 仓库的设计 D-20261205-1646-enterprise-user-plane-auth（企业版用户面认证与准入收进 Gateway）。 |
| [B_20261224_1117_agent-rpc-auth](bugfix/deploy/B_20261224_1117_agent-rpc-auth.md) | B | 企业版 AgentServer HTTP 服务凭据自动配置 | zhangfuzhi | 无独立 D：用户已确认以独立 Secret 修复默认 HTTP 部署，沿用部署工具的凭据生命周期。 |
| [B_20261224_1737_memory-config-release](bugfix/agent_runtime/B_20261224_1737_memory-config-release.md) | B | 企业版 Memory 配置的部署隔离、发布拒绝与工作负载切换 | robin1217 | [D-20261223-1018-pod-level-config-delivery](designs/active/D-20261223-1018-pod-level-config-delivery/design.md) |

<a id="module-deploy-jiuwenswarm-ee-daily-test"></a>

## deploy/jiuwenswarm-ee-daily-test

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261229_1728_daily-managed-memory-health](bugfix/deploy/B_20261229_1728_daily-managed-memory-health.md) | B | 每日测试在受管 Memory 首次发布前等待业务就绪而超时 | robin1217 | [D-20261223-1018-pod-level-config-delivery](designs/active/D-20261223-1018-pod-level-config-delivery/design.md) |

<a id="module-evaluation"></a>

## evaluation

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [2026-09-drop-enabled-fields](features/2026-09-drop-enabled-fields.md) | F | 删除两级 enabled 字段:禁用 = 删除,生命周期 = 存在性 + expires_at | wangmingqi | [Agent-Runtime-HLD](designs/archive/Agent-Runtime-HLD.md) |
| [2026-09-system-self-evaluation](features/2026-09-system-self-evaluation.md) | F | 系统自评估与建议能力(观测补齐 + 规则引擎 + LLM 分析) | wangmingqi | 无独立 D：新子包，方案与被否备选记录在本文，无独立设计 |
| [evaluation](specs/agent_runtime/evaluation.md) | S | evaluation —— 系统自评估(观测补齐 + 规则引擎 + LLM 分析) | wangmingqi | — |

<a id="module-foundation"></a>

## foundation

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261229_2230_runtime-log-retention](features/F_20261229_2230_runtime-log-retention.md) | F | 运行日志按保留天数与总容量清理 | xiaoxd16 | 无独立 D：沿用 agent-runtime Issue 97 给出的轮转触发和最旧归档优先策略，范围仅限现有日志处理器。 |

<a id="module-foundation-openjiuwen_runtime"></a>

## foundation/openjiuwen_runtime

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [2026-08-network-io-timeout-hardening](features/2026-08-network-io-timeout-hardening.md) | F | 网络/IO 抖动超时兜底:redis socket 超时 / MySQL 建连超时 / tick 上限 | wangmingqi | 无独立 D：框架层超时兜底，沿既有客户端构造点补参数，无独立设计 |
| [2026-08-postgresql-support-timeouts](features/2026-08-postgresql-support-timeouts.md) | F | PostgreSQL 接入服务框架 + asyncpg 超时兜底 | wangmingqi | 无独立 D：框架层数据库支持扩展，无独立设计 |
| [2026-08-production-observability](features/2026-08-production-observability.md) | F | 生产可观测性:日志体系完善 + /visualization 诊断端点 | wangmingqi | 无独立 D：可观测性补齐，无独立设计 |
| [2026-09-http-sse-link-mtls](features/2026-09-http-sse-link-mtls.md) | F | HTTP/SSE 内部链路 mTLS | u010240195 | [http-sse-link-mtls-design](designs/archive/http-sse-link-mtls-design.md) |
| [2026-12-runtime-template-init-container](features/2026-12-runtime-template-init-container.md) | F | 运行时模板 initContainer 装配模式 + 容器模板 restartPolicy | taoliankuan123 | 无独立 D：依据外部 spiffe 方案 v2（非本仓 D 资产）；两级分工、指纹兼容与被否方案记录在本文，无独立设计 |

<a id="module-foundation-openjiuwen_runtime-foundation-config_contract"></a>

## foundation/openjiuwen_runtime/foundation/config_contract

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [D-20261229-1454-memory-deployment-redis-lkg](designs/proposals/D-20261229-1454-memory-deployment-redis-lkg/design.md) | D | 无 PVC Memory Deployment 共享 Redis 集群级 LKG 离线自救设计 | robin1217 | — |
| [F_20261208_1144_csi-volume-source](features/F_20261208_1144_csi-volume-source.md) | F | 运行时模板支持 CSI 卷源（SPIRE workload API 等套接字卷） | taoliankuan123 | 无独立 D：无独立设计——方案在会话中给出（contract 白名单 + 渲染分支两层）并获用户确认后直接开发；改动范围小（契约扩展点单一、渲染沿用既有共享登记簿写法），未命中 jw-design 的多方案取舍条件。 |
| [F_20261223_1907_pod-level-config-delivery](features/F_20261223_1907_pod-level-config-delivery.md) | F | 企业版 Memory Pod 级配置下发 | robin1217 | [D-20261223-1018-pod-level-config-delivery](designs/active/D-20261223-1018-pod-level-config-delivery/design.md) |

<a id="module-jiuwenswarm-channels-web-enterprise_web_server"></a>

## jiuwenswarm/channels/web/enterprise_web_server

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [S_01_lite-user-plane-view-contract](specs/deploy/S_01_lite-user-plane-view-contract.md) | S | lite 部署工具与用户面 Catalog 的视图契约(强耦合) | caoyuzhe | — |

<a id="module-manager"></a>

## manager

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261208_2015_swarmflow-numeric-field-hint](features/F_20261208_2015_swarmflow-numeric-field-hint.md) | F | Swarmflow 策略数字上限分字段校验提示 | taoliankuan123 | 无独立 D：日常明确修复，经 jw-coding-flow 评估不命中 jw-design 触发条件（单组件提示优化，不新增公开能力、不跨模块、无 schema 变化），直接进入 jw-dev。 |
| [F_20261212_0242_swarmflow-agent-caps-required](features/F_20261212_0242_swarmflow-agent-caps-required.md) | F | Swarmflow 策略 Agent 上限必填与关系校验 | taoliankuan123 | 无独立 D：日常明确改动，经 jw-coding-flow 评估不命中 jw-design 触发条件（仅 manager 单模块、无跨模块数据形态变化、方案细节由需求直接给定），直接进入 jw-dev。 |
| [F_20261215_1715_retire-agent-client-registration](features/F_20261215_1715_retire-agent-client-registration.md) | F | 移除 Manager 的 Keycloak Agent 注册与凭据下发 | u010240195 | 无独立 D：按已确认的分步回退要求执行，保留 MCP 用户令牌，未单独立项设计。 |
| [F_20261215_1728_react-template-remove-basic-entries](features/F_20261215_1728_react-template-remove-basic-entries.md) | F | React 模板表单裁剪基础与上下文引擎配置入口 | taoliankuan123 | 无独立 D：管理面明确裁剪任务，经 jw-coding-flow 评估不命中 jw-design 触发条件（仅删除 web 表单入口，不新增能力、不改公开契约、不跨模块、无 schema/持久化变化），直接进入 jw-dev。 |
| [F_20261216_1257_enterprise-web-compact-admin](features/F_20261216_1257_enterprise-web-compact-admin.md) | F | 企业版 Web /compact 命令管理面配置（批次一） | hanxinyang | 无独立 D：无独立 D：按需求实施。 |
| [F_20261217_1154_ee-agent-memory-deploy](features/F_20261217_1154_ee-agent-memory-deploy.md) | F | JiuwenSwarm 企业版随产品部署 Agent Memory | xy3pe | 无独立 D：按已确认的单副本方案复用产品面组件编排和 Manager 部署参数传递机制，不引入新的调度协议、配置表或页面。 |
| [F_20261221_1605_enterprise-web-mcp-admin](features/F_20261221_1605_enterprise-web-mcp-admin.md) | F | 企业版 Web /mcp 命令管理面配置（批次二） | hanxinyang | 无独立 D：无独立 D：按需求实施。 |
| [B_20261222_1456_keycloak-skill-publish](bugfix/deploy/B_20261222_1456_keycloak-skill-publish.md) | B | 企业版部署清单遗漏 Keycloak Skill 发布配置 | yandong1109 | 无独立 D：依据 agent-runtime issue 254 补齐已有业务配置的传递与校验。 |
| [S_02_keycloak-skill-publish](specs/deploy/S_02_keycloak-skill-publish.md) | S | 企业版 Keycloak Skill 发布配置渲染规约 | yandong1109 | — |

<a id="module-resource_manager"></a>

## resource_manager

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [Agent-Runtime-HLD](designs/archive/Agent-Runtime-HLD.md) | D | Agent-Runtime 服务化高层设计(HLD) | wangmingqi | — |
| [D-20261223-1018-pod-level-config-delivery](designs/active/D-20261223-1018-pod-level-config-delivery/design.md) | D | JiuwenSwarm 企业版 Pod 级配置下发设计 | robin1217 | — |
| [http-sse-link-mtls-design](designs/archive/http-sse-link-mtls-design.md) | D | HTTP/SSE 内部链路 mTLS 设计 | u010240195 | — |
| [resource-manager-design](designs/archive/resource-manager-design.md) | D | Resource Manager 详细设计 | wangmingqi | — |
| [routing-deploy-mode-design](designs/archive/routing-deploy-mode-design.md) | D | agent-runtime 外部预建 Pod 模式(routing 供给模式)设计 | wangmingqi | — |
| [2026-08-27-audit-e2e-repro-fixes](features/2026-08-27-audit-e2e-repro-fixes.md) | F | 全量审计 → e2e 实锤 → 修复:16 项缺陷闭环 | wangmingqi | [Agent-Runtime-HLD](designs/archive/Agent-Runtime-HLD.md) |
| [2026-08-M8-deploy-lock-follower-waitroom](features/2026-08-M8-deploy-lock-follower-waitroom.md) | F | M8:deploy 锁输家改为 follower 等待室——跨副本冷竞争零多余 Pod | wangmingqi | [resource-manager-design](designs/archive/resource-manager-design.md) |
| [2026-08-container-table-split](features/2026-08-container-table-split.md) | F | 2026-08 容器表拆分 + config_sync 三段式契约(K8s 原生形态) | wangmingqi | [Agent-Runtime-HLD](designs/archive/Agent-Runtime-HLD.md) |
| [2026-08-pod-placing-fields](features/2026-08-pod-placing-fields.md) | F | Template 扩展 pod 落位字段(node_name/run_as_user/run_as_group)+ PVC 同 claim 跨容器去重 | wangmingqi | [Agent-Runtime-HLD](designs/archive/Agent-Runtime-HLD.md) |
| [2026-08-production-observability](features/2026-08-production-observability.md) | F | 生产可观测性:日志体系完善 + /visualization 诊断端点 | wangmingqi | 无独立 D：可观测性补齐，无独立设计 |
| [2026-08-redis-cluster](features/2026-08-redis-cluster.md) | F | Redis Cluster 兼容:键前缀 hash tag 化 + 集群客户端接入 | wangmingqi | [session-manager-design](designs/archive/session-manager-design.md)<br>[resource-manager-design](designs/archive/resource-manager-design.md) |
| [2026-08-scope-based-routing-config-sync](features/2026-08-scope-based-routing-config-sync.md) | F | scope 重构:config_sync 全量下发 + 规则化路由匹配 + 无请求预热 | wangmingqi | [Agent-Runtime-HLD](designs/archive/Agent-Runtime-HLD.md)<br>[session-manager-design](designs/archive/session-manager-design.md) |
| [2026-08-sidecar-containers](features/2026-08-sidecar-containers.md) | F | Template 扩展 sidecars 字段 + _build_pod_body 多容器(Pod 内可含 jiuwen box)+ 主/sidecar 卷挂载 | wangmingqi | [Agent-Runtime-HLD](designs/archive/Agent-Runtime-HLD.md) |
| [2026-09-agentserver-ns-follow-runtime](features/2026-09-agentserver-ns-follow-runtime.md) | F | AgentServer 默认 namespace 跟随 runtime 自身 ns(POD_NAMESPACE 兜底) | wangmingqi | [Agent-Runtime-HLD](designs/archive/Agent-Runtime-HLD.md) |
| [2026-09-config-refresh-generation](features/2026-09-config-refresh-generation.md) | F | config_refresh:全 scope Pod 强制刷新(代次日落 + 按存量配置重建) | wangmingqi | [Agent-Runtime-HLD](designs/archive/Agent-Runtime-HLD.md)<br>[resource-manager-design](designs/archive/resource-manager-design.md) |
| [2026-09-config-refresh-sunset-gate](features/2026-09-config-refresh-sunset-gate.md) | F | config_refresh 前置日落闸门(连续刷新 409 串行化) | wangmingqi | [Agent-Runtime-HLD](designs/archive/Agent-Runtime-HLD.md) |
| [2026-09-http-sse-link-mtls](features/2026-09-http-sse-link-mtls.md) | F | HTTP/SSE 内部链路 mTLS | u010240195 | [http-sse-link-mtls-design](designs/archive/http-sse-link-mtls-design.md) |
| [2026-09-robustness-hardening](features/2026-09-robustness-hardening.md) | F | 健壮性加固:三路审阅后封堵 14 项系统性短板(孤儿 Pod×2/无事务写库/零超时/故障期 500) | wangmingqi | [Agent-Runtime-HLD](designs/archive/Agent-Runtime-HLD.md) |
| [2026-09-scope-affinity-hold](features/2026-09-scope-affinity-hold.md) | F | scope 亲和保持:规则变更不即时迁移有效旧会话 + 路由性排除日落 | wangmingqi | [session-manager-design](designs/archive/session-manager-design.md) |
| [2026-09-sunset-drain-semantics-fix](features/2026-09-sunset-drain-semantics-fix.md) | F | 日落排空语义修复:sync 闸门基准改当前生效版本 + reclaim 落后 Pod 免老化即刻回收 + refresh 闸门过滤在集老代 Pod | wangmingqi | [session-manager-design](designs/archive/session-manager-design.md)<br>[resource-manager-design](designs/archive/resource-manager-design.md) |
| [2026-09-sunset-drain-window](features/2026-09-sunset-drain-window.md) | F | 日落优雅排空窗口:带会话 Pod 保留 session_ttl 再回收 + max_pods surge 余量 | wangmingqi | [resource-manager-design](designs/archive/resource-manager-design.md) |
| [2026-09-system-self-evaluation](features/2026-09-system-self-evaluation.md) | F | 系统自评估与建议能力(观测补齐 + 规则引擎 + LLM 分析) | wangmingqi | 无独立 D：新子包，方案与被否备选记录在本文，无独立设计 |
| [2026-09-unified-container-canonical](features/2026-09-unified-container-canonical.md) | F | 容器规范形统一——主/sidecar 单一 canonical,加容器字段只改一处 | wangmingqi | [Agent-Runtime-HLD](designs/archive/Agent-Runtime-HLD.md) |
| [2026-10-health-probe-timeout-config](features/2026-10-health-probe-timeout-config.md) | F | 健康探测超时可配(AGENT_RUNTIME_HEALTH_PROBE_TIMEOUT) | wangmingqi | 无独立 D：硬编码超时参数化，无独立设计 |
| [2026-10-redis-no-lua-compat](features/2026-10-redis-no-lua-compat.md) | F | Redis 无 Lua(EVAL 被禁)兼容模式:AGENT_RUNTIME_REDIS_LUA=off 时 WATCH/MULTI/EXEC 全链等价运行 | wangmingqi | [session-manager-design](designs/archive/session-manager-design.md)<br>[resource-manager-design](designs/archive/resource-manager-design.md) |
| [2026-10-routing-deploy-mode](features/2026-10-routing-deploy-mode.md) | F | routing 供给模式:外部预建 Pod 只分配不建删(零 K8s 权限) | wangmingqi | [routing-deploy-mode-design](designs/archive/routing-deploy-mode-design.md) |
| [2026-11-scope-index-no-scan](features/2026-11-scope-index-no-scan.md) | F | RM scope 枚举去全库 SCAN(索引集合)+ tick 租约/开火判据修正 | wangmingqi | 无独立 D：现网事故修复；方案记录在本文，无独立设计 |
| [2026-11-subprocess-deploy-mode](features/2026-11-subprocess-deploy-mode.md) | F | deploy_mode=subprocess:本机进程级拉起 AgentServer(轻量单机形态) | cyz95 | [Agent-Runtime-HLD](designs/archive/Agent-Runtime-HLD.md) |
| [2026-12-runtime-template-init-container](features/2026-12-runtime-template-init-container.md) | F | 运行时模板 initContainer 装配模式 + 容器模板 restartPolicy | taoliankuan123 | 无独立 D：依据外部 spiffe 方案 v2（非本仓 D 资产）；两级分工、指纹兼容与被否方案记录在本文，无独立设计 |
| [config-plane-api](specs/agent_runtime/config-plane-api.md) | S | agent-runtime 配置面接口文档 | wangmingqi | — |
| [resource-manager](specs/agent_runtime/resource-manager.md) | S | resource_manager(RM)规格 | wangmingqi | — |

<a id="module-service-openjiuwen_runtime"></a>

## service/openjiuwen_runtime

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [2026-08-network-io-timeout-hardening](features/2026-08-network-io-timeout-hardening.md) | F | 网络/IO 抖动超时兜底:redis socket 超时 / MySQL 建连超时 / tick 上限 | wangmingqi | 无独立 D：框架层超时兜底，沿既有客户端构造点补参数，无独立设计 |
| [2026-08-pod-placing-fields](features/2026-08-pod-placing-fields.md) | F | Template 扩展 pod 落位字段(node_name/run_as_user/run_as_group)+ PVC 同 claim 跨容器去重 | wangmingqi | [Agent-Runtime-HLD](designs/archive/Agent-Runtime-HLD.md) |
| [2026-08-postgresql-support-timeouts](features/2026-08-postgresql-support-timeouts.md) | F | PostgreSQL 接入服务框架 + asyncpg 超时兜底 | wangmingqi | 无独立 D：框架层数据库支持扩展，无独立设计 |
| [2026-08-production-observability](features/2026-08-production-observability.md) | F | 生产可观测性:日志体系完善 + /visualization 诊断端点 | wangmingqi | 无独立 D：可观测性补齐，无独立设计 |
| [2026-08-redis-cluster](features/2026-08-redis-cluster.md) | F | Redis Cluster 兼容:键前缀 hash tag 化 + 集群客户端接入 | wangmingqi | [session-manager-design](designs/archive/session-manager-design.md)<br>[resource-manager-design](designs/archive/resource-manager-design.md) |
| [2026-10-redis-no-lua-compat](features/2026-10-redis-no-lua-compat.md) | F | Redis 无 Lua(EVAL 被禁)兼容模式:AGENT_RUNTIME_REDIS_LUA=off 时 WATCH/MULTI/EXEC 全链等价运行 | wangmingqi | [session-manager-design](designs/archive/session-manager-design.md)<br>[resource-manager-design](designs/archive/resource-manager-design.md) |
| [2026-11-scope-index-no-scan](features/2026-11-scope-index-no-scan.md) | F | RM scope 枚举去全库 SCAN(索引集合)+ tick 租约/开火判据修正 | wangmingqi | 无独立 D：现网事故修复；方案记录在本文，无独立设计 |

<a id="module-session_manager"></a>

## session_manager

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [Agent-Runtime-HLD](designs/archive/Agent-Runtime-HLD.md) | D | Agent-Runtime 服务化高层设计(HLD) | wangmingqi | — |
| [D-20261223-1018-pod-level-config-delivery](designs/active/D-20261223-1018-pod-level-config-delivery/design.md) | D | JiuwenSwarm 企业版 Pod 级配置下发设计 | robin1217 | — |
| [routing-deploy-mode-design](designs/archive/routing-deploy-mode-design.md) | D | agent-runtime 外部预建 Pod 模式(routing 供给模式)设计 | wangmingqi | — |
| [session-manager-design](designs/archive/session-manager-design.md) | D | Session Manager 详细设计 | wangmingqi | — |
| [2026-08-27-audit-e2e-repro-fixes](features/2026-08-27-audit-e2e-repro-fixes.md) | F | 全量审计 → e2e 实锤 → 修复:16 项缺陷闭环 | wangmingqi | [Agent-Runtime-HLD](designs/archive/Agent-Runtime-HLD.md) |
| [2026-08-M8-deploy-lock-follower-waitroom](features/2026-08-M8-deploy-lock-follower-waitroom.md) | F | M8:deploy 锁输家改为 follower 等待室——跨副本冷竞争零多余 Pod | wangmingqi | [resource-manager-design](designs/archive/resource-manager-design.md) |
| [2026-08-container-table-split](features/2026-08-container-table-split.md) | F | 2026-08 容器表拆分 + config_sync 三段式契约(K8s 原生形态) | wangmingqi | [Agent-Runtime-HLD](designs/archive/Agent-Runtime-HLD.md) |
| [2026-08-pod-placing-fields](features/2026-08-pod-placing-fields.md) | F | Template 扩展 pod 落位字段(node_name/run_as_user/run_as_group)+ PVC 同 claim 跨容器去重 | wangmingqi | [Agent-Runtime-HLD](designs/archive/Agent-Runtime-HLD.md) |
| [2026-08-production-observability](features/2026-08-production-observability.md) | F | 生产可观测性:日志体系完善 + /visualization 诊断端点 | wangmingqi | 无独立 D：可观测性补齐，无独立设计 |
| [2026-08-redis-cluster](features/2026-08-redis-cluster.md) | F | Redis Cluster 兼容:键前缀 hash tag 化 + 集群客户端接入 | wangmingqi | [session-manager-design](designs/archive/session-manager-design.md)<br>[resource-manager-design](designs/archive/resource-manager-design.md) |
| [2026-08-routing-rules-expression-string](features/2026-08-routing-rules-expression-string.md) | F | routing_rules 改布尔表达式字符串——条件间任意 and/or 组合 | wangmingqi | [session-manager-design](designs/archive/session-manager-design.md) |
| [2026-08-scope-based-routing-config-sync](features/2026-08-scope-based-routing-config-sync.md) | F | scope 重构:config_sync 全量下发 + 规则化路由匹配 + 无请求预热 | wangmingqi | [Agent-Runtime-HLD](designs/archive/Agent-Runtime-HLD.md)<br>[session-manager-design](designs/archive/session-manager-design.md) |
| [2026-08-sidecar-containers](features/2026-08-sidecar-containers.md) | F | Template 扩展 sidecars 字段 + _build_pod_body 多容器(Pod 内可含 jiuwen box)+ 主/sidecar 卷挂载 | wangmingqi | [Agent-Runtime-HLD](designs/archive/Agent-Runtime-HLD.md) |
| [2026-09-agentserver-ns-follow-runtime](features/2026-09-agentserver-ns-follow-runtime.md) | F | AgentServer 默认 namespace 跟随 runtime 自身 ns(POD_NAMESPACE 兜底) | wangmingqi | [Agent-Runtime-HLD](designs/archive/Agent-Runtime-HLD.md) |
| [2026-09-config-refresh-generation](features/2026-09-config-refresh-generation.md) | F | config_refresh:全 scope Pod 强制刷新(代次日落 + 按存量配置重建) | wangmingqi | [Agent-Runtime-HLD](designs/archive/Agent-Runtime-HLD.md)<br>[resource-manager-design](designs/archive/resource-manager-design.md) |
| [2026-09-config-refresh-sunset-gate](features/2026-09-config-refresh-sunset-gate.md) | F | config_refresh 前置日落闸门(连续刷新 409 串行化) | wangmingqi | [Agent-Runtime-HLD](designs/archive/Agent-Runtime-HLD.md) |
| [2026-09-data-triad-alignment](features/2026-09-data-triad-alignment.md) | F | data / created_at / updated_at 三元组对齐 | programmegirl | 无独立 D：数据列对齐，无独立设计 |
| [2026-09-drop-enabled-fields](features/2026-09-drop-enabled-fields.md) | F | 删除两级 enabled 字段:禁用 = 删除,生命周期 = 存在性 + expires_at | wangmingqi | [Agent-Runtime-HLD](designs/archive/Agent-Runtime-HLD.md) |
| [2026-09-drop-legacy-inline-template-columns](features/2026-09-drop-legacy-inline-template-columns.md) | F | 删除 service_config_template legacy 内联容器列 | programmegirl | [Agent-Runtime-HLD](designs/archive/Agent-Runtime-HLD.md) |
| [2026-09-drop-message-timeout](features/2026-09-drop-message-timeout.md) | F | 删除模板字段 message_timeout(全链路死参数) | wangmingqi | [Agent-Runtime-HLD](designs/archive/Agent-Runtime-HLD.md) |
| [2026-09-robustness-hardening](features/2026-09-robustness-hardening.md) | F | 健壮性加固:三路审阅后封堵 14 项系统性短板(孤儿 Pod×2/无事务写库/零超时/故障期 500) | wangmingqi | [Agent-Runtime-HLD](designs/archive/Agent-Runtime-HLD.md) |
| [2026-09-routing-scope-enabled-expires](features/2026-09-routing-scope-enabled-expires.md) | F | routing_scope 增加 enabled / expires_at，生效时过滤 | programmegirl | 无独立 D：scope 字段扩展；enabled 后被 2026-09-drop-enabled-fields 删除 |
| [2026-09-scope-affinity-hold](features/2026-09-scope-affinity-hold.md) | F | scope 亲和保持:规则变更不即时迁移有效旧会话 + 路由性排除日落 | wangmingqi | [session-manager-design](designs/archive/session-manager-design.md) |
| [2026-09-scope-full-fastfail](features/2026-09-scope-full-fastfail.md) | F | 场景 F 快失败:拆除有界等待队列(scope 满 → 立即 503 SCOPE_FULL) | wangmingqi | [session-manager-design](designs/archive/session-manager-design.md) |
| [2026-09-session-create-rebind](features/2026-09-session-create-rebind.md) | F | session.create 临时 key 原子改绑(修复双计数与亲和断裂) | wangmingqi | [Agent-Runtime-HLD](designs/archive/Agent-Runtime-HLD.md)<br>[session-manager-design](designs/archive/session-manager-design.md) |
| [2026-09-sunset-drain-semantics-fix](features/2026-09-sunset-drain-semantics-fix.md) | F | 日落排空语义修复:sync 闸门基准改当前生效版本 + reclaim 落后 Pod 免老化即刻回收 + refresh 闸门过滤在集老代 Pod | wangmingqi | [session-manager-design](designs/archive/session-manager-design.md)<br>[resource-manager-design](designs/archive/resource-manager-design.md) |
| [2026-09-sunset-drain-window](features/2026-09-sunset-drain-window.md) | F | 日落优雅排空窗口:带会话 Pod 保留 session_ttl 再回收 + max_pods surge 余量 | wangmingqi | [resource-manager-design](designs/archive/resource-manager-design.md) |
| [2026-09-system-self-evaluation](features/2026-09-system-self-evaluation.md) | F | 系统自评估与建议能力(观测补齐 + 规则引擎 + LLM 分析) | wangmingqi | 无独立 D：新子包，方案与被否备选记录在本文，无独立设计 |
| [2026-09-template-table-runtime-terms](features/2026-09-template-table-runtime-terms.md) | F | 模板表策略四列改名:DB 列名统一为 wire 术语 | wangmingqi | [session-manager-design](designs/archive/session-manager-design.md) |
| [2026-09-unified-container-canonical](features/2026-09-unified-container-canonical.md) | F | 容器规范形统一——主/sidecar 单一 canonical,加容器字段只改一处 | wangmingqi | [Agent-Runtime-HLD](designs/archive/Agent-Runtime-HLD.md) |
| [2026-10-redis-no-lua-compat](features/2026-10-redis-no-lua-compat.md) | F | Redis 无 Lua(EVAL 被禁)兼容模式:AGENT_RUNTIME_REDIS_LUA=off 时 WATCH/MULTI/EXEC 全链等价运行 | wangmingqi | [session-manager-design](designs/archive/session-manager-design.md)<br>[resource-manager-design](designs/archive/resource-manager-design.md) |
| [2026-10-routing-deploy-mode](features/2026-10-routing-deploy-mode.md) | F | routing 供给模式:外部预建 Pod 只分配不建删(零 K8s 权限) | wangmingqi | [routing-deploy-mode-design](designs/archive/routing-deploy-mode-design.md) |
| [2026-11-scope-index-no-scan](features/2026-11-scope-index-no-scan.md) | F | RM scope 枚举去全库 SCAN(索引集合)+ tick 租约/开火判据修正 | wangmingqi | 无独立 D：现网事故修复；方案记录在本文，无独立设计 |
| [2026-12-runtime-template-init-container](features/2026-12-runtime-template-init-container.md) | F | 运行时模板 initContainer 装配模式 + 容器模板 restartPolicy | taoliankuan123 | 无独立 D：依据外部 spiffe 方案 v2（非本仓 D 资产）；两级分工、指纹兼容与被否方案记录在本文，无独立设计 |
| [F_20261217_1154_ee-agent-memory-deploy](features/F_20261217_1154_ee-agent-memory-deploy.md) | F | JiuwenSwarm 企业版随产品部署 Agent Memory | xy3pe | 无独立 D：按已确认的单副本方案复用产品面组件编排和 Manager 部署参数传递机制，不引入新的调度协议、配置表或页面。 |
| [config-plane-api](specs/agent_runtime/config-plane-api.md) | S | agent-runtime 配置面接口文档 | wangmingqi | — |
| [session-manager](specs/agent_runtime/session-manager.md) | S | session_manager(SM)规格 | wangmingqi | — |

<a id="module-tests"></a>

## tests

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [2026-08-27-audit-e2e-repro-fixes](features/2026-08-27-audit-e2e-repro-fixes.md) | F | 全量审计 → e2e 实锤 → 修复:16 项缺陷闭环 | wangmingqi | [Agent-Runtime-HLD](designs/archive/Agent-Runtime-HLD.md) |
| [2026-08-e2e-full-mounts-stage](features/2026-08-e2e-full-mounts-stage.md) | F | e2e 全量真实规格阶段(--with-mounts):三挂载/PVC 预置/逐字段断言 | wangmingqi | 无独立 D：测试增强，不改服务行为，无独立设计 |
| [2026-08-redis-cluster](features/2026-08-redis-cluster.md) | F | Redis Cluster 兼容:键前缀 hash tag 化 + 集群客户端接入 | wangmingqi | [session-manager-design](designs/archive/session-manager-design.md)<br>[resource-manager-design](designs/archive/resource-manager-design.md) |
| [2026-09-config-refresh-sunset-gate](features/2026-09-config-refresh-sunset-gate.md) | F | config_refresh 前置日落闸门(连续刷新 409 串行化) | wangmingqi | [Agent-Runtime-HLD](designs/archive/Agent-Runtime-HLD.md) |
| [2026-09-load-test-scenarios-checks](features/2026-09-load-test-scenarios-checks.md) | F | 压测脚本重设计:6 场景 + 可视化/ERROR 日志判定层 | wangmingqi | 无独立 D：压测工具重设计，不改服务代码，无独立设计 |
| [2026-09-scope-full-fastfail](features/2026-09-scope-full-fastfail.md) | F | 场景 F 快失败:拆除有界等待队列(scope 满 → 立即 503 SCOPE_FULL) | wangmingqi | [session-manager-design](designs/archive/session-manager-design.md) |
| [2026-10-redis-no-lua-compat](features/2026-10-redis-no-lua-compat.md) | F | Redis 无 Lua(EVAL 被禁)兼容模式:AGENT_RUNTIME_REDIS_LUA=off 时 WATCH/MULTI/EXEC 全链等价运行 | wangmingqi | [session-manager-design](designs/archive/session-manager-design.md)<br>[resource-manager-design](designs/archive/resource-manager-design.md) |
| [2026-11-scope-index-no-scan](features/2026-11-scope-index-no-scan.md) | F | RM scope 枚举去全库 SCAN(索引集合)+ tick 租约/开火判据修正 | wangmingqi | 无独立 D：现网事故修复；方案记录在本文，无独立设计 |
| [e2e-test-cases](specs/agent_runtime/e2e-test-cases.md) | S | agent-runtime 端到端测试用例说明（e2e-test-cases） | wangmingqi | — |
| [load-test](specs/agent_runtime/load-test.md) | S | load_test:场景化压测/浸泡工具(设计与指南) | wangmingqi | — |

<a id="module-unclassified"></a>

## 未分类

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [README](designs/README.md) | D | 设计资产 | wangmingqi | — |
| [README](features/README.md) | F | 实施与决策归档（features）写作规范 | wangmingqi | 无独立 D：说明文档，不对应具体实施 |
