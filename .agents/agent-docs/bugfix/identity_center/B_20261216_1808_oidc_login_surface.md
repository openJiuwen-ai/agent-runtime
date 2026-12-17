---
id: B_20261216_1808_oidc_login_surface
title: 修复 OIDC 登录回调丢失发起入口和切换入口时的账号连续性问题
type: B
author: zhangmeiliang
author_email: 215575865@qq.com
modules:
  - applications/manager/identity_center
files:
  - applications/manager/.env.example
  - applications/manager/identity_center/src/identity_center/core/federation/oidc/config.py
  - applications/manager/identity_center/src/identity_center/core/federation/login_service.py
  - applications/manager/identity_center/src/identity_center/infrastructure/config.py
  - applications/manager/identity_center/src/identity_center/security/tokens.py
  - applications/manager/identity_center/tests/unit_tests/test_oidc_federation.py
  - deploy/jiuwenswarm-ee/.env.example
  - deploy/jiuwenswarm-ee/global_vars.sh
  - deploy/jiuwenswarm-ee/templates/identity.template.yaml
  - deploy/jiuwenswarm-ee/var_handler.sh
designs: []
design_note: 依据工单 246 的复现结果和已有联合身份映射契约修复，未另建仓内设计。
---

# OIDC 登录入口绑定与账号连续性

## 现象与根因

[Bug #246](https://gitcode.com/openJiuwen/agent-runtime/issues/246) 涉及登录期间同一连接的入口配置发生变化。旧版 `server_code` 只在回调时查询连接的当前入口，登录状态没有保存发起入口。两个实例共享同一数据库但加载不同的连接配置时，回调可能将兑换码绑定到错误入口。

另见 [#233](https://gitcode.com/openJiuwen/agent-runtime/issues/233)。为了从两个入口登录而配置两个连接 ID，会为相同签发方和主体生成不同的平台用户。切换连接后，按原平台用户索引的历史可能不可见。

## 修复与兼容性

登录入口由代理头和请求参数校验确定。`browser_pkce` 按该入口签发令牌和刷新会话。`server_code` 将入口与浏览器绑定一起写入登录状态，回调只使用已保存的入口，并在向上游换票前核实当前连接仍允许该入口。缺失或无效的入口不能推断，相关在途登录需重新发起。

基于 [MR #1026](https://gitcode.com/openJiuwen/agent-runtime/pull/1026) 合入后的 `e896bebf`，保留显式 `manager,user`、分入口回调地址和回调入口校验。浏览器绑定核验通过后，若原入口已停用，消费登录状态并拒绝换票，防止配置回退后重用该状态。

连接 JSON 省略 `surface` 的默认行为从仅用户面改为双入口。显式的 `user` 和 `manager` 仍限制入口。本地 Demo 保持仅用户面。沿用原连接 ID 可以保留原平台账号。保留 `(connection_id, issuer, sub)` 隔离，避免跨信任关系合并用户。管理角色仍由 Manager 单独校验。

2026-12-17 评审修订。企业 SSO 和旧版 OIDC 环境变量单连接共用 `IDENTITY_FEDERATION_OIDC_SURFACE`，省略、空字符串或 `user` 仅允许用户面，`manager` 仅允许管理面，其他非空值校验失败。部署默认值为 `user`，服务端也兼容旧模板传入的空值。该变量不启用连接，也不覆盖 JSON 中的入口设置。需要共享连接时使用 JSON 并省略 `surface`。

## 验证与回退

在 `develop` 的 `75844d3e` 上，用户面切换到管理面和反向切换均复现了携带兑换码的 303。修复后两种场景均返回 404，登录状态已消费，没有调用上游换票接口或写入兑换码。JSON 双入口复用同一平台用户，回退到原连接后分别恢复原有映射。测试还覆盖显式入口限制、环境变量、JWT 与刷新会话、令牌交接、子路径和兑换码重放。

基于 `e896bebf`，在 `applications/manager/identity_center` 目录使用 Python 3.12.16 执行 `python -m pytest -q`，168 项测试通过。使用 FastAPI、SQLite、RSA 与模拟 OIDC 上游。未对真实集群的历史列表或 Keycloak 客户端做变更和联调。

环境变量回归覆盖企业 SSO、旧版浏览器和授权码流程的入口可见性、受限入口拒绝和令牌入口。文件优先级测试覆盖环境变量省略、留空和显式 `manager` 时 JSON 仍可共享或限制入口。使用 Bash 5.3 和 yq 4.55.1 本地渲染 Identity 清单并读取服务设置，省略、空值、`user`、`manager` 均符合预期，三个非法值被拦截。

回退时恢复原连接配置与回调地址，重新发起登录。此次变更不迁移表或历史数据。具体步骤见[企业认证服务接入](../../../../docs/jiuwenswarm-ee/zh/开发者指南/接口文档/企业认证服务接入.md)。
