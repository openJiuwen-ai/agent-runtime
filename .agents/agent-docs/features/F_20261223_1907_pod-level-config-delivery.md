---
id: F_20261223_1907_pod-level-config-delivery
title: 企业版 Memory Pod 级配置下发
type: F
author: robin1217
author_email: chenruikai@huawei.com
modules: [applications/manager, applications/agent_runtime, foundation/openjiuwen_runtime/foundation/config_contract, deploy]
files:
  - foundation/openjiuwen_runtime/foundation/config_contract/pod_config.py
  - applications/manager/manager_server/pyproject.toml
  - applications/manager/manager_server/src/manager_server/core/application_config/memory_fields.py
  - applications/manager/manager_server/src/manager_server/core/application_config/memory_native.py
  - applications/manager/manager_server/src/manager_server/core/application_config/memory_service.py
  - applications/manager/manager_server/src/manager_server/core/template/embedding_template.py
  - applications/manager/manager_server/src/manager_server/core/template/model_template.py
  - applications/manager/manager_server/src/manager_server/core/instance/component_status.py
  - applications/manager/manager_server/src/manager_server/infrastructure/k8s/inventory.py
  - applications/manager/manager_server/src/manager_server/routers/application_config_routers.py
  - applications/manager/manager_server/src/manager_server/core/deployment/env_builder.py
  - applications/manager/manager_server/tests/test_memory_service.py
  - applications/manager/manager_server/tests/unit_tests/manager/test_component_status.py
  - applications/manager/manager_server/tests/unit_tests/manager/test_deploy_tool_programmatic.py
  - applications/manager/manager_web/package.json
  - applications/manager/manager_web/package-lock.json
  - applications/manager/manager_web/src/hooks/useAsync.ts
  - applications/manager/manager_web/src/i18n/locales/zh.json
  - applications/manager/manager_web/src/i18n/locales/en.json
  - applications/manager/manager_web/src/pages/instance/ClusterContentHeading.tsx
  - applications/manager/manager_web/src/pages/instance/MemoryEditor.tsx
  - applications/manager/manager_web/src/pages/instance/MemoryNativeEditor.tsx
  - applications/manager/manager_web/src/pages/instance/memoryNative.ts
  - applications/manager/manager_web/src/pages/instance/MemoryServicePanel.tsx
  - applications/manager/manager_web/src/pages/instance/instanceDetailPanel/instanceDetailPanel.tsx
  - applications/manager/manager_web/src/pages/templates/EmbeddingTemplateModal.tsx
  - applications/manager/manager_web/src/pages/templates/EmbeddingTemplatesPage.tsx
  - applications/manager/manager_web/src/pages/templates/ModelReferences.tsx
  - applications/manager/manager_web/src/services/api.ts
  - applications/manager/manager_web/src/types/template.ts
  - applications/manager/manager_web/src/types/js-yaml.d.ts
  - applications/manager/manager_web/tests/memoryService.test.mjs
  - applications/agent_runtime/src/agent_runtime/config_plane.py
  - applications/agent_runtime/src/agent_runtime/resource_manager/k8s.py
  - applications/agent_runtime/tests/test_config_plane.py
  - applications/agent_runtime/tests/resource_manager/test_k8s_io_timeouts.py
  - applications/agent_runtime/scripts/e2e_memory_config.py
  - deploy/jiuwenswarm-ee/template_handler.sh
  - deploy/jiuwenswarm-ee/deploy_handler.sh
  - deploy/jiuwenswarm-ee/templates/agent-memory.template.yaml
designs: [D-20261223-1018-pod-level-config-delivery]
---

# 企业版 Memory Pod 级配置下发

## 关联依据与决策

2026-12-23 按[已批准设计](../designs/active/D-20261223-1018-pod-level-config-delivery/design.md)实施 P0 与 P1。[配置面接口](../specs/agent_runtime/config-plane-api.md)和[服务装配](../specs/agent_runtime/service-core.md)约定对接方式。沿用现有模板与 Runtime 探活链路。Gateway、租户抽取策略、标签层、自动扩缩容与向量重建不在范围内。

Manager 保存模板引用和配置声明。编辑时先锁涉及的模板，再锁集群和当前声明，按服务分配新发布号。用该号作为本次修改的单条编辑版本，删除后重建仍能识别旧编辑。提交后才下发，失败通过成功探活后的版本检查补推。回滚读取当前模板。待完成的跨目标发布被窄范围变更取代时继续检查全服务，防止遗漏未收敛的禁用。

Runtime 用控制令牌派生密钥加密 Redis 声明。Pod 下发与对账使用相同的两层合并规则。Memory 固定请求与后台任务的模型租约，通过受管配置入口切换。重排开关作为进程装配字段，同一 Embedder 的连接变更只在集群层允许。管理台使用脱敏选项，按配置层保留编辑版本，将单 Pod 恢复和整服务回滚分开确认。

## 执行与证据

基于 agent-runtime `9792b2ba`、agent-memory `0e2addd2` 的功能工作树。以下命令分别在各应用目录执行。

| 范围 | 验证入口 | 观察与边界 |
|---|---|---|
| Manager | `pytest tests/test_memory_service.py`、模板、组件状态、实例清理与部署测试 | 121 项通过，5 项部署脚本在 macOS 上失败。真实 SQLite 多连接并发和模拟 Runtime，覆盖冲突、模板级联、提交后中断、恢复和 UID 过期。未用 MariaDB 并发压测。 |
| Runtime | `pytest tests/test_config_plane.py tests/integration/test_http_smoke.py tests/test_main_lifecycle.py` | 14 项通过。验证无 Lua 事务、合并、对账、缓存丢失、拒绝繁忙或已更换的 Pod。 |
| Web | `npm run build`、`node --test tests/clusterNavigation.test.mjs`、本机 Chromium | 构建与 8 项导航测试通过。全套前端测试 238 项通过，1 项基线失败。浏览器用模拟接口核对模板选择、校验、发布与回滚影响范围。 |
| Memory | 见配套仓 `docs/features/config/F03-pod-level-config-delivery.md` | 230 项通过，1 项 Windows 专用测试跳过。EE HTTP 双端口、租约、冷启动、状态与错误码经虚拟环境验证。 |
| 跨仓 | `python scripts/e2e_memory_config.py --long-request` | 回环地址运行两套 EE 服务、真实 Runtime 路由和 Manager 客户端。SQLite、fakeredis、模拟 K8s 清单。五路 prefetch 全部 200，121 秒在途请求及后台任务均拦截重启。断链禁用恢复后返回 403，清空缓存后在线探活重建。 |
| 临时 K3s 双副本 | Linux x86_64、Python 3.11、真实 K8s API、NetworkPolicy 和 PVC | 下文记录独立于回环脚本的双副本验收。 |

跨仓脚本使用 Python 3.11，需安装两个 Runtime 应用及 Memory 的本地、认证、适配器和测试依赖。将 Runtime 的两个应用 src、foundation、service、Memory 仓根和 jiuwen_memory_entry/core 加入 PYTHONPATH，确保 IPv4 和 IPv6 的本机 8138 可用。只使用临时数据库与测试凭据。

### 双副本验收记录

1. 临时 Colima K3s 使用离线镜像包和其中的 pause 3.6。测试镜像使用 Linux Python，挂载两仓源码和依赖，直接启动 EE serve.py、Runtime 配置路由、RealK8sPodClient 和 fakeredis。AgentServer 与 JiuwenBox 使用对应标签的探测 Pod。Manager 事务与恢复另在跨仓脚本覆盖。
2. 先创建两副本 Deployment 并暂缓启动 Runtime。两个 Pod 的控制探针成功，数据探针均未就绪。启动 Runtime 并下发 R1 后均就绪。测试 8137 和 8138 发现 AgentServer 仅可连前者、Runtime 仅可连后者，JiuwenBox 均不可连。
3. 使用两个各有独立 PVC 的 StatefulSet 副本，验证修改抽取模型、禁用后 403 MODEL_DISABLED 以及同模型改 Embedder 地址。首次重启发现 fsGroup 重挂载把私有目录变为 2770。修复后沿用同一 PVC，两个副本均恢复 R6。R11 再改地址，两个副本均报告待重启，调用 Runtime 优雅删除 Pod-0，确认 330 秒终止宽限期、新 UID、Ready 和 R11 实际生效。
4. 在单独的双副本 Deployment 使用内置离线 Embedder。只给一个原 UID 下发 LLM 和并发 32，在 AgentServer 标签 Pod 内由身份代理补充受信身份头并发执行五次适配器 prefetch。记录到 22 次 HTTP 200，两个 Pod 的 UID 均保持，重启次数均为 0。

## 验证结论与遗留

发布与管理流程的进程级契约已在本机验证。全量 Web 的 initContainer 导入导出、Runtime 无 Lua 的并发路由上限及 macOS 五项部署脚本解码失败均在原始 develop 基线复现。验证不覆盖真实在线模型调用及生产环境的存储和 CNI 配置。

## 2026-12-24 设计定稿对照与补齐

对照 `feature/pod-level-config-delivery` 的 `67bf9e3b` 与 12 月 24 日设计定稿。候选为本仓工作区，包含已有未提交实现和本次补充。上节 K3s 记录属于先前版本。本轮保留两表、两个 Redis 键、模板事务级联、每轮健康探测补推、未收敛范围继承和 K8s 原生优雅删除，没有新增后台任务或修改 Gateway。

| 设计条款 | 基线差距 | 当前实现和对应回归 |
|---|---|---|
| §4.1～4.2、§5.1 | 前端硬编码字段，开放 Prompt，单 Pod 用增量和 `$unset` | `memory_fields.py` 定义白名单、范围、默认值和热更属性，补召回倍率、最低相关度和自动抽取。按需添加覆盖，整份替换本层声明。服务测试验证继承、非法输入、A 类限制。 |
| §5.4、§6.1 | PUT 预览仅返回单条声明，撤销和恢复缺少统一预览，单条版本不能发现其他层变更 | 预览、推送和对账共用 `merge_pod_desired_config`。三种操作均返回逐 Pod 影响、声明差异和脱敏模板值。正式提交检查发布号，编辑与撤销另查单条版本。`test_cas_history_and_scope` 验证并发编辑、跨层冲突与两类恢复。 |
| §5.2、§5.6 | 首次发布固定 R1，缺少存量索引与向量模型身份 | Runtime 汇总快照与 Pod 接受版本。首次发布核对有效副本、索引和模型身份。部署默认与模板之间切换也验证同一空间。覆盖 R105 接续 R106、未知基线、异模同维拒绝、同模型凭据更新和按当前模板恢复。 |
| §5.5、§6.2～6.3 | 缺少待重启字段、应用失败和版本上界，待重启会被归为失败 | Runtime 透传脱敏状态，落后于 Pod 的快照等待补推。Manager 保存上次观测值供离线查看，按当前版本和有效目标收敛。覆盖断链禁用后窄范围发布、旧 UID 清理、缺副本、失败回退与冷启同版重拉。 |
| §4.2、§6.2 | 页面缺少按需覆盖、状态分类、逐 Pod Diff、历史回填和状态页跳转 | 管理台表单、受控 JSON、预览弹窗和发布历史抽屉复用同一接口。冲突后重新拉取与预览，需要再次确认。Web 交互测试检查实际请求及页面内容。 |
| §6.4、§8 | 部署模板固定单副本，串行冷启无法在首个 Pod Ready 前核对全部 PVC | 增加初始副本数与共享存储索引标记。受管多副本 StatefulSet 并行创建。部署渲染和 K8s 客户端测试检查双副本、网络策略、独立 Secret、冷启清单、UID 删除前置条件和 330 秒宽限期。 |

### 验证与升级边界

- Python 3.11 使用已有虚拟环境，`PYTHONPATH` 优先指向当前工作区。Manager 的 `test_memory_service.py`、组件状态、模板禁用与路由、模板下发、实例清理和部署参数共 100 项通过。另用 yq 4.45.4 运行 `test_deploy_tool_programmatic.py -k memory`，10 项通过。
- Runtime 的 `test_config_plane.py`、`resource_manager/test_k8s_io_timeouts.py`、`integration/test_http_smoke.py` 和 `test_main_lifecycle.py` 共 24 项通过。Web 的 `memoryService.test.mjs` 和 `clusterNavigation.test.mjs` 共 14 项通过，含向量模板维度校验及参数保留，`npm run build` 成功。
- 配套 `agent-memory` 在 `a2f3ac6f` 上另有未提交实现。本次直接验证其 `test_host_snapshot.py`、`test_model_runtime.py`、`test_pipeline_stages.py` 共 26 项，`test_ee_config.py` 3 项通过，包含 Desired 装配失败后回退 LKG、保留禁用限制、请求租约和冷启。跨仓 `python scripts/e2e_memory_config.py --long-request` 通过，双副本回环验证五路 prefetch、121 秒在途与后台任务拦截、禁用后窄范围更新、对账追平、Redis 清空恢复和待重启字段。
- 本轮未重跑真 K8s、MariaDB 多副本竞争或线上模型调用。首次上线需配套更新 Memory、Runtime、Manager Server 和 Web。两个配置表无需 ALTER。旧版增量调用需改传整层声明与预览版本，原先的 Prompt 字段不再开放。已有 OrderedReady StatefulSet 保持原创建策略，不能通过更新副本参数原地变更策略。Deployment 仍以已接入共享存储为前提。

## 2026-12-24 管理台原生编辑与运行态反馈

以 `e9e99d75` 为基线，按设计 §4.2 和 §6.1 补齐阶段 1。下面的交互取代上一轮受控 JSON 折叠区和状态页跳转入口。

| 用户遇到的问题 | 改动和取舍 |
|---|---|
| 模板引用拆分显示，集群 ID 撑宽列表 | 列内只显示总数。单一去向直达，多来源按 Agent 模板与集群记忆分组。关联实例名称并保留作用范围。删除、禁用和级联规则不变。 |
| Runtime 离线后看不到 Memory Pod 及用量 | 连接状态统一走 Manager 的 K8s 只读库存和 kubelet Summary。配置页仍从 Runtime 读取生效状态。 |
| 原有配置文件难以迁移，折叠区空白也会响应 | 两个按钮切换表单与原生编辑。浏览器用 js-yaml 读取文件，在发起解析请求前剔除凭据值。服务端按 `native_path` 和现有类型约束分类。模板匹配不唯一时手动选择，部署段须明确确认，未知字段阻止导入。导出按字段元数据重建受管部分，避免下载原文件中的密钥。 |
| 缺少向量维度直到预览才报错，部署默认值下看不到实际基线 | 模板列表和下拉显示维度，缺维度禁止选择和自动匹配。模板候选接口只多返回维度。Pod 行显示实际模型、维度、提供商和索引状态。 |
| 发布版本和历史内容不直观 | 顶部明确标注「当前配置版本」。查看快照按需 GET 当次所有配置层，支持只读 YAML / JSON 展示，和回填、恢复分开。 |

仅更新 Manager Server 与 Web。继续使用扁平声明、两张表、两个 Redis 键和现有 Reconcile 协议。原生 Schema 下沉与存储格式切换保留到阶段 2。

### 本次回归

- Manager Server 在 Python 3.11 下执行 `pytest tests/test_memory_service.py tests/unit_tests/manager/test_{component_status,instance_routers,template_disable_guard,template_routers,template_save_after_runtime_accept,instance_data_lifecycle_purge,deployment_env_builder}.py`，112 项通过。包含原生 YAML 导入与全部托管字段 JSON 往返、匹配歧义、缺维度、输入错误、只读解析、引用保护和 Runtime 离线时的组件用量。
- Manager Web 执行 `node --test tests/memoryService.test.mjs tests/clusterNavigation.test.mjs`，21 项通过。交互测试检查了解析请求与下载内容、部署段确认、预览版本、引用跳转、快照只读、维度展示和连接卡片的七列与两个资源环。`npm run build` 成功。
- 本次使用真实 SQLite、模拟 Runtime、模拟 K8s 库存和 React 测试渲染器。未对真机集群执行发布，也未复测 MariaDB、实际 kubelet Summary 访问权限或在线模型。

### 2026-12-24 记忆配置状态展示精简

在 `bf646c80` 基础上调整前端展示，取代上文「当前配置版本」标题。顶部显示 AgentMemory 和已生效比例，仅高亮非零的待重启、待同步及异常数量。分母取期望与实测副本数中的较大值，缺少的副本计入待同步。Pod 表格精简为六列，悬停状态徽章可查看接受与生效版本。发布历史保留版本号，预览标题和成功提示不再显示版本。接口、状态判定和提交版本校验保持不变。

Manager Web 执行 `node --test tests/memoryService.test.mjs`，15 项通过，覆盖单副本全部生效、缺副本、应用失败、重启字段及版本提示。`npm run build` 成功。

## 2026-12-24 按最终设计接入 Memory Schema 与统一引用明细

以 `bf646c80` 为改造基线，对照配套仓 `agent-memory` 的 `6512770f` 与设计 §3～§6。此节取代阶段 1 的字段表、两键缓存、单一引用直达和旧页面标题约定。继续保留两张声明与发布表、扁平声明、模板引用和现有 Reconcile 协议。

| 原实现缺口 | 落地与边界 |
|---|---|
| Runtime 无法识别副本间的配置能力差异 | 逐次按 K8s 期望副本和控制端口 8138 的状态检查哈希。冷启不等待 8137 Ready。第三个同槽 Redis 键缓存已核对的 Schema，换 Pod 或换版本后重新拉取。混跑、缺副本与无法读到 Schema 分别反馈。 |
| Manager 内置业务字段且手工发布缺少能力门禁 | 以实时 Schema 驱动 JSON Schema 校验、生效方式、Pod 覆盖和模型绑定。Manager 最近缓存按进程、数据库与集群隔离，进程重启后可从 Runtime 重新获取。无缓存时保留原声明查看与原生草稿。手工预览和发布需要实时一致，既有禁用、补推与对账独立执行。 |
| 仅检查发布号不能发现待绑定模板变化 | 提交时重新读取实时 Schema 与副本状态，事务内按锁定的模板和配置层重算影响。除发布号、Schema 哈希和模板更新时间集合外，Web 同时回传 `expected_impact_hash`，覆盖预览后 Pod UID 或请求内容变化。确认接口参数见[当前规约](../specs/agent_runtime/config-plane-api.md)。 |
| 导入完整示例时无法区分自定义值与镜像默认值 | 按 `native_path` 映射显式值并解析具名引用。仅对未托管项按路径与值比较。部署段需确认，自定义或未知路径逐项报错。浏览器在发送前剥离凭据，导出仅含托管字段和模板标识。 |
| 记忆配置分组与控件写死，预览难以判断省略项 | 复用集群原生页头，健康时显示全部生效比例。配置管理与实例灰度分开，切换保留草稿。按 Schema 分组、本地化标签、单位和类型渲染两列常用字段。原生编辑器将校验与模板匹配合并到预览。差异逐项区分新增、修改、删除和恢复默认。 |
| 模板计数相同却有时直接跳走 | 模型和向量模板共用 `ModelReferences`。非零总数均打开明细，存在非记忆引用时才调用现有 `loadAgentTemplateCatalog`。Agent 名称进入详情页，剩余计数显示其他模板引用。加载失败可进入过滤列表。集群名称和作用范围进入对应记忆配置页。此交互沿用既有服务端计数与接口。 |

### 验证与限制

- Runtime 执行配置面、K8s 客户端超时、HTTP 冒烟和生命周期四组 pytest，25 项通过。覆盖业务端口未就绪、旧 Pod 缺少 Schema、混跑、缺副本和缓存重建。
- Manager Server 执行 `test_memory_service.py` 及上轮组件状态、实例、模板、清理和部署参数七组测试，118 项通过。直接读取配套仓 200 行 `config.example.yml`，保留 6 个显式托管项和 7 个部署路径，验证具名引用、修改 `embedder_dim`、跨模型保护、预览失效、两级降级、并发与自愈。Schema 校验在 `memory_fields.py` 内以纯 Python 实现，不新增第三方依赖（已移除早期引入的 `jsonschema`）。本机使用现有 Python 3.11 环境和配套仓已安装的依赖。
- Manager Web 执行 `node --test tests/memoryService.test.mjs`，19 项通过。连同 `clusterNavigation.test.mjs`、`agentTemplateCatalog.test.mjs`、`agentWorkspace.test.mjs` 共 38 项通过。覆盖动态新增需重启字段、原生往返、离线草稿、恢复默认及两类引用弹窗和跳转。`npm run build` 成功。
- 配套仓 `test_host_schema.py`、`test_host_snapshot.py` 和 `test_ee_config.py` 共 17 项通过，包含新增 A 类字段的装配与重启。跨仓 `scripts/e2e_memory_config.py --long-request` 用真实双副本控制端口、临时 SQLite 和无 Lua 的 fakeredis 验证五路并发、121 秒请求与后台任务的繁忙保护、断链时禁用、恢复对账、缓存清空、混合发布期间保留 LKG 和重启整版生效。
- 本机 Docker 守护进程不可用。两张配置表及短唯一索引经 SQLAlchemy MariaDB 方言编译验证，未在 MariaDB 11.8 实库、真实 Redis Cluster 或 K8s 集群上重验。跨仓契约测试可通过 `AGENT_MEMORY_ROOT` 指定配套仓目录。

## 查询、下发和编辑状态精简

以 `0479cae3` 为比较基线。配置查询曾复用补偿方法，查看历史甚至查询不存在的版本也可能触发下发。历史快照现在直接按集群和发布 ID 查库。当前配置只计算状态，发布后的推送与心跳负责更新发布记录。心跳仍在每轮探活成功后查询普通 `/pods`。

当前配置、预览和确认各自通过一次 [Runtime 联合查询](../specs/agent_runtime/config-plane-api.md) 获取副本状态、版本上界和 Schema。缓存命中时，双副本刷新从两次清单和四次状态请求降为一次清单和两次状态请求。分步升级时先更新 Runtime 和 Web，再更新 Manager Server。旧 Runtime 缺少联合结果时暂停手工发布，旧 Web 依赖已移除的顶层 `fields`。

Web 从 `schema.properties` 读字段，导入确认和模板选择随本次解析结果一起失效。记忆配置页在刷新失败时保留同一集群的上次响应，编辑器继续挂载，刷新成功前暂停发布。模板更新时间统一由事务写入，保留引用检查、预览版本校验和向量空间保护。

### 本轮验证

- Runtime 四组 pytest 通过 25 项，Manager Server 八组 pytest 通过 119 项。覆盖联合采集次数、失联时拒绝缓存授权、历史查询命中和 404 均不访问 Runtime、查询不写发布状态、心跳恢复和独立 Manager 冷缓存。
- Web 的 `memoryService.test.mjs` 通过 20 项，连同导航与模板回归共 41 项通过，`npm run build` 成功。轮询返回 503 后 YAML 草稿保留，重试成功后恢复预览。
- Web 全量 `node --test tests/*.test.mjs` 通过 260/261。唯一失败为 `serviceConfigExportImport.test.mjs:213` 的 initContainer 标记导入导出，在基线 `11d13fba` 的独立目录复现相同断言。
- 用 `0479cae3` 中的 `e2e_memory_config.py --long-request` 和配套仓 `e7747fbe` 的独立副本验证本轮服务端代码。双副本热更新、五路 prefetch、121 秒在途请求拒绝重启、禁用、对账、Redis 清空恢复和重启生效均通过。使用本机回环、SQLite 与 fakeredis，未在真实集群复测。

## 2026-12-24 多副本原生滚动重启

在 `1a1f4bf8` 上续写同一设计的重启流程。管理台入口统一为「记忆配置」，引用明细分组为「集群记忆配置」。管理员可先重启单个 Pod 验证 `synced`，再从「实例与灰度」确认全量滚动。页面沿用现有刷新机制，提交成功后立即刷新，之后每 15 秒读取一次配置。K8s Ready 和配置生效分别判断，回退至旧配置的副本仍能显示应用失败。

Runtime 复用查询期望副本数时读取的工作负载，按[配置面接口 §4](../specs/agent_runtime/config-plane-api.md#4-企业版-memory-配置下发)判断滚动状态。全量重启只更新模板的 `restartedAt` 注解，部署策略和副本替换由 Kubernetes 管理。单 Pod 重启保留控制端口查忙和 UID 前置条件。滚动期间拒绝再次滚动或手工重启健康副本。状态校验和 Patch 为两次 K8s 操作，同时读取到空闲状态的请求仍可能重叠。未新增重启任务、锁或后台调度。已有集群须更新[部署 Role](../specs/agent_runtime/service-core.md#企业版-memory-受管部署)。

### 验证范围

- Python 3.11 下，Runtime 的配置面、K8s 超时、HTTP 冒烟与生命周期测试共 35 项通过。Manager 的记忆服务、部署参数及 `test_agent_memory_deployment_from_manager` 共 72 项通过。使用 yq 4.45.4 渲染两种工作负载并检查 Role 的对象范围和权限。
- 进程内串联 Manager、Runtime 和 `kubernetes_asyncio==35.0.0`，模拟 K8s API 响应。两种工作负载均只发送一次 `application/merge-patch+json` 注解补丁。工作负载代次递增后再次请求，Manager 返回 `409 ROLLOUT_IN_PROGRESS`。本地双副本 `scripts/e2e_memory_config.py` 通过，使用回环、SQLite、fakeredis 和模拟清单。真实 K8s 控制器的滚动过程与 330 秒优雅退出未实测。
- Web 的 `memoryService.test.mjs`、`clusterNavigation.test.mjs`、`agentTemplateCatalog.test.mjs`、`agentWorkspace.test.mjs` 共 43 项通过，`npm run build` 成功。覆盖展示条件、确认与取消、无参数提交、冲突提示、刷新后恢复按钮及更名。
- `codecheck_precheck.py --base HEAD` 使用 Ruff 0.15.4、Pylint 4.0.5 检查 9 个 Python 文件，0 项问题。另用 Ruff 0.17.4 对同一批文件比较，基线 84 项、工作区 83 项，无新增诊断。

## 2026-12-24 发布与部署复查

对 `a06e4a64` 的复查补齐共享 Redis 隔离、拒绝状态保留、向量模板预检、Deployment 滚动判断和部署脚本边界。删除未上线的发布表声明摘要，保留逐 Pod 配置摘要与预览校验。复现步骤、决策和验证范围见[修复记录](../bugfix/agent_runtime/B_20261224_1737_memory-config-release.md)。

### 表单密度与预览修正

在 `435288fb` 上按实际分组调整原设计的固定双列布局。集群卡片限宽，宽屏下两项保持两列，三项及以上使用三列。默认值、取值范围和帮助文字紧凑排列。高级参数与 YAML/JSON 仍共用一份声明，取消原生预览保留编辑起始版本，避免刷新后以新版本号重交旧文本。连续发布时逐 Pod 展示预期的重启需求，未知基线单列。接口约定见[配置面接口 §4](../specs/agent_runtime/config-plane-api.md#4-企业版-memory-配置下发)。

## 2026-12-25 常用配置与高级配置

按[设计 §4.1](../designs/active/D-20261223-1018-pod-level-config-delivery/design.md)移除集群表单的高级参数折叠区和三列布局。常用配置只渲染两组四项，草稿仍保留完整声明。单 Pod 继续按可覆盖范围列出字段。旧版 `workload_guard` 请求按原有三个键校验，避免展示分组从 `protection` 改为 `runtime` 后误拒合法请求或放开日志级别等其他字段。

在 `d2dae23d` 工作区使用配套 Memory 新版 Schema 验证，Web 全量 273 项、Manager Server 的 `test_memory_service.py` 46 项通过，前端构建成功。覆盖常用字段修改后十项高级配置随预览和确认完整提交、向量模型锁定提示与可选下拉框、固定和临时 Pod 的覆盖范围。

### 2026-12-25 表单视图与 YAML / JSON

在 `d1b9653c` 工作区恢复表单底部的高级参数折叠区，替代上节仅在原生编辑器修改高级字段的交互。四项基础配置默认展开，十项高级参数按需展开，共用两列网格。折叠和切换视图都保留整份草稿，单 Pod 仍按可覆盖范围添加字段。

Manager Web 全量 274 项测试和生产构建通过。测试逐项编辑十个高级字段，核对显式零值、关闭状态、恢复默认后的计数，并验证表单与 YAML / JSON 往返后的预览和发布内容。

### 2026-12-25 分支 CodeCheck 复查

在 `94fc7077` 工作区以 `origin/develop`（`bd61ecd6`）为基线，按编辑、发布和查询归并内部参数，拆分快照和副本校验条件，复用路由测试夹具。对比变更前后的 Manager 记忆配置 OpenAPI，按参数位置和名称排序后 7 个接口的定义一致。

- `codecheck_precheck.py --base origin/develop` 使用 Ruff 0.15.4、Pylint 4.0.5 检查 30 个 Python 文件，0 项问题。
- 使用 Ruff 0.17.4、Pylint 4.1.4 复查，openLiBing 增量规则从 42 项降至 0 项，补充规则从 22 项降至 0 项。该版本 Ruff 对变更文件执行整文件检查，仍返回非零退出码。逐行对照基线，79 项历史诊断剩余 71 项，变更行无新增诊断。
- 本地定向测试通过 379 项，包含 Runtime 122 项、Manager Server 201 项、部署脚本 56 项。使用本机双副本、SQLite、FakeRedis 和模拟 K8s 清单验证 5 路并发检索、121 秒在途请求重启保护、断链恢复、缓存重建和重启后收敛。

### 2026-12-26 单 Pod 覆盖与声明格式修正

单 Pod 编辑保留清空后的必填控件，点击「移除」才恢复继承。新增覆盖优先使用集群值和 Schema 默认值，否则按类型初始化。模板列表在禁止删除、禁用向量模板时提示记忆配置引用，仅被记忆配置引用的 LLM 仍可禁用。

本次替代「常用配置与高级配置」一节中对旧分组请求的兼容处理。首版管理台和原生导入均生成扁平声明，移除 `spec.workload_guard` 解包。原生文件中的同名并发控制路径继续按 Schema 映射。接口和回归证据见[配置面接口 §4](../specs/agent_runtime/config-plane-api.md#4-企业版-memory-配置下发)及[修复记录](../bugfix/agent_runtime/B_20261224_1737_memory-config-release.md)。
