# 企业版 Agent Memory 设计

## 1. 整体架构

企业版 Work 通过 AgentServer 访问业务集群内的独立记忆服务。新任务能否读到旧事实，取决于认证身份、项目和成员权限，以及原文档和索引是否仍可用。工具参数、回执及跨任务复现见 [Agent Memory 接口文档](../接口文档/AgentMemory接口文档.md)。

本文核对 agent-runtime `f5ed8f50`、jiuwenswarm `b3ae7a03`、AgentServer 默认客户端 `54fa543c` 和 agent-memory `5c44535e`。宿主实现见 [租户绑定](https://gitcode.com/openJiuwen/jiuwenswarm/blob/b3ae7a03d0a9d31c9ae468e8f75b5ad695ecf060/jiuwenswarm/enterprise/tenant/memory.py)、[Rail 与 HTTP 客户端装配](https://gitcode.com/openJiuwen/jiuwenswarm/blob/b3ae7a03d0a9d31c9ae468e8f75b5ad695ecf060/jiuwenswarm/agents/harness/common/memory/jiuwen_rail_builder.py)、[系统记忆插件](https://gitcode.com/openJiuwen/jiuwenswarm/blob/b3ae7a03d0a9d31c9ae468e8f75b5ad695ecf060/jiuwenswarm/agents/harness/common/memory/system_plugin.py) 和 [集群装配](https://gitcode.com/openJiuwen/jiuwenswarm/blob/b3ae7a03d0a9d31c9ae468e8f75b5ad695ecf060/jiuwenswarm/agents/swarm/assembly.py)。

### 1.1 架构图

```mermaid
flowchart TB
    subgraph Business["业务读写链路"]
        U["用户新建任务或继续对话"] --> G["Gateway"]
        G --> A["AgentServer<br/>绑定身份、装配工具、调度预取和回写"]
        A -->|"HTTP 8137"| M["Agent Memory<br/>认证、授权、抽取和检索"]
        M --> D["Markdown 与 shadow 索引"]
        M --> B["成员名册"]
    end
    subgraph Control["管理面配置下发链路"]
        C["Manager<br/>配置声明、模型模板、发布历史"] --> R["Runtime<br/>发现 Pod、合并配置、调度重启"]
    end
    R -->|"逐 Pod 下发 8138"| M
    M -.->|"冷启和周期对账 8091"| R
```

- **业务读写**　Gateway 转发会话，AgentServer 直连记忆服务。Runtime 参与会话路由和资源调度，记忆正文不经过配置接口。只有 Agent Memory 进程打开服务端文档和索引。
- **管理面配置下发**　Manager 保存声明并向 Runtime 发布，Runtime 通过各 Pod 的控制端口下发。该链路不经过 Gateway。与[管理面配置下发生效设计](管理面配置下发生效设计.md)中的一般应用配置链路分开，变更 Memory 服务端配置无需按一般流程重启 AgentServer。

### 1.2 配置生效与跨任务读写时序

```mermaid
sequenceDiagram
    participant C as Manager
    participant R as Runtime
    participant A as AgentServer
    participant M as Agent Memory
    participant S as 文档与索引
    opt 受管模式下发布配置
        C->>R: POST /api/v1/config-plane/dispatch
        R->>M: POST /internal/v1/config/apply
        M-->>R: 报告生效版本和待重启字段
        M->>R: POST /api/v1/config-plane/reconcile
        R-->>M: 返回对账结果
    end
    Note over A,M: 任务 A 显式保存
    A->>M: POST /v1/add，携带身份及目标 Scope
    M->>M: 授权、选择写入路径、去重
    opt 有新增单元
        M->>S: 写 Markdown，更新 shadow
        S-->>M: 完成
    end
    M-->>A: 单元数组，可能为空
    opt 回合完成且允许自动同步
        A-)M: 后台提交普通 batch_add 或团队 add
    end
    Note over A,M: 新任务 B 使用同一记忆身份
    A->>M: 预取画像、项目记忆与摘要
    M-->>A: 返回可见上下文
    A->>M: 显式 POST /v1/search
    M->>S: 按授权范围和查询条件检索
    S-->>M: 候选条目
    M-->>A: items 和 errors 等字段
    A->>A: 转换为个人 results 或团队 hits
```

## 2. 个人记忆机制

### 2.1 写入和建索引

1. **显式保存**　用户明确要求记录新事实时，`agent_memory_conclude` 把 `conclusion` 作为正文，携带标签及 `pipeline="document_fact"`、`infer="true"`、`source_app="jiuwenswarm"`、`agent_label` 和项目键调用 `/v1/add`。
2. **回合后自动同步**　系统插件处理 `turn.complete` 时，要求本轮已记录、结束原因是 `completed` 且渠道允许写入。它异步调用 `sync_turn`，普通回合的用户和助手文本均有效时，用 `message_role` 标记两条来源，携带 `conversation` 标签提交 `/v1/batch_add`。达到 16 个在途任务时跳过本轮捕获。对话结束时这次写入可能尚未完成。
3. **抽取和去重**　服务校验目标 Scope，按写入流程协调并发。默认 `write.default.params.lock_wait_ms=130000`，表示获取写锁最多等待 130 秒。支持并行文档抽取的流程可在锁外抽取、重新持锁提交。抽取器生成候选，按类别、项目与归属去重。零候选或全部去重时可能返回 `[]`。
4. **保存和索引**　文档模式以 Markdown 保存可读内容，shadow 保存单元、归属、元数据及检索索引。新增时先写 Markdown 再插入 shadow，失败时尝试回滚文档。`system_metadata.md_filename` 记录相对文件名。个人工具见到合法数组就返回 `{"success":true}`，确认新增要结合单元、文档回读和检索。

### 2.2 新任务中的预取和显式检索

- `turn.start` 根据当前任务的真实绑定选择 Provider 并注册工具。前台 `prefetch` 并行读取 `USER.md`、检索当前项目、读取项目 `MEMORY.md` 作为无有效命中时的后备，还可读取画像及长期摘要。画像和后备文档分别从末尾保留最多 20 条、2,000 个字符，排除凭据。`prompt.compose` 将可用内容放入 `<memory-context>`。
- 普通预取排除 `team_memory` 和凭据，允许 `semantic`、`core`、`procedural` 或 `daily_memory`。显式 `agent_memory_search` 不限层级，可返回用户有权访问的凭据。预取未注入某条内容时，仍可按项目名显式查询。
- Work 前台主检索默认请求 5 条。`5c44535e` 适配器还会在未显式指定条数时发送 `X-Jiuwen-Memory-Recall-Policy: jiuwenswarm.work.prefetch.default.v1`。配套服务可用完整配置中的 `http.jiuwenswarm.work.prefetch_top_k` 调整为 1～50 条，修改后重启服务。`54fa543c` 客户端不发送此头。显式搜索和 Team 检索均不使用该策略。
- 服务在授权范围内按项目、类型等条件检索并排序。普通带用户身份的 shadow 召回按 `org / space / user / agent` 匹配，可跨记忆会话，严格去重等路径可使用完整五维。聊天任务 ID 不参与 Work 的记忆分区。普通 Work 更换任务仍可读到同一项目的有效条目。

## 3. 团队记忆机制

企业版 Work Cluster 走 `team.work.` 前缀对应的外部记忆路由。宿主根据项目目录生成项目键，根据工作区身份及专家团名生成团队键，准备项目与团队名册。`TeamMemoryMount` 绑定成员上下文，系统插件在该成员的回合中注册团队工具。名册准备失败时跳过挂载。主成员和专家都按普通成员登记，主成员没有管理权限。

| 记忆类型 | 写入条件 | 读取条件与共享示例 |
| --- | --- | --- |
| 项目日记 | 主成员或专家在全部绑定维度上均为有效成员。`daily` 保留单段来源及观察日，`auto` 也可抽取日记 | 项目、团队和分组坐标须精确匹配，未分组只匹配未分组。同项目同团队的有效专家能查主成员记录的联调结果。另一个团队即使项目相同也读不到这篇日记 |
| 项目长期记忆 | 有效项目成员提交材料，经抽取选中 `project` | 有该项目资格的成员可共享项目验收规则。换项目不能仅靠相同团队读取原项目规则 |
| 团队长期记忆 | 有效团队成员提交材料，经抽取选中 `team` | 同一团队的有效成员可共享协作约定。检索还受当前项目条件限制，不能推断同一团队在任何项目都能读到所有历史条目 |
| 用户画像 | 回合含可信用户来源时可抽取，显式写工具的助手来源不能充当用户陈述 | 同一组织、Bot 和用户下按画像归属读取。其他账号不能通过加入同名团队读取该用户偏好 |
| 专家经验 | 具有稳定身份的专家可提炼到 `agent` | 专家可用 `target="agent"` 读取自己的经验。另一专家不能指定该专家的身份，`main_agent` 的工具枚举也没有此目标 |

群体回合用 `/v1/add` 提交带角色的 `sources`。服务从当前有效维度中选择允许的落点，校验来源证据，在提交前再核对成员资格。显式 `daily` 不调用抽取模型。项目日记强制 `shareable=false`，通过受限的群体授权读取。搜索先计算调用成员可见的贡献者和过滤条件，再召回合并。文档读取也按条目权限过滤。

移出成员的变更在记忆服务生效后，该成员失去对应资格，原贡献可由仍有权限的成员读取。排查时核对服务端名册，群聊中的显示名称不能证明成员资格。专家不能触发主成员的普通项目补查。可信 EE 客户端给普通 Work 去掉群体绑定，且 Cluster 项目键带用户前缀，不能用普通 Work 搜索替代团队日记查询。

详见 [Team 文档记忆 F11](https://gitcode.com/openJiuwen/agent-memory/blob/5c44535e1bae25a3882745fb27b941d98440f7fe/docs/features/control/F11-team-document-memory.md) 和 [群体记忆 F12](https://gitcode.com/openJiuwen/agent-memory/blob/5c44535e1bae25a3882745fb27b941d98440f7fe/docs/features/control/F12-collective-memory.md)。企业版入口的坐标限制以 [serve.py](https://gitcode.com/openJiuwen/agent-memory/blob/5c44535e1bae25a3882745fb27b941d98440f7fe/docker/jiuwenswarm-ee/serve.py) 为准。

## 4. 多租户隔离

[多租隔离](../../核心功能/多租隔离.md)中的 `tenant_key` 用于选择本地运行实例和工作区。外部服务按以下规则校验每个请求。宿主使用当前三元组和部署凭据，忽略模型或插件自报的身份。

| 来源 | 认证身份、Scope 或元数据 | 边界 |
| --- | --- | --- |
| 业务集群 | 部署选择服务地址、凭据和持久化目录 | `cluster_id` 用于配置发布，不是记忆 Scope 字段。独立集群应分配独立后端和数据根 |
| `group_id` | `X-Org-Id`，`identity_org`、`scope_id` → `scope.org` | 组织边界，与专家团或群体维度 `group` 分开 |
| `bot_id` | `X-Space-Id`，`space` → `scope.space` | 同一用户在不同 Bot 下分属不同空间 |
| `user_id` | `X-Principal-Type: user`、`X-Principal-Id`，`identity_user` → `scope.user` | 认证用户决定可访问的用户范围 |
| 记忆成员 | `scope.agent` | 普通 Work 和无稳定模板的主成员用 `main_agent`。稳定专家取组名或 `expert` 与模板名组合的编码标识，如 `expert:qa` |
| 记忆会话 | `scope.session` | 企业版 Work 和 Cluster 使用空串。宿主保留该值，聊天会话仍各自独立 |
| 普通项目 | `system_metadata.project`，文档操作用 `context.extensions.coords.project` | 目录规范化后取安全目录名与路径散列前 12 位，未选目录用 `default`。同名目录在不同位置可能得到不同键 |
| Cluster 项目、团队 | `X-Jiuwen-Memory-Collective` 携带 `project` 和 `team`。条目保留 `project`、`team`、`group`、`collective_destination` 和 `memory_class` 等元数据 | 两个键均以 URL 编码后的用户 ID 和 `:` 开头。项目再接普通项目键，团队再接由组织、Bot、用户和专家团名派生的稳定键。此版 EE 无额外 `group` 坐标 |

服务先验证 `Authorization: Bearer <JIUWEN_MEMORY_API_KEY>`，再将头中的组织、用户注册为普通主体并绑定 Bot 空间。宿主要求有效租户键和完整三元组，各字段为无首尾空白的可打印 ASCII，长度不超过 256，不能是 `default`。群体成员请求只允许相同组织、Bot、用户下有明确 Agent 且空会话的成员。正文中的 Scope 和检索过滤条件都不能扩大授权。

**共用文件时的可见性**　`USER.md` 或某个项目日记文件可能包含多个主体或团队的块。目录只表示存放位置。服务按 shadow 中每条记忆的 Scope、类别、可信坐标、当前成员关系和授权条件筛选。即使使用同一部署密钥，不同用户仍需以各自认证身份访问。通用独立 HTTP 客户端有将逻辑 `user_id` 映射到 `session` 的路径，shadow 检索又可跨会话，不能靠更换逻辑 `user_id` 实现多用户硬隔离。禁止把服务端根目录作为用户工作区共享，也不要绕过服务直接读写整份文件。

## 5. 存储与持久化

默认镜像把 `memory_api.markdown_store.default.params.root` 设为 `/app/agent-memory/data`，`memory_api.globals.write_document=true`，`watch_document=false`。下表路径相对此根目录。文档模式的读取机制见 [F09](https://gitcode.com/openJiuwen/agent-memory/blob/5c44535e1bae25a3882745fb27b941d98440f7fe/docs/features/control/F09-agent-engine-doc-mode-read.md)。

| 文件或目录 | 作用 |
| --- | --- |
| `USER.md` | 跨项目的用户画像 |
| `memory/{project}/MEMORY.md`、`memory/{project}/daily_memory/YYYY-MM-DD.md` | 普通项目长期记忆和日记。无项目的底层文档省略 `{project}/`，与明确使用 `default` 不同 |
| `memory/team_memory/projects/{project}/MEMORY.md` | 群体项目长期记忆。路径段使用编码后的坐标 |
| `memory/team_memory/projects/u1%3Adefault/daily_memory/2026-12-29.md` | 接口文档中 `u1:default` 的项目日记实例，同项目同日可共用文件 |
| `memory/team_memory/projects/{project}/teams/{team}/MEMORY.md` | 有项目父级的团队长期文档。无项目父级时为 `memory/team_memory/teams/{team}/MEMORY.md`。专家文档按有效父级再定位到 `agents/{agent}/MEMORY.md` |
| `memory/.shadow/shadow.db` | SQLite 影子索引，保存单元 ID、Scope、元数据、文件关联、全文与向量索引 |
| `memory/.shadow/members.db` | 项目和团队名册，决定成员可访问范围 |
| `.host/` | 受管且启用本地持久化时保存加密的最近可用配置快照，无法代替业务文档和索引 |

备份和恢复时保持文档、索引及名册来自同一份一致的数据目录。只复制 Markdown 会丢失无法由文件名和正文推导的条目归属，默认也没有开启文件监听。切换后端、改挂载位置或更换向量模型不会自动迁移已有记忆。

| 部署形态 | 实际挂载 | 服务或容器在原 Pod 内重启 | Pod 删除重建 |
| --- | --- | --- | --- |
| 单副本 StatefulSet（K8s 使用 `MOUNT_TYPE=sc` 或 OpenShift） | `agent-memory-data` 挂载 `agent-memory` PVC，`ReadWriteOnce`。`MOUNT_TYPE` 仅在 K8s 生效 | 卷保留时可恢复 | 重新挂载原 PVC 可恢复。删除 PVC 后取决于底层卷和备份 |
| K8s StatefulSet，`MOUNT_TYPE=nfs` | 部署脚本移除独立 PVC，直挂 `{NFS_SHARE_PATH}/{NAMESPACE}/agent-memory` | 同一 NFS 目录可用时保留 | 挂回原目录可恢复，外部 NFS 目录须预先存在 |
| 多副本 StatefulSet | 每副本独立 PVC，或 NFS 下按 `POD_NAME` 划分子目录 | 原副本的本地数据保留 | 同名副本挂回原卷或子目录可恢复，副本间不自动共享数据 |
| Deployment | 脚本把数据卷改为 `emptyDir`，跳过 Memory 的 NFS 直挂。受管时 `AGENT_MEMORY_PVC=false` | 同一 Pod 的 `emptyDir` 保留 | 新 Pod 无旧目录。默认本地镜像不能据此保证持久化 |
| 已配置外部共享业务存储的镜像 | 按实际后端保存业务数据、索引与成员关系 | 后端仍在且配置相同时可恢复 | 重连同一持久后端才可恢复，Pod 本地临时文件不随之恢复 |

默认本地存储镜像适用于单副本。多副本 StatefulSet 和 Deployment 都需要预先配置共享业务存储，不能把多个本地 SQLite 目录当作同一记忆库。从单副本 PVC 切到每副本 PVC 时还需迁移原数据。

## 6. 配置与能力限制

### 6.1 启用条件

配置入口为仓库 `deploy/jiuwenswarm-ee/` 下的 `.env.example` 和 `templates/agent-memory.template.yaml`。组件选择和挂载以 `component_handler.sh`、`deploy_handler.sh`、`template_handler.sh` 和 `k8s_handler.sh` 的最终渲染结果为准。

| 配置 | 生效条件及用途 |
| --- | --- |
| `AGENT_MEMORY_IMAGE` | 默认空。填写企业版镜像后，默认 `up` 纳入可选组件，渲染 AgentServer 连接配置。拆分安装时同步更新相关管理面和产品面组件 |
| `AGENT_MEMORY_WORKLOAD`、`AGENT_MEMORY_REPLICAS`、`AGENT_MEMORY_STORAGE_SIZE` | 默认 `StatefulSet`、`1`、`4Gi`。工作负载也可为 `Deployment`。PVC 使用 `DATA_STORAGE_CLASS` |
| `AGENT_MEMORY_VECTOR_INDEX` | 默认 `unknown`。外部存储无法本地探测时，核实已有向量索引填 `true`，确认空库填 `false`。未知状态限制首次接管 |
| `JIUWEN_MEMORY_EXTERNAL_ENABLED=true`、`JIUWEN_MEMORY_BASE_URL` | 部署脚本注入 AgentServer。默认服务地址为 `http://jiuwenswarm-agent-memory:8137`。仅配置地址或密钥不会启用外部连接 |
| `JIUWEN_MEMORY_API_KEY`、`JIUWEN_MEMORY_EE_INTERNAL=true` | 前者通过 `jiuwenswarm-memory-gateway` Secret 注入 AgentServer 主容器与 Memory，后者在 Memory 启用企业入口。`--render-only` 只生成引用。不要向沙箱注入密钥 |
| `memory.plugin.default_enabled`、`agent_memory_enabled` | 系统记忆插件须安装并启用。会话元数据 `agent_memory_enabled` 优先，缺省取 `memory.plugin.default_enabled`（默认开启）。还需渠道允许访问及当前身份有效 |

外部 HTTP 由部署开关选择，独立于旧的 `memory.engine`。会话开启不会替代集群侧配置。企业版 Work Cluster 还需成功准备名册。若环境变量、Secret 或 AgentServer 模板变化，应更新工作负载并重建受影响的 AgentServer Pod，核对新实例的实际配置。只允许 AgentServer 访问数据端口 8137，Runtime 访问控制端口 8138，确保网络插件执行 NetworkPolicy。

### 6.2 模型与配置生效

- **离线默认值**　[镜像配置](https://gitcode.com/openJiuwen/agent-memory/blob/5c44535e1bae25a3882745fb27b941d98440f7fe/docker/jiuwenswarm-ee/config.example.yml) 使用 `keyword`、`echo`、64 维 `hashing` 和 `overlap` 重排。可验证个人显式写入、项目日记显式写入、文档读改删及词项相关检索。个人结论仍走抽取。默认后端不能保证语义改写召回或团队结构化抽取。
- **模型能力**　团队 `auto` 和自动提炼需要能按格式输出候选数组的 LLM。受管模式通过 `llm_template_id` 绑定抽取模型，`auto_extract=false` 拒绝需要抽取的请求，包括个人结论、普通回合自动抽取和团队 `auto`。显式日记跳过抽取，但受管入口若判定绑定模型已禁用，`add` 仍会被拒绝。语义检索通过 `embedder_template_id` 绑定向量模型，写索引、查询解析和去重应使用一致的模型与维度。切换前先完成历史索引迁移。
- **非受管模式**　启动时使用镜像默认配置，非空的 `/tmp/agent-memory-config.yml` 整体覆盖，需保留 `trusted` 认证和文档模式。修改完整配置后重启 Memory。AgentServer 本地 SDK 模型、目录设置不会上传到 HTTP 服务。
- **受管模式**　K8s 和 OpenShift 集群的启用条件相同。`AGENT_MEMORY_IMAGE` 非空、`AGENT_RUNTIME_DEPLOY_MODE=full` 且 `JIUWENSWARM_LINK_MTLS_MODE` 不为 `enforce` 时启用。模板注入 `AGENT_RUNTIME_URL`、`POD_NAME`、`POD_UID` 和 `AGENT_MEMORY_PVC`，不再挂载上述节点配置文件。Manager 与 Runtime 用 `jiuwenswarm-memory-manager` 中的 `AGENT_MEMORY_MANAGER_TOKEN`，Runtime 与 Memory 用 `jiuwenswarm-memory-control` 中的 `AGENT_MEMORY_CONTROL_TOKEN`。两个令牌和业务密钥均应独立。

**受管发布步骤**

1. 在管理台「记忆配置」读取当前 Schema，预览并发布集群默认配置，按需增加单 Pod 覆盖。首次装配成功后 8137 才就绪。管理面 `GET /api/v1/{cluster_id}/memory-service/config?include_fields=true` 可检查 `publish_allowed` 和字段定义。通过 API 发布时先用 `PUT /api/v1/{cluster_id}/memory-service/profiles/cluster/{cluster_id}` 传 `dry_run=true`，再按第 26.3 节回填预览版本与校验字段，提交整层声明。
2. Manager 保存 `pod_config_profile` 和 `pod_config_release`，提交后经 Runtime 下发。Runtime 按集群默认和 Pod 覆盖合并，向当前 Pod UID 发送快照。Memory 冷启及运行中向 Runtime 对账，运行中间隔 30 秒。
3. 核对 `accepted_release_revision`、`applied_release_revision` 和 `apply_state`。`auto_extract` 等热更新字段可在线生效。向量模板属于集群级重启字段，`restart_required` 时按 `restart_required_fields` 安排单 Pod 或滚动重启。`apply_failed` 时先查失败原因和当前实际版本。重启前确认在途请求和活跃后台任务均为零。

发布、回滚和重启参数见[管理面接口文档](../接口文档/管理面接口文档.md)第 26 节及 [Runtime 接口文档](../接口文档/runtime接口文档.md)第 6 节。管理面第 18 节的客户端 Memory 开关和 Task Memory 配置不能用于发布 Memory Pod 配置。

## 7. 异常与恢复机制

| 阶段 | 默认行为 | 对主对话的影响 |
| --- | --- | --- |
| 初始化 | HTTP 客户端探测 `GET /healthz`，失败记录日志。Cluster 准备名册的外层预算为 10 秒，缺少群体文档能力或准备失败时不挂载团队记忆 | 初始化可能等待，身份或连接不可用时跳过相应记忆能力，不自动切换本地 SDK |
| 预取 | 单路召回预算 5 秒，系统插件对 `prefetch` 整体限制 6 秒。单路失败按空处理，可使用已授权的画像或文档后备 | 可能增加首轮等待时间。预取失败时继续对话，可以没有记忆上下文 |
| 显式工具 | HTTP 读超时 30 秒，写超时 300 秒。写锁等待、抽取和落库都会消耗调用预算，宿主的外层超时可能先到 | 当前工具调用需等待结果或超时。失败通过工具回执报告，外层对话仍可能成功 |
| 后台同步 | 回合完成后排入异步任务，失败记录日志。批量请求还要检查单项错误 | 不等待写入完成即可返回对话，服务恢复后不会自动补齐漏写的回合 |
| 连续故障 | 同一 HTTP 客户端的常规读写共享熔断计数。连续 5 次计入的失败后短路 120 秒，冷却后允许新请求，成功重置计数 | 普通传输失败和一般 5xx 计入。显式工具的 4xx 拒绝、写锁超时和识别出的模型错误不按服务连续故障累计 |

企业版 HTTP 客户端不自动重发上述业务请求。模型自身的重试设置与客户端熔断相互独立。受管控制面断链时，启用持久化且存在可用快照的实例可在冷启对账失败 15 秒后尝试离线恢复配置。无 PVC 的实例等待 Runtime 下发。配置恢复不代表业务数据已恢复。

**写超时或服务恢复后的核验**

1. 保留调用时间、工具名、项目、成员与可用的请求 ID。写超时只表示客户端未确认，后台写入可能仍在继续。先核对服务访问日志、抽取与去重记录和 `doc add failed` 等错误，避免立即重复提交。
2. 确认服务就绪、集群后端和数据卷未改变，受管 Pod 配置已生效。团队场景再查 `collective_document` 及项目、团队名册。熔断中的客户端需等冷却结束。
3. 按原身份和项目回读日期文件或 `MEMORY.md`，再用新任务只搜项目名。命中后核对原事实和可用的条目 ID。文档可读但检索为空时先核对过滤条件、`errors`、shadow 索引和向量维度，勿直接补写或清空索引。
4. 确认原请求已结束、具备读取权限且确实没有保存，再按原意补写一次，重新回读。详细错误回执见 [Agent Memory 接口文档](../接口文档/AgentMemory接口文档.md)第 6 节。
