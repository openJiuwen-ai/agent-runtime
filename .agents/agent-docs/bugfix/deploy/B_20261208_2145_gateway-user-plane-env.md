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
  - deploy/jiuwenswarm-ee/deploy_handler.sh
  - docs/jiuwenswarm-ee/zh/快速开始/集群部署指南.md
designs: []
design_note: 部署侧补齐配置，没有独立设计；行为来自 agent-gateway 仓库的设计 D-20261205-1646-enterprise-user-plane-auth（企业版用户面认证与准入收进 Gateway）。
---

# 部署模板缺少 Gateway 企业版用户面认证所需的环境变量

## 现象与影响

agent-gateway 的 develop 自 2026-12-08 起包含“企业版用户面认证与准入收进 Gateway”的改动（合并请求 !582 到 !584）。企业版且 Gateway 处于 runtime 模式（部署模式为 `routing` 或 `full`）时，Gateway 启动时会校验 `GATEWAY_IDENTITY_CENTER_URL` 和 Manager 数据库的连接配置；缺少任何一项，进程报“企业版用户面认证缺少配置”并退出，不启动。

本仓库的部署模板没有向 Gateway 提供这些变量：`gateway-env.configmap.template.yaml` 和共用的 Secret 都没有对应的条目。按修复前的模板部署包含上述改动的 Gateway 版本时，Gateway 无法启动。

影响范围：所有部署模式为 `routing` 或 `full` 的企业版环境。`off` 模式和个人版不启用这项认证，不受影响。

## 关联设计与当前契约

本次修复没有独立设计，依据 agent-gateway 仓库的设计 `D-20261205-1646-enterprise-user-plane-auth` 和规约 `S_01_user_plane_auth`：Gateway 用身份中心校验平台会话，用只读账号读取 Manager 库的视图 `user_access_instance_grant` 来判断实例准入。部署侧的契约是：部署工具为 Gateway 提供身份中心地址和数据库的连接信息。

## 根因与修复决策

**根因**

二期的代码改动只在 agent-gateway 和 jiuwenswarm 两个仓库里完成，部署脚本没有同步增加 Gateway 新需要的变量。

只改模板还不够：存量集群升级时，新增的变量到不了正在运行的 Gateway。

- openshift 形态：`kctl_apply_resource` 对已存在的对象直接跳过（打印“已存在，更新用 replace”），`jiuwenswarm-gateway-envfile` 和 `jiuwenswarm-secret-configmap` 里新增的键不会写入集群。
- k8s 形态：`kubectl apply` 会更新本次目标组件的 ConfigMap 和 Secret，但 Pod 只在启动时读取 `envFrom`；Gateway 镜像不变时（例如先升级了镜像、之后再补模板），Pod 不会重建，仍然读不到新增的变量。
- k8s 形态单独执行 `./deploy.sh up gateway`：共用的 Secret 属于 `secret` 组件，集群里已经有这个 Secret 时它不会再被 apply，`GATEWAY_MANAGER_DB_PASSWORD` 仍然缺失。

**修复**

- `gateway-env.configmap.template.yaml` 增加 `GATEWAY_IDENTITY_CENTER_URL`、`GATEWAY_MANAGER_DB_TYPE`、`GATEWAY_MANAGER_DB_HOST`、`GATEWAY_MANAGER_DB_PORT`、`GATEWAY_MANAGER_DB_NAME`、`GATEWAY_MANAGER_DB_USER`、`GATEWAY_MANAGER_PG_SCHEMA`。取值复用部署中已有的变量：`IDENTITY_SVC_URL`、`DB_TYPE`、`DB_HOST`、`DB_PORT`、`MANAGER_DB_NAME`、`WEB_SERVER_DB_USER`、`MANAGER_PG_SCHEMA`。这些变量现在提供给 user-backend 使用，含义相同。
- `configmap-secret.template.yaml` 增加 `GATEWAY_MANAGER_DB_PASSWORD`，取值与 `WEB_SERVER_DB_PASSWORD` 相同。密码放在 Secret 里，与其他密码的做法一致。
- `.env.example` 的注释写明这个账号现在由 user-backend 和 Gateway 共用。
- `deploy_handler.sh` 在部署 gateway 组件时补齐存量集群（`reconcile_gateway_user_plane_env`，写法与 `reconcile_link_mtls`、`reconcile_web_tls` 一致）：
  - 两种集群形态下，都只补本次新增且集群里缺失的键，已有键的取值不改动。`GATEWAY_MANAGER_DB_PASSWORD` 沿用集群里现有的 `WEB_SERVER_DB_PASSWORD`；集群里没有这一项时取部署变量的值。
  - 部署 gateway 组件之前先记录集群里缺了哪些键（`gateway_user_plane_env_snapshot`）。本次运行补齐了配置时，给 Gateway 的 Deployment 打上 `kubectl.kubernetes.io/restartedAt` 注解触发一次滚动更新，两种集群形态都适用。
  - Gateway 不处于 runtime 模式（部署模式为 `off`）时不做这两步。
  - 首次部署时集群里还没有这两个对象，不属于“补齐”，不会多一次重启。重复执行 `up` 时键已齐全，也不会重启。

`MANAGER_PG_SCHEMA` 属于允许留空的变量，留空时这一行不渲染，Gateway 使用它自己的默认值 `public`。

**考虑过的其他做法**

- 让 Gateway 的代码在读不到自己的变量时改读 user-backend 的变量（`WEB_SERVER_*`）。环境变量按容器注入，Gateway 的容器里没有这些变量，代码层面的回退读不到，部署模板仍然需要改动。没有采用。
- 为 Gateway 另建一个数据库只读账号。隔离更彻底，但需要新增账号的创建、授权和密码管理；现有的账号已经用于读取所需的视图。本次先复用，是否另建账号列在遗留事项里。
- 不改部署流程，只在文档里写明存量环境需要手工 replace 这两个对象并重启 Gateway。这次修复要解决的正是已部署集群的升级；部署日志里只有一行“已存在”，运维容易误以为已经生效。没有采用，改为在部署流程里补齐。

## 回归证据与适用范围

- 候选版本为本分支（基于 develop `a3c80728`）加上本次变更。验证环境为 macOS，Python 3.11，bash 3.2。
- 按部署脚本替换占位符的规则（`<<变量>>` 替换为部署变量的值），用一组示例取值渲染 `gateway-env.configmap.template.yaml` 和 `configmap-secret.template.yaml`。渲染后的两个文件没有残留的占位符。
- 把渲染得到的 ConfigMap 和 Secret 的条目作为环境变量，交给 agent-gateway（develop `170fbe5d9`）的配置类 `UserPlaneSettings` 读取。`missing_configuration()` 返回空列表，说明变量名与 Gateway 读取的名称一致，必填项齐全；读到的数据库账号正是 user-backend 的账号。
- `reconcile_gateway_user_plane_env` 用模拟的集群对象验证：把 `deploy_handler.sh` 里的函数放到 bash 3.2 下执行，`kctl_http`、`kctl_patch`、`kctl_patch_strategic`、`kctl_run` 和 `yq` 换成按同样接口实现的替身，集群对象存成 JSON 文件。18 个场景全部符合预期：
  - openshift 形态，存量集群：缺失的键被补上，已有的键（包括运维手工添加的键和取值不同的键）不变，密码等于集群里的 `WEB_SERVER_DB_PASSWORD`，Gateway 重启一次。
  - openshift 形态，可选变量 `MANAGER_PG_SCHEMA` 留空：不补这个键。
  - openshift 形态和 k8s 形态，第二次执行、首次部署、`off` 模式：不补键，不重启。
  - k8s 形态，存量集群且镜像不变：重启一次。单独执行 `up gateway`（共用 Secret 没有被重新 apply）时，Secret 里缺少的键由补齐逻辑加上；完整执行 `up`（`secret` 组件已先更新 Secret）时不重复补键。
  - 集群里的 Secret 没有 `WEB_SERVER_DB_PASSWORD`：密码取部署变量的值。
  - 补键或重启的请求失败：部署中止，报错信息带上对象名。
  - 取值里带引号和反斜杠：写入的值与渲染结果一致。
  - 渲染结果里某个键的值为空：这个键不补，提示写到标准错误，不影响其余键的补齐请求。
- 没有验证的部分：
  - 在真实集群上用部署脚本完整部署一次。上面的替身只实现了本功能用到的调用，真实的 `yq`、`kubectl` 和 curl 通道没有在本地执行到这段逻辑。
  - user-backend 的只读账号对视图 `user_access_instance_grant` 的读取权限。user-backend 目前用同一个账号读取这个视图，按理具备，没有在真实的数据库上确认。
  - Manager 驱动的部署路径。命令行和 Manager 两条路径使用同一套模板和部署脚本，本次没有分别运行。

## 防错模式与资料同步

本次不新增规则文件。值得复用的做法：Gateway 新增启动必需的环境变量时，除了检查 `deploy/jiuwenswarm-ee/templates/` 下对应的 ConfigMap 和 Secret 模板，还要确认存量集群能拿到新增的键（openshift 形态的 apply 会跳过已存在的对象，Pod 不会重新读取 `envFrom`）。已更新 `.env.example` 的注释和《集群部署指南》“行为说明”里关于 Gateway 环境变量补齐的一条。

## 遗留与后续

| 遗留项 | 未处理原因 / 性质 | 影响与现有处置 | 后续入口 / 条件及所需验证 |
| --- | --- | --- | --- |
| Gateway 与 user-backend 共用同一个数据库只读账号 | 有意取舍：先复用现有的账号 | 两个组件持有同一份凭据 | 需要更严格的隔离时，为 Gateway 另建只有该视图读取权限的账号，并同步修改部署脚本 |
| 上线顺序 | 部署流程，不在本次范围 | 包含上述改动的 Gateway 必须先于停止校验的 user-backend（jiuwenswarm !11828）上线，否则两边都不校验 | 上线时先更新 Gateway，再更新 user-backend |
| 补齐只针对本次新增的键 | 有意取舍：与 `reconcile_link_mtls` 一样只处理本功能的字段，不改变其他对象“已存在则跳过”的规则 | 此前其他改动给这两个对象新增、但在存量 openshift 集群上被跳过的键，本次不会补 | 需要统一处理时，把补齐规则扩展到渲染出的全部键，并逐个确认新增键对存量集群的影响 |
| 单独执行 `up gateway` 时不检查 `WEB_SERVER_DB_USER` 是否为专用账号 | 有意取舍：不改动现有的校验规则（`check_web_server_vars` 只在部署 web-server 或 manager-server 时检查） | Gateway 现在也使用这个账号。只读账号由部署工具在部署管理面组件时创建，同一个集群上部署这些组件时校验会生效 | 希望单独部署 gateway 时也拦截时，把 `gateway` 加进 `check_web_server_vars` 的目标判断 |
| 是否重启只看本次运行开始时集群里缺不缺键 | 有意取舍：不引入额外的标记 | 补键成功但重启请求失败后，再次执行时键已齐全，不会再次重启。Gateway 镜像随升级变化时，Pod 仍会因镜像更新而重建；镜像不变且 Pod 因为缺少配置起不来时，就绪等待会失败，需要删除 Gateway 的 Pod | 需要覆盖这种情况时，在 Gateway 的 Pod 模板上加一个标记，补齐后没有标记就重启 |
