---
id: D-20261223-1018-pod-level-config-delivery
title: "JiuwenSwarm 企业版 Pod 级配置下发设计"
slug: pod-level-config-delivery
type: D
status: in-development
stage: active
author: robin1217
author_email: "chenruikai@huawei.com"
reviewers:
  - robin1217
created: 2026-12-23
updated: 2026-12-25
approved-date: 2026-12-23
domain: config
modules:
  - applications/manager
  - applications/agent_runtime
  - resource_manager
  - session_manager
  - deploy
files: []
---

# JiuwenSwarm 企业版 Pod 级配置下发设计

## 文档信息

| 项目 | 内容 |
| --- | --- |
| 编写与定稿日期 | 2026-12-23 创建，2026-12-24 定稿，2026-12-25 调整集群配置双视图与高级参数折叠区 |
| 状态 | 已实现并完成单元测试、双副本回环联调及单节点 K3s 集群实测；待成对 PR 合入 |
| 涉及仓库 | `openJiuwen/agent-runtime`（Manager Web / Manager Server / Agent Runtime / `deploy`）与 `openJiuwen/agent-memory`（Schema 真源、热更内核与 EE 控制面）；**Gateway 零改动** |
| 升级顺序 | 成对 PR 交付；滚动升级顺序为 **`agent-memory` → `agent-runtime` → `manager-server` + `manager-web`**（升级混跑期暂停手工发布，不中断数据面） |
| 对齐基准 | [config-plane-api.md](../../../specs/agent_runtime/config-plane-api.md)、[service-core.md](../../../specs/agent_runtime/service-core.md)、`agent-memory` `S08-config.md` 及企业版集成总方案 `§10.4` |

> **验证边界声明**：本方案已在测试 K3s 集群（`StatefulSet + PVC`、MariaDB、Redis）实测通过 4 服务滚动上线、实时 Schema 透传、200 行 `config.example.yml` 原生解析、单副本与 2 副本冷启对账及 K8s 原生滚动重启；**无 PVC Deployment 多副本、OpenShift 存量资源预检及 330 秒长尾优雅退出边界**目前经单测、本地回环 E2E 与模拟 API 验证，尚未在真实 OpenShift 或大规模多节点生产集群压测。

---

## 1. 背景、目标与边界

| 对比维度 | 现状（`0.1.0.beta01`） | 目标态 |
| --- | --- | --- |
| **配置编辑与接管** | 靠宿主机 `/tmp/agent-memory-config.yml` 启动，改并发或换模型需 SSH 改文件并重启 | 管理台提供表单视图和 YAML / JSON 视图，两者均可编辑全部受管字段。存量部署可导入 `agent-memory-config.yml`，预览后发布。热更新项无需重启。 |
| **生效粒度** | 仅整机文件，无法单 Pod 灰度，多节点 `hostPath` 无法随 Pod 漂移 | 支持 **`集群默认 → 单 Pod`** 两级差异覆盖、单 Pod 按需灰度与历史配置恢复 |
| **管理台集成** | 现有 `/{cluster_id}/memory` 仅管客户端开关（发往 Gateway），看不到 Memory Pod 与配置态 | 复用模型/向量模板（统一被引用计数与分组明细）；集群新增「记忆配置」Tab；状态页补与其它组件完全统一的 `AgentMemory` K8s 监控卡片 |
| **多副本形态** | 仅适配单节点 StatefulSet + PVC | 支持单副本/多副本（共享业务存储）StatefulSet 与无 PVC Deployment |

### 与企业版集成总方案（§10.4）的关系与取舍

企业版集成总方案 `§10.4` 早期设想由 Memory Pod 直接轮询配置数据库，并包含按 `(组织, 用户, Agent)` 路由抽取模型与离线撤权租约。本设计在落地时作了三项收敛：

1. **三层控制面取代 Memory 直连管理库**：由 Manager MariaDB 存配置真源、Agent Runtime 通过 K8s Pod 发现与可重建 Redis 缓存执行 Push + 30s Reconcile，Memory 无需跨集群直连 Manager 数据库，Gateway 保持零改动。
2. **Schema 由 Memory 单一维护**：避免 Manager 与 Memory 各自维护一套字段白名单与默认值导致漂移；混跑期间暂停手工发布，不做复杂的异构字段交集运算。
3. **首期聚焦 Pod 级配置与模板联动**：按 `(组织, 用户, Agent)` 的多租户抽取模型策略、标签批量灰度及离线安全租约后移至 P1.5/P2，首期明确采用最终一致的模型禁用契约。

### 支持的部署形态与业务存储要求

| 部署方式 | 支持情况 | 断网冷启 | 单 Pod 覆盖 |
| --- | --- | --- | --- |
| **StatefulSet 单副本 + PVC** | 支持 | 15s 超时后回退 `Last Known Good` | 按稳定 `pod_name` 跨重启保留 |
| **StatefulSet 多副本 + 共享业务存储 + PVC** | 支持（须满足共享存储条件） | 15s 超时后回退 `Last Known Good` | 按稳定 `pod_name` 跨重启保留 |
| **Deployment 多副本 + 共享业务存储**（PR #613） | 支持 | 保持不 Ready，等待控制面恢复 | 绑定 `pod_uid`，Pod 销毁自动清理 |
| **多副本 + 各自独立本地业务存储** | 不支持统一记忆服务 | — | — |

> Redis 缓存仅解决配置分发一致性，业务记忆一致性由 Memory 共享存储能力保障。

**明确不做**：独立配置迁移系统（迁移页面/迁移表/文件自动扫描）、运行期跨向量空间切换、已有向量索引重建、配置发布后自动触发重启、前端/自研多选分批重启编排器、重启期动态篡改工作负载滚动策略（`maxUnavailable`/`maxSurge`）、Argo Rollouts/OpenKruise 等额外 CRD、按 `(组织, 用户, Agent)` 路由抽取模型、标签批量灰度、`link-mtls` 第 5 角色、离线安全租约门控、模板版本化、面向 `AgentServer` 的通用配置框架；不引入 Nacos/Apollo/MQ/独立 etcd，不新增 Manager 后台定时协程，不经过 Gateway。

---

## 2. 总体架构与四项核心原则

```text
  Manager Web (表单视图与 YAML / JSON 共用草稿 → 校验·预览 → 发布)
        │
        ▼
  Manager Server 多副本 (MariaDB 2张表 + Schema 动态校验 + 模板关联 + 统一事务发布 + 复用 heartbeat_scanner)
        ├── 既有 /{cluster_id}/memory ──────────────► Gateway (零改动，只管客户端开关)
        └── dispatch / pods / schema / restart / rollout-restart (既有 Manager→Runtime 链路)
                │
                ▼
  Agent Runtime 多副本 (Redis 3个可重建缓存Key + K8s Pod 发现 + 2层合并/扇出/schema_hash 校验/单Pod删与K8s原生滚动重启)
        │ Push:   POST :8138/internal/v1/config/apply   ▲
        │ Status: GET  :8138/internal/v1/config/status  │ 30s / 冷启统一对账:
        │ Schema: GET  :8138/internal/v1/config/schema  │ POST /api/v1/config-plane/reconcile
        ▼                                               │
  ┌──────────────────────────────────────────────────────────┐
  │ Agent Memory Pod-0 / Pod-1 ... (生效态 + Schema 唯一真源) │
  │   前门 :8137 数据面 (仅 AgentServer 可达，只读内存快照)   │
  │   后门 :8138 控制面 (仅 Runtime 可达 + 独立控制令牌)      │
  │   统一入口 apply_host_snapshot() + SIGTERM 优雅停机       │
  └──────────────────────────────────────────────────────────┘
```

### 四项核心原则

1. **一份 Schema**：由 `agent-memory` 维护受管配置能力与镜像默认值真源，Runtime 缓存透传，Manager 动态消费；
2. **一份草稿**。表单视图与 YAML / JSON 视图共用完整的受管声明，往返切换保留所有显式值，省略的默认值不写入草稿。
3. **一份声明**：Manager MariaDB 只保存受管配置声明与模板引用（零明文密钥），Runtime Redis 只存可重建缓存；
4. **一个入口**：Memory 通过 `apply_host_snapshot()` 统一处理 Push、Reconcile 与冷启恢复，数据面只读进程内生效快照。

---

## 3. Schema 驱动与原生 YAML / JSON 接管

### 3.1 `agent-memory` 唯一 Schema 真源与装配边界

`agent-memory` 通过 `:8138/internal/v1/config/schema` 只读提供 `HOST_CONFIG_SCHEMA`，`:8138/internal/v1/config/status` 同步返回规范化 JSON 的 `schema_hash`（SHA-256）。当前 Schema 包含两组共 14 项。表单视图默认展示 4 项基础字段，展开「高级参数」可编辑另外 10 项。YAML / JSON 视图可编辑同一份完整声明。

| 分组 | 基础字段（`basic`） | 高级字段（`advanced`） |
| --- | --- | --- |
| 模型配置 `models` | `llm_template_id`、`embedder_template_id` | 无 |
| 运行配置 `runtime` | `max_concurrent`、`auto_extract` | `capacity`、`refill_per_sec`、`over_fetch_factor`、`min_score`、`recall_max`、`rerank_max`、`log_level`、`over_fetch_floor`、`memory_types`、`rerank_enabled` |

以下示例节选两个字段。分组和显示级别仅决定展示方式，生效方式由 `apply` 决定，单 Pod 覆盖范围见 §5.1。

```json
{
  "schema_version": "1",
  "schema_hash": "<sha256>",
  "groups": [
    {"id": "models", "label": {"zh": "模型配置", "en": "Model settings"}},
    {"id": "runtime", "label": {"zh": "运行配置", "en": "Runtime settings"}}
  ],
  "properties": {
    "max_concurrent": {
      "type": "integer", "minimum": 1, "default": 4,
      "native_path": "memory_api.security.default.params.workload_guard.params.max_concurrent",
      "group": "runtime", "display": "basic",
      "apply": "hot", "pod_override": true,
      "label": {"zh": "单 Pod 最大并发数", "en": "Max concurrency per Pod"},
      "unit": {"zh": "个请求", "en": "requests"}
    },
    "embedder_template_id": {
      "type": "string", "minLength": 1, "maxLength": 100,
      "native_path": "memory_api.globals.embedder_template_id",
      "binding": "embedding_template", "group": "models", "display": "basic",
      "apply": "restart_required", "pod_override": false,
      "label": {"zh": "向量模型", "en": "Embedding model"}
    }
  },
  "deployment_paths": ["memory_api.markdown_store", "memory_api.shadow_index", "..."],
  "system_defaults": {
    "memory_api.globals.embedder_dim": 64,
    "memory_api.embedder.default": "hashing",
    "memory_api.llm.default": "echo",
    "memory_api.tokenizer": {"default": {"target": "jieba"}}
  }
}
```

- **业务属性解耦与双语说明**：用稳定属性 `binding: "model_template" | "embedding_template"` 挂载模板校验、级联与向量空间保护，不依赖前端 UI 控件类型；每个字段携带 `help: {"zh", "en"}`（1～35 字操作影响说明，不占用 JSON Schema 仅接受字符串的 `description`）。
- **默认值唯一真源**：`system_defaults` 直接派生自 `agent-memory` 内置默认配置（`config.example.yml`），避免人工另维护第二份清单；A 类待重启对比基准同步保留原生部署默认值。
- **A 类（需重启）装配边界**：仅对**已有 Memory 装配引擎原生支持、可通过固定配置路径赋值且无需额外业务校验**的 A 类参数，由 `build_server()` 按 `native_path` 叠加至配置层；涉及插件切换、组件依赖、模型凭据与存储拓扑的配置仍走专门逻辑。
- **B 类（热生效）显式热更**：绑定到显式热更处理器（`DynamicSemaphoreGuard`、`DynamicTokenBucketLimiter`、`ConfigSource`、`ModelRuntimeSource`、`_HostExtractor` 与 `set_host_log_level`），启动期断言所有 `hot` 字段均有处理器覆盖；内置普通抽取器按请求模型租约自动在 `keyword` 与 `llm` 间热切（未绑定真实模型时不误把 `echo` 交给 JSON 解析器）。

### 3.2 Schema 一致性门禁与两级降级（不做异构交集计算与内置双份维护）

- **Schema 演进契约**：新版 Memory **必须向后兼容**升级前已发布的完整历史声明（删字段、改类型、收窄范围须配专项迁移）。
- **两级降级**（仅 `Runtime 实时 Schema → Manager 最近缓存 Schema`，不维护跨仓同步的 Manager 内置 Schema；无缓存时仍允许查看已有声明、编辑原始 YAML/JSON，恢复连接后再校验发布）：

| 集群状态 | 查看配置 | 编辑草稿 | 手工发布 | 说明 |
| --- | --- | --- | --- | --- |
| **全部期望副本在线且 `schema_hash` 一致** | 支持 | 支持 | **支持** | 正常态 |
| **新旧 `schema_hash` 混跑（滚动升级中）** | 支持 | 支持 | **暂停** | 升级完成一致后自动恢复 |
| **目标副本缺失或能力未知** | 支持 | 支持 | **暂停** | 防止离线旧副本恢复后不兼容 |
| **Runtime 离线（降级缓存或无缓存）** | 支持已有配置 | 支持 | **暂停** | 恢复实时校验后可发布 |

> 上述暂停仅针对管理员**手工配置发布**；已生效配置照常服务，自动补偿（心跳补推/对账）与已有模型模板禁用仍按原契约执行。

### 3.3 原生 YAML / JSON 解析、导入与导出规则

**统一入口与用户流程**：粘贴 YAML、粘贴 JSON、上传文件共用同一个只读解析入口 `POST /api/v1/clusters/{cluster_id}/memory-service/config/parse`；正常情况下管理员只需 **粘贴 → 预览变更 → 确认发布** 三步（校验合并在「预览变更」内，异常保留用户输入并精确定位路径）。

**路径 + 值联合分类（绝不静默丢弃自定义配置）**：

严格按 **`托管字段 ＞ 模型绑定 ＞ 部署字段 ＞ 系统默认段 ＞ 未知字段`** 顺序判定。用户显式填写的托管参数，即使取值等于镜像默认值（如 `rerank_enabled: true`、`recall_max: 100`），也保留进声明，防止未来镜像默认值变更导致用户显式配置漂移；仅**未托管且路径与值均与镜像默认一致**的配置自动忽略：

| 配置内容 | 判定与处理方式 |
| --- | --- |
| **1. 托管热更 / 需重启业务参数** | 优先按 Schema `native_path` 映射并保留声明（支持具名实例引用解析，如 `security.default.params.workload_guard: shared_budget`），严格按 `S08` 优先级 **实例 `params` ＞ `globals` ＞ 默认值**（冲突报错） |
| **2. 模型连接与凭据** | **浏览器先剥离 `api_key` 值仅留路径**；优先识别 `globals.*_template_id`（与同模型明文连接互斥）；否则按 `(base_url, model[, dimension])` 唯一匹配启用模板，未唯一匹配时在预览流程手选 |
| **3. 部署配置（`deployment_paths`）** | `markdown_store`/`shadow_index`/`kv_store`/`audit`/`authenticator`/`port`/`data_dir` 等：展示跳过清单，确认保持部署侧管理 |
| **4. 系统默认配置（`system_defaults`）** | **未托管且路径与值均与镜像默认配置一致**（如 `llm.default: echo`、`embedder.default: hashing` 且 `embedder_dim: 64`、未修改的 `tokenizer`/`chunker`/`retriever` 非托管默认项）→ **自动忽略**；**路径相同但实际值不同**（如用户改过 `embedder_dim: 128` 或自定义分块器）→ 标为自定义未托管配置并阻止接管（提示部署侧保留） |
| **5. 未知 / 未支持自定义路径** | 明确返回 **`400 UNSUPPORTED_MEMORY_CONFIG_PATHS`** 及具体路径与原因，禁止静默丢弃 |

**替换与导出语义**：
- 解析成功仅更新草稿；正式发布**整层替换集群默认托管声明**，**保留原有单 Pod 覆盖**；
- 预览 Diff 必须明确列出**新增、修改、删除及恢复默认值**的字段（例如原配置有 `log_level: DEBUG`、新粘贴 YAML 省略该项，预览显式展示 `日志级别：DEBUG → INFO（恢复默认）`）；
- 在表单视图中修改字段仅更新该键，切换至 YAML / JSON 时按 `native_path` 序列化完整草稿。预览与提交都按 `display` 拆分为 `spec` 和 `advanced`，保留显式默认值、数组和布尔值。
- 导出命名为 **「导出托管配置（YAML / JSON）」**，仅含托管参数与模板 ID（无明文 Key、无部署与骨架段），用于配置备份与 Manager 重新导入（跨集群重校验模板）。

---

## 4. 管理台交互与页面集成

### 4.1 集群「记忆配置」Tab（`/manager/instances/:id/memory-service`）

1. **原生无外框头部**（复用 `ClusterContentHeading`，与「连接状态」「运行资源」等 Tab 一致）：
   - 健康态仅展示标题 + **`● 全部已生效 (N/N)`** + 右侧 `刷新` / `发布历史`；仅在存在待重启、待同步、异常、Runtime 离线或版本混跑时于下方展示提醒条。
2. **双子 Tab 分层**：
   - **`配置管理`（默认）**：
     - 卡片右上角通过 **`[ 表单视图 | YAML / JSON ]`** 切换视图，英文界面使用 **`[ Form | YAML / JSON ]`**。
     - **表单视图**默认展开模型配置和运行配置两组共四个 `basic` 字段。下方的「高级参数（已配置 X / Y 项）」默认收起，点击标题展开全部十个 `advanced` 字段。X 是草稿里显式设置的高级字段数，Y 是 Schema 中高级字段总数。收起保留草稿。基础与高级字段共用同一套控件，中等及以上屏幕固定两列，小屏单列，组间加分隔线。字段保留修改标记、恢复默认、约束和 `help` 说明。需重启的字段标注「需重启」。向量模型锁定后仍保留下拉框，在下方用黄色提示当前模型和维度，允许选择同模型的其他模板。底部按整份草稿的修改项数控制放弃与预览，首次未配置可直接预览。
     - **YAML / JSON** 视图按原生路径编辑同一份草稿。保留格式切换、导入文件、导出托管配置和格式化。预览时检查模板匹配并确认跳过的部署项，取消预览保留原草稿和版本。
   - **`实例与灰度`**（存在待重启或异常实例时带角标提醒）：
     - **6 列精简 Pod 表**：`Pod` ｜ `状态` ｜ `当前向量基线`（模型、维度、provider、索引状态）｜ `覆盖项` ｜ `在途 / 后台` ｜ `操作`（编辑覆盖 / 优雅重启）；
     - 移除「接受 / 生效」列，版本信息收进状态徽章悬停提示；
     - **多副本一键「滚动重启」**：仅在 `replicas > 1` 且在线时展示于列表头部（存在 `待重启` Pod 时高亮主色，单副本隐藏）；**直接沿用工作负载既有滚动策略，不提供比例选择、不改写 `maxUnavailable`/`maxSurge`**；确认弹窗提示推荐先单 Pod 灰度验证、重启遵循 330s 优雅退出、关闭页面不中断；触发后复用现有 Pod 列表观察收敛，不另建进度条或任务表；
     - 单 Pod 的「编辑覆盖」弹窗默认继承集群配置。通过「＋ 添加覆盖项」选择所有允许覆盖的常用和高级字段（如 `log_level`），不提供 YAML/JSON 编辑器。可选范围见 §5.1。
3. **统一 `dry_run` Diff 预览弹窗**（`PUT`、`DELETE`、整服务恢复必经预览）：展示逐 Pod 实际影响（含无法还原历史凭据时的 `restart_unknown`「重启需求待确认」标注）、声明前后 Diff（含「恢复默认」标注）与脱敏模板解析结果。
4. **「发布历史」右侧抽屉**：保留发布版本号、时间、操作人、目标与状态；支持 **只读「查看快照」**（YAML/JSON 切换）、**「回填单 Pod 覆盖」** 与 **「恢复历史配置声明」**。

### 4.2 状态页与模型 / 向量模板页衔接

- **连接状态页（`/status`）**：`AgentMemory` 卡片与 `Gateway`/`Runtime`/`AgentServer` 完全一致（标题 `AgentMemory   ● ONLINE`，无多余「记忆配置」链接）；后端接入统一 K8s 库存 `inventory.py`（`app=jiuwenswarm-agent-memory`），补齐 CPU/内存环形图且不依赖 Runtime 在线。
- **模型 / 向量模板页**：「被引用」列只显示合并总数（如 `• 1` / `• 2`）；**点击任意非 0 引用数交互保持完全一致，统一弹出「引用明细」弹窗**（按 `Agent 模板` 与 `集群记忆配置` 分组直接列出具体对象名称——前端按需查出具体 Agent 模板名，记忆项展示可读 `cluster_name` 与作用范围——每项均可点击直达）；向量模板列表新增「维度」列。

---

## 5. 核心一致性、向量保护与生命周期规格

### 5.1 两级覆盖

优先级：`cluster < pod`，`manager_server` 与 `agent_runtime` 共用纯函数 `merge_pod_desired_config()`：

| 层级 | `target_type` | `target_key` | B 类热更新 | A 类需重启 | 生命周期 |
| --- | --- | --- | --- | --- | --- |
| L1 集群默认 | `cluster` | `<cluster_id>` | 支持 | 支持 | 随集群持久存在（兼作服务锁锚点） |
| L2 StatefulSet 单 Pod | `pod` | `<pod_name>` | 支持 | 仅非共享拓扑字段 | 跨重启保留 |
| L2 Deployment 单 Pod | `pod` | `<pod_name>` + `pod_uid` | 支持 | **禁止（`400`）** | 临时覆盖，Pod 销毁自动清理 |

单 Pod 的可选范围由 `pod_override` 和生效方式决定，与 `display` 无关。向量模型始终排除。StatefulSet 可覆盖允许重启的 `rerank_enabled`，Deployment 临时副本仅可覆盖 `hot` 字段。单 Pod `PUT` 整层替换该副本的差异声明，撤销全部调 `DELETE`。模型连接通过模板整组替换。

### 5.2 向量空间保护与存量首次接管指导

| 场景 | 是否允许 | 说明 |
| --- | --- | --- |
| 全新空库、所有期望副本均未装配（`applied_release_revision == 0` 且 `has_existing_vector_index is False`）首次绑定 | **允许** | 首次装配锁定向量空间（`provider + model + dimension`） |
| 同一模型修改地址 / Key（`provider + model + dimension` 一致） | **允许** | 仅集群级，标 `restart_required`，手动重启生效 |
| 服务已运行后切换模型身份 / 维度（无论当前索引是否为空） | **禁止（`422`）** | 防止共享存储多副本滚动重启窗口期内双空间混写 |
| 已有索引（`true`）或索引状态未知（`null`）换模型身份 / 维度 | **禁止（`422`）** | 返回 `EMBEDDER_MODEL_CHANGE_REQUIRES_REINDEX` 或 `MEMORY_BASELINE_UNKNOWN` |
| 切换共享存储后端 | **禁止（`422`）** | 返回 `STORAGE_CHANGE_NOT_SUPPORTED` |

**存量集群首次接管操作指导**（无需新建迁移系统，单副本允许一次计划内重启）：
1. 备份原 `/tmp/agent-memory-config.yml` 作为回退依据；
2. 部署侧保留原存储目录/存储后端及**实际向量模型身份**（避免切换后误报内置 `hashing/64` 导致与已有索引基线冲突）；
3. 切换为受管部署模式，启动 `:8138` 控制端口（此时业务端口 `:8137` 尚未 Ready）；
4. 在 Manager「记忆配置 → 配置管理 → YAML / JSON」粘贴完整原 YAML。
5. 基于 `:8138` 实时 Schema 执行解析、模板关联、预览与首次发布；
6. Memory 完成首次装配并使 `:8137` 进入 Ready；
7. 验证原有历史记忆检索正常。

> **两条接管边界**：① 首次发布判断 Pod 在线**以 `:8138` 控制端口可达为准，无需等待 `:8137` 业务 Ready**；② 首次接管失败且尚无 `LKG` 时，恢复原部署模式与原配置文件即可回退。

### 5.3 模板联动与连接预检（保持 Gateway 原行为）

| 模板操作 | 被 Memory 引用时 |
| --- | --- |
| 删除模型 / 向量模板 | 拒绝（合并计入被引用总数，返回可读集群名引用清单） |
| 修改抽取 LLM 连接 | 先校验 URL（不含 userinfo、query/fragment 且端口合法，否则 `422 UNSUPPORTED_LLM_TEMPLATE`），同事务生成新发布，提交后热推 |
| 禁用抽取 LLM（`enabled=false`） | **放行**，同事务发布；**最终一致契约**：已同步 Pod 立即返 `403 MODEL_DISABLED`，断链 Pod 沿用旧配置且管理台标未完成，恢复后自动收敛 |
| 修改 Embedder 地址/Key（同身份同维度） | 驱动固定 `target=openai` 并保留 `provider` 标识向量空间；仅放行 OpenAI 与 DashScope `/compatible-mode/v1`（否则 `422 UNSUPPORTED_EMBEDDER_TEMPLATE`），同事务发布并标 `restart_required` |
| 禁用或改 Embedder 模型身份/维度 | 拒绝（`422 EMBEDDER_MODEL_CHANGE_REQUIRES_REINDEX`） |

### 5.4 版本校验、预览有效性保护、统一事务与发布收敛

- **预览与提交一致性保护**（不新增表或预览任务）：
  - `PUT` / `DELETE` 校验 `expected_revision`；`PUT` / `DELETE` / `rollback` 正式提交必带 `expected_release_revision`、`expected_schema_hash` 及预览涉及模板版本摘要（`updated_at` 集合）；
  - 事务内按当前实时 Schema 与已锁最新模板重算实际影响——若 Schema 变更改变了生效方式或待绑定模板连接参数发生变化，返 **`409 REVISION_CONFLICT`** 要求重新预览。
- **MariaDB 统一事务（统一锁序，适配 `mariadb:11.8`）**：
  1. 按 `(template_type, template_id)` 字典序锁模板行（模板变更 `FOR UPDATE`；Profile 编辑/恢复 `LOCK IN SHARE MODE`）；
  2. 按 `(cluster_id, service_kind)` 字典序 `FOR UPDATE` 锁集群基线与当前 Profile；
  3. 校验版本与预览一致性，写模板或写/删 `pod_config_profile`；
  4. 读最新全量 Profile；若上条发布未收敛且本次目标不能覆盖旧目标则**继承全服务收敛范围**，旧未完成发布标 `superseded`，分配递增 `release_revision` 写完整 `pod_config_release` 快照；
  5. **提交事务后执行网络 `dispatch`**（提交后崩溃由现有 `heartbeat_scanner` 每轮探活成功后调 `GET /pods` 自动补推并收敛）。
- **收敛判据与重新纳管**：单 Pod 须满足 `apply_state == "synced"` 且 `accepted_release_revision == applied_release_revision == release_revision`（集群/全服务同时校验 `expected_replicas`）；重新纳管从 `max_existing_revision + 1` 起跳。

### 5.5 `apply_host_snapshot()`、混合配置生效与优雅重启

- **统一入口 + `Desired` / `LKG` 分离**：
  - 未首次装配（`bootstrapped == false`）：先核对保存的向量基线（含随 LKG 持久化的部署默认向量身份 `last_known_good_embedder`），再执行 A/B 全量装配；成功原子更新 `LKG` 并 Ready；有 PVC 离线恢复待重启版本时按 Schema 合并「LKG 启动字段 + Desired 热更字段」并保持 `restart_required`，若装配或热更重放失败则回退 `LKG`（继承 `Desired` 的模型禁用限制）并上报 `apply_failed`。
  - 已运行（`bootstrapped == true`）：`rev < accepted` → `409`；同版同 Hash → 幂等 `200`；新版同 Hash → 仅推进版本跳过重建；新版异 Hash → 校验并更新 `Desired`，热更新字段立即生效，**始终以「最新 `Desired` 与当前进程实际装配值（`boot`）之间的 A 类字段差异」决定 `restart_required_fields`**（沿用 `S08` 契约，不拆两次发布）：
    - **A 类差异为空**（含后续发布撤销了尚未生效的 A 类变更）：同步更新 `LKG`，整体标 `synced`；
    - **存在 A 类差异**（含 `R101` 待重启期间再发 `R102` 仅改 B 类热更字段）：B 类字段立即生效，整体**继续保持 `restart_required`** 且上次完整成功的 `LKG` 保持不变，待重启完成全量装配后才更新 `LKG` 并标整版 `synced`。
- **单 Pod 优雅重启与多副本 K8s 原生滚动重启**（职责清晰分离：**K8s 负责副本可用性、Memory 负责配置装配与 LKG 回退、Manager 负责展示配置是否真正生效**）：
  - **单 Pod 优雅重启（灰度验证 / 精准操作）**：Runtime 删前先校验工作负载状态（滚动期间禁止手工重启剩余健康 `Ready` 副本，返 **`409 ROLLOUT_IN_PROGRESS`**；保留对非 `Ready` 异常副本的恢复性重启），再查 `:8138/internal/v1/config/status`，若 `in_flight_requests > 0` 或 `active_background_tasks > 0` 返 **`409 POD_BUSY`**；空闲按 `pod_uid` 前置条件删 Pod，走原生 `SIGTERM` 停机（`terminationGracePeriodSeconds: 330` 对齐 LLM `300s` 超时，超限仍由 K8s 终止，不承诺绝对零中断）。
  - **多副本 K8s 原生滚动重启（全量生效）**：复用 `kubectl rollout restart` 语义，不自研多选分批编排器、重启任务表或分布式锁：
    - 仅单次 Patch `spec.template.metadata.annotations["kubectl.kubernetes.io/restartedAt"]`，**严格沿用工作负载部署期滚动策略，不修改 `maxUnavailable`/`maxSurge`**；
    - **并发窗口保护**：Runtime 基于 K8s 工作负载自身 `generation` / `status`（`observedGeneration != generation`、`updatedReplicas < replicas`；Deployment 含 `status.replicas > updatedReplicas`、`availableReplicas < replicas`、`unavailableReplicas > 0`；StatefulSet 含 `currentRevision != updateRevision`、`readyReplicas < replicas`；省略 `spec.replicas` 默认按 `1` 计）判定滚动中——滚动期间禁止重复触发滚动重启（返 **`409 ROLLOUT_IN_PROGRESS`**）；
    - **可用性与 LKG 边界**：不做全局空闲预检，依靠 `SIGTERM` 停接新请求 + `330s` 优雅退出；新 Pod **无法恢复业务 Ready**（如无 PVC Deployment 装配失败或无可用 `LKG`）时，K8s 按原生策略暂停推进以保护剩余健康副本；新 Pod **装配失败但成功回退 `LKG` 并恢复业务 Ready**（有 PVC StatefulSet）时，K8s 会继续滚动以保业务可用，管理台如实展示 `apply_failed` 而绝不误报生效成功——**需验证新配置正确性时，先单 Pod 灰度重启确认 `synced` 再全量滚动**；关闭管理台不中断滚动。

---

## 6. 接口、存储与安全契约

### 6.1 核心接口清单

| 方向 | 接口 | 用途 |
| --- | --- | --- |
| Web → Manager | `GET /api/v1/{cluster_id}/memory-service/config` | 查声明、生效 Schema（含 `schema_source`、`schema_consistent` 与发布可用标志）、模板候选（含向量维度）、逐 Pod 状态、分页发布摘要及按需 `release_id` 只读快照 |
| Web → Manager | `POST /api/v1/clusters/{cluster_id}/memory-service/config/parse` | 只读解析原生 YAML/JSON，按路径+值规则返回 `spec`、模板匹配、`deployment_paths`、`blocked_credentials` 或 `400` 精确路径错误 |
| Web → Manager | `PUT /api/v1/{cluster_id}/memory-service/profiles/{cluster\|pod}/{key}` | 保存集群默认或单 Pod 差异声明（支持 `dry_run=true`；正式提交带版本与 Schema/模板一致性校验） |
| Web → Manager | `DELETE /api/v1/{cluster_id}/memory-service/profiles/pod/{key}` | 撤销全部单 Pod 覆盖（支持 `dry_run=true`；正式提交带版本校验） |
| Web → Manager | `POST /api/v1/{cluster_id}/memory-service/rollback` | 按 `release_id` 恢复整服务历史声明（支持 `dry_run=true`；正式提交带版本与预览一致性校验） |
| Web → Manager | `POST /api/v1/{cluster_id}/memory-service/pods/{pod_name}/restart` | 触发单 Pod 优雅重启 |
| Web → Manager | `POST /api/v1/{cluster_id}/memory-service/rollout-restart` | 触发多副本 K8s 原生滚动重启（无策略参数，沿用工作负载既有滚动策略） |
| Manager → Runtime | `POST /api/v1/config-plane/dispatch` | 推送全量声明并扇出 Push |
| Manager → Runtime | `GET /api/v1/config-plane/pods` | 返回版本上界与逐 Pod 状态（已有发布后由 `heartbeat_scanner` 在探活成功时调用，兼做补同步与收敛） |
| Manager → Runtime | `GET /api/v1/config-plane/pods?include_schema=true` | 在同一次状态采集中校验全部期望副本的 `schema_hash` 一致性，附带 `schema_result`。混跑或缺副本时暂停手工发布 |
| Manager → Runtime | `POST /api/v1/config-plane/pods/{name}/restart` | 校验非滚动中（或目标非 Ready）且空闲后，按 UID 优雅删除 Pod |
| Manager → Runtime | `POST /api/v1/config-plane/rollout-restart` | 校验工作负载未处于滚动中后，仅 Patch `restartedAt` 触发 K8s 原生滚动重启 |
| Runtime → Pod `:8138` | `POST /internal/v1/config/apply` / `GET .../status` / `GET .../schema` | 下发快照 / 查状态（含 `schema_hash` 与向量基线）/ 拉取权威 Schema 与 `system_defaults` |
| Pod → Runtime | `POST /api/v1/config-plane/reconcile`（冷启 + 30s） | 合并 Pull + Ack：刷新状态并在版本落后或待装配时拉取新快照（无快照返 `503 CONFIG_PLANE_SYNCING`） |

### 6.2 存储模型与安全隔离

- **Manager MariaDB（2 张表，显式短唯一索引兼容 MariaDB 64 字符限制）**：
  - `pod_config_profile`：唯一索引 `uq_pod_config_profile (cluster_id, service_kind, target_type, target_key)`；
  - `pod_config_release`：唯一索引 `uq_pod_config_release (cluster_id, service_kind, release_revision)`（仅存完整声明与发布结果，已删无读取方的 `snapshot_hash` 列）。
- **Agent Runtime Redis（3 个带 `user_key_prefix()` 的同槽 `{config_plane}` 可重建缓存 Key，兼容共享 Redis、Cluster 与 `LUA=off`）**：
  - `<prefix>{config_plane}:snapshot:{service_kind}`（Fernet 加密全量声明）、`<prefix>{config_plane}:status:{service_kind}`（以 `pod_uid` 存状态，同 Hash 复用 `rejected:<uid>` 记录被拒发布号，防止旧版 `/status` 覆盖 `apply_failed`）、`<prefix>{config_plane}:schema:{service_kind}`（按 `schema_hash` 与 Pod UID 集合缓存 Schema）。
- **安全隔离与部署护栏**：`:8137` 仅放行 `agentserver`、`:8138` 仅放行 `agent-runtime`（K8s `NetworkPolicy`）；`Role/jiuwenswarm-agent-runtime-pods` 对 `statefulsets`/`deployments`（仅限 `resourceNames: ["jiuwenswarm-agent-memory"]`）授予 `["get", "patch"]`；部署脚本切换工作负载前检查冲突、OpenShift 复用资源前核查受管配置完整度；Manager 调用 Runtime 管理接口须提供 `AGENT_MEMORY_MANAGER_TOKEN`，与对账令牌 `AGENT_MEMORY_CONTROL_TOKEN` 和业务凭据 `JIUWEN_MEMORY_API_KEY` 分开注入；`reconcile` 核验 `(pod_name, pod_uid)`；浏览器解析前剥离凭据值、DB 只存 `template_refs`、Redis 与 Pod 本地快照均加密（`0600`）。

---

## 7. 高可用故障恢复矩阵

**数据面铁律**：正常读写记忆只读进程内生效快照，绝不同步依赖 Manager、Runtime、Redis 或 K8s API。

| 故障场景 | 业务影响 | 自动恢复方式 |
| --- | --- | --- |
| Manager 单副本故障 / 提交后退出 | 无影响 | 其他副本经 `heartbeat_scanner` 发现版本落后并补推 |
| Manager / Runtime 全部不可用 | 已运行 Pod 照常服务；管理台降级缓存只读/编辑草稿，暂停手工发布 | 恢复实时连接后自动对账并恢复发布 |
| Runtime 在线但 Redis 清空 | 已运行 Pod 不受影响；无 PVC 冷启等补推 | `heartbeat_scanner` 查 `/pods` 补快照，30s `reconcile` 补状态，Schema 按需重拉 |
| 滚动升级新旧 Schema 混跑 / 副本缺失 | 已运行配置照常服务、自动补偿与模型禁用照常执行，暂停手工发布 | 全部副本升级完成且 `schema_hash` 一致后自动恢复手工发布 |
| B 类热切或新模型构造失败 | 零副作用保留旧快照与旧 `_Lease` | 修正重发或下次对账重试 |
| A 类重启后 `Desired` 装配失败 | 有 PVC 回退 `LKG`（保留模型禁用限制）并上报 `apply_failed`；无 PVC 保持不 Ready | 修正配置重新发布后重启 |
| 单 Pod 重启遇活跃请求或后台任务 | 返回 `409 POD_BUSY` 不中断 | 管理员稍后重试 |
| 滚动重启遇活跃请求或后台任务 | 停止接收新请求，等待已有请求完成，超过 `330s` 宽限期可能被终止 | K8s 按 `terminationGracePeriodSeconds: 330` 优雅退出 |
| 滚动重启期间重复滚动或手工重启剩余健康副本 | 返回 `409 ROLLOUT_IN_PROGRESS` 拒绝（保留非 Ready 异常副本恢复入口） | 等待当前滚动收敛后再操作 |

---

## 8. 验收标准

### 8.1 单元测试与集成测试

| 验证维度 | 通过标准 |
| --- | --- |
| **配置入口与草稿** | 表单默认仅展开两组四项。展开高级参数并编辑十项，计数随设置和恢复默认更新。收起后切换到 YAML / JSON 核对草稿，修改日志级别再切回表单可见新值。修改并发数后，预览和正式提交均保留十项。已锁定的向量模型显示基线且仍可选择模板。单 Pod 可添加 `log_level`，不能添加向量模型，临时副本还应排除重启项。 |
| **Schema 驱动、一致性门禁与两级降级** | ① `agent-memory` 新增 1 个原生支持的 A 类字段，**不改 `agent-runtime`**，表单按 `display` 决定字段是否折叠，两种视图都可编辑、校验并下发该字段，重启后生效；② 双 Pod 混跑不同 `schema_hash` 或存在缺失副本时暂停手工发布，自动补偿与模板禁用仍正常，升级齐平后自动恢复；③ Runtime 离线有缓存时可看配置/编草稿但禁发布，无缓存时仍可看声明/编原始 YAML |
| **完整 200 行 YAML 路径+值导入与往返** | ① 直接导入原始 200 行 `config.example.yml`：镜像默认段自动忽略，部署段列清单确认，明文 Key 浏览器剥离；② 修改某未托管默认项的值（如 `embedder_dim: 128` 搭配 `hashing`）不被静默跳过而明确拦截提示；③ `YAML → 表单 → JSON → YAML` 往返语义完全一致，不额外写入默认值；省略已有参数时预览显式标出「恢复默认」，且保留单 Pod 覆盖 |
| **混合 A/B 发布与预览失效保护** | ① 同次发布含热更新 + 重启参数：热更字段立即生效，整体标待重启且 `LKG` 不变，重启装配成功后标整版生效；② 预览后 Schema 或待绑定模板发生变化，旧预览提交被 `409` 拒绝并要求重新预览 |
| **事务、收敛、自愈与向量保护** | 多 Manager 并发不丢改、连续发布收敛范围继承、提交后崩溃补推、Redis 在线清空自愈、重新纳管版本接续、MariaDB 11.8 短唯一索引建表；全新未装配空库可首次绑定向量模型，已运行服务（含空索引）及共享存储多副本跨模切换均 `422` 拒绝 |
| **UI 精简、统一与滚动重启** | 记忆配置原生无外框头部、去掉 `R*` 与 `接受/生效` 列、单卡分节表单、配置与实例分 Tab、校验合并进预览；多副本「实例与灰度」展示无策略参数的「滚动重启」（单副本隐藏，仅 Patch `restartedAt`，不改写工作负载策略）；滚动期间重复滚动或重启剩余健康副本返 `409 ROLLOUT_IN_PROGRESS`（非 Ready 异常副本仍可恢复）；状态页 `AgentMemory` 7 列 + CPU/内存环无多余链接；模型/向量模板「被引用」合并总数，点击任意非 0 引用数统一弹出分组「引用明细」弹窗并按可读 `cluster_name` 导航 |

### 8.2 2 副本 K8s 端到端验收

| 场景 | 验收结果 |
| --- | --- |
| 单 Pod B 类热切 | 仅改 `agent-memory-0` LLM 与 `max_concurrent=32` → 零重启生效、`prefetch()` 5 路并发零 `429`、`agent-memory-1` 不受影响 |
| 模板联动与禁用最终一致 | 改模板自动热推；禁用抽取 LLM 时已同步 Pod 返 `403 MODEL_DISABLED`，断链 Pod 恢复后自动收敛 |
| A 类单 Pod 重启与无 PVC 冷启 | 变更标「待重启」并列字段，繁忙返 `409 POD_BUSY`，空闲经 `SIGTERM`（330s 宽限）重建后 `synced`；无 PVC 断网冷启不 Ready |
| 多副本滚动重启（正常 / 异常 / 并发保护） | ① 正常滚动期间关闭管理台，K8s 持续完成滚动且重开可见收敛态；② 双副本 StatefulSet 新配置装配失败但 `LKG` 可用时业务恢复 Ready、管理台如实标 `apply_failed` 不误报成功；③ 双副本 Deployment 新配置装配失败且无 `LKG` 时保留符合既有滚动策略的健康副本；④ 滚动期间再次滚动重启或手工重启剩余健康副本返 `409 ROLLOUT_IN_PROGRESS` |
| 安全反例 | 控制/数据面令牌相同 fail-fast；数据面 Key 调 `:8138` 拒；`NetworkPolicy` 阻断 `agentserver`/`jiuwenbox`；全链路零明文 Key |

---

## 9. 主要风险与应对

| 风险 | 应对措施 |
| --- | --- |
| 滚动升级顺序颠倒导致新旧接口/Schema 兼容异常 | 固定按 `agent-memory → agent-runtime → manager-server + manager-web` 升级；混跑期暂停手工发布，保留自动对账与数据面服务 |
| 存量集群切换受管模式时默认向量基线失真 | 接管流程强制保留原存储与实际向量身份，PVC 随 LKG 持久化 `last_known_good_embedder`，装配前核对失败即拒绝就绪 |
| OpenShift 复用既有资源导致控制面配置缺失 | `deploy_handler.sh` 在复用前主动核对 Memory/Runtime 凭据、8138 入站规则与 Role `patch` 权限，缺失即中止并提示按接管流程重建 |
| 多套环境共享 Redis 导致配置缓存串写 | Runtime 所有配置面 Key 统一拼接 `OPENJIUWEN_SERVICE_REDIS_KEY_PREFIX`，同时保留 `{config_plane}` 同槽 Tag |
| 有 PVC StatefulSet 滚动重启遇坏配置回退 LKG 导致继续滚动 | 明确 K8s 管可用性、Memory 管回退、Manager 如实标 `apply_failed`；弹窗引导先单 Pod 灰度重启确认 `synced` 再全量滚动 |
| 滚动重启期间超 330s 长尾请求可能中断 | `terminationGracePeriodSeconds: 330` 对齐默认 300s LLM 超时并文档明示边界，不承诺绝对零中断 |

---

## 10. 参考代码与配套文档入口

### `openJiuwen/agent-runtime`
- `foundation/openjiuwen_runtime/foundation/config_contract/pod_config.py`：集群 + 单 Pod 两层配置合并纯函数
- `applications/agent_runtime/src/agent_runtime/config_plane.py` & `resource_manager/k8s.py`：Redis 缓存、Push/Reconcile、Schema 校验、单 Pod 优雅删与 K8s 原生滚动重启
- `applications/manager/manager_server/src/manager_server/core/application_config/memory_service.py` / `memory_native.py` / `memory_fields.py`：事务发布、原生 YAML 解析、Schema 动态校验与模板联动
- `applications/manager/manager_web/src/pages/instance/MemoryServicePanel.tsx` / `MemoryEditor.tsx` / `MemoryNativeEditor.tsx` & `pages/templates/ModelReferences.tsx`：记忆配置工作台与统一模型引用明细弹窗
- `deploy/jiuwenswarm-ee/deploy_handler.sh` & `template_handler.sh`：受管部署、工作负载互斥与 OpenShift 存量校验
- [config-plane-api.md](../../../specs/agent_runtime/config-plane-api.md)、[service-core.md](../../../specs/agent_runtime/service-core.md)、[F_20261223_1907_pod-level-config-delivery.md](../../../features/F_20261223_1907_pod-level-config-delivery.md)、[B_20261224_1737_memory-config-release.md](../../../bugfix/agent_runtime/B_20261224_1737_memory-config-release.md)

### `openJiuwen/agent-memory`
- `jiuwen_memory/config/host_schema.py`：唯一权威 `HOST_CONFIG_SCHEMA`、双语 `help` 与 `system_defaults`
- `jiuwen_memory/config/host_snapshot.py` & `api/memory_api_impl/managed_assembly.py`：`apply_host_snapshot()`、Desired/LKG 离线恢复、`_HostExtractor` 租约热切换
- `docker/jiuwenswarm-ee/serve.py` & `storage/shadow_impl/sqlite_shadow_index.py`：双端口监听、统一 `resolve_shadow_db_path` 向量基线探测与 `SIGTERM` 优雅停机
- `docs/specs/S08-config.md`、`docs/features/config/F03-pod-level-config-delivery.md`、`docker/jiuwenswarm-ee/README.md`
