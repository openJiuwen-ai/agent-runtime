---
id: B_20261208_2145_gateway-user-plane-env
title: 部署模板缺少 Gateway 企业版用户面认证所需的环境变量
type: B
author: yechenzhen
author_email: yechenzhen1@huawei.com
modules: [deploy/jiuwenswarm-ee]
files:
  - deploy/jiuwenswarm-ee/templates/gateway-env.configmap.template.yaml
  - deploy/jiuwenswarm-ee/templates/configmap-secret.template.yaml
  - deploy/jiuwenswarm-ee/.env.example
designs: []
design_note: 部署侧补齐配置，没有独立设计；行为来自 agent-gateway 仓库的设计 D-20261205-1646-enterprise-user-plane-auth（企业版用户面认证与准入收进 Gateway）。
---

# 部署模板缺少 Gateway 企业版用户面认证所需的环境变量

## 现象与影响

agent-gateway 的 develop 自 2026-12-08 起包含“企业版用户面认证与准入收进 Gateway”的改动（合并请求 !582 到 !584）。企业版且 Gateway 处于 runtime 模式（部署模式为 `routing` 或 `full`）时，Gateway 启动时会校验 `GATEWAY_IDENTITY_CENTER_URL` 和 Manager 数据库的连接配置；缺少任何一项，进程报“企业版用户面认证缺少配置”并退出，不启动。

本仓库的部署模板没有向 Gateway 提供这些变量：`gateway-env.configmap.template.yaml` 和共用的 Secret 都没有对应的条目。按现有模板部署包含上述改动的 Gateway 版本时，Gateway 无法启动。

影响范围：所有部署模式为 `routing` 或 `full` 的企业版环境。`off` 模式和个人版不启用这项认证，不受影响。

## 关联设计与当前契约

本次修复没有独立设计，依据 agent-gateway 仓库的设计 `D-20261205-1646-enterprise-user-plane-auth` 和规约 `S_01_user_plane_auth`：Gateway 用身份中心校验平台会话，用只读账号读取 Manager 库的视图 `user_access_instance_grant` 来判断实例准入。部署侧的契约是：部署工具为 Gateway 提供身份中心地址和数据库的连接信息。

## 根因与修复决策

**根因**

二期的代码改动只在 agent-gateway 和 jiuwenswarm 两个仓库里完成，部署脚本没有同步增加 Gateway 新需要的变量。

**修复**

- `gateway-env.configmap.template.yaml` 增加 `GATEWAY_IDENTITY_CENTER_URL`、`GATEWAY_MANAGER_DB_TYPE`、`GATEWAY_MANAGER_DB_HOST`、`GATEWAY_MANAGER_DB_PORT`、`GATEWAY_MANAGER_DB_NAME`、`GATEWAY_MANAGER_DB_USER`、`GATEWAY_MANAGER_PG_SCHEMA`。取值复用部署中已有的变量：`IDENTITY_SVC_URL`、`DB_TYPE`、`DB_HOST`、`DB_PORT`、`MANAGER_DB_NAME`、`WEB_SERVER_DB_USER`、`MANAGER_PG_SCHEMA`。这些变量现在提供给 user-backend 使用，含义相同。
- `configmap-secret.template.yaml` 增加 `GATEWAY_MANAGER_DB_PASSWORD`，取值与 `WEB_SERVER_DB_PASSWORD` 相同。密码放在 Secret 里，与其他密码的做法一致。
- `.env.example` 的注释写明这个账号现在由 user-backend 和 Gateway 共用。

`MANAGER_PG_SCHEMA` 属于允许留空的变量，留空时这一行不渲染，Gateway 使用它自己的默认值 `public`。

**考虑过的其他做法**

- 让 Gateway 的代码在读不到自己的变量时改读 user-backend 的变量（`WEB_SERVER_*`）。环境变量按容器注入，Gateway 的容器里没有这些变量，代码层面的回退读不到，部署模板仍然需要改动。没有采用。
- 为 Gateway 另建一个数据库只读账号。隔离更彻底，但需要新增账号的创建、授权和密码管理；现有的账号已经用于读取所需的视图。本次先复用，是否另建账号列在遗留事项里。

## 回归证据与适用范围

- 候选版本为本分支（基于 develop `b6ae293c9`）加上本次变更。验证环境为 macOS，Python 3.11。
- 按部署脚本替换占位符的规则（`<<变量>>` 替换为部署变量的值），用一组示例取值渲染 `gateway-env.configmap.template.yaml` 和 `configmap-secret.template.yaml`。渲染后的两个文件没有残留的占位符。
- 把渲染得到的 ConfigMap 和 Secret 的条目作为环境变量，交给 agent-gateway（develop `170fbe5d9`）的配置类 `UserPlaneSettings` 读取。`missing_configuration()` 返回空列表，说明变量名与 Gateway 读取的名称一致，必填项齐全；读到的数据库账号正是 user-backend 的账号。
- 没有验证的部分：
  - 在真实集群上用部署脚本完整部署一次。
  - user-backend 的只读账号对视图 `user_access_instance_grant` 的读取权限。user-backend 目前用同一个账号读取这个视图，按理具备，没有在真实的数据库上确认。
  - Manager 驱动的部署路径。命令行和 Manager 两条路径使用同一套模板和部署变量，本次没有分别运行。

## 防错模式与资料同步

本次不新增规则文件。值得复用的做法：Gateway 新增启动必需的环境变量时，同时检查 `deploy/jiuwenswarm-ee/templates/` 下对应的 ConfigMap 和 Secret 模板。已更新 `.env.example` 的注释。

## 遗留与后续

| 遗留项 | 未处理原因 / 性质 | 影响与现有处置 | 后续入口 / 条件及所需验证 |
| --- | --- | --- | --- |
| Gateway 与 user-backend 共用同一个数据库只读账号 | 有意取舍：先复用现有的账号 | 两个组件持有同一份凭据 | 需要更严格的隔离时，为 Gateway 另建只有该视图读取权限的账号，并同步修改部署脚本 |
| 上线顺序 | 部署流程，不在本次范围 | 包含上述改动的 Gateway 必须先于停止校验的 user-backend（jiuwenswarm !11828）上线，否则两边都不校验 | 上线时先更新 Gateway，再更新 user-backend |
