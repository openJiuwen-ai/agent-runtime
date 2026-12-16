---
id: 2026-12-identity-center-auth
title: "identity_center 内部 JWT 签发与验签接入（manager-server；agent-runtime 为纯内部控制面）"
type: F
author: zhao_ting_v
modules:
  - applications/agent_runtime
  - applications/manager/identity_center
  - applications/manager/manager_server
---
# identity_center 内部 JWT：签发与 JWKS 验签（manager-server 管理面消费；agent-runtime 不验用户 JWT）

- 日期：2026-12-10
- 涉及模块：identity_center（签发）/ manager_server（管理面消费）/ agent-runtime（内部控制面）/ 测试 / 部署 / 文档

## 背景与动机

企业部署统一身份时，Keycloak 是唯一身份源，但组件不应各自对接 Keycloak。此前
manager-server 没有统一验签内部 JWT 的入口，只验单 PEM。需要统一为“identity_center
唯一对接 Keycloak，签发 RS256 内部 JWT（含 `roles`/`tenant_id`/`groups`/`surface`），
各直接消费方只认这个 JWT”，并统一以 `GATEWAY_IDENTITY_CENTER_URL` 配置即启用严格
验签、留空即回退原行为。

agent-runtime 的全部 `/api/session` 端点都是 Manager/内部调用，用户身份由调用
runtime 的上游接入层认证；runtime 自身不解析、不验签用户 JWT，其控制面安全由
link mTLS（enforce）或网络隔离承担。

## 方案

- identity_center 签发内部 JWT：`iss=openjiuwen-identity`、`aud=openjiuwen`，TTL 30min，
  携带 `roles`/`tenant_id`/`groups`/`surface`/`preferred_username`，header 带 `kid`。
- 公钥经 `GET /v1/auth/jwks` 公布（JWKS，按 `kid` 选钥，支持轮换重叠窗口）；
  `GET /v1/auth/public_key` 单 PEM 仅旧版兼容/无 kid 旧格式兜底。
- 多部门租户模型（`IDENTITY_FEDERATION_TENANT_GROUPS_ENABLED=1`）：Keycloak 部门组落成
  租户 org，`tenant_id`=首个部门组；角色组经 role_mappings 排除、映射为本地角色。
- manager-server：JWKS 按 `kid` 选钥；JWKS 可用但无该 kid → 拒绝；仅 JWKS 不可用或无
  kid 旧格式才回落单 PEM。
- agent-runtime：不启用 JWT 验签。8 个 `/api/session` 控制面端点
  （route/touch/rebind + config_sync/config_refresh/cleanup/register_pods/
  deregister_pods）由内部服务认证（link binding / mTLS）保护；`/healthz`、
  `/visualization/*` 保持原有内部访问方式。部署时 runtime 端口不得直接暴露给浏览器
  或普通用户网络，生产应设 `JIUWENSWARM_LINK_MTLS_MODE=enforce`，否则需 NetworkPolicy、
  安全组或等价网络隔离。
- 存量迁移原语：`/v1/users/by-username/{username}`（本地→联邦 `preferred_username`，
  分页、`connection_id` 消歧）与 `GET /v1/users/federated`（按连接分页导出）。

## 实现

- identity_center：`security/tokens.py`（claims/kid）、`security/jwt_keys.py`（多钥落库、
  轮换开关 `IDENTITY_JWT_ROTATION_SECONDS` 默认 0、多副本刷新
  `IDENTITY_JWT_KEY_REFRESH_SECONDS` 默认 60）、`core/federation/*`（OIDC 连接/角色映射/
  部门租户/成员同步/审计）、`routers/iam_routers.py`（迁移查询/导出）。
  轮换关闭时不启动周期刷新任务；refresh session 只保存登录面，roles/tenant 在刷新时重算。
- manager_server：`security/jwt_verify.py`（JWKS 选钥/拒绝/兜底）、
  `infrastructure/config.py`（`IDENTITY_JWKS_URL`）；`fastapi` 约束收紧 `<0.120`
  （新版本惰性路由包含破坏既有路由策略扫描测试）。
  `IDENTITY_JWKS_URL` 留空时从 `IDENTITY_PUBLIC_KEY_URL` 推导；JWKS 404/405
  立即回落 PEM，已命中 kid 后验签失败不再回落到单 PEM。
- agent-runtime：不新增验签实现、不引入 PyJWT 依赖；`main.py` 维持原中间件装配
  （link binding guard + 指标 + healthz/visualization + session handlers）。

## 验证

- identity_center 全量 130 passed（租户隔离、JWKS 轮换/刷新、回填、迁移查询等；unit 113 + system 17）。
- manager_server 全量 389 passed（JWKS 选钥/未知 kid 拒绝/PEM 兜底）。
- agent-runtime 定向回归 20 项通过（`test_http_smoke.py` + `test_main_lifecycle.py` +
  `test_link_mtls.py` + `test_link_profile_runtime.py`）：8 个 `/api/session` 端点不依赖
  Authorization，`JIUWENSWARM_LINK_MTLS_MODE` off/observe/enforce 行为不变，启动不访问
  identity_center。
- P4 联调（mock Keycloak 双 realm → identity_center → 消费方）场景通过。

## 影响面

- 配置：`manager/.env.example`（`IDENTITY_JWKS_URL` 等）、`manager/README.md`。
  agent-runtime 不读取 `GATEWAY_IDENTITY_CENTER_URL`；该 URL 只控制 skillhub、
  agent-insight 等直接消费方。
- 兼容性：manager-server 未配置 `IDENTITY_JWKS_URL` 时沿用单 PEM 行为；轮换默认关闭；
  agent-runtime 无新增开关，接口与请求结构不变。
- 遗留：存量 session/workspace/skill/trace/项目成员的改绑脚本与回滚（当前只提供迁移
  原语）；bot/project 资源级授权属二期资源注册表。

