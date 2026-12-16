---
id: F_20261216_1640_shared_oidc_login_surface
title: 管理面与用户面共用 OIDC 连接
type: F
author: zhangmeiliang
author_email: 215575865@qq.com
modules:
  - applications/manager/identity_center
files:
  - applications/manager/identity_center/src/identity_center/core/federation/oidc/config.py
  - applications/manager/identity_center/src/identity_center/core/federation/login_service.py
  - applications/manager/identity_center/src/identity_center/routers/federation_routers.py
  - applications/manager/identity_center/tests/unit_tests/test_oidc_federation.py
designs: []
design_note: 沿用既有单连接双入口方案和联合身份键，未另建仓内设计。
---

# 管理面与用户面共用 OIDC 连接

## 需求与决策

[GitCode #233](https://gitcode.com/openJiuwen/agent-runtime/issues/233) 记录了更换连接 ID 后用户历史不可见的问题。不同连接可能代表不同的信任关系，因此保留 `(connection_id, issuer, sub)` 身份键。两个入口复用同一连接时，沿用该连接已有的平台用户。其他连接的账号、角色和历史不自动迁移。

连接 JSON 中的 `surface` 只限制可用入口。省略时两个入口均可用，显式值保持原限制。纯环境变量部署没有入口参数，为避免升级时自动开放管理面，`from_settings` 对两种变量来源都显式指定 `user`。本地 Demo 仍限用户面。登录使用既有代理头与参数校验，缺少两者时按用户面处理。平台 JWT 和刷新会话均绑定本次登录入口，管理权限仍由 Manager 判断。

`server_code` 将发起入口保存在已有登录状态的 JSON 字段中，回调从该状态生成一次性 code。回调参数不能重选入口。旧状态缺少该字段时沿用显式限制或原默认值 `user`，无需更改表结构。用户面使用子路径部署时，回跳地址也按发起入口选择。

接口行为见[认证中心接口文档](../../../docs/jiuwenswarm-ee/zh/开发文档/接口文档/认证中心接口文档.md)，升级与回调配置见[企业认证服务接入](../../../docs/jiuwenswarm-ee/zh/开发者指南/接口文档/企业认证服务接入.md)。

## 验证与限制

2026-12-16 在 `applications/manager/identity_center` 下用 Python 3.12.16 执行 `python -m pytest -q`。基线 `a0b475d2` 原有 110 项通过。对基线先运行首批 5 个新增用例，管理面连接可见性和两种入口的服务端流程共 3 项失败。实现后共 116 项通过，包括升级前登录状态的回归用例。

评审阶段补测环境变量单连接。在 `c1798a7a` 的代码上，`IDENTITY_SSO_*`、旧版浏览器登录和旧版服务端登录均在管理面列出了连接。修复后这 3 个用例均确认管理面列表为空、配置和登录接口返回 404，且没有访问上游。双入口服务端流程使用省略 `surface` 的真实 JSON 配置验证。全套 119 项通过。

测试通过 FastAPI 路由、RSA 签名与验签、SQLite 记录验证用户映射、入口隔离、刷新会话、令牌交接、一次性换码与重放拒绝。上游 OIDC 接口使用 HTTP 模拟。未连接真实 Keycloak 或集群。上线前应核对两侧代理头、回调地址、浏览器 Cookie 和保留账号的管理角色。
