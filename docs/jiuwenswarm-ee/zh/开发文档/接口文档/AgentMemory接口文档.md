# Agent Memory 接口文档

## 1. 总览

Work 的 Agent 模式用个人记忆保存新事实，Cluster 模式用团队记忆记录协作结果。跨任务验证时，先看工具回执，再新建任务，仅用项目名查回内容。第 4 节给出两组完整实测样例。

| 项 | 说明 |
| --- | --- |
| 调用方 | AgentServer 在当前任务中注册工具，绑定身份后访问独立 Agent Memory 服务 |
| 数据接口 | 集群内 `http://jiuwenswarm-agent-memory:8137`，业务请求使用 `POST /v1/…`，探活使用 `GET /healthz` |
| 配置接口 | [管理面接口文档](管理面接口文档.md)第 26 节和 [Runtime 接口文档](runtime接口文档.md)第 6 节。业务调用不经过这两组接口 |
| 适用版本 | agent-runtime `f5ed8f50`，jiuwenswarm `b3ae7a03`，AgentServer [构建文件](https://gitcode.com/openJiuwen/jiuwenswarm/blob/b3ae7a03d0a9d31c9ae468e8f75b5ad695ecf060/docker/jiuwenswarm-ee/Dockerfile.agentserver)默认固定 [JiuwenMemory 客户端 54fa543c](https://gitcode.com/openJiuwen/agent-memory/blob/54fa543c0f0bf6e82b21218d5339dadbe413b271/jiuwen_memory_adapter/jiuwenswarm/README.md)，独立服务及新版适配器 `5c44535e` |
| 对接依据 | [企业版镜像与认证](https://gitcode.com/openJiuwen/agent-memory/blob/5c44535e1bae25a3882745fb27b941d98440f7fe/docker/jiuwenswarm-ee/README.md)、[MemoryAPI 规约 S02](https://gitcode.com/openJiuwen/agent-memory/blob/5c44535e1bae25a3882745fb27b941d98440f7fe/docs/specs/S02-memory-api.md)、[适配器说明](https://gitcode.com/openJiuwen/agent-memory/blob/5c44535e1bae25a3882745fb27b941d98440f7fe/jiuwen_memory_adapter/jiuwenswarm/README.md)、[企业版 Agent Memory 设计](../设计文档/企业版AgentMemory设计.md) |

下文工具参数是模型可填写的字段。宿主提供组织、Bot、用户、成员和会话绑定。Provider 返回 JSON 字符串，宿主解析为对象。HTTP 请求体和响应见第 5 节。

## 2. Work Agent 个人记忆

### 2.1 写入 `agent_memory_conclude`

用户明确要求保存本轮直接陈述或确认的新事实时调用。正文写清主体、事实和必要条件，保留代号、日期等原值。更正或删除已有内容时先读文档定位。

| 参数 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `conclusion` | string | 是 | 非空事实文本，如 `青松项目代号为 Q7M2` |
| `tags` | string[] | 否 | 标签，省略或空数组使用 `["conclude"]` |
| `project` | string | 否 | 项目坐标。企业版插件省略时补当前项目键，未选项目目录时为 `default`。项目名可直接写入正文 |

调用 `agent_memory_conclude({"conclusion":"青松项目代号为 Q7M2","project":"default"})`，正常回执为 `{"success":true}`。缺少正文返回 `{"success":false,"error":"Missing required parameter: conclusion"}`。

**如何确认已保存**　工具只确认写请求正常返回，不报告 `item_id` 或新增数。服务经过抽取和去重，`/v1/add` 返回空数组 `[]` 时也得到相同的成功回执。空数组表示本次没有返回新增单元，无法区分零候选与全部去重，也无法证明原事实已存在。

1. 能查看服务响应时，核对数组中 `id`、`segments[].content` 和 `system_metadata.md_filename`。模型抽取可能改写原句或产生多个条目。
2. 用 `agent_memory_read_md_file` 回读相应文件，核对 `blocks[].memory` 和 `blocks[].item_id`。画像查 `USER.md`，项目事实查 `MEMORY.md`，日记查对应日期文件。
3. 在同一身份和项目新建任务，显式检索原事实。回读和检索分别验证文档内容与可召回性。要确定由哪次请求新增，还需核对对应请求的写入记录，回合后自动同步也可能保存同一事实。

### 2.2 检索 `agent_memory_search`

| 参数 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `query` | string | 是 | 非空查询，如 `青松项目`。缺失返回 `{"success":false,"error":"Missing required parameter: query"}` |
| `top_k` | integer | 否 | 建议传正整数，默认 10，上限 50。省略、`null` 或 0 按 10 处理 |
| `project` | string | 否 | 默认与写入相同。指定时使用实际项目键精确匹配，显示名称与目录派生键可能不同 |

- 显式查询排除 `system_metadata.memory_class = team_memory`，有项目键时追加 `system_metadata.project` 等值过滤。直接调用适配器且项目为空时不追加该条件。`tier`、`filters` 和 `is_credential` 均非工具参数。
- 显式查询不限 `tier`，可命中已建索引的 `episodic` 原文，也可能返回有权访问的凭据。**通用预取**才排除凭据，并选取 `semantic`、`core`、`procedural` 或标为 `daily_memory` 的条目。不要在日志、示例或回答中展示凭据正文。
- 成功返回 `success`、`results` 和实际条数 `count`。每项只有正文 `memory` 和相关性分数 `score`。无命中示例为 `{"success":true,"results":[],"count":0}`。

跨任务需保持同一业务集群及记忆后端、工作区三元组、记忆主体和项目键，允许读取，且原条目仍有效并已建立索引。企业版 Work 使用空记忆会话，聊天任务 ID 变化不会改变该绑定。换项目目录、账号或 Bot 后应重新核对作用域。

## 3. Work Cluster 团队记忆

### 3.1 写入 `team_memory_write`

| 参数 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `content` | string | 是 | 去掉首尾空白后须非空。记录用户明确要求保存的日程、进展或已确认成果。不要把计划写成已完成事项 |
| `kind` | string | 否 | `auto`（默认）或 `daily`。其他值返回 `{"success":false,"error":"kind must be auto or daily"}` |

工具没有 `target`、`project`、`team` 或成员参数。宿主绑定坐标，服务检查当前成员资格。个人事实与偏好由回合中真实用户来源抽取，显式工具提交的来源角色为 `assistant`。

| 对比项 | `kind="daily"` | `kind="auto"` |
| --- | --- | --- |
| 场景 | 明确要求保存某次联调、日程或当日进度 | 从已确认的成果中提炼可复用规则或经验 |
| 写入方式 | `infer=false`、`record_kind="daily"`，单段正文加观察日 `[YYYY-MM-DD]`。工具未传发生时间时用部署本地日期 | `infer=true`，按来源证据和授权范围提炼，可能零条或多条，不保证逐字保存 |
| 目标 | 当前项目日记。要求项目、团队均已绑定且成员资格有效 | 在获准落点中选择，如项目、团队、专家自身经验，也可能形成项目日记 |
| 依赖和限制 | 不调用抽取模型。仍需文档写入、去重和索引可用。受管模式禁用绑定的 LLM 时，写入口也会拒绝此请求 | 需要可返回结构化候选数组的 LLM 和群体抽取器。受管模式须允许自动抽取。默认离线 `echo` 无法完成这项抽取，本例环境返回 HTTP 503 |

例如调用 `team_memory_write({"kind":"auto","content":"团队已确认每次发布前都要核对回滚清单"})`。核对 `written` 和 `status` 后再告知用户结果。

| 回执 | 含义 |
| --- | --- |
| `{"success":true,"written":1,"status":"written"}` | 服务返回 1 条。`written` 等于返回数组长度，有新增时 `status` 为 `written` |
| `{"success":true,"written":0,"status":"no_new_memory"}` | 本次零新增。可能无候选、被去重或没有可写落点，需回查或核对服务日志 |
| `{"success":false,"error":"A non-empty content is required"}` | 参数校验失败，未发起写请求 |

### 3.2 检索 `team_memory_search`

| 参数 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `query` | string | 是 | 去掉首尾空白后须非空 |
| `top_k` | integer | 否 | 默认 5，工具声明范围 1～5 |
| `target` | string | 否 | 省略时查询当前身份可见的记忆。实际枚举取决于宿主绑定和成员身份 |

| `target` | 检索范围与权限 | 用于核实来源的 `team_memory_read` 参数 |
| --- | --- | --- |
| `profile` | 当前用户画像，按 `memory_class=user_profile` 过滤。同一用户的成员可在授权范围内读取 | `{"target":"profile","name":"USER.md"}` |
| `project` | 当前项目长期记忆及有权读取的项目日记。日记还要求团队匹配，主成员和专家均须具备对应资格 | `{"target":"project","name":"MEMORY.md"}` 或 `{"target":"project","name":"2026-12-29.md"}` |
| `team` | 当前团队的长期记忆，按团队成员资格共享 | `{"target":"team","name":"MEMORY.md"}` |
| `agent` | 仅非空且非 `main_agent` 的成员提供，查询当前专家自身经验 | `{"target":"agent","name":"MEMORY.md"}` |
| `group` | 通用适配器仅在绑定 `group` 时提供。此版 EE 入口只接受 `project` 和 `team` 坐标，不提供该选项 | 不适用 |

`main_agent` 在空记忆会话且省略 `target` 或选 `project` 时，还会补查项目键相同的普通记忆，排除 `team_memory`、`daily_memory` 和非空 `collective_destination`，合并后按分数降序、正文去重并截断。专家没有此补查。企业版 Cluster 项目键带用户前缀，普通 Work 的键通常不同，不能假定两者互通。

成功返回 `{"success":true,"hits":[],"count":0}` 表示本次无可见命中。有结果时每项包含 `item_id`、`content`、`score`、`is_credential`，见第 4 节。显式查询不会统一排除凭据。`hits` 不含文件名，日期前缀只能作线索。**判别来源时用上述参数回读，并比对 `units[].item_id`**。项目日期文件对应项目日记，`target=team` 的 `MEMORY.md` 对应团队长期记忆，`target=project` 的 `MEMORY.md` 则是项目长期记忆。也可核对 HTTP 原始结果的 `system_metadata.md_filename`、`memory_class` 和 `collective_destination`。

### 3.3 配套文档工具

| 操作 | 个人 | 团队 | 用法 |
| --- | --- | --- | --- |
| 读取 | `agent_memory_read_md_file` | `team_memory_read` | 个人传 `md_filename` 和可选 `project`，团队传 `target`、`name`。可用 `offset`（从 1 开始）、`limit` 指定行范围 |
| 更正 | `agent_memory_edit_md_file` | `team_memory_edit` | 先读后改，在相同文件参数上增加唯一定位的 `old_text` 和替换内容 `new_text` |
| 整块删除 | `agent_memory_delete_md_file` | `team_memory_delete` | 先读后删，提供能唯一定位一块的 `old_text` 或 `item_id`。更正、删除均需用户明确要求及写权限 |

## 4. 跨任务复现

两组均使用第 1 节版本。实测在本机启动 `5c44535e` 的 `docker/jiuwenswarm-ee/serve.py` 企业版 HTTP 入口，采用 [config.example.yml](https://gitcode.com/openJiuwen/agent-memory/blob/5c44535e1bae25a3882745fb27b941d98440f7fe/docker/jiuwenswarm-ee/config.example.yml) 的单实例离线配置，仅将文档根指向临时持久目录。使用 `trusted` 认证、`keyword` 抽取、`echo`、64 维 `hashing`、Markdown 和 SQLite shadow。按宿主的 `trusted_http_client` 装配客户端，分别验证了 `54fa543c` 和 `5c44535e`。下列回执取自前者。

- 在产品中复现时，启用外部服务、会话记忆和读写权限，确认 `/healthz` 返回 200。每组保持账号、工作区、项目目录和模式一致，写入后点**新建任务**，不复制历史消息。示例均未选项目目录，普通项目键为 `default`。青松和云杉是正文中的业务名称。
- 测试使用合成三元组 `org-a / bot-a / u1`，`session=""`。Cluster 还需要 `collective_document=true`，主成员 `main_agent` 和专家 `expert:qa` 均已登记为项目、团队的有效成员。
- 本次在工具与 HTTP 层用全新 Provider 模拟新任务，不传旧对话。重启服务复用原目录后也能检索、回读下列条目。未经过网页和聊天模型。日期、ID、分数和命中数随环境变化，验收以正文和对应条目为准。

### 4.1 Agent 个人记忆

1. **任务 A**　要求“请记住，青松项目代号为 Q7M2”。调用 `agent_memory_conclude`。

```json
{"conclusion":"青松项目代号为 Q7M2","project":"default"}
```

写入回执

```json
{"success":true}
```

2. **新建任务 B**　只问“青松项目的代号是什么？请调用个人记忆检索工具核对。”调用 `agent_memory_search`，查询词只有项目名。

```json
{"query":"青松项目","project":"default"}
```

检索回执

```json
{
  "success": true,
  "results": [{"memory":"青松项目代号为 Q7M2","score":0.3333333333333333}],
  "count": 1
}
```

再调用 `agent_memory_read_md_file({"md_filename":"MEMORY.md","project":"default"})`，核对实测回读结果。

```json
{
  "success": true,
  "md_filename": "MEMORY.md",
  "count": 1,
  "blocks": [{"item_id":"34a8bd7b-a9ed-4eea-938e-e890fb0ad36a","tier":"semantic","memory":"青松项目代号为 Q7M2"}]
}
```

### 4.2 Cluster 团队记忆

1. **任务 A**　要求“请将云杉项目联调通过，验收代号为 S9K4 写入项目日记”。主成员调用 `team_memory_write`。

```json
{"content":"云杉项目联调通过，验收代号为 S9K4","kind":"daily"}
```

首次写入回执

```json
{"success":true,"written":1,"status":"written"}
```

2. **新建任务 B**　由同一工作区内有权限的专家查询。只问“云杉项目的验收代号是什么？请查项目记忆。”调用 `team_memory_search`。

```json
{"query":"云杉项目","target":"project"}
```

检索回执

```json
{
  "success": true,
  "hits": [{
    "item_id": "4174040f-b217-4fa9-a8de-b424300351e5",
    "content": "[2026-12-29] 云杉项目联调通过，验收代号为 S9K4",
    "score": 0.11764705882352941,
    "is_credential": false
  }],
  "count": 1
}
```

按实际写入日调用 `team_memory_read({"target":"project","name":"2026-12-29.md"})`。回读的 `units[0].item_id` 与上面的命中一致，确认来源为项目日记。

```json
{
  "success": true,
  "target": "project",
  "count": 1,
  "units": [{
    "item_id": "4174040f-b217-4fa9-a8de-b424300351e5",
    "content": "[2026-12-29] 云杉项目联调通过，验收代号为 S9K4",
    "tier": "semantic",
    "is_credential": false
  }]
}
```

同日再次提交相同正文，实测返回 `{"success":true,"written":0,"status":"no_new_memory"}`。

## 5. AgentServer 对接独立服务

### 5.1 鉴权和坐标

部署 Secret `jiuwenswarm-memory-gateway` 的键为 `JIUWEN_MEMORY_API_KEY`。AgentServer 主容器用它提供 Bearer 凭据，从受信租户上下文绑定以下身份头。不要把该密钥发给浏览器、模型或沙箱。

```http
POST /v1/add HTTP/1.1
Host: jiuwenswarm-agent-memory:8137
Content-Type: application/json
Authorization: Bearer <JIUWEN_MEMORY_API_KEY>
X-Org-Id: org-a
X-Space-Id: bot-a
X-Principal-Type: user
X-Principal-Id: u1
```

群体正文请求另加下列头，值是宿主绑定的 JSON 对象。普通 Work 请求和成员管理请求均不加该头。

```http
X-Jiuwen-Memory-Collective: {"project":"u1:default","team":"u1:main_team_b8ebf4a0ced0e6f61c8e6f9d"}
```

头中 `X-Org-Id`、`X-Space-Id`、`X-Principal-Id` 分别对应 `group_id`、`bot_id`、`user_id`。请求体 `scope` 是目标范围，须受认证身份覆盖。改变正文中的 Scope 无法切换用户。单独使用通用 HTTP Provider 时须补齐企业宿主的身份绑定，只有 Bearer 不足以调用企业版数据接口。

### 5.2 工具与 HTTP 对应关系

| 工具或触发点 | 方法和路径 | 请求与返回要点 |
| --- | --- | --- |
| `agent_memory_conclude` | `POST /v1/add` | `content`、`scope`、`tags`、`system_metadata`。返回记忆单元数组，空数组也合法 |
| `agent_memory_search` | `POST /v1/search` | `query`、`context.scope`、`top_k`、`disclosure`、`filters`。把 `items` 投影为 `results` |
| `team_memory_write` | `POST /v1/add` | `content` 为空串，正文在 `system_metadata.sources`，返回数组长度即 `written` |
| `team_memory_search` | `POST /v1/search` | 携带群体坐标头，按 `target` 生成过滤条件。主成员补查普通项目时另发不带群体头的查询。结果投影为 `hits` |
| 普通回合后同步 | `POST /v1/batch_add` | `items` 分用户和助手两项，另带公共 `scope`、`tags`、`system_metadata`。逐项检查 `outcomes[].index`、`units`、`error`、`error_type`。团队回合带 `sources` 走 `POST /v1/add` |
| 两组读文档工具 | `POST /v1/read_md_file` | `context`、`md_filename` 和可选 `line_range`（从 1 开始的闭区间），返回单元数组。无文件或范围内无完整块可返回 `[]` |
| 两组编辑、删除工具 | `POST /v1/edit_md_file`、`POST /v1/delete_md_file` | 均传 `context`、`md_filename`。编辑另传 `old_text`、`new_text`，返回新单元数组。删除另传 `old_text`、`item_id` 定位，返回被删 ID 数组 |
| 初始化与预取 | `GET /healthz`、`POST /v1/search`、`POST /v1/read_md_file`、`POST /v1/profile-summary-prefetch` | 探活检查 `status` 和 `collective_document`。画像摘要传 `{}` 取 `body`。长期摘要读 `memory_summary.md` 并传 `whole_document=true`，与普通块读取区分 |
| 宿主管理成员 | `POST /v1/init_collective_dimension`、`POST /v1/add_collective_members`、`POST /v1/remove_collective_members`、`POST /v1/list_collective_members` | 登记或添加用 `dimension`、`members`，查询用 `dimension`、`status`，返回含 `scope`、`role`、`status` 的成员数组。移除用 `dimension`、`targets`，返回整数。模型无权自行登记 |

### 5.3 脱敏请求与响应

以下业务请求对应第 4 节。HTTP 成功状态为 200。响应仅摘录相关字段，保留真实嵌套层级。`add`、普通文档读取都返回顶层数组，正文取 `segments[].content` 并用换行拼接。

**个人写入**　`POST /v1/add`。注意 `infer` 为字符串 `"true"`。

```json
{
  "content": "青松项目代号为 Q7M2",
  "scope": {"org":"org-a","space":"bot-a","user":"u1","agent":"main_agent","session":""},
  "tags": ["conclude"],
  "system_metadata": {
    "pipeline":"document_fact","infer":"true","source_app":"jiuwenswarm",
    "agent_label":"main_agent","project":"default"
  }
}
```

```json
[{
  "id": "34a8bd7b-a9ed-4eea-938e-e890fb0ad36a",
  "tier": "semantic",
  "segments": [{"content":"青松项目代号为 Q7M2"}],
  "system_metadata": {"memory_class":"long_term_memory","md_filename":"memory/default/MEMORY.md"}
}]
```

**个人检索**　`POST /v1/search`。`items[].content` 和 `score` 对应工具中的 `memory` 和 `score`。

```json
{
  "query": "青松项目",
  "context": {"scope":{"org":"org-a","space":"bot-a","user":"u1","agent":"main_agent","session":""}},
  "top_k": 10,
  "disclosure": "l2",
  "filters": {"system_metadata.memory_class":{"ne":"team_memory"},"system_metadata.project":{"eq":"default"}}
}
```

```json
{
  "items": [{"unit_id":"34a8bd7b-a9ed-4eea-938e-e890fb0ad36a","content":"青松项目代号为 Q7M2","score":0.3333333333333333}],
  "errors": []
}
```

**团队日记写入**　`POST /v1/add`。此处 `infer` 为布尔值。改用 `auto` 时设为 `true` 并移除 `record_kind`。

```json
{
  "content": "",
  "scope": {"org":"org-a","space":"bot-a","user":"u1","agent":"main_agent","session":""},
  "tags": [],
  "system_metadata": {
    "infer": false,
    "source_app": "jiuwenswarm",
    "sources": [{"id":"tool","role":"assistant","text":"云杉项目联调通过，验收代号为 S9K4"}],
    "record_kind": "daily"
  }
}
```

```json
[{
  "id": "4174040f-b217-4fa9-a8de-b424300351e5",
  "tier": "semantic",
  "segments": [{"content":"[2026-12-29] 云杉项目联调通过，验收代号为 S9K4"}],
  "system_metadata": {"collective_destination":"project","memory_class":"daily_memory","shareable":false}
}]
```

**专家检索项目**　`POST /v1/search`。`target` 由适配器转换为过滤条件。HTTP 的 `unit_id` 转为工具的 `item_id`，`is_credential` 由 `system_metadata.is_credential` 转为布尔值，缺省为 `false`。

```json
{
  "query": "云杉项目",
  "context": {"scope":{"org":"org-a","space":"bot-a","user":"u1","agent":"expert:qa","session":""}},
  "top_k": 5,
  "disclosure": "l2",
  "filters": {
    "system_metadata.collective.project": {"eq":"u1:default"},
    "system_metadata.collective_destination": {"in":["","project"]}
  }
}
```

```json
{
  "items": [{
    "unit_id": "4174040f-b217-4fa9-a8de-b424300351e5",
    "content": "[2026-12-29] 云杉项目联调通过，验收代号为 S9K4",
    "score": 0.11764705882352941,
    "system_metadata": {
      "collective_destination":"project","memory_class":"daily_memory",
      "md_filename":"memory/team_memory/projects/u1%3Adefault/daily_memory/2026-12-29.md"
    }
  }],
  "errors": []
}
```

**专家回读日记**　`POST /v1/read_md_file`。团队文档用 `context.extensions.collective_target`，普通项目文档用 `context.extensions.coords.project`。

```json
{
  "context": {
    "scope": {"org":"org-a","space":"bot-a","user":"u1","agent":"expert:qa","session":""},
    "extensions": {"collective_target":"project"}
  },
  "md_filename": "2026-12-29.md"
}
```

```json
[{"id":"4174040f-b217-4fa9-a8de-b424300351e5","segments":[{"content":"[2026-12-29] 云杉项目联调通过，验收代号为 S9K4"}],"tier":"semantic"}]
```

**个人回合后同步**　`POST /v1/batch_add`。以下为独立的一轮，逐项返回结果，不能用整批 HTTP 状态判断每项是否成功。

```json
{
  "items": [
    {"content":"请记住校验步骤","system_metadata":{"message_role":"user"}},
    {"content":"好的","system_metadata":{"message_role":"assistant"}}
  ],
  "scope": {"org":"org-a","space":"bot-a","user":"u1","agent":"main_agent","session":""},
  "tags": ["conversation"],
  "system_metadata": {"pipeline":"document_fact","infer":"true","source_app":"jiuwenswarm","agent_label":"main_agent","project":"default"}
}
```

```json
{
  "outcomes": [
    {"index":0,"units":[{"id":"517b071d-9aa0-48f8-81d9-c9fbd9f71724"}],"error":"","error_type":""},
    {"index":1,"units":[{"id":"8a8188fa-db0d-4e6a-9907-5b111b6d5e07"}],"error":"","error_type":""}
  ]
}
```

## 6. 异常处理

### 6.1 状态码和工具回执

状态码指 Agent Memory 数据接口。表中“无”表示未发出请求或客户端没有收到 HTTP 响应。按实际请求路径判断错误，以下以 `add`、`search` 为例。

| 场景 | HTTP | 工具回执示例 | 处理建议 |
| --- | --- | --- | --- |
| Provider 未初始化 | 无 | `{"success":false,"error":"provider not initialized"}` | 检查插件、会话开关、身份和装配日志 |
| 请求参数被服务拒绝 | 400，`ValidationError` | `{"success":false,"error":"/v1/add rejected: HTTP 400."}` | 检查字段类型、来源结构、`infer` 和 `record_kind` 组合 |
| 多次失败后熔断 | 无 | `{"success":false,"error":"AgentMemory temporarily unavailable (repeated failures); will retry."}` | 检查服务就绪状态，冷却后先读验证。原调用不会自动重放 |
| 连接失败或建连超时 | 无 | `{"success":false,"error":"Unable to connect to the memory service."}` | 核对地址、Service、端口、网络策略和就绪 Pod |
| 服务不可用 | 503 | `{"success":false,"error":"Memory search failed: HTTP 503."}` | 查后端健康和对应请求日志 |
| 写锁等待超时 | 400，`LockTimeoutError` | `{"success":false,"error":"Timed out waiting for the memory write lock."}` | 检查同主体并发写入，待前一写结束后回查 |
| HTTP 读请求超时 | 无 | `{"success":false,"error":"Memory search request timed out."}` | 查服务负载和检索耗时，恢复后可重查 |
| HTTP 写请求超时 | 无 | `{"success":false,"error":"Memory service request timed out; write outcome is unknown."}` | 服务可能仍在执行。先查日志、读文档和检索，避免重复写 |
| 写入失败 | 503 或 500 | `{"success":false,"error":"Memory write failed: HTTP 503."}` 或 `{"success":false,"error":"Memory write failed: HTTP 500."}` | 查存储、索引和抽取器。`auto` 使用离线模型时也可能报 503 |
| 上游模型超时 | 504，`LLMTimeoutError` | `{"success":false,"error":"Memory model request timed out."}` | 核对模型服务和超时设置。`502 LLMServiceError` 也会透出脱敏模型提示 |
| 认证失败 | 401 | `{"success":false,"error":"/v1/add rejected: HTTP 401."}` | 核对网关 Secret 及四个身份头，勿打印密钥 |
| 权限不足或受管写入被关闭 | 403 | `{"success":false,"error":"/v1/add rejected: HTTP 403."}` 或 `{"success":false,"error":"/v1/search rejected: HTTP 403."}` | 按服务端响应体的 `error` 排查。`PermissionDeniedError` 查 Scope、坐标和名册，`MODEL_DISABLED`（异常类 `ModelDisabled`）查模型启用状态，`AUTO_EXTRACTION_DISABLED`（异常类 `AutoExtractionDisabled`）查 `auto_extract` 配置 |
| 无可见命中 | 200 | `{"success":true,"results":[],"count":0}` 或 `{"success":true,"hits":[],"count":0}` | 核对身份、可见性、项目键、查询词和索引。服务可能过滤无权读取的条目 |

服务错误体示例取自离线 `auto` 写入。工具不会原样转发整个错误体。

```json
{"error":"BackendError","message":"service temporarily unavailable","retryable":true,"request_id":"d5e9b0bc5cfb4ce98fb12b0bbd607d02"}
```

### 6.2 聊天 HTTP 或 SSE 成功后如何验收

1. **确认执行**　查看该轮工具调用事件、工具结果或 AgentServer 日志中的 `handle_tool_call CALLED tool=`。只有回答文本、HTTP 200 或 SSE 正常结束，都无法证明工具被调用。也可能只发生了预取或后台同步。
2. **确认结果**　解析同次工具回执，先看 `success`、`error`，再看 `written`、`status` 或命中正文。检索时还应检查 `/v1/search` 原始响应中的 `errors` 数组。适配器只转换 `items`，即使有命中也可能存在部分召回失败。
3. **确认持久化**　用响应头 `X-Request-ID` 或错误体 `request_id` 关联服务访问日志中的 `route`、`status`、`request_id`。群体写入可查 `Collective add` 的 `written`、`deduplicated`。个人写入的 `agent_memory_conclude stored=` 日志也可能对应空数组。按第 4 节回读并跨任务验证，不在排障记录里复制敏感请求头或记忆正文。

字段和错误语义可对照 [Work 工具](https://gitcode.com/openJiuwen/agent-memory/blob/5c44535e1bae25a3882745fb27b941d98440f7fe/jiuwen_memory_adapter/jiuwenswarm/work_memory.py)、[Team 工具](https://gitcode.com/openJiuwen/agent-memory/blob/5c44535e1bae25a3882745fb27b941d98440f7fe/jiuwen_memory_adapter/jiuwenswarm/team_memory.py)、[HTTP 客户端](https://gitcode.com/openJiuwen/agent-memory/blob/5c44535e1bae25a3882745fb27b941d98440f7fe/jiuwen_memory_adapter/jiuwenswarm/agent_memory_provider.py)、[检索结果转换](https://gitcode.com/openJiuwen/agent-memory/blob/5c44535e1bae25a3882745fb27b941d98440f7fe/jiuwen_memory_adapter/jiuwenswarm/scene_read.py) 和 [HTTP 集成测试](https://gitcode.com/openJiuwen/agent-memory/blob/5c44535e1bae25a3882745fb27b941d98440f7fe/tests/integration/jiuwen_memory_adapter/test_agent_memory_provider_http.py)。
