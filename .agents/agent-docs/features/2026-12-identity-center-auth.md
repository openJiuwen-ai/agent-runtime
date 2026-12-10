---
id: 2026-12-identity-center-auth
title: "identity_center 内部 JWT 签发与验签接入（agent-runtime / manager-server）"
type: F
author: zhao_ting_v
modules:
  - applications/agent_runtime
  - applications/manager/identity_center
  - applications/manager/manager_server
---
# identity_center 内部 JWT：签发、JWKS 验签与严格模式（agent-runtime / manager-server 接入）

- 日期：2026-12-10
- 涉及模块：identity_center（签发）/ agent_runtime（消费）/ manager_server（管理面消费）/ 测试 / 部署 / 文档

## 背景与动机

企业部署统一身份时，Keycloak 是唯一身份源，但组件不应各自对接 Keycloak。此前
agent-runtime / manager-server 没有统一验签内部 JWT 的入口：agent-runtime 保留厂商
登录语义，manager-server 只验单 PEM。需要统一为“identity_center 唯一对接 Keycloak，
签发 RS256 内部 JWT（含 `roles`/`tenant_id`/`groups`/`surface`），各组件只认这个 JWT”，
并统一以 `GATEWAY_IDENTITY_CENTER_URL` 配置即启用严格验签、留空即回退原行为。

## 方案

- identity_center 签发内部 JWT：`iss=openjiuwen-identity`、`aud=openjiuwen`，TTL 30min，
  携带 `roles`/`tenant_id`/`groups`/`surface`/`preferred_username`，header 带 `kid`。
- 公钥经 `GET /v1/auth/jwks` 公布（JWKS，按 `kid` 选钥，支持轮换重叠窗口）；
  `GET /v1/auth/public_key` 单 PEM 仅旧版兼容/无 kid 旧格式兜底。
- 多部门租户模型（`IDENTITY_FEDERATION_TENANT_GROUPS_ENABLED=1`）：Keycloak 部门组落成
  租户 org，`tenant_id`=首个部门组；角色组经 role_mappings 排除、映射为本地角色。
- agent_runtime 严格模式：验签 identity_center JWT → `LocalPrincipal`
  （`user_id←sub`、`organization_id←tenant_id`、`roles←roles`）；`surface=user` 强制；
  中间件用验签 principal 覆盖请求体 metadata 身份，无 token 401。
- manager-server：JWKS 按 `kid` 选钥；JWKS 可用但无该 kid → 拒绝；仅 JWKS 不可用或无
  kid 旧格式才回落单 PEM。
- 存量迁移原语：`/v1/users/by-username/{username}`（本地→联邦 `preferred_username`，
  分页、`connection_id` 消歧）与 `GET /v1/users/federated`（按连接分页导出）。

## 实现

- identity_center：`security/tokens.py`（claims/kid）、`security/jwt_keys.py`（多钥落库、
  轮换开关 `IDENTITY_JWT_ROTATION_SECONDS` 默认 0、多副本刷新
  `IDENTITY_JWT_KEY_REFRESH_SECONDS` 默认 60）、`core/federation/*`（OIDC 连接/角色映射/
  部门租户/成员同步/审计）、`routers/iam_routers.py`（迁移查询/导出）。
- agent_runtime：`src/agent_runtime/identity_auth.py`（验签 + 中间件）+ `main.py` 装配，
  `/healthz`、`/visualization/*` 豁免。
- manager_server：`security/jwt_verify.py`（JWKS 选钥/拒绝/兜底）、
  `infrastructure/config.py`（`IDENTITY_JWKS_URL`）；`fastapi` 约束收紧 `<0.120`
  （新版本惰性路由包含破坏既有路由策略扫描测试）。

## 验证

- identity_center 全量 111 passed（租户隔离、JWKS 轮换/刷新、回填、迁移查询等）。
- agent_runtime `test_identity_auth.py` 27 passed（surface、null-tenant 覆盖、groups 类型）。
- manager_server 全量 389 passed（JWKS 选钥/未知 kid 拒绝/PEM 兜底）。
- P4 联调（mock Keycloak 双 realm → identity_center → 五个消费方）10/10 场景通过。

## 影响面

- 配置：见 `agent_runtime.server.env.example` / `agent_runtime.local.env.example`
  （`GATEWAY_IDENTITY_CENTER_URL` 等）与 `manager/.env.example`（`IDENTITY_JWKS_URL` 等）、
  `manager/README.md`。
- 兼容性：`GATEWAY_IDENTITY_CENTER_URL` 未配置时 agent-runtime 不启用验签，原行为不变；
  轮换默认关闭。
- 遗留：存量 session/workspace/skill/trace/项目成员的改绑脚本与回滚（当前只提供迁移
  原语）；bot/project 资源级授权属二期资源注册表。
