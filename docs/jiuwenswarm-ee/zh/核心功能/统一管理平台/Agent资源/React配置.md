# React配置

## 功能说明

**React配置**是由管理员在管理面维护的 Agent 运行策略模板，管理面入口为「Agent资源 → React模板」。它决定 Agent 对话的执行方式：包含主 Agent 的循环参数、子 Agent 的启停与轮次、上下文引擎的压缩与卸载策略等。管理面下发后，引用该模板的 Agent 按模板中的配置运行，模板未配置的键由运行时默认值兜底。

React 模板本身不会直接生效，需要被 **Agent 模板** 的「React配置」槽位引用（单选），再随 Agent 模板配置到集群后，才会下发到运行面。


典型用途：

- 为不同业务场景的 Agent 配置不同的运行策略，例如客服 Agent 开启会话记忆压缩，研发 Agent 提高轮次上限。
- 调整单轮任务的最长等待时间与主 Agent 轮次上限，防止任务打转或长时间无响应。
- 开启常驻子 Agent 运行时，把单任务工具替换为子 Agent 派生、等待、消息等一组工具。
- 开启上下文引擎，对长会话做压缩、摘要卸载与记忆沉淀，控制上下文占用。

## 使用流程概览

完整生效链路如下：

1. 在「Agent资源 → React模板」新建 React 模板。
2. 在「Agent资源 → Agent模板」新建或编辑 Agent 模板，在「React配置」槽位选择一条已启用的 React 模板。
3. 将该 Agent 模板配置到集群，并授权给组织或用户。
4. 用户登录用户面后，引用该模板的 Agent 即按此运行策略执行对话。

## 管理面配置

### React模板列表

进入「Agent资源 → React模板」，页面顶部可按模板 ID、名称、描述模糊搜索，并可按启用状态过滤、按模板名称/描述/更新时间排序。列表各列：

| 列 | 说明 |
| ---- | ---- |
| **模板名称** | 管理面展示用名称，下方同时展示模板 ID |
| **描述** | 模板用途说明 |
| **已启用** | 启用/禁用开关，下方标签显示该模板的主 Agent 名（`agent_name`） |
| **被引用数** | 引用该模板的 Agent 模板数量；大于 0 时可点击跳转到「Agent模板」页查看引用方 |
| **更新时间** | 最近一次保存时间 |
| **操作** | 编辑、删除 |

![React模板列表页](../../../assets/核心功能/统一管理平台/Agent资源/React配置/react-01-list.png)

### 新建 React 模板

点击「新建React模板」，填写基本信息后，在四个分组页签中按需配置，最后点击「保存」：

| 字段 | 说明 |
| ---- | ---- |
| **模板名称** | 必填，最多 128 个字符 |
| **模板描述** | 可选，说明用途，最多 512 个字符 |

#### 基础

主 Agent 的基础运行参数：

| 字段 | 对应键 | 说明 |
| ---- | ---- | ---- |
| **主Agent名** | `agent_name` | 主 Agent 的名称，默认 `main_agent` |
| **Skill 模式** | `skill_mode` | skill检索方式选择，下拉选择 `all` 或 `auto_list` |
| **单轮循环等待上限（秒）** | `completion_timeout` | 单轮任务循环的等待上限；留空 = 不限制 |
| **主Agent轮次上限** | `max_iterations` | 主 Agent 内层 ReAct 轮次上限；留空 = 不限制 |

![React模板弹窗（基础页签）](../../../assets/核心功能/统一管理平台/Agent资源/React配置/react-02-basic-tab.png)

#### 子Agent

- **常驻子Agent运行时**（`subagent_runtime.enabled`）：开启后，任务工具 `task_tool` 被 `subagent_spawn` / `wait` / `list` / `send_input` / `close` / `resume` 六个子 Agent 工具替换。
- **子 Agent 列表**（`subagents`）：预置 `general_agent`、`code_agent`、`research_agent` 三个子 Agent 卡片，每个卡片可配置：
  - **启用**：两态开关，默认关；配置体中缺省或空值按关处理。
  - **最大轮次**（`max_iterations`）：该子 Agent 的轮次上限，留空 = 默认值。
- 已存模板中非预置名称的子 Agent，编辑时会原样保留，保存不会丢失。

![子Agent页签](../../../assets/核心功能/统一管理平台/Agent资源/React配置/react-03-subagents-tab.png)

#### 上下文引擎

上下文引擎（`context_engine_config`）负责长会话的压缩、卸载与记忆沉淀。顶部为全局项：

| 字段 | 对应键 | 说明 |
| ---- | ---- | ---- |
| **启用上下文引擎** | `enabled` | 总开关，关闭后其下压缩器均不生效 |
| **启用卸载重载** | `enable_reload` | 被压缩内容重载开关 |
| **上下文窗口上限** | `context_window_tokens` | 上下文窗口 token 上限，留空 = 省略键 |

其下为六个折叠卡，每个折叠卡都有「其余键」JSON 区域：

| 折叠卡 | 字段（对应键） | 默认值 |
| ---- | ---- | ---- |
| **压缩原文归档**（`compression_recall_config`） | 启用（`enabled`） | 关 |
| | 归档分块大小（`chunk_size_tokens`） | 3000 |
| | 相邻分块重叠大小（`chunk_overlap_tokens`） | 500 |
| **消息摘要卸载**（`message_summary_offloader_config`） | 不压缩工具白名单（`protected_tool_names`），逗号分隔的工具名列表 | 空 = 省略 |
| | 即时单条返回占比上限（`add_message_threshold_ratio`）| 0.1 |
| | 空闲时间间隔（`ttl_seconds`，秒） | 300 |
| | 闲时上下文窗口占比上限（`ttl_context_occupancy_ratio`） | 0.5 |
| | 闲时单条返回占比上限（`ttl_message_threshold_ratio`） | 0.05 |
| **会话记忆压缩器**（`session_memory_compressor_config`） | 启用（`enabled`） | 关 |
| | 笔记替换触发上下文上限（`trigger_context_ratio`） | 0.8 |
| | memory 子对象 → 开始记录笔记下限（`memory.update_trigger_context_ratio`） | 0.1 |
| **对话压缩器**（`dialogue_compressor_config`） | 上下文触发压缩上限（`trigger_context_ratio`） | 0.8 |
| | 压缩目标下限（`min_target_context_ratio`） | 0.1 |
| | 模型（`model_template_id`） | 空 = 继承主 Agent 模型 |
| **当前轮压缩器**（`current_round_compressor_config`） | 上下文触发压缩上限 / 压缩目标下限 | 0.8 / 0.1 |
| | 保留尾部消息数下限（`keep_recent_messages`） | 4 |
| | 模型（`model_template_id`） | 空 = 继承主 Agent 模型 |
| **轮次级压缩器**（`round_level_compressor_config`） | 上下文触发压缩上限 / 压缩目标下限 | 0.8 / 0.1 |
| | 保留尾部消息数下限（`keep_recent_messages`） | 0 |
| | 模型（`model_template_id`） | 空 = 继承主 Agent 模型 |

压缩器的「模型」下拉列出「模型」页中已启用的模型模板。选择后，保存时校验该模型模板必须存在；下发时管理面会把它解析成压缩器专用的内联模型配置（不占用 Agent 的对话模型槽位），模型模板更新后会自动重推引用它的 React 模板。不选择则压缩时使用主 Agent 模型。

![上下文引擎页签](../../../assets/核心功能/统一管理平台/Agent资源/React配置/react-04-context-engine-tab.png)

#### 自定义 JSON

「自定义 JSON」页签用于配置后续新增配置项，填写 JSON 对象。


#### 保存校验

保存时管理面会做以下校验，不通过则拦截并提示具体配置项：

- 模板名称必填；名称与描述不能含有不安全内容。
- 所有必填数字字段（预填出厂默认值的项）不能清空。
- 自定义 JSON 及各「其余键」区域必须是合法 JSON 对象。
- 压缩器引用的模型模板必须存在。

### 编辑、禁用与删除

- **编辑**：点击行内「编辑」。模板已被 Agent 模板引用并配置到集群时，保存会把变更下发到网关并触发运行时刷新：对应运行时下全部 AgentServer Pod 优雅日落并按新配置重建，存量会话不受影响，重建期间新会话可能冷启动变慢，短时间内连续变更可能被容量保护暂时拒绝，稍后自动恢复。建议在业务低峰期修改。
- **禁用**：通过列表中「已启用」开关切换。仍被 Agent 模板引用时禁用会失败，避免引用方 Agent 的运行策略静默失效；禁用后（未被引用时）不再出现在 Agent 模板的「React配置」选择列表中。
- **删除**：点击行内「删除」并确认。仍被 Agent 模板引用时删除会失败，需先在「Agent模板」中移除对应引用并保存。

### 绑定到 Agent 模板并配置到集群

1. **绑定**：进入「Agent资源 → Agent模板」，新建或编辑目标模板，在「React配置」槽位选择一条已启用的 React 模板（单选），保存。保存时若引用的 React 模板不存在或不可解析，保存会失败。

   ![Agent模板中的React配置槽位](../../../assets/核心功能/统一管理平台/Agent资源/React配置/react-05-agent-template-slot.png)

2. **配置到集群**：参考[Agent资源](../集群管理/Agent资源.md#添加-agent)中的「添加 Agent」章节，将该 Agent 模板添加到集群并授权。

## 注意事项

- 一个 Agent 模板只能引用一条 React 模板；多个 Agent 模板可复用同一条，修改一次即可同步到所有引用方。
- React 模板内容需与运行时版本能力匹配：表单未覆盖的键请通过「其余键」/「自定义 JSON」透传，键名与取值以所用运行时版本的 `react` 配置为准，填错键名时模板能保存，但运行时不会按预期生效。
- 必填数字字段的默认值取自运行时出厂配置并固化进模板；运行时版本升级后，模板中的值不会随之变化，如需跟进新默认值请手动编辑模板。
- 修改已被集群引用的 React 模板会触发对应运行时下全部 AgentServer Pod 重建（详见「编辑、禁用与删除」），请避免短时间内连续保存。
- 删除或禁用前先确认「被引用数」为 0，相关校验失败时按提示先解除 Agent 模板中的引用。
