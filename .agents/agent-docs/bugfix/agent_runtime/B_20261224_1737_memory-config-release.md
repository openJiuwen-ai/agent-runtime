---
id: B_20261224_1737_memory-config-release
title: 企业版 Memory 配置的部署隔离、发布拒绝与工作负载切换
type: B
author: robin1217
author_email: chenruikai@huawei.com
modules: [applications/agent_runtime, applications/manager, deploy/jiuwenswarm-ee]
files:
  - applications/agent_runtime/src/agent_runtime/config_plane.py
  - applications/agent_runtime/src/agent_runtime/resource_manager/k8s.py
  - applications/agent_runtime/tests/test_config_plane.py
  - applications/agent_runtime/scripts/e2e_memory_config.py
  - applications/manager/manager_server/src/manager_server/core/application_config/memory_service.py
  - applications/manager/manager_server/src/manager_server/core/application_config/memory_fields.py
  - applications/manager/manager_server/src/manager_server/manager_config_push/client.py
  - applications/manager/manager_server/src/manager_server/routers/application_config_routers.py
  - applications/manager/manager_server/src/manager_server/core/application_config/memory_native.py
  - applications/manager/manager_server/src/manager_server/core/template/model_template.py
  - applications/manager/manager_server/src/manager_server/models/application_config_models.py
  - applications/manager/manager_server/tests/test_memory_service.py
  - applications/manager/manager_server/tests/unit_tests/manager/test_deploy_tool_programmatic.py
  - applications/manager/manager_server/tests/unit_tests/manager/test_runtime_push_reject_detail.py
  - applications/manager/manager_web/src/pages/instance/MemoryServicePanel.tsx
  - applications/manager/manager_web/src/pages/instance/MemoryEditor.tsx
  - applications/manager/manager_web/src/services/api.ts
  - applications/manager/manager_web/src/i18n/locales/zh.json
  - applications/manager/manager_web/src/i18n/locales/en.json
  - applications/manager/manager_web/tests/memoryService.test.mjs
  - applications/manager/manager_web/tests/serviceConfigExportImport.test.mjs
  - deploy/jiuwenswarm-ee/.env.example
  - deploy/jiuwenswarm-ee/args_handler.sh
  - deploy/jiuwenswarm-ee/k8s_handler.sh
  - deploy/jiuwenswarm-ee/deploy_handler.sh
  - deploy/jiuwenswarm-ee/template_handler.sh
designs: [D-20261223-1018-pod-level-config-delivery]
---

# 企业版 Memory 配置发布与部署修复

## 现象与根因

在 `a06e4a64` 上复查 [Pod 级配置下发](../../features/F_20261223_1907_pod-level-config-delivery.md)。部署隔离、单个副本拒绝和工作负载切换需要分别验证，仅检查首次发布返回值无法覆盖。

| 触发条件 | 根因与修复 |
|---|---|
| 两套部署共享 Redis，先发布 R41 再发布 R2 | 三个键都缺部署前缀。控制令牌相同时第二套被误判为旧版，令牌不同时无法解密另一套的快照。三个键统一使用 `user_key_prefix()`。 |
| Pod 拒绝 R2 后继续上报已生效的 R1 | 原先只在推送响应中记录拒绝。现在将拒绝版本保存在现有状态 Hash，按 UID 和当前发布号判断。保留实时版本和在途计数，接受目标版本或更换 UID 后清理。 |
| 首次绑定 DashScope 向量模板 | 向量模型曾沿用 LLM 驱动。改用 OpenAI 协议并保留向量空间身份，预览时拒绝不支持的地址和协议，更新绑定模板时同样校验。 |
| Deployment 仍有旧副本或省略副本数 | 滚动判断补充总副本数与已更新数的比较。期望数仅在缺省时取 1。 |
| 关闭受管模式、切换工作负载或清空镜像后完整卸载 | 探针仅更换连接方式。在线部署在渲染前排除另一种同名工作负载，冲突时保留原清单供显式停止。完整卸载按 Secret 的创建标记清理。 |

## 可删减的过度设计

发布声明摘要没有读取方，模板连接变化也无法从该摘要推断。发布表尚未上线，直接删除列和写入计算。保留确认预览所用的 `impact_hash` 与逐 Pod 合并后生成的 `snapshot_hash`。拒绝状态复用原有 Redis Hash 和心跳。

## 回归证据与边界

- 基于该提交的工作区，Runtime 41 项、Manager Server 125 项、部署脚本 15 项、Manager Web 44 项通过。使用 yq 渲染实际清单，模拟 K8s API 的 200、403 和 404，检查切换前的原清单及启动探针的 36 次失败阈值。Web 构建和增量 Python CodeCheck 通过。
- 共享 Redis 测试分别使用相同和不同控制令牌。两套部署均保留自己的快照、状态和 Schema。双副本联调使用回环 HTTP、SQLite、fakeredis 和模拟 K8s 清单，注入一次 R2 拒绝，检查发布、刷新、心跳均返回 `partial_failed`，重试成功后恢复 `succeeded`。配套 Memory 的配置校验器接受了 Manager 生成的 DashScope 兼容模式向量配置。
- 仍按[配置面接口 §4](../../specs/agent_runtime/config-plane-api.md#4-企业版-memory-配置下发)检查单 Pod 空闲状态。未就绪副本可能仍有在途请求或后台任务，控制端口不可达时不执行删除。工作负载切换和 Redis 前缀约定见[受管部署](../../specs/agent_runtime/service-core.md#企业版-memory-受管部署)。未接入真实集群或外部模型服务。

## 2026-12-24 存量接管与连续发布复查

在 `435288fb` 上复现两类状态偏差。OpenShift 会把已存在的资源视为部署成功，原来的工作负载和策略却没有启用控制面。连续发布时，最新声明也可能领先于进程的实际装配版本。

- 使用真实部署脚本、渲染清单和模拟 OpenShift 响应，验证可新建或复用已受管资源。逐项移除 Memory 或 Runtime 的控制凭据、8138 入站规则和 Role 的补丁权限，均在写清单前停止。按[存量接管流程](../../specs/agent_runtime/service-core.md#企业版-memory-受管部署)重建，脚本不自动删除资源。
- LLM 模板地址在 Memory 绑定预览、确认及已绑定模板更新时检查。带查询参数的地址仍可供其他服务使用。已绑定模板更新时先预检再推送 Gateway，并在写库事务内复查。
- 双副本 `e2e_memory_config.py --long-request` 使用本地真实 Memory 装配逻辑。关闭重排后仅修改令牌桶容量，两个副本的预览与实际状态均为待重启。恢复重排默认值时预览为热生效，两个副本均同步成功。121 秒在途请求期间拒绝重启。历史模板仅记录标识，无法还原旧密钥时使用 `restart_unknown` 提示。
- 取消原生预览后保留文本对应的编辑版本。另一管理员更新声明后刷新时展示冲突，放弃后读取新版本。无发布记录时跳过心跳中的控制面请求，手动查询和首次接管仍读取实时 Schema。

## 2026-12-24 重挂 PVC 与漏收向量模板更新

在 `0a1c6fc0` 上，首次纳管只检查生效版本，漏掉了重挂 PVC 后尚未装配的已接受快照。预览还会用同一份当前模板解析前后声明，掩盖离线副本错过的连接变更。

- 用配套 Memory 持久化 R1，再以新 UID 打开原目录。SQLite 索引为空，接受版本为 1，生效版本为 0。管理台显示模型锁定，Manager 拒绝预览和确认不兼容的模型，声明和发布记录均未写入。
- 本地双副本联调中，一个副本漏收 R2 地址更新。恢复连接后预览仅调整容量的 R3，该副本显示 `restart_unknown`，另一个显示 `restart_required`。发布后两个副本均上报 `embedder.base_url` 待重启。判断复用现有版本号，不保存历史凭据。
- 使用渲染出的 Deployment 和模拟 OpenShift 响应，验证现网 `AGENT_MEMORY_VECTOR_INDEX=unknown` 与期望的 `false` 不符时保留原清单、停止部署。更新工作负载使标记一致后可继续部署。

## 2026-12-25 重新纳管、连续发布与原生导入

基于 `e1aaf294` 的工作区，配套 Memory 为 `c62f61d1`。本地双副本使用真实 Memory 装配逻辑、临时回环端口、SQLite、fakeredis 和模拟 K8s 清单。启动与重挂时按部署入口读取向量模型和索引基线。

- 已运行的副本缺少生效声明，或从部署继承切换到显式填写 Schema 默认值时，预览显示 `restart_unknown`。用重排关闭的进程验证两种场景，正式发布后均上报重排待重启。等待首次装配的副本可直接接收配置。
- R2 关闭重排，一个副本拒绝撤销该变更的 R3。R4 仅调整容量，按实际生效的 R1 比较，两个副本均预览为热生效并同步成功。另一次 R2 被拒后经对账恢复，心跳前查询历史已显示成功，紧接着手工发布 R3 仍保留 R2 成功记录。
- 向量模板的非数字端口和超范围端口在绑定预览时返回 422，未写入声明。原生导入验证默认、具名和内联检索器的参数优先级，官方示例改为内联后保留 `recall_max=41`。部署帮助与配置示例明确多副本共享业务存储要求。
- 状态采集复用一次 Redis Hash 读取清理过期 UID。管理台仅在打开历史时查询发布列表。修正导入测试使用的旧返回结构，并用花括号分隔 Shell 变量与中文标点，消除本地部署测试中的 UTF-8 解码失败。

Manager Server 定向测试 161 项、Runtime 定向测试 113 项、Web 全量测试 272 项、部署脚本测试 54 项通过。前端构建、Python CodeCheck、双副本五路并发和 121 秒在途请求重启保护通过。未连接真实 Kubernetes、OpenShift、MariaDB、Redis Cluster 或外部模型服务。

## 2026-12-25 管理接口鉴权与实际装配基线

在 `0b9e42c7` 上验证本次修复。以[配置面接口 §4](../../specs/agent_runtime/config-plane-api.md#4-企业版-memory-配置下发)为准。

- 受管模式下的 Runtime 管理接口原先只依赖内网。Manager 与 Runtime 使用独立管理凭据，Memory 的对账凭据不能发起管理请求。两类 Secret 仅注入各自调用方与 Runtime。部署时复用已有的单键 Secret 创建和回收逻辑。跨命名空间的程序化部署继承管理令牌，拒绝与现存值不符的部署。分开卸载时保留另一方仍需使用的凭据。
- 删除单独的 Runtime Schema 查询，Manager 通过不带请求体的 GET 合并读取状态与 Schema。缺失集群在读取历史、模板或访问 Runtime 前返回 404。空 Schema 只能降级展示。单 Pod 名称在拼接路径前校验，空覆盖只能通过 DELETE 撤销。
- 下发前检查正整数版本及每一层声明，包括当前没有匹配 Pod 的覆盖。故障时保留原快照。K8s 清单失败、Redis 瞬断、目标消失与 UID 改变分别返回明确错误，删除仍使用查询到的 UID，不对替换后的 Pod 重试。
- 首次继承部署配置时也须逐副本核对向量身份。未知身份的空库拒绝空声明且发布号保持 0，补绑有效模板后两副本同步到 R1。选择具名或内联检索器时只跳过被替换的 `retriever.default`。此前跳过所有未选中实例，导致拼错的 `defualt` 和未引用的 `custom` 被静默丢弃。导入接口回归用例验证修复前返回 200，修复后返回 400 并列出两条错误路径。
- 按已生效声明核对漏收的向量绑定变更。漏收解绑后再次发布，两副本都预览并上报 `restart_required`。显式与继承之间切换时，部署默认值不可知则显示 `restart_unknown`。不新增历史凭据快照。表单保留输入中的空格，数组提交过滤空项，关闭发布历史不立即重查全量状态。

回归覆盖 Runtime 122 项、Manager Server 313 项（含共用 HTTP 传输）、Manager Web 275 项、部署脚本 56 项。前端生产构建通过。Manager 的 53 项 Memory 测试另用配套 `agent-memory` 提交 `22ee04f8` 复核。该版本的双副本 HTTP 联调使用临时回环端口、SQLite、fakeredis 和模拟 K8s。五路检索逐次收到响应，121 秒请求执行期间重启返回 409，原请求返回 200。模拟检索全部断线时联调断言按预期失败。未连接真实 Kubernetes、OpenShift、MariaDB、Redis Cluster 或外部模型服务。

## 2026-12-26 覆盖草稿与异常配置恢复

在 `328ceb4e` 上复现并修正以下问题。

- 单 Pod 编辑器将清空值当作删除键，导致输入框消失。测试分别覆盖继承模板、无模板时的必选提示、字符串重填，以及无默认值的布尔、数组和枚举提交。列表按实际引用显示提示，恢复启用失败时展示 LLM 连接校验原因。
- 历史模板的非法地址可能使摘要解析抛错。已禁用或正在解绑的模板允许以空地址展示，仍在使用的启用态模板继续严格校验。未知集群在解析和编辑前直接返回 404，写事务内保留集群行锁。MariaDB 方言编译测试核对模板更新时间至少推进一秒的 SQL。
- Fake 和 subprocess 客户端缺少 Memory 清单方法。Runtime 在写缓存前返回 503，仅具备清单能力时保留查忙逻辑，空闲后缺少重启方法返回 404。

本地验证通过 Runtime 125 项、Manager Server 205 项、Manager Web 280 项和前端生产构建。数据库用 SQLite 验证事务，MariaDB 仅编译 SQL。未连接真实 Kubernetes 或 MariaDB。
