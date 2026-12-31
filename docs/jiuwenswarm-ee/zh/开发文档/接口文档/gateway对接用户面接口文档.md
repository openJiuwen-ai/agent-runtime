# Gateway 对接用户面接口文档

> **目标**：描述企业版浏览器对接 Gateway 的 HTTP/SSE 接口。
>
> **读者**：企业版前端、网关维护者。管理面配置下发见 [Gateway 对接管理面接口文档](./gateway对接管理面接口文档.md)。同目录《用户面接口文档》是另一份文件，本文不覆盖、不替换它。

---

## 目录与覆盖范围

**本文档覆盖**：企业版 WebChannel 上、浏览器经反代访问的 HTTP/SSE。默认端口 `WEB_PORT`（缺省 **19000**）。业务路径在 `/api/v1`，企业文件在 `/file-api`。一条 HTTP 请求在网关内还原成 Web RPC 方法，与 WebSocket 共用 `invoke.py` 的 `dispatch_web_request`。

**明确不在范围内**：

- 管理面 Config Receiver（`/api/v1/model-templates` 等，`{code,message,data}` 信封，调用方是 Manager）。
- 个人版接口与行为差异（分享 `/share-api/*`、华为账号 `/api/v1/auth/*`、A2A、WebSocket `/ws`，以及个人版定时任务身份可空、非 cron 会话直播 404）。Link mTLS 为 enforce 时，该监听关闭 WebSocket。正文只写企业版行为。
- 写保护会直接拒绝的配置写入：`config.set` / `save_all`、`models.*` 写方法、`a2a.*`、`agents.` / `teams.` / `extensions.` / `plugins.` / `mcp.server.` 前缀、白名单之外的 `skills.*`。拒绝文案为 `FORBIDDEN`「企业版配置由管理面统一下发」。
- 飞书、企微、钉钉通道长连接。

**章节导览**：

1. 总体架构
2. HTTP 传输
3. 通用契约（含 §3.3 业务失败形态）
4. 对话
5. 团队
6. 会话与附件
7. 项目
8. 定时任务
9. 企业文件
10. 配置、模型与语言
11. 技能
12. 专家包与专家团
13. 连接器
14. 工作区
15. A4P 授权
16. 相关文档

每条接口按管理面文档的条目来写：接口名称、请求方法、请求路径、请求参数、返回参数。`GET` 的业务字段在 Query，其余在 JSON Body。路径里的 `{session_id}` 等占位符不再重复放进 Body。成功时一元 JSON 的 `data` 就是下面的返回参数。

---

## 1. 总体架构

### 1.1 进程与端口

| 服务 | 入口 | 默认监听 | 说明 |
| --- | --- | --- | --- |
| WebChannel | `agent_gateway` Web 宿主 | `WEB_PORT`，缺省 `19000` | 企业版浏览器入口。HTTP/SSE 与 Config Receiver 挂在同一个 FastAPI |
| Config Receiver | `register_manager_config_routes` | 同一端口 | 只给 Manager。见管理面 Gateway 文档 |
| AgentServer | Gateway 南向 | 集群内 | 业务执行。Gateway 经 E2A 转发，浏览器不直连 |

企业平面在该宿主上挂用户 HTTP 和企业文件路由，并追加专家包、专家团。不挂 A2A ingress。

### 1.2 与管理面文档的边界

| 维度 | 本文 | Gateway 对接管理面接口文档 |
| --- | --- | --- |
| 调用方 | 浏览器，经反代按实例选上游 | Manager `gateway_request` |
| 探活 | `GET /api/v1/health` | `GET /api/health` |
| 成功 JSON | `request_id` / `ok` / `data` | `code` / `message` / `data` |
| Link 角色 | 管理面路径以外按 `web-server` | 配置下发路径按 `manager` |

Link mTLS 为 enforce 时，该监听要求客户端证书，并设置 `web_listener_ws_enabled = false`。未强制时 `/ws` 仍在，不在本文展开。

### 1.3 请求如何进入业务

1. HTTP 路由按路径还原 Web RPC 方法名（核心路由在 `web_http_routes.py`，其余在 `http_routes/mapped.py`）。
2. `dispatch_web_request` 先做企业技能上传校验，再做写保护。
3. 通过后与 WebSocket 同一条管道：本地 handler 或转发 AgentServer。
4. 一元调用把返回帧包成 HTTP JSON。`chat.send` 与 `Accept: text/event-stream` 的 `history.get` 改为 SSE。

企业版归一化仍作用于转发前的消息：无 `query` 时把 `content` 复制为 `query`；`chat.send` / `history.get` 按流式处理。`chat.resume` 会被改写成 `chat.interrupt`，企业 HTTP 客户端不调用 `chat.resume`，本文不登记。

---

## 2. HTTP 传输

### 2.1 一元 JSON

```json
{
 "request_id": "…",
 "ok": true,
 "data": {},
 "metadata": { "rpc_method": "chat.send", "transport": "web-http" }
}
```

失败时 `ok` 为 `false`。业务结果在 `data`，不在信封外层。

```json
{
  "request_id": "…",
  "ok": false,
  "error": { "code": "BAD_REQUEST", "message": "…", "details": {} }
}
```

响应头有 `X-Request-Id`；走 RPC 的接口还有 `X-Web-RPC-Method`。创建会话成功时 HTTP **201**，其余一元接口成功为 **200**。

### 2.2 SSE

`POST /api/v1/chat/completions` 在 `Accept: text/event-stream` 或 Body `enable_streaming=true`（默认 true，企业客户端固定传 true）时返回 `text/event-stream`。

```text
id: <request_id>
event: web.response
data: { ... }

id: <request_id>
event: <rpc event 名，缺省 message>
data: { ... }
```

- 受理帧事件名是 `web.response`；失败是 `chat.error`。
- 保活行是 `: keepalive`。
- `data` 是事件 payload，不再包一层 `{request_id, ok}`。

`GET /api/v1/sessions/{session_id}/history` 仅当 `Accept` 含 `text/event-stream` 时走 SSE，否则一元 JSON。

### 2.3 身份与参数位置

| 来源 | 规则 |
| --- | --- |
| 路径 | `{session_id}`、`{id}`、`{name}`、`{project_id}`、`{team_name}` 写入对应 RPC 字段 |
| Query | 仅映射表声明的键。`true`/`false`/`yes`/`no` 转布尔；纯数字转整数。`1`/`0` 仍是整数 |
| Body | 非 GET 的其余字段，即 RPC `params` |
| 请求头 | 见下表「企业路由身份」 |

部分历史接口同时返回 camelCase 与 snake_case（例如 `session.create` 的 `sessionId` 与 `session_id`），语义相同，前端按需要择一使用。

**企业路由身份**（`/api/v1` 与本文所列 RPC）：

| 请求头 | 说明 |
| --- | --- |
| `X-Group-Id` | 组织 / 群组，必填（由反代或 BFF 注入） |
| `X-Bot-Id` | 当前选中的机器人，必填 |
| `X-User-Id` | 当前用户，必填 |
| `X-Gateway-Id` | 可选 |
| `X-Session-Id` | 可选；建议复用浏览器会话，少占临时 `webhttp_*` |

在信任上游身份头的企业部署下（默认：`GATEWAY_WEB_HTTP_TRUST_CLIENT_HEADERS` 未关且 `gateway.edition = enterprise`），网关把上述头解析进 `metadata.routing` 与 `Message.user_id`，作为 **workspace / Skill / 定时任务等租户隔离的权威来源**。**不要用 Query 或 Body 里的 `group_id` / `bot_id` / `user_id` 去覆盖或切换租户**；与 Header 冲突时以 Header 为准（与 `skills.list` 等实测一致）。

个别接口的 HTTP 映射允许把 `group_id` 等写进 Query 或 Body（例如部分技能源、定时任务），这些字段进入 RPC `params` 时 **不会改写** 已由 Header 固定的 `metadata.routing`；前端仍应只依赖 `X-*` 头表达「当前登录用户 + 选中机器人」。

**例外**：

- **`/file-api/*`**：不走 `§2.1` 信封；`group_id` / `bot_id` / `user_id` 可取请求头，Query 同名键仅在对应头缺失时参与归一，仍不得用 Query 冒充他人身份。
- **`cron.job.*`**：除请求头外，网关还会在 Body/Query 校验三元组齐全；属主不一致时 `NOT_FOUND` 或空列表，不泄露存在性。

企业版定时任务要求 `group_id`、`bot_id`、`user_id` 齐全；缺一返回 `BAD_REQUEST`，不用空列表掩盖。

---

## 3. 通用契约

### 3.1 错误码

错误码在 HTTP 体的 `error.code`。状态码由网关映射。

| code | HTTP | 语义 |
| --- | --- | --- |
| `BAD_REQUEST` | 400 | 参数不合法、必填缺失 |
| `UNAUTHORIZED` | 401 | 未认证 |
| `FORBIDDEN` | 403 | 无权限，或企业写保护拒绝 |
| `NOT_FOUND` | 404 | 资源不存在。越权访问他人任务也常返回此码，不泄露存在性 |
| `CONFLICT` | 409 | 状态冲突 |
| `TIMEOUT` | 504 | 等待超时 |
| `SERVICE_UNAVAILABLE` | 503 | AgentServer 或本地依赖不可用 |
| `INTERNAL_ERROR` | 500 | 未捕获异常 |

### 3.2 企业写保护

`is_enterprise_write_forbidden`（`agent_gateway/channel_manager/web/invoke.py`）在进入 handler 之前执行。命中则 HTTP 403，`error.code` 为 `FORBIDDEN`，message 为「企业版配置由管理面统一下发」。

放行且本文登记的技能写操作只有白名单内的卸载、启停、本地导入、上传、源安装、更新。`config.get` 与 `models.list` 只读放行。

### 3.3 业务失败与 HTTP 状态

除 `§3.1` 的网关错误外，部分 RPC 在 **HTTP 200** 且 `ok: true` 时仍表示业务未成功：

| 模式 | 典型场景 | 判定方式 |
| --- | --- | --- |
| 信封 `ok: false` | 参数错误、资源不存在 | `error.code` |
| `data.success: false` | 技能源安装/搜索/更新 | HTTP 200，读 `success` 与 `error_code` |
| `data.type` 为失败态 | MCP `connect_failed`、`show_failed` | HTTP 200，读 `type` 与 `code` |
| 非 RPC 文件 API | `file-api/upload-obs` | 响应体顶层 `ok: false` 与 `error`，不一定走 `§2.1` 信封 |

技能、MCP、部分专家包操作以各节返回表为准，不要只用 HTTP 状态码判断成败。

**批量 `results[]` 元素**（会话归档/恢复、项目批量操作等多处复用）：

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `session_id` | string | 是 | 目标会话 |
| `ok` | bool | 是 | 该条是否成功 |
| `error` | string | 否 | 失败说明 |
| `code` | string | 否 | 失败码 |

---

## 4. 对话

### 4.1 探活

- **接口名称**：探活
- **请求方法**：`GET`
- **请求路径**：`/api/v1/health`
- **请求参数**：无
- **返回参数**：不经 RPC。

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `status` | string | 是 | 位于 `data.status`，固定 `ready` |

#### Agent 连接状态

- **接口名称**：Agent 连接状态（`connection.status`）
- **请求方法**：`GET`
- **请求路径**：`/api/v1/connection/status`
- **请求参数**：无
- **说明**：走 `§2.1` RPC 信封。与 `/health` 不同：本接口反映南向 Runtime/AgentServer 是否可执行，而不只是网关进程存活。

- **返回参数**：

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `agent_ready` | bool | 是 | Runtime 是否可执行。应以此为准，不要用单纯的传输连通冒充可执行 |
| `protocol_version` | string | 是 | 固定 `1.0` |
| `server_ready` | bool | 否 | 托管 Runtime 时可能出现 |
| `runtime_ready` | bool | 否 | 托管 Runtime 时可能出现 |
| `runtime_state` | string | 否 | 托管 Runtime 时可能出现 |
| `recovery_state` | string | 否 | 托管 Runtime 恢复状态 |

#### 订阅会话事件

- **接口名称**：订阅会话事件
- **请求方法**：`GET`
- **请求路径**：`/api/v1/sessions/{session_id}/live`
- **请求参数**：无（`session_id` 在路径中）
- **返回参数**：`text/event-stream`
- **说明**：用于定时任务结果和团队页。

#### 订阅定时任务运行

- **接口名称**：订阅定时任务运行
- **请求方法**：`GET`
- **请求路径**：`/api/v1/cron/runs/live`
- **请求参数**：无
- **返回参数**：`text/event-stream`
- **说明**：按当前身份订阅定时任务运行通知。

企业客户端发消息走 `POST /api/v1/chat/completions`，答题走 `POST /api/v1/chat/{session_id}/actions/answer`。同进程上还挂着 `POST /api/v1/chat/send` 与 `…/actions/user_answer`，企业前端不调用。

SSE 的 `event` 是事件名，`data` 是事件内容，不再包 `{request_id, ok}`。企业前端会遇到的事件：

| event | 含义 |
| --- | --- |
| `web.response` | 已受理。`accepted: true` 只表示网关收下了请求 |
| `chat.delta` | 本轮增量输出 |
| `chat.final` | 本轮结束 |
| `chat.error` | 流中途失败，含 `code` |
| `chat.ask_user_question` | 需要用户作答，带 `request_id` |
| `chat.interrupt_result` | 中断、暂停、恢复或补充的结果 |
| `chat.processing_status` | `is_processing` 表示该会话是否仍在执行 |

### 4.2 发送消息

- **接口名称**：发送消息（`chat.send`）
- **请求方法**：`POST`
- **请求路径**：`/api/v1/chat/completions`

企业客户端 Body 必须包含 `session_id` 和 `query`，并设 `enable_streaming: true`。

发送一条用户消息，启动一轮 agent 执行。**网关只回受理 ack，全部对话内容经事件流推送**。

- **请求参数**（Body）：

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `query` | string 或 object | 是 | HTTP 入口必填。字符串是消息正文；对象用于结构化入站（如 A2UI）。支持 `@文件名` 引用（网关内联文件内容，有大小上限）与 `@agent-xxx` 智能体提及（网关注入 system-reminder 提示） |
| `content` | string 或 object | 否 | 与 `query` 同义。仅当 Body 没有 `query` 时，转发前复制为 `query`。本 HTTP 模型要求带 `query`，只传 `content` 会在校验层被拒绝 |
| `session_id` | string | 是 | 已有会话 id（先 `POST /sessions`）。事件按这个 id 投递 |
| `enable_streaming` | bool | 否 | 缺省 `true`。企业客户端应传 `true`；为 `true` 或 `Accept` 含 `text/event-stream` 时响应为 SSE |
| `mode` | string | 否 | 不传默认 `"agent"`（归一为 `agent.work.normal`）；非 string 拒绝；未知串兜底 `agent.work.normal`；`team` 前缀的未知值拒绝（`UNKNOWN_TEAM_MODE`）。会话模式，决定单 agent / 集群执行路径与路由维度 |
| `files` | list[dict] \| dict | 否 | 缺省无附件（不触发外链导入）；项结构见下方「files 项」；带外链的项触发网关 E2A `file.import_url`。文件附件，**两种形态**：直接发送时为 list（项结构见下）；`media.persist` 落盘后回传 chat.send 时为 dict（`{uploaded_images: [...]}` 等）。外链由 **AgentServer** 下载落盘（Gateway 不接触内容），导入失败保留原值由下游报可重试错误 |
| `attachments` | list[dict] | 否 | 缺省不处理（正文 `@引用` 才生效）；项结构见下方「attachments 项」。结构化附件。网关把每项解析为 `@"<path>"` 前缀并入正文，并从正文中剥离对应的 `@` 提及；优先级高于正文的 `@` 引用（两者同时存在时只处理 attachments） |
| `model_name` | string | 否 | 缺省沿用会话模型选择（`session.selection.set` 持久值），无则用配置默认模型。本轮使用的模型（透传 AgentServer 解析）；与 `session.selection.set` 持久化的选择互补，单轮生效 |
| `input_mode` / `runtime_mode` | string | 否 | 缺省按普通发送（会先取消同 session 在途流）；枚举 `steer` / `follow_up`（大小写不敏感）；两者同传必须一致（否则 `BAD_REQUEST`）；语义见下方「input_mode 详解」。会话内补充输入（不新开一轮、不取消在途流） |
| `attach_goal` | bool | 否 | 默认 false。企业 Web 不传。为 true 时只订阅 Goal 输出，不把 query 写入对话 |
| `source` | string | 否 | 缺省无来源标记（普通消息，会取消在途流）；枚举见下方「source 枚举」。消息来源标记，影响是否取消在途流与路由行为 |
| `request_id` | string | source 为中断恢复型时必填 | 中断恢复型 chat.send 的载荷：对应所答问题的关联 id |
| `answers` | list[dict] | source 为中断恢复型时必填 | 答案数组，项结构同「回答提问」的 answers 项 |
| `is_supplement` | bool | 否 | 网关在「补充」时自己合成，客户端不传 |
| `cwd` | string | 否 | 缺省由服务端按会话工作区/全局默认解析。工作目录，供附件路径解析与 agent 环境 |
| `trusted_dirs` | list[string] | 否 | 缺省为空列表。可信目录列表 |
| `work_mode` / `project_dir` / `project_id` | string | 否 | 缺省不携带；session 已存在时忽略；会话与项目的绑定校验发生在 `session.create`（§6.2）。环境参数（`work_mode` 枚举 `work` / `code`） |

**files 项**（两种形态）：

```jsonc
// 形态一：外链（网关转发 AgentServer 下载落盘，成功后原位替换为形态二）
{ "url": "https://example.com/report.pdf" } // 或 "uri"
// 形态二：已落盘（media.persist / document.persist / file.import_url 的产物）
{ "path": "/abs/or/rel/path.pdf", "name": "report.pdf", "mime_type": "application/pdf" }
```

- 仅当列表中**存在**带 `url`/`uri` 的项才触发导入请求；纯本地 `path` 项原样透传。
- 导入结果按原 `files` 顺序合并；单用户共享目录部署用覆盖命名，AgentOS 多用户部署用防冲突命名（`overwrite` 语义不同）。
- AgentServer 不可达或导入失败时**保留原样**，由后续 chat 链路返回可重试错误——不阻断整条消息。

**attachments 项**：

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `path` | string | 是 | 文件引用路径（相对 `cwd` 解析）；strip 后为空的项被丢弃 |
| `type` | string | 否 | `"file"`。附件类型标记 |
| `filename` | string | 否 | 取 `path` 文件名。展示名 |

按解析后的 path 去重。

**input_mode**：

| 值 | 语义 | 约束 |
|----|------|------|
| `steer` | **转向**：把文本注入正在运行轮次的转向队列，实时影响当前执行，不新开轮 | 接受非空文本，**另可带已上传图片引用**（`media_items`，png/jpeg/webp/gif，引用式无内联数据；有图片引用时允许空文本，其余附件仍拒绝）；可带 `expected_execution_id` 精确锚定目标执行，该 id 对应的执行已结束/已变更时拒绝（`SESSION_INPUT_TARGET_CHANGED` 语义）；跨会话输入未获准入时 `SESSION_INPUT_QUEUE_REQUIRED` |
| `follow_up` | **补充**：挂在当前轮之后作为后续输入，同样不取消在途流 | 不支持 `expected_execution_id` |
| （未传/未知值） | 按普通 chat.send 处理（会先取消同 session 在途流） | — |

**source 枚举**：

| 值 | 语义 | 是否取消在途流 |
|----|------|--------------|
| `proactive_recommendation` | 主动推荐推送产生的消息 | 否 |
| `ask_user_interrupt` | 回答 `chat.ask_user_question` 的中断恢复（+`request_id`+`answers`） | 否 |
| `confirm_interrupt` | 回答确认类中断（含计划审批，见「回答提问」） | 否 |
| `permission_interrupt` | 回答工具权限确认中断 | 否 |
| `evolution_interrupt` | 回答技能演进审批中断 | 否 |
| `client_tool_interrupt` | 回答 `chat.client_tool_request`（客户端本地工具执行结果）的中断恢复（+`answers`，无需 `request_id`） | 否 |

**会话配置与装备参数**（均可选）：

| 参数 | 类型 | 缺省行为 | 说明 |
|------|------|---------|------|
| `skills` | list[string] | 缺省不携带 | 用户选中的 skill 名（如 `/doc` `/review` 或 UI 选择器）；单 Agent 作为 prompt 提示，普通 Team 同时更新 Team 级 Skill 可见性，专家团不允许额外选择 |
| `agent_template_name` | string | 缺省保持当前专家 | 会话期望专家名：非空 load/切换，`""` 卸载当前专家 |
| `agent_group_name` | string | 缺省不携带 | 首次 Team 构建时选择的专家团包；**会话建立后不可切换**；与非空 `skills` 互斥（含从 metadata 继承的场景） |
| `plugin_names` | list[string] | 缺省保持 | 期望插件包名**全集**：差量同步，`[]` 卸载全部插件 |
| `enable_swarmflow` | bool | 缺省沿用会话持久值，首次回退 team 配置 | team 模式 SwarmFlow 编排开关；true 激活编排循环。**与 plan 模式无后端互斥校验，仅前端互斥** |
| `swarmflow_budget` | int | 缺省用服务端默认预算 | 编排轮次上限；仅 `enable_swarmflow=true` 时有意义 |
| `swarmflow_worktree` | bool | 缺省保持会话持久值，首次回退 team 配置 | 会话级 worktree 隔离开关；true 时团队配备 worktree manager |
| `team_dispatch_mode` | `"autonomous"` \| `"scheduled"` | 缺省沿用会话持久值，首次回退 team 配置 | 派发模式；**仅会话首请求能改** |
| `team_bootstrap_mode` | `"leader"` \| `"framework"` | 缺省沿用会话持久值 | 团队引导方式；仅 dispatch=scheduled 时合法 |
| `target_team_id` | string | 缺省不携带 | 用户消息明确指定的 Team；Owner 走常规路径，组织 Expert 走定向执行 |
| `workspace_dir` | string | 缺省不携带（回落 `cwd`/全局默认） | 工作空间目录；服务端会尝试创建该目录并同时约束 cwd 与沙箱 |

- **返回参数**（SSE 受理帧的 `data`）：`accepted: true` 只表示已受理，成败看后续 `chat.final`、`chat.error` 或 `chat.interrupt_result`。

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `accepted` | bool | 是 | 固定 `true`，只表示已受理 |
| `session_id` | string | 是 | 本轮会话 id |
- **说明**：普通发送会先取消该会话的在途输出。`steer`、`follow_up`、`attach_goal`、中断恢复和主动推荐不取消。网关先推 `chat.processing_status`（`is_processing: true`）。
- **请求示例**：

```json
{
  "session_id": "sess_001",
  "query": "总结这份周报",
  "enable_streaming": true
}
```

- **常见错误**：参数不合法为 `BAD_REQUEST`。未知 team 模式在事件里返回 `UNKNOWN_TEAM_MODE`。流启动失败时一元响应 `ok: false`。

### 4.3 中断当前轮次

- **接口名称**：中断当前轮次（`chat.interrupt`）
- **请求方法**：`POST`
- **请求路径**：`/api/v1/chat/{session_id}/actions/interrupt`

中断、暂停、恢复或补充当前轮次。

- **请求参数**（Body）：

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `session_id` | string | 是 | — |
| `intent` | string | 否（默认 `"cancel"`） | 枚举：`cancel` / `pause` / `resume` / `supplement` |
| `new_input` | string | supplement 用（缺省空串） | 非空时走"切换任务"语义 |
| `attachments` | list[dict] | 否（缺省无附件） | supplement 附件（结构同 chat.send 的 attachments 项） |
| `mode` | string | 否（缺省回退该会话已注册的模式；无会话状态时信封不带此键，由 AgentServer 自行定位） | 会话模式；AgentServer 据此定位正确的 adapter/runtime。team 会话正常流程下可省（网关从会话状态自动回填 team），**重连后立即 interrupt 的场景建议显式携带** |
| `team` | bool | 否（缺省 false） | team 模式提示标志；与 `mode` 为 team 变体二选一即可（`is_team_params` 任一为真即入 team 语境） |
| `work_mode` | string | 否 | `work` 或 `code`。只在按会话找不到运行实例时参与定位 |
| `project_dir` | string | 否 | 绝对路径。只在按会话找不到运行实例时，和 `work_mode` 一起用来定位 |
| `trusted_dirs` | list[string] | 否（缺省空列表——不附加可信目录，工具文件访问范围不受额外授权） | 可信目录列表（非字符串项被服务端丢弃） |

`mode`、`team`、`work_mode`、`project_dir`、`trusted_dirs` 只用来定位要停的运行实例，不改变中断语义。按会话找不到时也成功。

- **返回参数**：

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `accepted` | bool | 是 | 固定 `true` |
| `session_id` | string | 是 | 被中断的会话 |
| `intent` | string | 否 | 实际执行的 `cancel` / `pause` / `resume` / `supplement` |

- **说明**：
  - `cancel`（默认）：停掉该会话正在跑的输出和工具，然后推 `chat.interrupt_result`，并把 `chat.processing_status` 设为 `is_processing: false`。没有在跑的任务时也成功，文案为「当前会话任务已终止」。
  - `pause` / `resume`：在检查点暂停或恢复，不取消当前输出。结果事件里带 `intent`、`success`、`message`。
  - `supplement`：先结束旧的一轮，再用 `new_input` 开一轮新的发送。演进审批还没结束时会排队。
  - 流式输出、工具执行和模型生成都可以取消。暂停只在检查点生效。

### 4.4 回答提问

- **接口名称**：回答提问（`chat.user_answer`）
- **请求方法**：`POST`
- **请求路径**：`/api/v1/chat/{session_id}/actions/answer`

- **请求参数**（Query）：

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `wait_for_result` | bool | 否 | 缺省 `false`。为 `true` 时等到终态再返回，见返回参数中的 `resolved` |

- **请求参数**（Body）：回答 `chat.ask_user_question`。

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `session_id` | string | 是 | 目标会话 |
| `request_id` | string | 是 | 所答问题的关联 id，即 `chat.ask_user_question` payload 的 `request_id`；AgentServer 按其前缀分派（`symphony_experience_*` 经验安装、`team_skill_evolve_*`/`skill_evolve_*`/`evolve_simplify_*` 技能演进审批、`call_*` 工具确认等） |
| `answers` | list[dict] | 是 | 答案数组，项结构见下表；与问题按 `question` 文本或顺序对应 |
| `evolution_meta` | dict | 否（缺省不携带） | 演进审批元数据（下发问题时的 `evolutionMeta` 原样回传）。缺省时服务端取空 dict，分派仍靠 `request_id` 前缀完成，但 `event_kind` 等上下文退化为启发式判定——功能不中断，精度降级 |
| `plan_approval_kind` | string | 否（缺省不携带——team plan 结构校验分支不触发（校验以键存在性为条件），答案按 `request_id` 正常分派） | 计划审批类型（下发问题的 `planApprovalKind` 回传） |
| `plan_content` / `plan_language` | string | 否 | 不传则不做计划结构校验。`plan_language` 为 `cn` 或 `en` |

**answers 项**：

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `question` | string | ask_user_interrupt 场景必填 | 所答问题的**原始文本**（后端据此把答案归属到对应问题）；其余场景可省 |
| `selected_options` | list[string] | 是 | 选中的选项 `label` 列表（多选时多项） |
| `custom_input` | string | 否 | 自定义补充输入（自由文本作答）；缺省空串——无补充文本，拒绝类反馈退化为默认文案 |
| `card_id` | string | 否 | 卡片 id（多卡片场景定位）；缺省不携带——答案按 `request_id` 归属问题（permission 场景多卡片时才需卡片定位） |

- **返回参数**：默认先回受理。Query `wait_for_result=true` 时等到终态再返回，`resolved: false` 也是终态。超时为 `TIMEOUT`（HTTP 504），不表示业务已取消。

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `accepted` | bool | 是 | 固定 `true` |
| `session_id` | string | 是 | 目标会话 |
| `request_id` | string | 否 | 所答问题的关联 id |
| `resolved` | bool | 否 | 仅 `wait_for_result=true` 时出现 |

### 4.5 回答工作流提问

- **接口名称**：回答工作流提问（`chat.swarmflow_reply`）
- **请求方法**：`POST`
- **请求路径**：`/api/v1/chat/{session_id}/actions/swarmflow-reply`

回答工作流里的人工节点（`chat.ask_user_question` 且 `source` 为 `swarmflow_human`）。网关本地空壳受理（回 `accepted: true`），转发给 AgentServer 投递到该 run 的 reply topic，不取消当前输出。

下发问题（`chat.ask_user_question`，`source` 为 `swarmflow_human`）的 payload：

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `request_id` | string | 是 | 固定格式 `swarmflow:{run_id}:{correlation_id}` |
| `source` | string | 是 | 固定 `swarmflow_human` |
| `questions` | array | 是 | 单题：`question` 为人工节点提示语（空时用占位文案），`header` 为 `{agent_name} · {phase_name}`，`options` 为空、不可多选 |
| `swarmflow_meta` | object | 是 | 回答时按其取 `run_id` / `correlation_id`。含 `run_id`、`correlation_id`、`agent_id`、`agent_name`、`executor`（执行成员名，无团队上下文为 null）、`workflow_name` |

- **请求参数**（Body）：

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `session_id` | string | 是 | 目标会话 |
| `correlation_id` | string | 是 | 人机回合关联 id，取下发问题的 `swarmflow_meta.correlation_id` |
| `answer` | string | 与 skip 二选一 | 人的回复正文，非空 |
| `skip` | bool | 与 answer 二选一 | 缺省不携带。`true` 表示跳过该人工轮（用户点了弹窗的跳过/取消）；此时 `answer` 可省 |
| `run_id` | string | 否 | 工作流 run，取下发问题的 `swarmflow_meta.run_id`；影响投递目标 `swarmflow:<run_id>:<corr>`（缺省 `swarmflow:<corr>`） |

- **返回参数**：

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `accepted` | bool | 是 | 固定 `true`，只表示网关已受理；投递成败看后续事件 |
| `session_id` | string | 是 | 目标会话 |

- **常见错误**：`session_id`、`correlation_id` 缺失，或 `answer` 与 `skip` 均缺省时失败（`missing session_id/correlation_id/answer`）。不取消当前输出。

### 4.6 SwarmFlow 运行控制

控制团队会话中正在运行的 SwarmFlow（动态工作流）run：详情面板任务进度条上的暂停 / 恢复 / 停止。三个接口共用一套入参与返回契约，仅动作不同。团队休眠（无运行实例承接 run）时前端将按钮置灰，正常流程不会调到这里。

#### 暂停 / 恢复 / 停止运行

- **接口名称**：暂停 SwarmFlow 运行（`swarmflow.pause`）、恢复（`swarmflow.resume`）、停止（`swarmflow.stop`）
- **请求方法**：`POST`
- **请求路径**：
  - `/api/v1/sessions/{session_id}/swarmflow/actions/pause`
  - `/api/v1/sessions/{session_id}/swarmflow/actions/resume`
  - `/api/v1/sessions/{session_id}/swarmflow/actions/stop`

- **请求参数**（Body）：

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `run_id` | string | 是 | 工作流 run id（即 `team.task` 事件携带的 `workflow_run_id`）。字符串、非空、≤256、无首尾空白、无控制字符 |
| `workflow_run_id` | string | 否 | `run_id` 的别名。两者同传时必须相等，否则拒绝 |

`run_id` 在**网关转发前**校验（与 WS 入口共用同一份校验器）：缺失、非字符串、带首尾空白或控制字符、超长、两别名不一致均返回 `BAD_REQUEST`（HTTP 400），不透传 AgentServer。路径 `session_id` 不进 Body（南向腿写入 `X-Session-Id` 头）。

- **返回参数**：成功 HTTP 200。

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `run_id` | string | 是 | 被控制的 run |
| `status` | string | 是 | `paused` / `resumed` / `stopped`，对应三个动作 |

- **常见错误**（信封 `ok:false`，按 §3.3 判定，`error.details` 可能带权威 `status`）：

| 场景 | `error.message` |
| --- | --- |
| 团队休眠，无运行实例承接 | 团队不可用的本地化文案（随用户语言） |
| run 未找到（无任何状态记录） | `workflow run not found` |
| 点的是已终态的陈旧卡片 | `workflow already {status}`，`details.status` 为权威终态 |
| 进程重启后控制句柄丢失 | `workflow is {status} but no live control handle`，`details.status` 来自状态快照 |

`stop` 对处于 `paused` 的 run 由服务端合成终态并触发树刷新（已解栈的暂停 run 不会再收到引擎回发的停止事件）；对活跃 run 由引擎事件路径正常收敛。工作流的阶段 / 成员进度不单独设接口，经会话 live 流（§4.1 `sessions/{session_id}/live`）以 `team.task` / `team.member` 事件推送，任务携带 `workflow_run_id`，树视图据此渲染。

### 4.7 获取对话历史

- **接口名称**：获取对话历史（`history.get`）
- **请求方法**：`GET`
- **请求路径**：`/api/v1/sessions/{session_id}/history`

- **请求参数**（Query）：路径 `session_id` 必填。不带 `cursor` 和 `limit` 时走页码协议；二者出现其一时走游标协议。

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `page_idx` | int | 否 | 页码协议使用。缺省 `1`，必须 ≥ 1 |
| `cursor` | string | 否 | 游标协议使用。空白视为首页 `null`。不是整数，也不是 `offset` 的别名 |
| `limit` | int | 否 | 游标协议使用。缺省 `50`，合法范围 **1–50**。Query 不是整数时网关先回落 `50`。只传 `limit`、不传 `page_idx` 时也走游标协议 |
| `subagent_id` | string | 否 | 仅游标协议转发。子代理历史 |

- **返回参数**（一元 JSON）：网关把 `history.message` 事件收成 `messages`。找不到历史为 HTTP 404，`error.code` 为 `NOT_FOUND`。`Accept` 含 `text/event-stream` 时改为 SSE，事件体另带 `next_cursor`、`has_more`。

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `session_id` | string | 是 | 路径中的会话 id |
| `messages` | array | 是 | 本页历史消息，元素为 wire 消息对象（与 SSE `history.message` 的 payload 一致）；常见含 `role`、`content` 等，随消息类型变化 |
| `total_pages` | int | 否 | 页码协议的总页数；游标协议可能为空 |
| `page_idx` | int | 是 | 当前页码 |

---

## 5. 团队

### 5.1 列出团队

- **接口名称**：列出团队（`team.list`）
- **请求方法**：`GET`
- **请求路径**：`/api/v1/teams`

- **请求参数**（Query）：

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `session_id` | string | 软必填 | 缺省回退请求 envelope 的 session_id；两者皆空 → 返回空列表**不报错**。关联会话 |
- **返回参数**：异常时降级为空列表，仍 `ok=true`。

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `session_id` | string | 是 | 关联会话 |
| `teams` | array | 是 | 团队卡片，元素见下表。异常时为 `[]` |
| `default_team_id` | string | 否 | 默认团队 |

`teams` 元素：

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `team_id` | string | 是 | 团队 id |
| `team_name` | string | 是 | 团队名 |
| `display_name` | string | 是 | 展示名 |
| `state` | string | 是 | `running`、`pending` 或 `configured` |
| `leader_id` | string | 否 | 领队 id |
| `organization_id` | string | 否 | 组织 id |
| `is_leader` | bool | 是 | 当前身份是否为领队 |
| `capabilities` | array | 否 | 能力列表 |
| `agent_group_name` | string | 否 | 专家团包名 |
| `source` | string | 否 | 来源 |
| `is_owner` | bool | 是 | 当前身份是否为属主 |

### 5.2 团队快照

- **接口名称**：团队快照（`team.snapshot`）
- **请求方法**：`GET`
- **请求路径**：`/api/v1/sessions/{session_id}/team/snapshot`

- **请求参数**（Query）：

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `session_id` | string | 否 | 缺省回退请求 envelope 的 session_id。关联会话 |
| `team_name` | string | 否 | 缺省取会话活跃 team。点名团队（多 team 并发时才需显式） |
- **数据源三级回退**：live（session 级 monitor）→ live-scoped（指定 team 的只读 monitor）→ db（TeamDB）；响应含 `members_source: "live"|"live-scoped"|"db"|"empty"`。
- **返回参数**：`title` / `content` 超过 4096 字符时截断，并附带 `title_truncated` / `title_original_size`、`content_truncated` / `content_original_size`。

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `team_id` | string | 否 | 团队 id |
| `members_source` | string | 是 | `live`、`live-scoped`、`db` 或 `empty` |
| `members` | array | 是 | 成员，元素见下表 |
| `tasks` | array | 是 | 任务，元素见下表 |

`members` 元素：

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `member_id` | string | 是 | 成员 id |
| `name` | string | 是 | 成员名 |
| `status` | string | 是 | 成员状态 |
| `execution_status` | string | 否 | 执行状态 |
| `mode` | string | 否 | 执行模式 |
| `role` | string | 否 | 角色 |
| `cli_agent` | string | 否 | CLI 代理标识 |

`tasks` 元素：

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `task_id` | string | 是 | 任务 id |
| `team_name` | string | 否 | 所属团队 |
| `title` | string | 否 | 标题。超长时截断 |
| `content` | string | 否 | 正文。超长时截断 |
| `status` | string | 否 | 任务状态 |
| `assignee` | string | 否 | 负责人 |
| `updated_at` | string | 否 | 更新时间 |
- **恒 ok=true**（读失败降级空快照）。

### 5.3 获取团队历史

- **接口名称**：获取团队历史（`team.history.get`）
- **请求方法**：`GET`
- **请求路径**：`/api/v1/sessions/{session_id}/team/history`

- **请求参数**（Query）：

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `session_id` | string | 是 | 非空。缺失 → `ok:false {error:"session_id is required"}`（无 code） |
| `member_name` | string | 否 | 非空时仅返回该成员相关记录 |
| `cursor` / `offset` | int | 否 | 缺省 0；0 ≤ v ≤ total（互为别名） |
| `limit` | int | 否 | 缺省 500；**1–1000** |
| `max_bytes` | int | 否 | 缺省 2MB；**2048–6MB**。records 消毒并按 max_bytes 分页 |

- **返回参数**：读异常时降级为空列表。

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `session_id` | string | 是 | 路径中的会话 |
| `records` | array | 是 | 本页记录。异常时为 `[]` |
| `cursor` | int | 是 | 本页起点 |
| `next_cursor` | int | 否 | 下一页起点 |
| `has_more` | bool | 是 | 是否还有后续页 |
| `total` | int | 是 | 过滤后的总条数 |

### 5.4 删除团队

- **接口名称**：删除团队（`team.delete`）
- **请求方法**：`DELETE`
- **请求路径**：`/api/v1/teams/{team_name}`

- **请求参数**（Body）：

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `team_name` | string | 是 | strip 非空。空缺 → `BAD_REQUEST "team_name is required"` |
| `team` | bool | 条件必填 | 与 mode 为 team 模式二选一（任一为真即入 team 语境），否则 `UNSUPPORTED_MODE "team.delete is only supported for team mode"`。团队语境标志 |
| `mode` | string | 条件必填 | 为 team 模式变体时入 team 语境。团队模式 |
- **返回参数**：失败时另附 `error` 与 `code`。

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `team_name` | string | 是 | 被删除的团队 |
| `session_ids` | array | 是 | 已处理的会话 |
| `failed_session_ids` | array | 是 | 删除失败的会话 |
| `deleted` | bool | 是 | 是否已删除 |
| `recovery_required` | bool | 否 | 是否需要恢复 |
- **常见错误**：`NOT_FOUND`（team 不存在）、`STOP_TIMEOUT`/`DELETE_FAILED`（运行时错误）。

### 5.5 停止团队

- **接口名称**：停止团队（`team.stop`）
- **请求方法**：`POST`
- **请求路径**：`/api/v1/teams/actions/stop`
- **请求参数**（Body）：`team_id`、`session_id`、`team_name` 至少传一个，用来定位团队。

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `team_id` | string | 条件 | 与 `session_id`、`team_name` 至少传一个 |
| `session_id` | string | 条件 | 与 `team_id`、`team_name` 至少传一个 |
| `team_name` | string | 条件 | 与 `team_id`、`session_id` 至少传一个 |

- **返回参数**：

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `runtime_stopped` | bool | 是 | 运行时是否已停 |
| `team` | object | 是 | 见下表 |

`team`：

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `team_id` | string | 是 | 团队 id |
| `team_name` | string | 是 | 团队名 |
| `status` | string | 是 | 停止后的状态 |
| `team_session_id` | string | 否 | 团队会话 id |
- **说明**：写保护不拦截 `team.stop`。缺团队上下文时按该方法自己的错误返回。

### 5.6 查询团队配额

- **接口名称**：查询团队配额（`team.quota.get`）
- **请求方法**：`GET`
- **请求路径**：`/api/v1/teams/quota`
- **请求参数**（Query）：路由身份见 **§2.3**，须带 `X-Group-Id` / `X-Bot-Id` / `X-User-Id`。下列 Query 键仅在本接口映射允许时出现，**不能**用来覆盖 Header 切换租户。

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `group_id` | string | 否 | 映射转发用；租户仍以请求头为准 |
| `bot_id` | string | 否 | 同上 |
| `user_id` | string | 否 | 同上 |

- **返回参数**：

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `teams` | object | 是 | `used`、`limit`、`default`；占用中时另有 `occupying_ids` |
| `teammates_default_limit` | int | 是 | 队员默认上限 |
| `org` | object | 否 | 有组织配额时出现：`group_id`、`used`、`limit` |

### 5.7 创建团队

5.7–5.11 为企业版团队控制面接口（创建、查询与成员管理）。租户身份与参数位置遵循 **§2.3**。

- **接口名称**：创建团队（`team.create`）
- **请求方法**：`POST`
- **请求路径**：`/api/v1/teams`

- **请求参数**（Body）：

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `session_id` | string | 是 | 团队归属会话。缺省回退请求 envelope 的 session_id；两者皆空 → `BAD_REQUEST "session_id is required"` |
| `team_name` | string | 条件 | 与 `template_id` 成对出现：按模板创建 |
| `template_id` | string | 条件 | 与 `team_name` 成对出现：按模板创建 |
| `description` | string | 条件 | 别名 `prompt`。按描述生成团队：LLM 生成团队名、取默认模板。与 `team_name + template_id` 二选一，两组皆缺 → `BAD_REQUEST "either team_name+template_id or description is required"` |
| `mode` | string | 否 | 会话模式，缺省 `team` |

- **说明**：一次调用完成三步——创建团队绑定（按模板或按描述生成）→ 绑定到 `session_id` → 落一条 `creating` 状态的控制面实体；中途失败自动回滚绑定、实体与配额占用。同一会话已有未删除团队时拒绝。创建时按当前命中的团队配额预校验（每用户团队数、每组织团队数、团队人数上限含 Leader 与模板预置成员），超限为 `QUOTA_EXCEEDED` 且响应另附 `quota` 明细，文案随用户语言。生成式创建遇同名冲突会追加 `_2`…`_100` 后缀重试。
- **返回参数**：失败时另附 `error` 与 `code`。

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `team` | object | 是 | 团队实体，见下表 |
| `binding` | object | 是 | 团队绑定，见下表 |
| `session_id` | string | 是 | 团队归属会话 |
| `mode` | string | 是 | 规范化后的会话模式 |
| `template` | object | 否 | 生成式创建时返回所选默认模板摘要 |

`team`：

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `team_id` | string | 是 | 团队 id |
| `team_name` | string | 是 | 团队名 |
| `owner_user_id` | string | 是 | 创建者用户 id；另有 `owner_group_id`、`owner_bot_id` |
| `status` | string | 是 | 创建后为 `creating`；随生命周期转为 `running`、`paused`、`stopping`、`stopped` 或 `deleted` |
| `runtime_mode` | string | 是 | 当前为 `local` |
| `template_id` | string | 否 | 模板 id |
| `team_session_id` | string | 是 | 团队会话 id |
| `runtime_active` | bool | 是 | 团队运行时是否活跃 |
| `runtime_pending` | bool | 是 | 团队运行时是否待启 |
| `created_at` | number | 是 | 创建时间戳；另有 `updated_at` |

`binding`：

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `team_name` | string | 是 | 团队名 |
| `template_id` | string | 否 | 模板 id |
| `session_ids` | array | 是 | 绑定的会话列表 |
| `last_session_id` | string | 否 | 最近绑定的会话 |
| `model_selection` | object | 否 | 业务级模型选择 |

- **常见错误**：`BAD_REQUEST`（缺参 / 非法 `session_id`）、`FORBIDDEN`（无用户身份）、`NOT_FOUND`（会话不存在 / 无可用团队模板）、`CONFLICT`（会话已有团队 / 团队名耗尽）、`QUOTA_EXCEEDED`（超配额）、`INTERNAL_ERROR`（内部失败，已回滚）。

### 5.8 查询团队

- **接口名称**：查询团队（`team.get`）
- **请求方法**：`GET`
- **请求路径**：`/api/v1/teams/lookup`

- **请求参数**（Query）：`team_id`、`session_id`、`team_name` 至少传一个，服务端按此顺序解析定位团队。租户身份见 **§2.3**。

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `team_id` | string | 条件 | 与 `session_id`、`team_name` 至少传一个 |
| `session_id` | string | 条件 | 与 `team_id`、`team_name` 至少传一个 |
| `team_name` | string | 条件 | 与 `team_id`、`session_id` 至少传一个 |

- **返回参数**：仅团队 Owner 或在队成员（`active` / `pending`）可见。

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `team` | object | 是 | 团队实体，字段同 §5.7 的 `team`，另附 `memberships[]`（元素形状同 §5.9） |
| `teammate_quota` | object | 否 | 队员配额快照：`used`（含 Leader）、`limit`、`default`。配额服务不可用时缺省 |

- **常见错误**：`NOT_FOUND`（团队不存在）、`FORBIDDEN`（无用户身份 / 非团队成员）。

### 5.9 列出团队成员

- **接口名称**：列出团队成员（`team.members.list`）
- **请求方法**：`GET`
- **请求路径**：`/api/v1/teams/memberships`

- **请求参数**（Query）：与 §5.8 相同，`team_id`、`session_id`、`team_name` 至少传一个。租户身份见 **§2.3**。

- **返回参数**：仅 Owner 或在队成员可见。

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `team_id` | string | 是 | 团队 id |
| `session_id` | string | 否 | 团队会话 id |
| `memberships` | array | 是 | 成员记录，元素见下表 |
| `my_membership` | object | 否 | 调用者本人的成员记录，形状同元素 |
| `is_owner` | bool | 是 | 调用者是否为团队 Owner |

`memberships` 元素：

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `membership_id` | string | 是 | 成员记录 id |
| `team_id` | string | 是 | 团队 id |
| `user_id` | string | 是 | 成员用户 id；另有 `group_id`、`bot_id` |
| `member_name` | string | 是 | 座位名（格式约束见 §5.10） |
| `member_type` | string | 是 | 当前为 `human` |
| `display_name` | string | 否 | 展示名 |
| `permissions` | array | 是 | 默认 `team:view`、`team:send`、`team:task:read`、`team:task:claim`、`team:member:leave` |
| `status` | string | 是 | `pending`、`active`、`left`、`revoked`、`expired` |
| `joined_at` | number | 否 | 加入时间戳；另有 `updated_at`、`expires_at` |

- **常见错误**：`NOT_FOUND`（团队不存在）、`FORBIDDEN`（无用户身份 / 非团队成员）。

### 5.10 加入团队

- **接口名称**：加入团队（`team.member.join`）
- **请求方法**：`POST`
- **请求路径**：`/api/v1/teams/memberships/actions/join`

- **请求参数**（Body）：`team_id`、`session_id`、`team_name` 至少传一个定位团队。租户身份见 **§2.3**。

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `team_id` | string | 条件 | 与 `session_id`、`team_name` 至少传一个 |
| `session_id` | string | 条件 | 与 `team_id`、`team_name` 至少传一个；缺省回退请求 envelope 的 session_id |
| `team_name` | string | 条件 | 与 `team_id`、`session_id` 至少传一个 |
| `member_name` | string | 否 | 座位名：小写字母开头，仅小写字母 / 数字 / 连字符；缺省由 user_id 派生 `human-<hash>` |
| `display_name` | string | 否 | 展示名 |

- **说明**：团队运行时活跃时立即拉起人形座位，成员资格置 `active`；团队休眠时记 `pending`，待运行时启动后物化（`seat_ready` 为 false 即 `pending`）。已在队（`active` / `pending`）时不传座位名或传原座位名则幂等复用。跨租户（不同 group + bot 范围）加入被拒绝，邀请凭证机制尚未开放。
- **返回参数**：失败时另附 `error` 与 `code`。

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `membership` | object | 是 | 调用者的成员记录，形状同 §5.9 元素 |
| `team` | object | 是 | 团队实体，字段同 §5.7 的 `team` |
| `session_id` | string | 是 | 团队会话 id |
| `seat_ready` | bool | 是 | 座位是否已物化 |
| `reused_seat` | bool | 是 | 是否复用了已有座位 |

- **常见错误**：`NOT_FOUND`（团队不存在 / 已删除）、`FORBIDDEN`（无用户身份 / 跨租户）、`CONFLICT`（座位被他人占用 / 指定座位名与本人已有座位不符 / 座位属非人形成员）、`SPAWN_FAILED`（座位拉起失败）、`BAD_REQUEST`（`member_name` 非法）。

### 5.11 离开团队

- **接口名称**：离开团队（`team.member.leave`）
- **请求方法**：`POST`
- **请求路径**：`/api/v1/teams/memberships/actions/leave`

- **请求参数**（Body）：与 §5.10 相同，`team_id`、`session_id`、`team_name` 至少传一个定位团队。租户身份见 **§2.3**。

- **返回参数**：失败时另附 `error` 与 `code`。

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `membership` | object | 是 | 调用者的成员记录，形状同 §5.9 元素，`status` 已置为 `left` |

- **说明**：离开只置状态，座位行保留，团队归属不变；Owner 也可离开。成员快照可按 §5.9 重建。
- **常见错误**：`NOT_FOUND`（非成员 / 已离开 / 团队不存在）、`FORBIDDEN`（无用户身份）。

---

## 6. 会话与附件

归档、取消归档、删除会话、移除或恢复项目时，网关会广播 `session.archived`、`session.unarchived`、`session.deleted`、`session.lifecycle.updated`、`project.lifecycle.updated`、`project.removed`、`project.restored`。归档文件在 `agent/sessions_archived/`。取消归档时如果所属项目已被移除，会连带恢复项目。

对这些资源的后续请求：会话已归档返回 `SESSION_ARCHIVED`，已删除返回 `NOT_FOUND`，生命周期操作还在进行返回 `OPERATION_IN_PROGRESS`。cron / heartbeat 会话不能单独归档（`FORBIDDEN`），会话正忙为 `SESSION_BUSY`。

### 6.1 列出会话

- **接口名称**：列出会话（`session.list`）
- **请求方法**：`GET`
- **请求路径**：`/api/v1/sessions`

- **请求参数**（Query）：

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `limit` | int | 否 | 缺省 20；1–200 钳制（AgentServer 侧执行）。分页大小 |
| `offset` | int | 否 | 缺省 0；≥0。偏移 |
- **返回参数**：不返回归档会话和临时探针会话，按 `last_message_at` 倒序。

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `sessions` | array | 是 | 会话卡片，元素见下表 |
| `total` | int | 是 | 总条数 |
| `limit` | int | 是 | 本页大小 |
| `offset` | int | 是 | 偏移 |

`sessions` 元素：

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `session_id` | string | 是 | 会话 id |
| `title` | string | 否 | 标题 |
| `created_at` | string | 否 | 创建时间 |
| `last_message_at` | string | 否 | 最近消息时间 |
| `message_count` | int | 否 | 消息数 |
| `mode` | string | 否 | 会话模式 |
| `team_name` | string | 否 | 团队名 |
| `agent_group_name` | string | 否 | 专家团包名 |
| `pinned` | bool | 否 | 是否置顶 |
| `pin_order` | int | 否 | 置顶序号 |
| `project_dir` | string | 否 | 项目目录 |
| `project_id` | string | 否 | 项目 id |
| `cron_id` | string | 否 | 定时任务 id |
| `last_user_message_at` | string | 否 | 最近用户消息时间 |
| `model` | string | 否 | 当前模型 |
| `model_selection` | object | 否 | 模型选择 |
| `moa_enabled` | bool | 否 | 是否开启多模型协作 |
| `work_mode` | string | 否 | `work` 或 `code` |
| `lifecycle_operation` | string | 否 | 进行中的生命周期操作 |
| `execution_blocked` | bool | 否 | 执行是否被挡住 |
| `stop_pending` | bool | 否 | 是否正在停止 |
- **说明**：AgentServer 不可达时为 `SERVICE_UNAVAILABLE`。项目内会话用 `project.get_sessions`。
- **常见错误**：元数据读失败 `INTERNAL_ERROR`；代理层 `SERVICE_UNAVAILABLE`/`AGENT_SERVER_TIMEOUT`。

### 6.2 创建会话

- **接口名称**：创建会话（`session.create`）
- **请求方法**：`POST`
- **请求路径**：`/api/v1/sessions`

- **请求参数**（Body）：

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `mode` | string | 否 | 缺省 `"agent"`，归一化为 canonical后**持久化到会话 metadata**——`session.list`/`get_metadata` 的 `mode` 字段即它；Web 常发 `mode="team"`+`work_mode` 组合推导；会话登记模式不锁死每轮执行，chat.send 的 mode 仍独立生效 |
| `project_id` / `project_dir` | string | 否 | 项目绑定：两空或 `default`/`default_code` → 默认项目；仅传 id 自动补 dir；同传须与项目记录一致（否则 `BAD_REQUEST`）；project 不存在/隐藏 `NOT_FOUND`；`project_dir` 必须绝对路径 |
| `work_mode` | string | 否 | 按通道推断（web→`work`）；非法值/与项目记录不一致 `BAD_REQUEST`；**绑定后不可变** |
| `title` / `model_name` | string | 否 | 缺省均为 `""`（空标题 / 不指定模型） |
| `model_selection` | object | 否 | 缺省不设置。结构见「设置模型选择」 |
| `moa_enabled` / `persist_session` | bool | 否 | 非布尔 `BAD_REQUEST`；`persist_session` 对已存在会话不可变更（`CONFLICT`） |
| `previous_session_id` / `cron_id` | string | 否 | 缺省均为 `""`；前台切换信号 / 定时任务会话 |
| `session_id` | string | 否 | Web 入口会丢掉该字段，不报错，也不使用客户端指定的 id。已有会话用 `session.switch` |

- **返回参数**：成功 HTTP 201。

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `sessionId` | string | 是 | 新建会话 id，与 `session_id` 相同 |
| `session_id` | string | 是 | 新建会话 id |
| `projectId` | string | 是 | 绑定的项目 id |
| `projectDir` | string | 是 | 项目目录 |
| `workMode` | string | 是 | `work` 或 `code` |
| `persist_session` | bool | 是 | 是否持久化 |
| `moa_enabled` | bool | 是 | 是否开启多模型协作 |
| `prewarm_hit` | bool | 否 | 是否命中预热 |
| `prewarm_status` | string | 否 | 预热状态 |
- **请求示例**：

```json
{ "mode": "agent", "title": "周报", "work_mode": "work" }
```

- **返回示例**（`data`）：

```json
{
  "sessionId": "sess_001",
  "session_id": "sess_001",
  "projectId": "default",
  "workMode": "work",
  "persist_session": true
}
```

- **常见错误**：`BAD_REQUEST`、`NOT_FOUND`、`CONFLICT`。网关兜底码为 `SESSION_CREATE_FAILED`。成功 HTTP 201，没有广播事件。

### 6.3 获取会话详情

- **接口名称**：获取会话详情（`session.get_metadata`）
- **请求方法**：`GET`
- **请求路径**：`/api/v1/sessions/{session_id}`

- **请求参数**（Query）：

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `session_id` | string | 是 | strip 非空；缺省回退帧级 session_id。目标会话 |
- **返回参数**：下表列出常用字段；`metadata.json` 里另有未列出的键时原样透传。网关注入字段见表末。

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `session_id` | string | 是 | 会话 id |
| `channel_id` | string | 否 | 通道 |
| `user_id` | string | 否 | 用户 |
| `created_at` | string | 否 | 创建时间 |
| `last_message_at` | string | 否 | 最近消息时间 |
| `title` | string | 否 | 标题 |
| `message_count` | int | 否 | 消息数 |
| `mode` | string | 否 | 会话模式 |
| `team_name` | string | 否 | 团队名 |
| `team_template_id` | string | 否 | 团队模板 |
| `project_dir` | string | 否 | 项目目录 |
| `project_id` | string | 否 | 项目 id |
| `persist_session` | bool | 否 | 是否持久化 |
| `model` | string | 否 | 当前模型 |
| `moa_enabled` | bool | 否 | 是否开启多模型协作 |
| `cron_id` | string | 否 | 定时任务 id |
| `pinned` | bool | 否 | 是否置顶 |
| `pin_order` | int | 否 | 置顶序号 |
| `status` | string | 否 | 会话状态 |
| `work_mode` | string | 否 | `work` 或 `code` |
| `is_processing` | bool | 是 | 网关注入。会话是否仍在执行 |
| `queued_session_messages` | array | 否 | 网关注入。跨会话排队的消息 |
| `can_continue_queued_session_messages` | bool | 否 | 网关注入。排队消息是否可继续 |
- **常见错误**：`BAD_REQUEST`（无 session_id）、`NOT_FOUND`、归档会话 `SESSION_ARCHIVED`。

### 6.4 重命名会话

- **接口名称**：重命名会话（`session.rename`）
- **请求方法**：`PATCH`
- **请求路径**：`/api/v1/sessions/{session_id}`

与 `session.pin` 共用本路径。Body 不含 `pinned` / `pin` 时走 rename。

- **请求参数**（Body）：

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `session_id` | string | 是 | strip 非空；缺省回退帧级 session_id。目标会话 |
| `title` | string \| null | 否 | 缺省不携带=查询；空串/纯空白=清除；非空=设置（strip 后截断 200 字符）。三语义标题 |
- **返回参数**：会话不存在时不报错，自动补建 metadata。归档会话为 `SESSION_ARCHIVED`。

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `session_id` | string | 是 | 会话 id |
| `title` | string | 是 | 写入后的标题 |
| `previous_title` | string | 否 | 改名前的标题 |

### 6.5 置顶会话

- **接口名称**：置顶会话（`session.pin`）
- **请求方法**：`PATCH`
- **请求路径**：`/api/v1/sessions/{session_id}`

与 `session.rename` 共用本路径。Body 含 `pinned` 或 `pin` 时走 pin。`pinned` 必须是布尔。

- **请求参数**（Body）：

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `session_id` | string | 是 | strip 非空。目标会话 |
| `pinned` | bool | 是 | **严格布尔**（isinstance bool，字符串拒绝）。置顶/取消 |
- **返回参数**：幂等。操作后全部置顶会话紧凑重编号 1..N。

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `pinned` | bool | 是 | 是否置顶 |
| `pin_order` | int | 是 | 置顶序号。未置顶时为 `0` |
- **常见错误**：`BAD_REQUEST`、`NOT_FOUND`。

### 6.6 删除会话

- **接口名称**：删除会话（`session.delete`）
- **请求方法**：`DELETE`
- **请求路径**：`/api/v1/sessions/{session_id}`

- **请求参数**（Body）：

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `session_id` | string | 与 session_ids 二选一 | strip 非空。单条 |
| `session_ids` | list[string] | 与 session_id 二选一 | 1–100。批量 |
- **返回参数**：先停止运行，再删除会话目录。

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `session_id` | string | 是 | 已删除的会话 |
| `project_id` | string | 否 | 所属项目 |

### 6.7 切换会话

- **接口名称**：切换会话（`session.switch`）
- **请求方法**：`POST`
- **请求路径**：`/api/v1/sessions/{session_id}/actions/switch`

- **请求参数**（Body）：

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `session_id` | string | 是 | strip 非空。切换目标 |
| `previous_session_id` | string | 否 | 缺省不携带——不上报信号，不影响切换。前一前台会话信号 |
| `mode` | string | 否 | 缺省 `"agent.plan"`，归一化。会话模式 |
| `previous_mode` | string | 否 | 缺省不携带——不上报。前一模式信号 |
| `team` | bool | 否 | 缺省 false。团队提示标志 |
| `view_id` | string | 否 | 缺省不携带——不上报。前台视图 scope |
- **返回参数**：先提交再回响应。

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `session_id` | string | 是 | 切换后的当前会话 |
| `mode` | string | 是 | 归一化后的模式 |
| `switched` | bool | 是 | 是否完成切换 |
| `moa_enabled` | bool | 是 | 是否开启多模型协作 |
- **常见错误**：`BAD_REQUEST`；目标归档 `SESSION_ARCHIVED` 等 SessionProvisionError code。

### 6.8 归档会话

- **接口名称**：归档会话（`session.archive`）
- **请求方法**：`POST`
- **请求路径**：`/api/v1/sessions/actions/archive`

把会话移入归档。可单条或批量（1–100）。

- **请求参数**（Body）：

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `session_id` | string | 与 session_ids 二选一 | strip 非空。单条 |
| `session_ids` | list[string] | 与 session_id 二选一 | 1–100。批量 |

- **返回参数**：单条和批量字段不同。

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `session_id` | string | 单条 | 已归档的会话 |
| `archived` | bool | 单条 | 固定 `true` |
| `archived_at` | string | 单条 | 归档时间 |
| `project_id` | string | 单条 | 所属项目 |
| `succeeded_count` | int | 批量 | 成功条数 |
| `failed_count` | int | 批量 | 失败条数 |
| `results` | array | 批量 | 逐条结果，元素字段见 §3.3 |
- **常见错误**：cron/heartbeat 会话 `FORBIDDEN`；忙碌 `SESSION_BUSY`；已归档再调为幂等成功。

### 6.9 取消归档

- **接口名称**：取消归档（`session.unarchive`）
- **请求方法**：`POST`
- **请求路径**：`/api/v1/sessions/actions/unarchive`

把归档会话恢复。参数与归档相同，可单条或批量。所属项目已被移除时会连带恢复项目。

- **请求参数**（Body）：

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `session_id` | string | 与 session_ids 二选一 | strip 非空。单条 |
| `session_ids` | list[string] | 与 session_id 二选一 | 1–100。批量 |

- **返回参数**：单条和批量字段不同。

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `session_id` | string | 单条 | 已恢复的会话 |
| `restored` | bool | 单条 | 固定 `true` |
| `project_id` | string | 单条 | 所属项目 |
| `succeeded_count` | int | 批量 | 成功条数 |
| `failed_count` | int | 批量 | 失败条数 |
| `results` | array | 批量 | 逐条结果，元素字段见 §3.3 |

### 6.10 列出归档会话

- **接口名称**：列出归档会话（`session.archived.list`）
- **请求方法**：`GET`
- **请求路径**：`/api/v1/archived-sessions`

- **请求参数**（Query）：

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `limit` | int | 否 | 缺省 20；1–200。分页大小 |
| `offset` | int | 否 | 缺省 0；≥0。偏移 |
| `work_mode` | string | 否 | `work` 或 `code`。形态过滤 |
| `keyword` | string | 否 | 缺省不过滤。关键词 |
| `project_id` | string | 否 | 缺省不过滤。项目 |

- **返回参数**：按 `archived_at` 倒序、`session_id` 升序。目录还在搬迁的条目带 `finalizing` / `stop_pending`。

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `sessions` | array | 是 | 归档会话。每项另有 `project_hidden`，表示所属项目是否已移除 |
| `total` | int | 是 | 总条数 |
| `limit` | int | 是 | 本页大小 |
| `offset` | int | 是 | 偏移 |
| `has_more` | bool | 是 | 是否还有后续页 |

### 6.11 设置模型选择

- **接口名称**：设置模型选择（`session.selection.set`）
- **请求方法**：`POST`
- **请求路径**：`/api/v1/sessions/{session_id}/actions/selection`

- **请求参数**（Body）：

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `session_id` | string | 是 | 路径中的会话。缺省回退当前会话 |
| `model_selection` | object | 是 | 见下表。多余字段拒绝 |

`model_selection`：

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `type` | string | 是 | `model` 或 `model_group` |
| `id` | string | 是 | 去空白后非空 |
| `route_id` | string \| null | 否 | 仅 `model_group` 可带；`type` 为 `model` 时携带则拒绝。缺省表示该组默认路由 |

- **返回参数**：

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `model_selection` | object | 是 | `type`、`id`、`route_id`，含义与请求相同 |
- **常见错误**：定时任务会话不能选 `model_group`（`BAD_REQUEST`）。选不到模型为 `MODEL_SELECTION_NOT_FOUND`。字段不合法为 `BAD_REQUEST`。

### 6.12 列出素材

- **接口名称**：列出素材（`session.assets.list`）
- **请求方法**：`GET`
- **请求路径**：`/api/v1/sessions/{session_id}/assets`

- **请求参数**（Query）：

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `session_id` | string | 是 | 缺省回退信封 session_id。会话 id |
- **返回参数**：错误码 `INVALID_PARAMS`。

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `assets` | array | 是 | 素材列表，元素见下表 |

`assets` 元素：

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `asset_id` | string | 是 | `asset_` 加 8 位十六进制 |
| `name` | string | 是 | 展示名 |
| `kind` | string | 是 | `image`、`video`、`audio` 或 `document` |
| `path` | string | 是 | 文件路径 |
| `source` | string | 是 | `upload` 或 `generated` |
| `created_at` | string | 是 | 登记时间 |
| `client_id` | string | 否 | 上传幂等键 |
| `name_history` | array | 否 | 曾用名 |

### 6.13 登记素材

- **接口名称**：登记素材（`session.assets.register`）
- **请求方法**：`POST`
- **请求路径**：`/api/v1/sessions/{session_id}/assets`

- **请求参数**（Body）：

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `session_id` | string | 是 | 路径中的会话 |
| `items` | list | 是 | 每项 `path` 必须为存在的绝对文件路径（缺失→该项 created=null）；`source` ∈ {upload, generated}（非法回落 upload）；`client_id` ≤60 幂等键（同 client_id 已存在则幂等返回原素材）；`name` 缺省取 stem/非法自动洗牌/冲突追加 -N。批量注册 |
- **返回参数**：upload 按 `client_id`、generated 按 `path` 幂等去重。

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `assets` | array | 是 | 登记后的全部素材 |
| `created` | array | 是 | 与请求 `items` 等长。新建或命中的素材；失败项为 `null` |

### 6.14 重命名素材

- **接口名称**：重命名素材（`session.assets.rename`）
- **请求方法**：`PATCH`
- **请求路径**：`/api/v1/sessions/{session_id}/assets/{asset_id}`

- **请求参数**（Body）：

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `session_id` | string | 是 | 路径中的会话 |
| `asset_id` | string | 是 | 不存在 → `ASSET_NOT_FOUND`。目标素材 |
| `name` | string | 是 | 非空 ≤60、无 `@\r\n\t`；大小写不敏感冲突 → `NAME_CONFLICT`。新名称 |
- **返回参数**：旧名写入 `name_history`。

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `assets` | array | 是 | 重命名后的全部素材 |

### 6.15 图片落盘

- **接口名称**：图片落盘（`media.persist`）
- **请求方法**：`POST`
- **请求路径**：`/api/v1/sessions/{session_id}/media`

- **请求参数**（Body）：顶层 `media_items` 为数组。仅处理 `type` 为 `image` 的项，最多 8 张。AgentServer 在存满 8 张后停止（跳过非图片项继续计数）；chat.send 网关路径是先取前 8 项再过滤。可选带回 `content` / `query`，会原样出现在返回里。

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `media_items` | array | 是 | 图片项列表，元素字段见下表 |
| `content` | string 或 object | 否 | 原样带回 |
| `query` | string 或 object | 否 | 原样带回 |

`media_items` 元素：

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `type` | string | 是 | 须为 `"image"`，其余跳过。仅图片落盘 |
| `mimeType` / `mime_type` | string | 是 | lower+strip；表：image/png→.png、image/jpeg→.jpg、image/webp→.webp、image/gif→.gif；表外丢弃。MIME |
| `base64Data` / `base64_data` | string | 与 path 二选一 | 解码后 ≤10MB；`data:...;base64,` 前缀自动剥离。上传正文 |
| `_persisted` + `path` | bool+string | 否 | path 须存在否则丢弃。网关预上传大图直接透传 |

- **处理**：图片落盘 `agent/sessions/<sid>/uploads/<安全文件名>`（同名原子去重）；**超过 4MB E2A 预算的**在网关解码后经 E2A 分块上传（2MB/块）替换为 `_persisted:true` 落盘记录；上传失败**保留原 base64** 由下游报可重试错误（网关不重复解码）。企业版落盘前按当前配额策略缓存做门禁；策略刚变更时与 §6.18 相同，按重载后的额度判断。
- **返回参数**：

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `content` | string | 否 | 原样带回的正文 |
| `query` | string | 否 | 原样带回的查询 |
| `media_items` | array | 是 | 每项 `type` 为 `image`，并含 `filename`、`mime_type`、`path`、`size_bytes` |
| `files` | object | 是 | `uploaded_images` 为数组，每项含 `filename`、`path`、`mime_type`、`size_bytes` |
- **常见错误**：归一化异常 `INTERNAL_ERROR`；企业版项越出租户根 `FORBIDDEN`；超限/非法项**静默丢弃不报错**。

### 6.16 删除已落盘图片

- **接口名称**：删除已落盘图片（`media.discard`）
- **请求方法**：`DELETE`
- **请求路径**：`/api/v1/sessions/{session_id}/media`

- **请求参数**（Body）：

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `path` | string | 是 | 须为**当前会话 uploads 目录直接子文件**：绝对路径、拒 symlink/目录/其他会话/用户原图。只删会话上传副本 |

- **返回参数**：文件已不存在时 `deleted` 为 `false`，重复删除仍成功。

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `deleted` | bool | 是 | 本次是否删掉了文件 |

- **常见错误**：`BAD_REQUEST`（path required、must be absolute、outside session uploads、refusing symlink、not a file）；`INTERNAL_ERROR`（OSError）。

### 6.17 文档落盘

- **接口名称**：文档落盘（`document.persist`）
- **请求方法**：`POST`
- **请求路径**：`/api/v1/sessions/{session_id}/documents`
- **请求参数**（Body）：

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `documents` | array | 条件 | 与 `media_items` 至少提供一种文档项 |
| `media_items` | array | 条件 | 只处理 `type` 为 `document` 的项 |

单项解码后不超过 100MB，企业版最多 20 项。超限项进入 `document_errors`，不静默丢弃。企业版落盘前按当前配额策略缓存做门禁；策略刚变更时与 §6.18 相同，按重载后的额度判断。

- **返回参数**：

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `forbidden_formats` | array | 否 | 被拒绝的格式 |
| `files` | object | 是 | `uploaded_documents` 为已落盘文档 |
| `document_errors` | array | 否 | 超限或失败的项 |

### 6.18 导入外链文件

- **接口名称**：导入外链文件（`file.import_url`）
- **请求方法**：`POST`
- **请求路径**：`/api/v1/sessions/{session_id}/files/import`
- **请求参数**（Body）：

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `files` | array | 是 | 项含 `url` 或 `uri`，可选 `name` / `filename` |
| `overwrite` | bool | 否 | 缺省 false |

- **返回参数**：失败项带 `error`，整体仍 `ok=true`。企业 OBS：1–20 项，图片不超过 10MiB，超配额 `WORKSPACE_QUOTA_EXCEEDED`。Agent 落盘前门禁按进程内配额策略缓存判断；管理面改策略并投影到 Gateway 后，在线 AgentServer 会重载该缓存，同一会话再导入原先超额的附件时按新额度判断。通知未到达时，导入路径按 60 秒 TTL 再读 Gateway 库。

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `files` | array | 是 | 原项并上 `path`、`filename`、`size`、`mime_type` |

---

## 7. 项目

### 7.1 列出项目

- **接口名称**：列出项目（`project.list`）
- **请求方法**：`GET`
- **请求路径**：`/api/v1/projects`

- **请求参数**（Query）：

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `filter` | string | 否 | 缺省 `all`；枚举 all\|pinned\|unpinned。置顶过滤 |
| `work_mode` | string | 否 | 缺省不过滤；非法 `BAD_REQUEST`。形态过滤 |
| `include_hidden` | bool | 否 | 缺省 false。含隐藏项目 |
- **返回参数**：默认项目按 `work_mode` 拆成虚拟项 `default` / `default_code`。置顶在前，非置顶按最近消息倒序。

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `projects` | array | 是 | 项目卡片。含 `session_count`（只计非置顶普通 web 会话）、`git`、`execution_blocked`、`stop_pending` |

### 7.2 列出项目会话

- **接口名称**：列出项目会话（`project.get_sessions`）
- **请求方法**：`GET`
- **请求路径**：`/api/v1/projects/{project_id}/sessions`

- **请求参数**（Query）：

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `project_id` | string | 是 | strip 非空。项目 id |
| `work_mode` | string | 否 | 缺省不过滤。形态过滤 |
| `limit` | int | 否 | 缺省返回全部。分页 |
| `offset` | int | 否 | 缺省 0。偏移 |
- **返回参数**：排除置顶与 cron 会话，按最近用户消息倒序。

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `sessions` | array | 是 | 项目内普通会话 |
| `total` | int | 是 | 总条数 |

### 7.3 列出项目定时会话

- **接口名称**：列出项目定时会话（`project.get_cron_sessions`）
- **请求方法**：`GET`
- **请求路径**：`/api/v1/projects/{project_id}/cron-sessions`

- **请求参数**（Query）：

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `project_id` | string | 是 | strip 非空。项目 id |
| `cron_id` | string | 否 | 缺省不过滤。按任务过滤 |
| `limit` / `offset` | int | 否 | 缺省全部 / 0。分页 |
- **返回参数**：只含定时执行会话（带 `cron_id`，或 `channel_id` 为 `__cron__`）。

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `sessions` | array | 是 | 定时执行会话 |
| `total` | int | 是 | 总条数 |

### 7.4 列出置顶会话

- **接口名称**：列出置顶会话（`project.pinned_sessions`）
- **请求方法**：`GET`
- **请求路径**：`/api/v1/projects/pinned-sessions`
- **请求参数**：无

- **返回参数**：全部置顶会话（跨项目），按 `pin_order` 升序。

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `sessions` | array | 是 | 置顶会话 |

### 7.5 创建项目

- **接口名称**：创建项目（`project.create`）
- **请求方法**：`POST`
- **请求路径**：`/api/v1/projects`

- **请求参数**（Body）：

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `name` | string | 是 | 非空、无控制字符、无 `<>:"/\\。?*`、非 Windows 保留名、非全点/空格、≤200 字符 |
| `project_dir` | string | 否 | 须为绝对路径。目录不存在为 `PROJECT_DIR_MISSING`。缺省 `~/.jiuwenswarm/agent/workspace/{work 或 code}/<name>` |
| `work_mode` | string | 否 | 枚举 work\|code。形态 |
- **返回参数**：目录命中隐藏项目时恢复，`restored` 为 `true`。命中可见项目或同名冲突为 `CONFLICT`。

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `project_id` | string | 是 | 项目 id |
| `project_dir` | string | 是 | 项目目录 |
| `restored` | bool | 是 | 是否由隐藏项目恢复 |
| `work_mode` | string | 是 | `work` 或 `code` |
| `git` | object | 否 | Git 状态 |
| `project` | object | 是 | 项目卡片 |

### 7.6 重命名项目

- **接口名称**：重命名项目（`project.rename`）
- **请求方法**：`PATCH`
- **请求路径**：`/api/v1/projects/{project_id}`

- **请求参数**（Body）：

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `project_id` | string | 是 | 默认项目 `FORBIDDEN`。目标 |
| `name` | string | 是 | 同 create 的 name 校验。新名 |
- **返回参数**：

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `project_id` | string | 是 | 项目 id |
| `name` | string | 是 | 新名称 |
| `work_mode` | string | 是 | `work` 或 `code` |

### 7.7 置顶项目

- **接口名称**：置顶项目（`project.pin`）
- **请求方法**：`POST`
- **请求路径**：`/api/v1/projects/{project_id}/actions/pin`

- **请求参数**（Body）：

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `project_id` | string | 是 | 默认项目 `FORBIDDEN`。目标 |
| `pinned` | bool | 是 | **严格布尔**。置顶/取消 |
- **返回参数**：置顶区紧凑重编号。

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `pinned` | bool | 是 | 是否置顶 |
| `pin_order` | int | 是 | 置顶序号 |

### 7.8 移除项目

- **接口名称**：移除项目（`project.remove`）
- **请求方法**：`DELETE`
- **请求路径**：`/api/v1/projects/{project_id}`

- **请求参数**（Body）：

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `project_id` | string | 是 | 默认项目 `FORBIDDEN`。软删除目标 |
- **行为**：立即受理（不再预检运行中会话，AgentServer 隐藏项目并后台停会话）→ 停该项目 cron（失败 `CRON_STOP_FAILED`）→ 返回下表；幂等；广播 `project.removed`（按 user_id 收窄）。

- **返回参数**：

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `project_id` | string | 是 | 已隐藏的项目 |
| `hidden` | bool | 是 | 固定 `true` |
| `affected_sessions` | array | 是 | 受影响的会话 |
| `stopped_cron_jobs` | array | 是 | 已停止的定时任务 |

### 7.9 恢复项目

- **接口名称**：恢复项目（`project.restore`）
- **请求方法**：`POST`
- **请求路径**：`/api/v1/projects/actions/restore`

- **请求参数**（Body）：

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `project_id` | string | 是 | strip 非空。恢复目标 |
- **返回参数**：未隐藏为 `CONFLICT`；同名被占为 `PROJECT_NAME_CONFLICT`；成功后广播 `project.restored`。

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `project_id` | string | 是 | 已恢复的项目 |
| `restored` | bool | 是 | 固定 `true` |
| `work_mode` | string | 是 | `work` 或 `code` |
| `affected_sessions` | array | 是 | 受影响的会话 |

### 7.10 归档项目会话

- **接口名称**：归档项目会话（`project.sessions.archive`）
- **请求方法**：`POST`
- **请求路径**：`/api/v1/projects/{project_id}/sessions/actions/archive`

- **请求参数**（Body）：

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `project_id` | string | 是 | strip 非空。项目目标 |
- **返回参数**：

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `project_id` | string | 是 | 项目 id |
| `succeeded_count` | int | 是 | 成功条数 |
| `failed_count` | int | 是 | 失败条数 |
| `results` | array | 是 | 逐条结果，元素字段见 §3.3 |
- **说明**：错误码和广播事件见第 6 章开头。

### 7.11 删除项目已归档会话

- **接口名称**：删除项目已归档会话（`project.sessions.delete_archived`）
- **请求方法**：`POST`
- **请求路径**：`/api/v1/projects/{project_id}/sessions/actions/delete-archived`

删除该项目下已归档的会话。

- **请求参数**（Body）：

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `project_id` | string | 是 | strip 非空。项目 |

- **返回参数**：

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `project_id` | string | 是 | 项目 id |
| `succeeded_count` | int | 是 | 成功条数 |
| `failed_count` | int | 是 | 失败条数 |
| `results` | array | 是 | 逐条结果，元素字段见 §3.3 |

---

## 8. 定时任务

企业版 `cron.job.*` 要求 `group_id`、`bot_id`、`user_id` 齐全。HTTP 优先取 `X-Group-Id` / `X-Bot-Id` / `X-User-Id`。缺一 → `BAD_REQUEST`。三元齐全但对不上属主 → `NOT_FOUND` 或空列表，不泄露存在性。

### 8.1 列出定时任务

- **接口名称**：列出定时任务（`cron.job.list`）
- **请求方法**：`GET`
- **请求路径**：`/api/v1/cron/jobs`

- **请求参数**（Query）：

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `project_id` | string | 否 | 缺省不过滤——返回当前用户全部可见任务；支持虚拟项目 `default`/`default_code`（精确匹配），或空 project_id 的 job 按 work_mode 消歧。项目过滤 |
| `group_id` / `bot_id` / `user_id` | string | 是 | 去空白后均须非空，通常来自请求头。缺一为 `BAD_REQUEST` |
- **返回参数**：隐藏项目的任务不出现。带 `user_id` 的连接只返回 `job.user_id` 与之相等的任务。企业版每个 job 另附 `active_session_id`。`job` 字段见 §8.2。

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `jobs` | array | 是 | 定时任务列表 |
- **常见错误**：三元身份缺一 → `BAD_REQUEST "enterprise cron requires group_id, bot_id and user_id"`。

### 8.2 创建定时任务

- **接口名称**：创建定时任务（`cron.job.create`）
- **请求方法**：`POST`
- **请求路径**：`/api/v1/cron/jobs`

- **请求参数**（Body）：

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `name` | string | 是 | trim 非空、≤64 字符 |
| `cron_expr` | string | 是 | 5 字段（min hour dom month dow）或 7 字段 Quartz（秒开头）；5 字段自动补秒/年；`croniter.is_valid` + 以 job 时区当前时间试算 |
| `timezone` | string | 否 | `"Asia/Shanghai"`；IANA 时区，非法 `BAD_REQUEST` |
| `description` | string | 是 | **即运行时 prompt**；trim 非空、≤500 字符；含"每天/每周…"等措辞时归一为 name |
| `enabled` | bool | 否 | `true` |
| `targets` | string | 视配置 | 推送渠道枚举：`web/tui/feishu/whatsapp/wecom/xiaoyi/wechat/dingtalk` 或 `feishu_enterprise:<app_id>` |
| `session_id` | string | 否 | web handler **无条件覆盖为当前 web 会话 id** |
| `mode` | string | 否 | `"agent"`；枚举 `CRON_JOB_MODES`（agent、team、code、三段式、`proactive.tick` 等；legacy 别名归一） |
| `wake_offset_seconds` | int | 否 | 0；≥0（负数归 0） |
| `delete_after_run` | bool | 否 | false（执行一次后自动删除，提醒类） |
| `timeout_seconds` | int | 否 | 3600；60 ≤ v ≤ 259200 |
| `model_name` | string | 否 | AgentServer 默认模型；经 config 自配 → Zen 免费缓存 → 登录免费模型解析；未知模型报错（附前 20 个可用模型） |
| `model_selection` | dict | 否 | ModelSelection 校验 + 解析 |
| `mcp` | list[string] | 否 | strip/去空/去重，不校验存在性（断连降级） |
| `project_id` / `project_dir` / `work_mode` | string | 否 | 项目归属解析（显式 id > (work_mode, dir) > 默认项目）；`work_mode` 枚举 `code/work`，design 拒绝 |
| `id` | string | 否 | `uuid4.hex`（显式指定用） |
| `user_id` / `_auth_session` | — | 服务端注入 | 连接 user_id / 登录会话（客户端传值被覆盖） |
| `group_id` / `bot_id` / `user_id` | string | 是 | 同列出定时任务，缺一为 `BAD_REQUEST` |

- **说明**：`cron_expr` 五段是「分 时 日 月 周」，例如 `0 9 * * *` 表示每天 09:00。语法合法但永远不会触发（如 2 月 30 日）也是 `BAD_REQUEST`。`description` 会作为执行时的用户消息。推到 `web` 时，结果是带 cron 信息的 `chat.final`。每次触发使用新的执行会话，不复用创建时的 `session_id`。`proactive.tick` 由配置开关维护，面板不能删。
- **返回参数**：`job` 字段如下。另含本次写入的 `mode`、`model_name`、`timeout_seconds`、`next_run_at`。

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `job` | object | 是 | 见下表 |

`job`：

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `id` | string | 是 | 任务 id |
| `name` | string | 是 | 任务名 |
| `enabled` | bool | 是 | 是否启用 |
| `expired` | bool | 是 | 是否已过期 |
| `cron_expr` | string | 是 | 表达式 |
| `timezone` | string | 是 | IANA 时区 |
| `description` | string | 是 | 执行时的用户消息 |
| `targets` | string | 否 | 推送渠道 |
| `project_id` | string | 否 | 所属项目 |
| `work_mode` | string | 否 | `work` 或 `code` |
| `user_id` | string | 是 | 属主 |
| `group_id` | string | 是 | 企业组 |
| `bot_id` | string | 是 | 机器人 |
| `mode` | string | 否 | 本次写入的执行模式 |
| `model_name` | string | 否 | 本次写入的模型 |
| `timeout_seconds` | int | 否 | 本次写入的超时 |
| `next_run_at` | string | 否 | 下次触发时间 |
| `active_session_id` | string | 否 | 企业版列表附带的当前执行会话 |
- **常见错误**：`BAD_REQUEST`（含项目正在做生命周期操作 `OPERATION_IN_PROGRESS`）、`SERVICE_UNAVAILABLE`、`INTERNAL_ERROR`。

### 8.3 更新定时任务

- **接口名称**：更新定时任务（`cron.job.update`）
- **请求方法**：`PATCH`
- **请求路径**：`/api/v1/cron/jobs/{id}`

- **请求参数**（Body）：

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `id` | string | 是 | `str` 强转；不存在/非本人 → `NOT_FOUND`。任务 id |
| `patch` | dict | 是 | 可改字段：name/cron_expr/timezone/description/enabled/wake_offset_seconds/targets/mode/model_name/model_selection/mcp/session_id/project 字段（身份字段不可改——sticky 剥离）；work_mode 单独 patch / 无 marker 的项目字段 patch 被拒。补丁 |
- **返回参数**：cron 变更时重新试算；model 变更时重算凭据绑定。`job` 字段同 §8.2。

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `job` | object | 是 | 更新后的任务，字段同 §8.2 |

- **常见错误**：企业版三元缺一为 `BAD_REQUEST`；`NOT_FOUND`、`BAD_REQUEST`、`SERVICE_UNAVAILABLE`。

### 8.4 删除定时任务

- **接口名称**：删除定时任务（`cron.job.delete`）
- **请求方法**：`DELETE`
- **请求路径**：`/api/v1/cron/jobs/{id}`

- **请求参数**（Body）：

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `id` | string | 是 | `str` 强转。任务 id |
- **行为**：停用 → 取消在途执行（并发 CHAT_CANCEL）→ 经 E2A 删除该 job 的执行会话（失败抛带 code 的 RuntimeError，如 `SESSION_BUSY`；**企业版跳过会话级联**只删 store 记录）→ 删 store。`proactive.tick` 内置任务拒绝面板删除（`BAD_REQUEST`）。
- **返回参数**：企业版三元缺一为 `BAD_REQUEST`；找不到为 `NOT_FOUND`。

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `deleted` | bool | 是 | 固定 `true` |

### 8.5 启停定时任务

- **接口名称**：启停定时任务（`cron.job.toggle`）
- **请求方法**：`POST`
- **请求路径**：`/api/v1/cron/jobs/{id}/actions/toggle`

- **请求参数**（Body）：

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `id` | string | 是 | `str` 强转；`proactive.tick` 拒绝。任务 id |
| `enabled` | bool | 是 | **严格布尔**（None 拒绝）。目标状态 |
- **返回参数**：内部即更新 `enabled`。启用时复查项目闸门。企业版三元缺一为 `BAD_REQUEST`。

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `job` | object | 是 | 更新后的任务，字段同 §8.2 |

### 8.6 预览下次触发

- **接口名称**：预览下次触发（`cron.job.preview`）
- **请求方法**：`POST`
- **请求路径**：`/api/v1/cron/jobs/{id}/actions/preview`

- **请求参数**（Body）：

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `id` | string | 是 | `str` 强转。任务 id |
| `count` | int | 否 | 缺省 5；夹取 **1–50**。预览条数 |
- **返回参数**：时间为 ISO，按任务时区计算。一次性任务没有下次触发时提前截断。

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `next` | array | 是 | 每项含 `wake_at`、`push_at` |

### 8.7 立即执行定时任务

- **接口名称**：立即执行定时任务（`cron.job.run_now`）
- **请求方法**：`POST`
- **请求路径**：`/api/v1/cron/jobs/{id}/actions/run-now`

- **请求参数**（Body）：

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `id` | string | 是 | `str` 强转。任务 id |
- **行为**：**拒绝停用与过期任务**（`enabled=false` → "任务已暂停，无法执行"、`expired` → "任务已过期，无法执行"，`BAD_REQUEST`；`proactive.tick` 例外）；立即预分配**真实执行会话**（复用 wake 阶段，非 proactive 模式响应即带真实 session_id）；`run_id = "<job_id>:<unix秒>"`。企业版手动触发遇审批提问先挂起（复用 pending 会话）。
- **返回参数**：企业审批挂起并复用会话时，另带 `awaiting_approval: true` 与 `reused_pending_session: true`。

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `accepted` | bool | 是 | 固定 `true` |
| `run_id` | string | 是 | `<job_id>:<unix秒>` |
| `session_id` | string | 是 | 本次执行会话 |
| `awaiting_approval` | bool | 否 | 企业审批挂起时为 `true` |
| `reused_pending_session` | bool | 否 | 复用挂起会话时为 `true` |

---

## 9. 企业文件

### 9.1 读取原始文件

- **接口名称**：读取原始文件
- **请求方法**：`GET` / `HEAD`
- **请求路径**：`/file-api/raw-file`
- **请求参数**（Query）：

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `path` | string | 是 | 会话内上传文件路径 |
| `session_id` | string | 是 | 目标会话 |
| `group_id` / `bot_id` / `user_id` | string | 是 | 路由身份见 **§2.3**；请求头必填，Query 仅当头缺失时补齐 |

- **返回参数**：不是 §2.1 的 RPC 信封。

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| 响应体 | bytes | 是 | 文件字节流，或按实现返回的分块 |

### 9.2 上传对象

- **接口名称**：上传对象
- **请求方法**：`POST`
- **请求路径**：`/file-api/upload-obs`
- **说明**：不走 `§2.1` RPC 信封。路由身份见 **§2.3**（`X-Group-Id` / `X-Bot-Id` / `X-User-Id` 必填）。

- **请求参数**（Body）：

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `filename` | string | 否 | 展示文件名；缺省或非法时回落 `upload` |
| `content_base64` | string | 是 | 文件内容，标准 Base64。解码后须 **1–50 MiB** |

- **返回参数**：成功 HTTP 200。

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `ok` | bool | 是 | 固定 `true` |
| `url` | string | 是 | 短效下载 URL（约 10 分钟） |
| `name` | string | 是 | 规范化后的文件名 |
| `size` | int | 是 | 字节数 |

- **常见错误**：缺路由身份 → 400、`ok: false`、`error: routing_identity_required`；过大 → 413 `file_too_large`；Body 非法或空文件 → 400 `invalid_upload`；对象存储不可用 → 503 `object_store_unavailable`

### 9.3 删除对象

- **接口名称**：删除对象
- **请求方法**：`DELETE`
- **请求路径**：`/file-api/upload-obs`
- **说明**：路由身份规则同 §9.2。删除租户前缀下、由上传接口签发的对象。

- **请求参数**（Body）：

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `url` | string | 是 | §9.2 返回的 `url` |

- **返回参数**：成功 HTTP 200，`{"ok": true}`。失败时 `ok: false` 与 `error`（`routing_identity_required`、`invalid_upload`、`object_store_unavailable`）。

### 9.4 下载对象

- **接口名称**：下载对象
- **请求方法**：`GET` / `HEAD`
- **请求路径**：`/file-api/download`
- **说明**：代理 OBS 已签名 GET，不走 RPC 信封。路由身份用于校验 URL 是否属于当前租户。

- **请求参数**（Query）：

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `url` | string | 是 | 上传或业务下发的预签名 URL，最长 16384 字符 |
| `session_id` | string | 否 | 若对象元数据带 session-id，须一致否则 403 `download_context_mismatch` |
| `name` | string | 否 | 下载展示名；缺省从对象名推导 |
| `inline` | bool | 否 | `1` / `true` 时在安全 MIME 下尝试内联展示 |

- **返回参数**：文件字节流（`GET`）或仅响应头（`HEAD`）。支持 `Range` / `206`。常见错误：`invalid_download_url`（400）、`forbidden_download_url`（403）、`obs_download_failed`（502/上游状态）

容器文件接口（`/file-api/list-files`、`/file-api/file-content` 等）不是企业平面增量，本文不展开。

---

## 10. 配置、模型与语言

### 10.1 读取配置

- **接口名称**：读取配置（`config.get`）
- **请求方法**：`GET`
- **请求路径**：`/api/v1/config`
- **请求参数**：无
- **返回参数**：企业版功能开关面板。值都是字符串。不含模型名、`api_key` 和 `CONFIG_SET_ENV_MAP`。读不到配置时按默认值填，仍 `ok=true`。

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `a2ui_enabled` | string | 是 | `"true"` / `"false"`。已选机器人时改为该机器人模板上的值；未选或查不到模板时为 `"false"` |
| `rsi_enabled` | string | 是 | `"true"` / `"false"`。缺省 `"true"` |
| `trajectory_ui_diagnosis_enabled` | string | 是 | `"true"` / `"false"`。缺省 `"false"` |
| `team_organization_ui_enabled` | string | 是 | `"true"` / `"false"`。缺省 `"false"` |
| `comfyui_workflow_enabled` | string | 是 | `"true"` / `"false"`。缺省 `"false"` |
| `task_full_duplex_enabled` | string | 是 | `"true"` / `"false"`。缺省 `"false"` |
| `task_asr_enabled` | string | 是 | `"true"` / `"false"`。缺省 `"false"` |
| `permissions_enabled` | string | 是 | `"true"` / `"false"`。缺省 `"false"` |
| `prompt_suggestion_enabled` | string | 是 | `"true"` / `"false"`。缺省 `"true"` |
| `symphony_enabled` | string | 是 | `"true"` / `"false"`。缺省 `"false"` |
| `team_scheduled_dispatch_enabled` | string | 是 | `"true"` / `"false"`。团队派发模式为 `scheduled` 时为 `"true"` |
| `multi_model_collaboration_enabled` | string | 是 | `"true"` / `"false"`。缺省 `"false"` |
| `moa_jev_enabled` | string | 是 | `"true"` / `"false"`。缺省 `"false"` |
| `moa_verifier_interval` | string | 是 | 正整数字符串。缺省为配置里的默认间隔 |
| `app_version` | string | 是 | 运行版本 |
| `runtime_platform` | string | 是 | 环境变量 `JIUWENSWARM_RUNTIME_PLATFORM`，未设置时为 `"default"` |
| `setup_guide_enabled` | string | 是 | 固定 `"false"` |

### 10.2 列出模型

- **接口名称**：列出模型（`models.list`）
- **请求方法**：`GET`
- **请求路径**：`/api/v1/models`
- **请求参数**：无。`bot_id` 取请求头里的路由身份，不作为 Query 字段。
- **返回参数**：按该机器人读 Gateway 企业库，不下发凭据。没有 `model_groups`。

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `models` | array | 是 | 模型列表，元素见下表。没有可用模型时为 `[]` |
| `active_model` | string | 是 | `models` 第一项的 `model_name`；列表为空时为 `""` |
| `model_source` | string | 是 | 固定 `"enterprise"` |

`models` 元素：

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `model_id` | string | 是 | 模板 `template_id`；没有则用 `ent-{序号}-{model_name}` |
| `model_name` | string | 是 | 来自企业库 `model_id` |
| `api_base` | string | 是 | 模型地址，缺省 `""` |
| `api_key` | string | 是 | 恒为 `""` |
| `model_provider` | string | 是 | 缺省 `""` |
| `timeout` | number | 是 | 缺省 `60` |
| `temperature` | number | 是 | 缺省 `0.95` |
| `reasoning_level` | string | 是 | 参数为 `false` 时为 `"off"`，否则为参数原值 |
| `is_default` | bool | 是 | 仅第一项为 `true` |
| `alias` | string | 是 | 模板名 `template_name`，缺省 `""` |
| `origin_index` | int | 是 | 在企业库列表中的序号，从 0 起 |

### 10.3 读取语言偏好

- **接口名称**：读取语言偏好（`locale.get_conf`）
- **请求方法**：`GET`
- **请求路径**：`/api/v1/locale`
- **请求参数**：无
- **返回参数**：界面语言缺省或非法值归一为 `zh`；企业版同时返回用户生效的模型回复语言（用户未单独配置时回退集群默认，缺省为 `auto`）。

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `preferred_language` | string | 是 | 界面语言：`zh` 或 `en` |
| `model_response_language` | string | 否 | 企业版返回；模型回复语言：`auto`（跟随提问语言）、`zh` 或 `en` |

### 10.4 设置语言偏好

- **接口名称**：设置语言偏好（`locale.set_conf`）
- **请求方法**：`PUT`
- **请求路径**：`/api/v1/locale`
- **请求参数**（Body）：企业版至少传 `preferred_language` 或 `model_response_language` 之一，仅写入请求中出现的字段。

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `preferred_language` | string | 否 | 界面语言：`zh` 或 `en`（去空白后小写） |
| `model_response_language` | string | 否 | 企业版支持；模型回复语言：`auto`、`zh` 或 `en`（去空白后小写） |

- **返回参数**：仅包含本次写入的字段。

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `preferred_language` | string | 否 | 写入后的 `zh` 或 `en` |
| `model_response_language` | string | 否 | 写入后的 `auto`、`zh` 或 `en` |

- **常见错误**：两字段均未传、非法取值或非企业版传入 `model_response_language` 时返回 `BAD_REQUEST`

## 11. 技能

下列方法都在企业写保护白名单内。白名单外的 `skills.*` 会得到 `FORBIDDEN`，本文不登记。布尔参数除特别声明外按 Python 真值处理，字符串 `"false"` 会被当成 true；HTTP Query 层会把 `true`/`false`/`yes`/`no` 先转成布尔。

**企业身份**：每次请求须带 **§2.3** 的 `X-Group-Id` / `X-Bot-Id` / `X-User-Id`。`skills.list`、`skills.get` 及多数读写在 HTTP 映射里 **不转发** Query 里的 `group_id` / `bot_id` / `user_id`（仅业务 Query，如 `with_installed`、`session_id`、`origin`）。源安装、更新等虽可能在映射表含租户 Query，**workspace 仍按请求头路由**；前端不要在 URL 上拼一套租户三元组指望切换用户。

### 11.1 列出技能

- **接口名称**：列出技能（`skills.list`）
- **请求方法**：`GET`
- **请求路径**：`/api/v1/skills`

- **请求参数**（Query）：路由身份仅 **§2.3** 请求头；本接口 Query **不含** `group_id` / `bot_id` / `user_id`。

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `refresh_marketplaces` | bool | 否 | 缺省 false。企业版忽略该参数，不 clone/pull marketplace |
| `with_installed` | bool（真值） | 否 | 缺省 false。为真时只把 `skills.installed` 的 `plugins` 内联进同一响应，不附带其 `skills`。`plugins` 排除 `source_type` 为 `prebuilt` / `user` / `builtin` 的记录，企业 workspace 通常为 `[]` |

- **返回参数**：卡片字段见下表。命中安装账本时再带账本字段。`skill_type` 为 `skillpack` 时另含技能包字段，列表不含成员明细。

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `skills` | array | 是 | 技能卡片 |
| `plugins` | array | 否 | 仅 `with_installed` 为真时出现，且不含其 `skills` |

技能卡片（frontmatter 去掉 `body`，路径字段为 `path`）：

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `name` | string | 是 | 技能名 |
| `description` | string | 否 | 描述 |
| `version` | string | 否 | 优先 `.archive` 当前版本；没有则账本 `version`，再没有则 `version_id` |
| `author` | string | 否 | 作者 |
| `tags` | array | 否 | 标签 |
| `allowed_tools` | array | 否 | 允许的工具 |
| `path` | string | 否 | 技能目录 |
| `source` | string | 否 | 来源 |
| `display_name` | string | 否 | 展示名 |
| `display_name_zh` / `display_name_en` | string | 否 | 双语展示名 |
| `description_zh` / `description_en` | string | 否 | 双语描述 |
| `installed` | bool | 是 | 是否已安装 |
| `enabled` | bool | 是 | 是否启用 |
| `is_builtin` | bool | 是 | 账本 `source_type` 为 `user` 或 `prebuilt` 时为 false |
| `is_builtin_source` | bool | 是 | 同上 |
| `proprietary` | bool | 否 | 是否专有 |
| `has_evolutions` | bool | 否 | 是否有演进 |
| `skill_type` | string | 否 | 含 `skillpack` |

安装账本命中时追加：

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `installation_id` | string | 是 | 安装记录 id |
| `source_type` | string | 是 | 来源类型 |
| `source_id` | string | 否 | 来源 id |
| `skill_id` | string | 否 | 来源内技能 id |
| `version_id` | string | 否 | 版本 id |
| `origin` | string | 否 | 安装来源 |
| `installed_at` | string | 否 | 安装时间 |
| `updated_at` | string | 否 | 更新时间 |
| `removable` | bool | 是 | 是否可卸载 |
| `consistency` | string | 否 | 一致性 |
| `market_display_name` | string | 否 | 市场展示名 |
| `sync_status` | string | 否 | 仅 prebuilt |

`skill_type` 为 `skillpack` 时追加：

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `member_count` | int | 是 | 成员数 |
| `requested_enabled` | bool | 否 | 请求的启用状态 |
| `config` | object | 否 | 包配置 |
| `blocked_members` | array | 否 | 被挡住的成员 |
- **特殊**：每次列举先把手动拷入 skills 目录、尚未登记的技能补登记为 local。企业版不扫描包内 builtin 目录和 marketplace 未装副本。`version` 优先取 `.archive` 当前版本；企业版没有档案时回落到账本 `version`，再没有则用 `version_id`。账本 `source_type` 为 `user` 或 `prebuilt` 时 `is_builtin` 与 `is_builtin_source` 为 false。

### 11.2 获取技能详情

- **接口名称**：获取技能详情（`skills.get`）
- **请求方法**：`GET`
- **请求路径**：`/api/v1/skills/{name}`

- **请求参数**（Query）：

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `name` | string | 是 | 路径参数，经 `_safe_path_name` |
| `origin` | string | 否 | Query 会转发。handler 不按它消同名歧义 |
| `version` | — | — | 本路由不转发。HTTP 读到的始终是 workspace 副本 |

定位顺序：workspace 目录名精确匹配 → frontmatter 规范名 → 容器包成员 → marketplace 未装副本 → 白名单内置；同名取扫描到的第一个。

- **返回参数**：frontmatter 全字段，再加下表。企业版没有 `.archive` 当前版本时，`version` 回落到账本 `version`，再没有则用 `version_id`。`skill_type` 为 `skillpack` 时另含 §11.1 的技能包字段，以及 `skillpack.workflow_graph`、`skillpack.members`。安装账本字段与列表相同。

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `content` | string | 是 | 正文。本地相对图片改写为受控预览 URL，不改磁盘 |
| `file_path` | string | 是 | 列表里的 `path` 在详情中改用此名 |
| `source` | string | 否 | 来源 |
| `display_name` | string | 否 | 展示名 |
| `enabled` | bool | 是 | 是否启用 |
| `config` | object | 否 | 含 `enabled` |
| `version` | string | 否 | 见上文回落顺序 |
| `skill_type` | string | 否 | 含 `skillpack` |
| `is_builtin` | bool | 是 | 账本 `source_type` 为 `user` 或 `prebuilt` 时为 false |
| `is_builtin_source` | bool | 是 | 同上 |
| `proprietary` | bool | 否 | 是否专有 |
| `has_evolutions` | bool | 否 | 是否有演进 |
- **常见错误**：`SKILL_NOT_FOUND`；SkillPack 元数据损坏 → `SKILL_INVALID_METADATA`。`SKILL_VERSION_NOT_FOUND` / `SKILL_VERSION_CONTENT_INVALID` 只在 handler 收到非空 `version` 时出现，当前 HTTP 路由到不了。

### 11.3 列出技能文件

- **接口名称**：列出技能文件（`skills.files.list`）
- **请求方法**：`GET`
- **请求路径**：`/api/v1/skills/{name}/files`

- **请求参数**（Query）：

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `name` | string | 是 | strip 非空 + `_safe_path_name`。技能名（仅 workspace 副本） |
| `version` | 任意 | 条件拒绝 | **键存在且值非 None（含空串）即拒绝**："skills.files.list 不接受 version 参数"。显式不支持版本查询 |

- **返回参数**：隐藏 `.archive/`，跳过 symlink 与越根条目，按路径小写排序。

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `name` | string | 是 | 技能名 |
| `files` | array | 是 | 每项含 `path`（POSIX 相对路径）、`type`（`file` 或 `directory`）、`size`、`mime_type` |
- **常见错误**：仅 `SKILL_NOT_FOUND`（不安全 name 走无 code 的 ValueError——**本方法不会触发 SKILL_UNSAFE_PATH**）。

### 11.4 读取技能文件

- **接口名称**：读取技能文件（`skills.files.get`）
- **请求方法**：`GET`
- **请求路径**：`/api/v1/skills/{name}/files/content`

- **请求参数**（Query）：

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `name` | string | 是 | strip 非空 + `_safe_path_name`。技能名（仅 workspace 副本） |
| `path` | string | 是 | strip 非空；安全校验：拒绝空、绝对路径、`..`、首段 `.archive`、越根、symlink（文件或任一父目录）、目录、硬链接（nlink>1）。文件相对路径 |
| `version` | 任意 | 条件拒绝 | 同 files.list |

- **返回参数**：文本（`text/*`，或后缀白名单、不超过 512KB 且 utf-8 可解码）带 `encoding` 与 `content`；否则带 `download_url`（600 秒，绑定会话）。

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `name` | string | 是 | 技能名 |
| `path` | string | 是 | 文件相对路径 |
| `type` | string | 是 | 固定 `file` |
| `mime_type` | string | 是 | MIME |
| `size` | int | 是 | 字节数 |
| `encoding` | string | 否 | 文本时为 `utf-8` |
| `content` | string | 否 | 文本正文 |
| `download_url` | string | 否 | 非文本时的下载地址 |
- **常见错误**：`SKILL_UNSAFE_PATH` / `SKILL_NOT_FOUND`（超 512KB 不报错，静默走 download_url）。

### 11.5 启停技能

- **接口名称**：启停技能（`skills.toggle`）
- **请求方法**：`POST`
- **请求路径**：`/api/v1/skills/actions/toggle`

- **请求参数**（Body）：

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `name` | string | 是 | 空 → `{success:false, detail:"缺少参数: name"}`；`_safe_path_name`。技能名 |
| `enabled` | **bool（严格）** | 是 | `isinstance(enabled, bool)` 不满足即拒（HTTP 也不强转）——**字符串 "true" 被拒**。目标启停状态 |
| `dry_run` | bool（真值） | 否 | 缺省 false；**字符串 "false" 为真 → 进入探测模式**。不落任何状态，仅返回关联技能包 |
| `origin` | string | 否 | 缺省 null；strip。精确匹配安装账本（单机版 prebuilt 拦截定位；企业版写 plugin enabled） |

- **返回参数**：`dry_run` 与正式写入的字段不同。SkillPack 另附 §11.1 的技能包投影。

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `success` | bool | 是 | 是否成功 |
| `name` | string | 是 | 技能名 |
| `enabled` | bool | 是 | 目标启停状态 |
| `parent_skillpacks` | array | dry_run | 关联技能包名 |
| `config` | object | 正式写入 | 含 `enabled` |
| `detail` | string | 正式写入 | `配置已更新；下次 reload / rebuild / 新会话后执行面生效。` |
- **常见错误**：单机版 prebuilt → `{success:false, error_code:"prebuilt_not_toggleable"}`；**含缺失/损坏成员的技能包拒绝启用**（disabled 成员不阻塞）；SkillPack 元数据损坏 → `SKILL_INVALID_METADATA`；清单锁忙 → `code:"SKILL_INVENTORY_BUSY"`。成功后**重建 agent 实例**。

### 11.6 卸载技能

- **接口名称**：卸载技能（`skills.uninstall`）
- **请求方法**：`POST`
- **请求路径**：`/api/v1/skills/actions/uninstall`

- **请求参数**（Body）：

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `name` | string | 是 | **HTTP 映射路径**：缺失 / `null` / 空串 → HTTP **400**、`ok=false`、`error.code=BAD_REQUEST`（消息含 `REST 路径缺占位符 ['name']`，由 `RestAssemblyError` 映射，不到达 AgentServer）；**WS/RPC 已进入 skill_manager 时**：空 → `{success:false, detail:"缺少参数: name"}`；`_safe_path_name` 失败时回退从 origin 尾段提取再校验。技能名 |
| `origin` | string | 否 | 缺省 null；strip。企业版按 origin 精确删除同名多条中的指定一条 |

- **返回参数**：普通路径与企业 entity 路径字段不同。

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `success` | bool | 是 | 固定 `true` |
| `restorable` | bool | 普通路径 | 是否已做成员备份 |
| `name` | string | 企业 entity | 已卸载的技能名 |
- **常见错误**：HTTP 映射缺 `name` → **400 / BAD_REQUEST**（见上，与业务体 `{success:false, detail}` 不同）；prebuilt（及企业版 builtin）→ `{success:false, error_code:"prebuilt_not_removable"}`；源码内置 → `{success:false, detail:"内置技能不允许删除"}`（无码）；被有效 SkillPack 引用 → `code:"SKILL_REFERENCED_BY_PACK"` + `referencing_skillpacks[]`；锁忙 → `SKILL_INVENTORY_BUSY`。
- **副作用**：内置校验通过后先做**成员备份**到包内 `_member_backup/`（`_` 前缀使扫描跳过；失败仅告警，restorable=false）；成功后仅轻量刷新 skill rails、**不重建实例**。

### 11.7 从本地导入技能

- **接口名称**：从本地导入技能（`skills.import_local`）
- **请求方法**：`POST`
- **请求路径**：`/api/v1/skills/actions/import-local`

- **请求参数**（Body）：

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `download_token` | string | 与 `path` **二选一** | 同传或全空 → `SKILL_INVALID_PACKAGE`"download_token 与 path 必须且只能提供一个"；token 经校验+过期检查+会话绑定（`_session_id` 由分发层注入）；指向文件须为 `.zip`/`.skill`/`.skill.zip`。`send_file_to_user` 签发的短期令牌导入 |
| `path` | string | 与 `download_token` 二选一 | 本地分支须**绝对路径**（支持 `~` 展开、拒 symlink 与黑名单根）；URL 分支**仅 HTTPS + host 白名单**（默认 `*.obs.*.myhuaweicloud.com`，env `IMPORT_LOCAL_ALLOWED_DOWNLOAD_HOSTS` 覆盖）、`allow_redirects=False`、超时默认 60s（env `IMPORT_LOCAL_REMOTE_TIMEOUT`）。本地绝对路径（zip/skill 包、单 SKILL.md、含 SKILL.md 目录）或 https 归档 URL |
| `force` | bool（真值） | 否 | 缺省 false；**字符串 "false" 为真 → 覆盖**（⚠️ 与 import_upload 的宽松解析不同）。同名已存在时是否覆盖；不覆盖 → `SKILL_IMPORT_OVERWRITE_REQUIRED` |
| `checksum_sha256` | string | 否 | 缺省 ""；仅 URL 分支校验（小写 hex 比对）。不匹配 → `{success:false, detail:"下载文件校验失败（SHA256 不匹配）"}`（**无 code**） |

- **返回参数**：新装时 `version` 为 `null`。

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `success` | bool | 是 | 固定 `true` |
| `skill` | object | 是 | `name`、`description`、`version`、`skill_type`、`source`、`workspace_path` |
- **常见错误**：`SKILL_DOWNLOAD_TOKEN_INVALID` / `SKILL_INVALID_PACKAGE`（坏 zip/无 SKILL.md）/ `SKILL_UNSAFE_PATH`（zip slip/symlink）/ `SKILL_FILE_TOO_LARGE`（解包配额：总 100MB、5000 文件、单文件 32MB）/ `SKILL_IMPORT_OVERWRITE_REQUIRED` / `SKILL_BUILTIN_READ_ONLY` / `SKILL_NAME_CONFLICT`（企业版覆盖 prebuilt）。成功后**重建 agent 实例**。

### 11.8 上传导入技能

- **接口名称**：上传导入技能（`skills.import_upload`）
- **请求方法**：`POST`
- **请求路径**：`/api/v1/skills/actions/import-upload`

- **请求参数**（Body）：

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `path` | string | 是 | strip 非空（缺 → `SKILL_INVALID_PACKAGE`）；`resolve(strict=True)` 须存在且为普通文件；扩展名**仅 `.zip`**（`.skill`/`.skill.zip` 显式拒绝）；**>50MB → `SKILL_FILE_TOO_LARGE`**。HTTP 上传产物临时路径（`/file-api/skills/upload-temp` 保留待后续 RPC） |
| `overwrite` | bool | 否 | 缺省 false；**宽松字符串解析**："1"/"true"/"yes"/"on" 小写后才为真——"false" 为假（与 force 不同）。同名已存在且 false → `SKILL_ALREADY_EXISTS`（注意：本方法冲突码是 ALREADY_EXISTS，区别于 import_local 的 OVERWRITE_REQUIRED） |

- **返回参数**：与 `skills.import_local` 相同。`origin` 固定 `file-api:upload`。

### 11.9 列出技能源

- **接口名称**：列出技能源（`skills.source.providers`）
- **请求方法**：`GET`
- **请求路径**：`/api/v1/skills/sources`
- **请求参数**：无业务必填项。

列出已注册的技能源，包含 `enabled=false` 的来源。不返回 endpoint、token 或密钥。

- **返回参数**：没有 `source` 别名。禁用来源仍列出，但不能搜索或安装。`capabilities` 为已排序字符串数组，例如 `search`、`check_updates`、`get_artifact`。

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `success` | bool | 是 | 固定 `true` |
| `providers` | array | 是 | 来源列表 |

`providers` 元素：

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `source_id` | string | 是 | 来源 id |
| `provider_type` | string | 是 | 提供方类型 |
| `display_name` | string | 是 | 展示名 |
| `enabled` | bool | 是 | 是否启用 |
| `priority` | int | 是 | 优先级 |
| `capabilities` | array | 是 | 能力名 |

### 11.10 搜索技能源

- **接口名称**：搜索技能源（`skills.source.search`）
- **请求方法**：`GET`
- **请求路径**：`/api/v1/skills/sources/search`

- **请求参数**（Query）：

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `source_id` | string | 是 | 非空。已注册来源 ID |
| `q` | string | 否 | 缺省空串。关键词 |
| `page` | int | 否 | 缺省 1，必须 ≥ 1 |
| `page_size` | int | 否 | 缺省 20，必须 1–100 |

- **返回参数**：`skills` 与 `items` 相同。`total`、`next_page` 未知时为 `null`。候选项空值省略。不输出 `summary`、`labels`、`versions`、`downloadable`。

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `success` | bool | 是 | 业务是否成功 |
| `source` | string | 否 | 来源展示名 |
| `source_id` | string | 是 | 来源 id |
| `items` | array | 是 | 候选项，字段见下表 |
| `skills` | array | 是 | 与 `items` 相同 |
| `total` | int | 否 | 未知时为 `null` |
| `page` | int | 是 | 当前页 |
| `page_size` | int | 是 | 页大小 |
| `count` | int | 是 | 本页条数 |
| `next_page` | int | 否 | 未知时为 `null` |

候选项稳定字段：

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `source_id` | string | 是 | 来源 id |
| `skill_id` | string | 是 | 来源内技能 id |
| `version_id` | string | 是 | 版本 id |
| `name` | string | 是 | 技能名 |
| `display_name` | string | 否 | 展示名 |
| `short_description` | string | 否 | 短描述 |
| `version` | string | 否 | 版本号 |
| `icon_uri` | string | 否 | 图标 |
| `tags` | array | 否 | 标签 |
| `category_name` | string | 否 | 分类 |
| `all_versions` | array | 否 | 全部版本 |

`metadata` 里下列键会提升到候选项顶层：`namespace`、`slug`、`canonical_slug`、`owner_display_name`、`homepage`、`rating_*`、`download_count`、`updated_at`、`previous_version`、`fingerprint`、`accessible`、`asset_type`。
- **常见错误**：HTTP 200、`success:false`，带 `error_code` 与 `error_message`。缺 `source_id` → `missing_params`；`page` / `page_size` 非法 → `invalid_params`；来源未注册 / 禁用 / 无 search 能力 → `source_not_found` / `source_disabled` / `source_capability_unsupported`。远端 HTTP 成功但条目缺少 `skill_id`、`version_id` 或 `name` → `source_response_invalid`。连接失败或来源无法启动 → `source_unavailable`。

### 11.11 从技能源安装

- **接口名称**：从技能源安装（`skills.source.install`）
- **请求方法**：`POST`
- **请求路径**：`/api/v1/skills/sources/actions/install`

- **请求参数**（Body）：

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `source_id` | string | 是 | 非空。稳定来源 ID |
| `skill_id` | string | 是 | 非空。来源内 Skill ID。与 `source_id`、`version_id` 缺一即 `missing_params` |
| `version_id` | string | 是 | 非空。精确制品版本 ID |
| `display_name` | string | 否 | 缺省 `""`，截断 200。市场展示名，写入安装记录 |
| `version` | string | 否 | 缺省 `""`，截断 100。制品描述未提供版本时的回退值 |
| `author` | string | 否 | 缺省 `""`，截断 200。制品描述未提供作者时的回退值 |
| `force` | **bool（严格）** | 否 | 缺省 false。必须是 JSON 布尔，字符串 `"true"` / `"false"` → `invalid_params`。同一 `source_id+skill_id` 已安装且未置 true → `skill_already_installed` |

- **返回参数**：`skill` 只保留非 null 键。`display_name` 为空或等于 `name` 时，用 `market_display_name` 回填。

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `success` | bool | 是 | 固定 `true` |
| `skill` | object | 是 | 见下表 |

`skill`：

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `installation_id` | string | 否 | 安装记录 id |
| `name` | string | 否 | 技能名 |
| `declared_name` | string | 否 | 声明名 |
| `source_type` | string | 否 | 来源类型 |
| `source_id` | string | 否 | 来源 id |
| `skill_id` | string | 否 | 来源内技能 id |
| `version_id` | string | 否 | 版本 id |
| `version` | string | 否 | 版本号 |
| `enabled` | bool | 否 | 是否启用 |
| `installed` | bool | 否 | 是否已安装 |
| `removable` | bool | 否 | 是否可卸载 |
| `consistency` | string | 否 | 一致性 |
| `author` | string | 否 | 作者 |
| `market_display_name` | string | 否 | 市场展示名 |
| `display_name` | string | 否 | 展示名 |
- **常见错误**：HTTP 200、`success:false`，带 `error_code` 与 `error_message`。同名但属于另一条安装记录、与内置目录撞名，或 `force` 覆盖预置技能 → `skill_name_conflict`。制品描述缺少下载 URL → `artifact_descriptor_invalid`。下载失败、跳转被拒或大小不符 → `artifact_download_failed`。摘要不一致 → `artifact_checksum_mismatch`。验签失败 → `artifact_signature_invalid`。坏包 → `invalid_package`。

### 11.12 检查技能更新

- **接口名称**：检查技能更新（`skills.updates.check`）
- **请求方法**：`GET`
- **请求路径**：`/api/v1/skills/updates`

- **请求参数**（Query）：

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `source_id` | string | 否 | 缺省检查全部具备 `source_id`、`skill_id`、`version_id` 的安装记录。传入时只查这一个来源。HTTP 不转发 `source_ids` |

- **返回参数**：单个来源检查失败时顶层仍为 `success: true`，失败写在对应条目的 `error_code`。条目值为 null 时省略该键。没有 `downloadable`。向来源查询失败（例如返回 5xx 或网络错误）时，该条 `has_update` 为 `false`，`remote_status` 为 `unknown`，表示当时无法判断远端状态。可访问但不可下载时 `remote_status` 为 `not_downloadable`，同样不提示更新。

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `success` | bool | 是 | 固定 `true` |
| `items` | array | 是 | 更新条目 |
| `count` | int | 是 | 条目数 |

`items` 元素：

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `installation_id` | string | 否 | 安装记录 id |
| `name` | string | 否 | 技能名 |
| `source_id` | string | 否 | 来源 id |
| `skill_id` | string | 否 | 来源内技能 id |
| `current_version_id` | string | 否 | 当前版本 id |
| `current_version` | string | 否 | 当前版本号 |
| `latest_version_id` | string | 否 | 最新版本 id |
| `latest_version` | string | 否 | 最新版本号 |
| `has_update` | bool | 是 | 是否有更新。来源失败时为 `false` |
| `fingerprint_matched` | bool | 否 | 指纹是否一致 |
| `accessible` | bool | 否 | 是否可访问 |
| `remote_status` | string | 否 | `available`：可下载。`no_access`：不可访问。`not_downloadable`：能查到但不可下载。`removed`：远端已无该技能。`unknown`：查询来源失败，无法判断远端状态。只有 `available` 且存在可下载的新版本时，`has_update` 才为 `true` |
| `error_code` | string | 否 | 该来源失败时的错误码 |
| `checked_at` | string | 否 | 检查时间 |

### 11.13 更新技能

- **接口名称**：更新技能（`skills.update`）
- **请求方法**：`POST`
- **请求路径**：`/api/v1/skills/actions/update`

- **请求参数**（Body）：

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `source_id` | string | 是 | 非空。稳定来源 ID |
| `skill_id` | string | 是 | 非空。来源内 Skill ID。与 `source_id`、目标版本缺一即 `missing_params` |
| `target_version_id` | string | 条件 | 与 `version_id` 至少提供一个。优先读 `target_version_id`，缺省回退 `version_id` |
| `expected_current_version_id` | string | 否 | 缺省不核对。仅在目标版本与账本当前 `version_id` 不同时生效；不一致 → `skill_version_conflict` |
| `display_name` / `version` / `author` | string | 否 | 与安装相同，只在真正重新安装时写入 |

- **返回参数**：目标版本等于当前 `version_id` 时不下载，`skill` 为安装账本全字段加上 `installed`、`enabled`、`removable`、`consistency`（prebuilt 另有 `sync_status`）。目标版本不同时 `force=true` 走安装，`skill` 与 `skills.source.install` 的精简子集相同。未找到该 `source_id+skill_id` 为 `skill_not_found`。失败为 HTTP 200、`success: false`，带 `error_code` 与 `error_message`。

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `success` | bool | 是 | 是否成功 |
| `skill` | object | 否 | 成功时的安装记录。字段见上文 |

---

## 12. 专家包与专家团

### 12.1 列出专家包

- **接口名称**：列出专家包（`agent_templates.list`）
- **请求方法**：`GET`
- **请求路径**：`/api/v1/agent-templates`

- **请求参数**（Query）：

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `filter` / `query` / `cache_mode` / `refresh` | — | 否 | 与「列出专家团」相同 |
| `include_team_compatibility` | bool | 否 | **严格 `is True`**（字符串 "true" 无效）；仅给**本地卡**附加 `teamCompatible:{leader:bool, member:bool}`（member=false 当存在 AGENT.md）。Team 兼容标记 |

- **返回参数**：可另带顶层 `cache`。`connection_state`：没有 connector 时，已安装为 `connected`，否则 `disconnected`；有 connector 时对各 MCP 状态取与——任一 `connecting` 则为 `connecting`，全部 `connected` 则为 `connected`，否则 `disconnected`。

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `templates` | array | 是 | 专家包卡片 |
| `cache` | object | 否 | 走缓存时出现 |

本地卡片：

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `id` | string | 是 | 包 id |
| `displayName` | string | 是 | 展示名 |
| `displayDescription` | string | 否 | 展示描述 |
| `category` | string | 否 | 分类 |
| `tags` | array | 否 | 标签 |
| `source` | string | 是 | 来源 |
| `avatar` | string | 否 | 头像 |
| `installed` | bool | 是 | 是否已安装 |
| `connection_state` | string | 是 | 连接状态，见上文 |
| `teamCompatible` | object | 否 | 仅请求打开兼容标记时出现：`leader`、`member` |
| `runtime` | object | 否 | 含 `provider_name` |

Hub 卡片另含 `packageName`、`version`，`source` 为 `hub`，`installed` 为 `false`，`connection_state` 为 `disconnected`。

### 12.2 专家包详情

- **接口名称**：专家包详情（`agent_templates.show`）
- **请求方法**：`GET`
- **请求路径**：`/api/v1/agent-templates/{id}`

- **请求参数**（Query）：

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `id` | string | 是 | `name` 别名；Hub id 先查状态店映射。模板 ID |

- **返回参数**：Hub 未装卡另含 `packageName`。

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `template` | object | 是 | 见下表 |

`template`：

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `id` | string | 是 | 包 id |
| `displayName` | string | 是 | 展示名 |
| `displayDescription` | string | 否 | 展示描述 |
| `source` | string | 是 | 来源 |
| `avatar` | string | 否 | 头像 |
| `version` | string | 否 | 版本 |
| `details` | string | 否 | 详情 |
| `tags` | array | 否 | 标签 |
| `skills` | array | 否 | 技能 |
| `tools` | array | 否 | 工具 |
| `rails` | array | 否 | rails |
| `mcps` | array | 否 | 连接器 |
| `persona` | string | 否 | 人设 |
| `installed` | bool | 是 | 是否已安装 |
| `connection_state` | string | 是 | 连接状态 |
| `pending_connectors` | array | 否 | 未就绪的 connector |
| `quickInputs` | array | 否 | 快捷输入 |
| `packageName` | string | 否 | 仅 Hub 未装卡 |

### 12.3 列出专家包文件

- **接口名称**：列出专家包文件（`agent_templates.file.list`）
- **请求方法**：`GET`
- **请求路径**：`/api/v1/agent-templates/{id}/files`
- **请求参数**（Query）：路径中的 `id`
- **返回参数**：

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `tree` | array | 是 | 目录项为 `path`、`type: "dir"`、`children`；文件项为 `path`、`type: "file"`、`size`、`previewable` |
- **说明**：与专家团文件列表共用同一套预览缓存。

### 12.4 读取专家包文件

- **接口名称**：读取专家包文件（`agent_templates.file.read`）
- **请求方法**：`GET`
- **请求路径**：`/api/v1/agent-templates/{id}/files/content`
- **请求参数**（Query）：

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `path` | string | 是 | 包内相对路径 |

- **返回参数**：文本带 `content`；PDF 的 `content` 为 `null`，另给 `download_url`。

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `path` | string | 是 | 包内相对路径 |
| `content` | string | 否 | 文本正文。PDF 为 `null` |
| `download_url` | string | 否 | 仅 PDF |

### 12.5 安装专家包

- **接口名称**：安装专家包（`agent_templates.install`）
- **请求方法**：`POST`
- **请求路径**：`/api/v1/agent-templates/{id}/actions/install`

- **请求参数**（Body）：

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `id` | string | 是 | strip 非空。包 ID |

- **说明**：**connector 就绪门**：manifest 声明的 connector 有未连接项时失败，不写入已安装；通过后 `installed` 为 `true`。整体 120 秒超时，超时报「安装超时，请稍后重试」。企业白名单门在安装前。external harness 包另校验：manifest 不得含 tools/rails/subagents。

- **返回参数**：connector 就绪且安装成功时，`data` 通常为已安装卡片（与列表/详情字段一致）。connector 未就绪时失败：

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `error` | string | 否 | connector 未就绪时的失败原因 |
| `pending_connectors` | array | 否 | 尚未连接的 connector |

### 12.6 卸载专家包

- **接口名称**：卸载专家包（`agent_templates.uninstall`）
- **请求方法**：`POST`
- **请求路径**：`/api/v1/agent-templates/{id}/actions/uninstall`

- **请求参数**（Body）：

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `id` | string | 是 | strip 非空。包 ID |

- **说明**：先卸载运行中的会话实例，只查 local / built_in，不回收 connector 的 MCP 记录。
- **返回参数**：

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `notice` | string | 否 | 声明过 connector 时为「本装备依赖的 connector 仍保持连接，可在 MCP 管理页断开」。否则响应为 `{}` |

### 12.7 列出专家团

- **接口名称**：列出专家团（`agent_groups.list`）
- **请求方法**：`GET`
- **请求路径**：`/api/v1/agent-groups`

- **请求参数**（Query）：

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `filter` | string | 否 | 缺省不过滤；枚举 `builtin`（source==builtin）/`local`（source==local 或 builtin/hub 且已装）/`builtin+hub`（source∈{builtin,hub}）/`mine`（source==local 或已装）；其它值忽略；**filter∈{local,mine} 时不请求 Hub**。来源过滤 |
| `query` | string | 否 | 缺省不过滤；空格分词 AND 匹配 name/displayName/description/category/tags（casefold）。关键词 |
| `cache_mode` | string | 否 | 缺省=直连 Hub 分页搜索（≤100 页）；**仅 "prefer_cache" 且 query 为空时走缓存**（TTL 600s）。目录缓存 |
| `refresh` | bool（真值） | 否 | 缺省 false。仅 prefer_cache 模式生效，强制重载 |

- **返回参数**：Hub 拉取失败时只返回本地卡。可另带顶层 `cache`。Hub 卡与本地卡同构，但 `source` 为 `hub`，`installed` 为 `false`，`members` 与 `skills` 为 `[]`。

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `agentGroups` | array | 是 | 专家团卡片 |
| `cache` | object | 否 | 走缓存时出现 |

本地卡片：

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `id` | string | 是 | 包 id |
| `name` | string | 是 | 包名 |
| `displayName` | string | 是 | 展示名 |
| `displayDescription` | string | 否 | 展示描述 |
| `category` | string | 否 | 分类 |
| `tags` | array | 否 | 标签 |
| `source` | string | 是 | 来源 |
| `installed` | bool | 是 | 是否已安装 |
| `avatar` | string | 否 | 头像 |
| `memberCount` | int | 是 | 成员数 |
| `members` | array | 是 | 每项含 `id`、`agentTemplateId`、`displayName`、`role`、`avatar` |
| `skills` | array | 是 | 每项含 `id`、`displayName` |
| `capabilities` | object | 是 | `canUse`、`canInstall`、`canUninstall`、`canPreviewFiles`、`canEdit`、`canPublish` |

### 12.8 专家团详情

- **接口名称**：专家团详情（`agent_groups.show`）
- **请求方法**：`GET`
- **请求路径**：`/api/v1/agent-groups/{id}`

- **请求参数**（Query）：

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `id` | string | 是 | `name` 兼容别名；解析顺序 local→built_in→resources。专家团包 ID |

- **返回参数**：不存在为 not found；Hub 身份不匹配为 `HUB_ASSET_NOT_FOUND`。`group` 等于列表卡片，再加上下表。

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `group` | object | 是 | 列表卡片加详情字段 |

详情在列表卡片之外追加：

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `version` | string | 否 | 版本 |
| `updatedAt` | string | 否 | manifest 修改时间 |
| `details` | string | 否 | README 或 description |
| `persona` | string | 否 | 人设 |
| `leaderId` | string | 是 | 固定 `leader` |
| `quickInputs` | array | 否 | 快捷输入 |
| `disabledRuntimes` | array | 否 | 不可用的运行时 |

### 12.9 列出专家团文件

- **接口名称**：列出专家团文件（`agent_groups.file.list`）
- **请求方法**：`GET`
- **请求路径**：`/api/v1/agent-groups/{id}/files`

- **请求参数**（Query）：

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `id` | string | 是 | strip 非空。包 ID |

- **返回参数**：隐藏点文件和 symlink 不列出。Hub 包先映射到本地定义，没有定义时下载 ZIP 预览。

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `tree` | array | 是 | 目录项为 `path`、`type: "dir"`、`children`；文件项为 `path`、`type: "file"`、`size`、`previewable` |

### 12.10 读取专家团文件

- **接口名称**：读取专家团文件（`agent_groups.file.read`）
- **请求方法**：`GET`
- **请求路径**：`/api/v1/agent-groups/{id}/files/content`
- **请求参数**（Query）：

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `path` | string | 否 | 包内相对路径，缺省按空路径 |

- **返回参数**：文本带 `content`；PDF 的 `content` 为 `null`，另给 `download_url`。

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `path` | string | 是 | 包内相对路径 |
| `content` | string | 否 | 文本正文。PDF 为 `null` |
| `download_url` | string | 否 | 仅 PDF |

### 12.11 创建专家团

- **接口名称**：创建专家团（`agent_groups.create`）
- **请求方法**：`POST`
- **请求路径**：`/api/v1/agent-groups`

- **请求参数**（Body）：

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `id` | string | 是 | `_reject_package_name`（违规 → `AGENT_GROUP_NAME_INVALID`）。包 ID |
| `name` | string | 是 | 非空 strip；casefold 全库查重 → `AGENT_GROUP_DUPLICATE`。展示名 |
| `description` / `persona` | string | 是 | 非空。persona 写入 manifest instruction |
| `leaderId` | string | 是 | 非空 + 包名校验；缺失 → `AGENT_GROUP_LEADER_REQUIRED`；须为已存在的 Team 兼容专家模板。领队模板 ID |
| `memberIds` | list[string] | 是（必须为 list） | 缺失/非 list → `AGENT_GROUP_MEMBERS_REQUIRED`；逐项校验（见错误码总表）。成员模板 ID 列表 |
| `skills` | list[string] | 否（但必须为 list） | 每项须为工作区已存在 skill；去重。复制进包 `skills/` |
| `quickInputs` | list[string] | 否 | 双语化 {zh,en} |
| `tags` | list[{zh, en, id?}] | 否 | zh/en 非空 |
| `category` | string | 否 | 缺省 "" |
| **禁止字段** | — | — | `model/mcps/pluginNames/apiKey/apiBase/path` 任一存在即报 `unsupported agent_group field` |

- **返回参数**：创建后为未安装定义，`installed` 为 `false`，`source` 为 `local`。

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `id` | string | 是 | `package_id` |
- **成员模板校验**：找不到 → `AGENT_GROUP_MEMBER_NOT_FOUND`；package_type 错 → `AGENT_GROUP_TEMPLATE_INVALID`；Team 加载失败 → `AGENT_GROUP_MEMBER_INCOMPATIBLE`；成员含 AGENT.md → `AGENT_GROUP_MEMBER_AGENT_MD`。

### 12.12 上传导入专家包 / 专家团

企业版上传本地专家或专家团 zip 分三步：先经 `/file-api/upload-obs` 上传到本租户 OBS（见 §9.2），再调用 `assets.stage_url` 暂存，最后调用 `assets.import` 导入。两个接口都要求当前 Agent 模板开启 `upload_local_expert`（上下文字段 `allow_local_expert_upload`），由网关在转发前校验，查询失败按拒绝处理。

**暂存资产包**

- **接口名称**：暂存资产包（`assets.stage_url`）
- **请求方法**：`POST`
- **请求路径**：`/api/v1/assets/actions/stage-url`

- **请求参数**（Body）：

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `url` | string | 是 | 本租户 OBS 预签名 URL。只允许读取本租户对象前缀下的对象，越界报 `ASSET_UNSAFE_PATH` |
| `name` | string | 是 | 文件名，非法文件名拒绝 |

- **返回参数**：

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `path` | string | 是 | 受控暂存路径，传给 `assets.import` |

**导入资产包**

- **接口名称**：导入资产包（`assets.import`）
- **请求方法**：`POST`
- **请求路径**：`/api/v1/assets/import`

- **请求参数**（Body）：

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `path` | string | 是 | `assets.stage_url` 返回的暂存路径 |
| `kind` | string | 是 | `agent_template`（专家）或 `agent_group`（专家团），须与包内容一致 |

- **返回参数**：

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `kind` | string | 是 | 实际导入的类型 |
| `id` | string | 是 | 包 ID |
| `pending_connectors` | list[string] | 否 | 尚未连接的 connector |

- **说明**：导入结束（成功或失败）后服务端删除暂存包；未发起导入的暂存包 1 小时后回收。重导入内置专家团返回 `ASSET_BUILTIN_READ_ONLY`。

**错误码**：

| code | HTTP | 触发条件 |
| --- | --- | --- |
| `ASSET_KIND_REQUIRED` | 400 | 未带 `kind` |
| `ASSET_KIND_NOT_ALLOWED` | 403 | `kind` 不是专家 / 专家团，或与包内容不一致 |
| `ASSET_UPLOAD_DISABLED` | 403 | 当前 Agent 模板未开启 `upload_local_expert` |
| `ASSET_UPLOAD_UNAUTHORIZED` | 401 | 管理面拒绝用户凭据 |
| `ASSET_UPLOAD_FORBIDDEN` | 403 | 用户无权访问该 Agent 上下文 |
| `ASSET_UPLOAD_POLICY_UNAVAILABLE` | 503 | 凭据或上下文缺失，或管理面不可达 |
| `ASSET_INVALID_PACKAGE` / `ASSET_UNSAFE_PATH` / `ASSET_CREDENTIAL_DETECTED` | 400 | 包结构非法 / 路径或 URL 越界 / 包内含凭据 |
| `ASSET_ALREADY_EXISTS` | 409 | 同 ID 资产已存在 |
| `ASSET_BUILTIN_READ_ONLY` | 403 | 与内置资产 ID 相同 |
| `ASSET_LIMIT_EXCEEDED` | 413 | 超过体积或文件数限制 |

### 12.13 安装专家团

- **接口名称**：安装专家团（`agent_groups.install`）
- **请求方法**：`POST`
- **请求路径**：`/api/v1/agent-groups/{id}/actions/install`

- **请求参数**（Body）：

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `id` | string | 是 | strip 非空。包 ID |

- **说明**：本地无定义时下载 Hub 资产校验后安装，`installed` 为 `true`。没有 connector 门，也没有超时，和专家包、插件不同。找不到时兜底 `AGENT_GROUP_REQUEST_FAILED`。
- **返回参数**：成功时为 `{}`。

### 12.14 卸载专家团

- **接口名称**：卸载专家团（`agent_groups.uninstall`）
- **请求方法**：`POST`
- **请求路径**：`/api/v1/agent-groups/{id}/actions/uninstall`

- **请求参数**（Body）：

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `id` | string | 是 | strip 非空。包 ID |

- **说明**：先删定义，再停运行中的 organization / expert Team。文件删除失败则不停任何运行时。只查 local / built_in。
- **返回参数**：成功时为 `{}`。

### 12.15 创建专家包

- **接口名称**：创建专家包（`agent_templates.create`）
- **请求方法**：`POST`
- **请求路径**：`/api/v1/agent-templates/actions/create`
- **说明**：管理面配置同步占用 `POST /api/v1/agent-templates`，用户面创建使用 `/actions/create` 子路径。

- **请求参数**（Body）：

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `id` | string | 是 | 包名校验。包 ID |
| `name` / `description` / `persona` | string | 是 | 非空 |
| `skills` | list[string] | 是（可为空列表） | 每项须为已存在 skill |
| `mcps` | list[string] | 否 | connector 名单，去重 |
| `quickInputs` / `tags` | list | 否 | 缺省为空 |

- **返回参数**：成功时为 `{}`。创建后 `source` 为 `local`。

### 12.16 更新专家包

- **接口名称**：更新专家包（`agent_templates.update`）
- **请求方法**：`PUT`
- **请求路径**：`/api/v1/agent-templates/{id}`

- **请求参数**（Body）：同 §12.15 的可选字段，全量覆写。
- **说明**：仅 `local` 包可改；先卸载运行会话中的模板实例，使更新立即生效。
- **返回参数**：成功时为 `{}`。

### 12.17 删除专家包

- **接口名称**：删除专家包（`agent_templates.delete`）
- **请求方法**：`POST`
- **请求路径**：`/api/v1/agent-templates/{id}/actions/delete`
- **说明**：管理面配置同步占用 `DELETE /api/v1/agent-templates/{template_id}`，用户面删除使用 `/actions/delete` 子路径。仅 `local` 包可删；先卸载运行实例，再永久删除。
- **返回参数**：成功时为 `{}`。

---

## 13. 连接器

企业用户使用「我的连接器」和「连接器广场」。我的连接器、聊天扩展面板、智能体编辑器调用 `mcp.list`，`filter` 为 `local`。连接器广场按已下发的连接器源搜索：`mcp.list` 传 `filter=hub` 和该源的 `source_id`，安装走 `mcp.install`。

预置连接器（`source=enterprise`）由管理面下发，会话里直接开关，详情页不提供安装、解绑、卸载。广场连接器为 `source=hub`，自定义连接器为 `source=local`。其余出现在「我的」里的连接器可以走 `show`、`connect`、`wait_auth`、`cancel_connect`、`save_credentials`、`disconnect`。未安装且非预置的条目可以 `install`；Hub 来源的卸载走 `uninstall`，自定义连接器删除走 `delete_custom`。`register_custom` 只有当前 Agent 模板打开了「允许自定义连接器」才会出现入口。

### 13.1 列出连接器

- **接口名称**：列出连接器（`mcp.list`）
- **请求方法**：`POST`
- **请求路径**：`/api/v1/mcp/actions/list`

我的连接器传 `filter=local`。连接器广场传 `filter=hub`，并带所选源的 `source_id`。

- **请求参数**（Body）：

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `filter` | string | 是 | strip+lower。只接受 `hub`、`local`。缺省、`builtin` 或其他值报 `filter must be hub or local`，不静默兜底内置目录。`hub`=所选广场的远端目录；`local`=已连接的广场包（`source=hub`）+ 全部自定义（含已注册未连接，`source=local`）+ 当前 Agent 模板下发的预置（`source=enterprise`） |
| `source_id` | string | `filter=hub` 时必填 | 所选连接器源。缺省报 `source_id is required`；源未注册报 `connector source is not registered`。`filter=local` 不需要 |
| `query` | string | 否 | 缺省 ""；casefold 分词 **AND** 匹配 name/display_name/description/category/tags。搜索词 |
| `cache_mode` | string | 否 | 仅精确 `"prefer_cache"` 且 **query 为空**时走目录缓存并附 `cache`；其他值静默忽略。缓存策略 |
| `refresh` | bool | 否 | **严格 `is True`**——字符串 "true" 不生效。强刷缓存 |

- **返回参数**：`filter=hub` 拉远端目录失败时报错，不回退成内置目录或本地卡片。只安装、尚未连接的广场包留在 `filter=hub` 的结果里（`installed=true`），不进入 `filter=local`。

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `type` | string | 是 | 固定 `list` |
| `items` | array | 是 | 连接器卡片 |
| `cache` | object | 否 | 走缓存时出现 |

`items` 元素：

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `id` | string | 是 | 资产 id |
| `name` | string | 是 | 包名 |
| `package_name` | string | 否 | 包名 |
| `display_name` | string | 否 | 展示名 |
| `description` | string | 否 | 描述 |
| `category` | string | 否 | 分类 |
| `integration_state` | string | 否 | 集成状态 |
| `connection_state` | string | 否 | 连接状态 |
| `has_bundled_skills` | bool | 否 | 是否带捆绑技能 |
| `icon` | string | 否 | 图标 |
| `source` | string | 否 | 来源。预置为 `enterprise`，广场为 `hub`，自定义为 `local`。列表会把历史值 `preset` 规范成 `enterprise` |
| `installed` | bool | 是 | 是否已安装 |
| `version` | string | 否 | 版本 |
| `tags` | array | 否 | 标签 |

`filter=local` 时，同一列表里三类来源对照如下（只保留名称和来源）：

```json
{
  "type": "list",
  "items": [
    { "name": "qa-orders", "source": "enterprise", "installed": true },
    { "name": "qa-vault-east", "source": "hub", "installed": true },
    { "name": "qa-mine", "source": "local", "installed": true }
  ]
}
```

### 13.2 连接器详情

- **接口名称**：连接器详情（`mcp.show`）
- **请求方法**：`POST`
- **请求路径**：`/api/v1/mcp/actions/show`

- **请求参数**（Body）：

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `id` | string | 与 name 二选一（id 优先） | 两者皆空 → `MCP_BAD_REQUEST`。Hub asset id |
| `name` | string | 与 `id` 二选一 | 运行时包名 |

- **返回参数**：`tools` 为空时临时连接回填。找不到时为 `{type: "show_failed", code: "MCP_NOT_FOUND"}`。`item` 脱敏，并含 `tools`、`skills`、`mcp_spec`、`cli_spec_present`、`bundled_skills`。

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `type` | string | 是 | 成功为 `detail` |
| `item` | object | 是 | 连接器详情，字段见上文 |

### 13.3 安装连接器

- **接口名称**：安装连接器（`mcp.install`）
- **请求方法**：`POST`
- **请求路径**：`/api/v1/mcp/actions/install`

- **请求参数**（Body）：

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `id` | string | 是 | strip 非空；包名校验拒绝 `.`/`..`/路径；与 builtin 冲突拒绝。Hub asset id |
| `source_id` | string | 是 | 与广场列表所选源一致。缺省报 `source_id is required` |
| `version_id` | string | 是 | 与列表或详情卡片一致。缺省报 `version_id is required` |
| `package_name` | string | 否 | 下载前包名冲突预检。最终包名以 ZIP 内 `manifest.id` 为准 |

- **返回参数**：同一 `id` 已安装且包目录仍在时幂等返回，不再下载。新装时连接失败不致命，不回滚安装。Hub 资产不存在为 `MCP_INTERNAL`。

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `id` | string | 已安装 | 幂等早退 |
| `name` | string | 已安装 | 幂等早退 |
| `installed` | bool | 已安装 | 固定 `true` |
| `type` | string | 新装 | 固定 `installed` |
| `item` | object | 新装 | 安装后的卡片 |
| `connect` | object | 新装 | `type` 为 `connected`、`auth_required`、`credentials_required`、`connect_failed` 或 `cancelled` |

### 13.4 卸载连接器

- **接口名称**：卸载连接器（`mcp.uninstall`）
- **请求方法**：`POST`
- **请求路径**：`/api/v1/mcp/actions/uninstall`

- **请求参数**（Body）：

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `id` | string | 与 `ids` / `names` 至少提供一个 | 单包卸载。asset id 或包名。服务端会收成单元素列表 |
| `ids` | string 或 string[] | 与 `id` / `names` 至少提供一个 | 批量卸载。优先于 `id` |
| `names` | string 或 string[] | 与 `id` / `ids` 至少提供一个 | `ids` 缺省时的别名 |
| `source_id` | string | 否 | 广场源 ID。传入后，目标不在该源时按未找到处理，不回落到自定义连接器 |

未提供 `id`、`ids`、`names` 时，HTTP 200 且信封 `ok: false`，`code` 为 `MCP_BAD_REQUEST`，`error` 为 `ids is required`。

- **返回参数**：删除 `mcp/mcp_hub/` 下的安装包和 `hub_state.json` 中的安装记录，并清连接状态、捆绑技能已安装副本和本地凭据。单包卸载同样返回 `results` 数组。清凭据和刷新 skill rails 尽力而为。断开连接不走本接口。预置连接器（`source=enterprise`）不可卸载。

业务处理完成后，即使个别条目失败，HTTP 仍为 200，信封 `ok: true`，`data.type` 为 `uninstalled`。顶层 `applied` 只聚合各条 `results[].ok`。live 注销是否生效改由可选的 `results[].applied` 表达。调用方应按 `results[].ok` 判断每一条包是否卸掉；若该条 `ok` 为 `true` 且出现 `results[].applied: false`，表示包已卸，但 live 注销未完成或目录仍被占用，需按该条 `error` 等待下次 reload 或重启后再清理。判断时同时看 `results[].ok` 与可选的 `results[].applied`。

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `type` | string | 是 | 固定 `uninstalled` |
| `applied` | bool | 是 | 全部 `results[].ok` 为 `true` 时为 `true`。任一条失败则为 `false`。live 注销结果见 `results[].applied` |
| `results` | array | 是 | 与请求中的 id 一一对应 |

`results` 元素：

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `id` | string | 是 | 请求中的标识 |
| `ok` | bool | 是 | 该条包是否卸掉。包已卸但 live 注销未完成或目录仍被占用时仍为 `true` |
| `package_name` | string | 否 | 实际包名 |
| `source` | string | 否 | `hub` / `local` / `enterprise` / `builtin`；找不到时可能为空串 |
| `applied` | bool | 否 | 仅在包已卸、但 live 注销失败或目录仍被占用时出现，值为 `false`。此时该条 `ok` 仍为 `true`。顶层 `applied` 仍只按各条 `ok` 聚合：全部条目 `ok` 为 `true` 时顶层为 `true`；若同时有其他条目失败，顶层为 `false` |
| `code` | string | 否 | 失败码，如 `MCP_NOT_FOUND`、`MCP_BAD_REQUEST`、`MCP_BUILTIN_NOT_REMOVABLE`、`MCP_INTERNAL` |
| `error` | string | 否 | 失败或 live 注销未完成的原因 |

- **请求示例（单包）**：

```json
{
  "id": "qa-ea4f1751151e-vault-stdio"
}
```

- **返回示例（单包成功）**：

```json
{
  "type": "uninstalled",
  "applied": true,
  "results": [
    {
      "id": "qa-ea4f1751151e-vault-stdio",
      "ok": true,
      "package_name": "qa-ea4f1751151e-vault-stdio",
      "source": "hub"
    }
  ]
}
```

- **返回示例（目标不存在）**：

```json
{
  "type": "uninstalled",
  "applied": false,
  "results": [
    {
      "id": "missing-connector",
      "package_name": "missing-connector",
      "source": "",
      "ok": false,
      "code": "MCP_NOT_FOUND",
      "error": "mcp 'missing-connector' not found"
    }
  ]
}
```

- **返回示例（预置连接器不可卸载）**：

```json
{
  "type": "uninstalled",
  "applied": false,
  "results": [
    {
      "id": "preset-connector",
      "package_name": "preset-connector",
      "source": "enterprise",
      "ok": false,
      "code": "MCP_BUILTIN_NOT_REMOVABLE",
      "error": "enterprise connector cannot be removed"
    }
  ]
}
```

- **返回示例（包已卸，但 live 注销未完成）**：该条 `ok` 为 `true`，因此顶层 `applied` 为 `true`；live 注销未完成只体现在 `results[0].applied: false`。

```json
{
  "type": "uninstalled",
  "applied": true,
  "results": [
    {
      "id": "qa-ea4f1751151e-vault-stdio",
      "ok": true,
      "package_name": "qa-ea4f1751151e-vault-stdio",
      "source": "hub",
      "applied": false,
      "error": "MCP package directory is still in use; it will be removed after restart"
    }
  ]
}
```

### 13.5 连接

- **接口名称**：连接（`mcp.connect`）
- **请求方法**：`POST`
- **请求路径**：`/api/v1/mcp/actions/connect`

- **请求参数**（Body）：

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `name` | string | 是 | strip 非空 → `MCP_BAD_REQUEST`。包名或自定义 MCP 名 |

- **响应**：按阶段返回下表之一。探测失败为 `{type: "connect_failed", code: "MCP_UNREACHABLE"}`。

| `type` | 说明 |
| --- | --- |
| `connected` | 已连接 |
| `auth_required` | CLI 型含 `auth_url`、`step_index`、`steps_total`、`auth_domain`、`command`、`install`。host-OAuth 型含 `auth_pending`、`host_oauth`、`credential_kind` |
| `credentials_required` | 含 `required_tokens`、`credential_kind`、`title`、`description`、`doc_url` |
| `cancelled` | 与取消请求竞态 |
- **常见错误**：探测失败 → `{type:"connect_failed", code:"MCP_UNREACHABLE"}`（先写 connecting、探测通过才 flip connected，失败回滚）；KeyError → `MCP_NOT_FOUND`；CliConnectError → 结构化 code+runtime+install_cmd。

### 13.6 等待授权

- **接口名称**：等待授权（`mcp.wait_auth`）
- **请求方法**：`POST`
- **请求路径**：`/api/v1/mcp/actions/wait-auth`

- **请求参数**（Body）：

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `name` | string | 是 | strip 非空 |
| `step_index` | int | 否 | 缺省 0；`int` 强转，非数字报错；负数 clamp 0。多步 CLI 起始步 |

- **hold-open 轮询**：CLI 型 **200 次 × 3s ≈ 10 分钟**；host-OAuth 型轮询间隔 1 秒；每轮先查 cancel 标记；多步采用新 step_index 防死循环。
- **返回参数**：超时或失败为 `{type: "connect_failed", code: "MCP_AUTH_FAILED"}`。

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `type` | string | 是 | `connected`、`cancelled` 或 `connect_failed` |

### 13.7 取消连接

- **接口名称**：取消连接（`mcp.cancel_connect`）
- **请求方法**：`POST`
- **请求路径**：`/api/v1/mcp/actions/cancel-connect`

- **请求参数**（Body）：

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `name` | string | 是 | strip 非空 → `MCP_BAD_REQUEST`。包名 |
- **返回参数**：幂等，不改动已经 `connected` 的实例。

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `type` | string | 是 | 固定 `cancelled` |
| `name` | string | 是 | 包名 |

### 13.8 断开连接

- **接口名称**：断开连接（`mcp.disconnect`）
- **请求方法**：`POST`
- **请求路径**：`/api/v1/mcp/actions/disconnect`

- **请求参数**（Body）：

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `name` | string | 是 | strip 非空 → `MCP_BAD_REQUEST`。包名 |
- **返回参数**：找不到为 `MCP_NOT_FOUND`。不删除安装包，也不删除安装记录，之后可直接再连接，不必重新安装。广场包保留 `mcp/mcp_hub/` 下的安装包和 `hub_state.json` 中的安装记录，清掉连接状态、捆绑技能的已安装副本和本地凭据。自定义连接器不删记录，只回到 `registered` 并抹掉凭据。彻底删除广场包走 `mcp.uninstall`，彻底删除自定义连接器走 `mcp.delete_custom`。`item` 脱敏。

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `type` | string | 是 | 固定 `disconnected` |
| `name` | string | 是 | 包名 |
| `applied` | bool | 是 | 断开是否生效 |
| `item` | object | 是 | 脱敏后的卡片 |
| `error` | string | 否 | 失败原因 |

### 13.9 注册自定义连接器

- **接口名称**：注册自定义连接器（`mcp.register_custom`）
- **请求方法**：`POST`
- **请求路径**：`/api/v1/mcp/actions/register-custom`

本接口与单机版共用，参数表仍包含 `stdio`、`command`、`args`。企业版自定义连接器不使用 `stdio`，只使用 `streamable-http` 和 `sse`。直接传入 `stdio` 时服务端仍会接受，不会按版本拒绝。广场安装包不受此限制，包内仍可以是本机进程型 MCP。

- **请求参数**（Body）：

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `name` | string | 是 | strip；与 builtin 包冲突 → `MCP_NAME_CONFLICT`；**其余所有 params 键原样作为 config 透传**。自定义 MCP 名 |
| `transport` | string | 是 | 枚举 {stdio, sse, http, streamable-http, streamable_http}（lower；http/streamable_http 归一化 streamable-http）。传输类型 |
| `command` | string | stdio 必填 | 空 → "stdio transport requires command"。可含整条命令 |
| `args` | list/str | 否 | list 原样；str 单元素；空 → 按空白拆分 command。启动参数 |
| `url` | string | 远程必填 | 空 → "remote transport requires url"。sse/http/streamable-http |
| `headers` / `env` | dict | 否 | 键值强转 str |
| `timeout_s` | number | 否 | >0 才写入，int 截断。超时 |

- **返回参数**：只把状态持久化为 `registered`，不发起连接。编辑已连接实例会先移除旧的 live 实例。`item` 脱敏。

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `type` | string | 是 | 固定 `registered` |
| `name` | string | 是 | 自定义连接器名 |
| `item` | object | 是 | 脱敏后的卡片 |

### 13.10 删除自定义连接器

- **接口名称**：删除自定义连接器（`mcp.delete_custom`）
- **请求方法**：`POST`
- **请求路径**：`/api/v1/mcp/actions/delete-custom`

- **请求参数**（Body）：

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `name` | string | 是 | strip；builtin → `MCP_BAD_REQUEST "cannot be deleted"`。自定义 MCP 名 |
- **返回参数**：没有 state 记录为 `MCP_NOT_FOUND`。

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `type` | string | 是 | 固定 `deleted` |
| `name` | string | 是 | 自定义连接器名 |
| `applied` | bool | 是 | 删除是否生效 |
| `item` | object | 是 | `name`、`removed: true`、`was_connected` |
| `error` | string | 否 | 失败原因 |

### 13.11 保存凭据

- **接口名称**：保存凭据（`mcp.save_credentials`）
- **请求方法**：`POST`
- **请求路径**：`/api/v1/mcp/actions/save-credentials`

- **请求参数**（Body）：

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `name` | string | 是 | strip 非空 |
| `tokens` | dict | 是 | **非空 dict**；value 为 None 静默跳过（不计入 saved_keys）、其余强转 str。Form-B `${VAR}` 占位符填值 |

- **返回参数**：token 不回显。不触发重载，需要再调 connect。

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `type` | string | 是 | 固定 `credentials_saved` |
| `name` | string | 是 | 包名 |
| `saved_keys` | array | 是 | 已保存的键，排序后，不含值为 `null` 的键 |

---

## 14. 工作区

### 14.1 工作区目录

- **接口名称**：工作区目录（`workspace.tree`）
- **请求方法**：`GET`
- **请求路径**：`/api/v1/workspace/tree`

- **请求参数**（Query）：

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `relative_path` | string | 否 | 相对租户根。空表示根目录，不能跳出根 |
| `deletable_only` | bool | 否 | 为真时按「仅可删除」规则过滤当前层。缺省不过滤 |
| `offset` | int | 否 | 仅在 `deletable_only` 且 `relative_path=agent/sessions` 时生效。按已命中的可删会话计数，缺省 `0`，范围 `0`～`100000` |
| `limit` | int | 否 | 仅在 `deletable_only` 且 `relative_path=agent/sessions` 时生效。缺省 `20`，范围 `1`～`100` |
- **返回参数**：目录不存在为 `NOT_FOUND`。路径逃出租户根为 `FORBIDDEN`，消息为 `path escapes tenant root`。`offset` / `limit` 非法时为 `BAD_REQUEST`。

`deletable_only` 为真时：
- 其它目录只返回本层可删条目，以及通往可删区域的祖先目录。可删区域根为 `agent/workspace/projects`、`agent/workspace/todo`、`agent/workspace/prompt_attachment`、`agent/workspace/received_files`、`agent/workspace/uploads`。
- `agent/sessions` 只返回 `uploads` 下确有条目的会话，并分页。会话目录本身 `deletable=false`，可删的是其下 `uploads`。
- 会话目录尚未创建时返回空列表。

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `relative_path` | string | 是 | 当前目录 |
| `entries` | array | 是 | 目录项，见下表 |
| `offset` | int | 否 | 仅 `deletable_only` 且当前目录为 `agent/sessions` 时返回 |
| `limit` | int | 否 | 同上 |
| `has_more` | bool | 否 | 同上。后面还有命中会话时为 `true` |
| `next_offset` | int \| null | 否 | 同上。有下一页时为下一页 `offset`，否则为 `null` |

`entries` 元素：

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `name` | string | 是 | 文件名 |
| `relative_path` | string | 是 | 相对租户根 |
| `is_dir` | bool | 是 | 是否目录 |
| `size_bytes` | int | 否 | 字节数 |
| `mtime_ms` | int | 否 | 修改时间，毫秒 |
| `ctime_ms` | int | 否 | 创建时间，毫秒 |
| `zone` | string | 否 | 所属区域 |
| `deletable` | bool | 是 | 是否可删 |
| `mime_hint` | string | 否 | MIME 提示 |

### 14.2 预览工作区文件

- **接口名称**：预览工作区文件（`workspace.preview`）
- **请求方法**：`GET`
- **请求路径**：`/api/v1/workspace/preview`

- **请求参数**（Query）：

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `relative_path` | string | 是 | 空 → `BAD_REQUEST`。相对租户根文件路径 |
| `max_bytes` | int | 否 | 缺省 512KiB；**硬顶 1MiB**（`min(int(...), 1MiB)`）。只读前 limit+1 字节判定截断 |
- **返回参数**：二进制（含 NUL，或可打印占比低于 85%）或不可解码时 `content` 为 `null`。目录为 `BAD_REQUEST`。

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `relative_path` | string | 是 | 相对租户根 |
| `truncated` | bool | 是 | 是否因 `max_bytes` 截断 |
| `content` | string | 否 | 文本内容。二进制为 `null` |

### 14.3 工作区用量

- **接口名称**：工作区用量（`workspace.usage`）
- **请求方法**：`GET`
- **请求路径**：`/api/v1/workspace/usage`
- **请求参数**（Query，均可选）：

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `force_refresh` | bool | 否 | 为真时 Gateway 转发 Agent 同步 `du`。用户点击刷新时传；首次进入与横幅轮询不传 |
| `session_id` | string | 否 | 真实聊天会话 id |

- **说明**：身份取自请求的 `group_id` / `bot_id` / `user_id`。默认读 Gateway `workspace_quota_usage`。缓存未命中或 `force_refresh` 时再向 Agent 查询并由 Gateway 写库。缓存 `reported_at` 超过 TTL（默认 300 秒，环境变量 `GATEWAY_WORKSPACE_USAGE_CACHE_TTL_SECONDS`）时先返回旧值，再后台刷新。
- **返回参数**：

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `user_id` | string | 是 | 用户 |
| `group_id` | string | 是 | 企业组 |
| `bot_id` | string | 是 | 机器人 |
| `used_bytes` | int | 是 | 已用字节 |
| `limit_bytes` | int | 是 | 配额字节 |
| `percent` | number | 是 | 使用百分比 |
| `status` | string | 是 | `ok`、`warn` 或 `block` |
| `source_policy_id` | string | 否 | 命中的配额策略 |
| `unlimited` | bool | 是 | 是否不限额 |

### 14.4 删除工作区条目

- **接口名称**：删除工作区条目（`workspace.entries.delete`）
- **请求方法**：`DELETE`
- **请求路径**：`/api/v1/workspace/entries`

- **请求参数**（Body）：

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `relative_paths` | list[string] | 是 | 非 list → `BAD_REQUEST 'invalid workspace request'`。逐条独立删除 |
- **返回参数**：可删区域只有 `session_workspace`、`session_todo`、`artifact`。`error` 取 `forbidden_zone`、`bad_path`、`not_found`、`io_error`、`delete_too_deep`（深度 ≥ 32）、`delete_too_many`（超过 5000）。symlink 只删链接，不跟随。

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `results` | array | 是 | 逐条结果 |

`results` 元素：

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `relative_path` | string | 是 | 请求中的路径 |
| `ok` | bool | 是 | 该条是否成功 |
| `error` | string | 否 | 失败原因，枚举见上文 |
| `freed_bytes` | int | 否 | 释放的字节 |

---

## 15. A4P 授权

聊天区在会话已连接时查询待授权，授权卡上可以完成、拒绝或改选。网关经 E2A 转发。Agent 未就绪或缺少 Web 会话时直接拒绝（`AGENT_NOT_READY` / `A4P_WEB_SESSION_REQUIRED`）。

### 15.1 查询待授权

- **接口名称**：查询待授权（`a4p.authorization.pending`）
- **请求方法**：`GET`
- **请求路径**：`/api/v1/a4p/authorization/pending`
- **请求参数**：无

- **返回参数**：没有待授权时 `pending` 为 `null`，否则取该会话最新一条。

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `pending` | object | 否 | 没有待授权时为 `null` |

`pending`：

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `requestId` | string | 是 | 授权请求 id |
| `kind` | string | 是 | 授权类型 |
| `mandate` | object | 否 | 授权委托 |
| `signingOptions` | object | 否 | 签名选项 |
| `uiContext` | object | 否 | 界面上下文 |
| `originalActions` | array | 否 | 原始动作 |
| `preparedActionIndexes` | array | 否 | 已选动作下标 |
| `replacesRequestId` | string | 否 | 被替换的请求 |
| `repreparing` | bool | 否 | 是否正在改选 |

### 15.2 完成授权

- **接口名称**：完成授权（`a4p.authorization.complete`）
- **请求方法**：`POST`
- **请求路径**：`/api/v1/a4p/authorization/actions/complete`
- **请求参数**（Body）：

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `requestId` | string | 是 | 待完成的授权。未知键拒绝，只允许 `requestId`、`session_id` |

- **返回参数**：

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `requestId` | string | 是 | 已完成的授权 |

- **常见错误**：`A4P_NOT_PENDING`、`A4P_ROUTE_MISMATCH`、`A4P_AUTHORIZATION_INVALID`。

### 15.3 拒绝授权

- **接口名称**：拒绝授权（`a4p.authorization.reject`）
- **请求方法**：`POST`
- **请求路径**：`/api/v1/a4p/authorization/actions/reject`
- **请求参数**（Body）：

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `requestId` | string | 是 | 待拒绝的授权 |
| `reason` | string | 否 | 缺省 `User rejected A4P authorization` |

- **返回参数**：

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `requestId` | string | 是 | 已拒绝的授权 |

- **常见错误**：`A4P_NOT_PENDING`、`A4P_ROUTE_MISMATCH`。

### 15.4 改选授权动作

- **接口名称**：改选授权动作（`a4p.authorization.reprepare`）
- **请求方法**：`POST`
- **请求路径**：`/api/v1/a4p/authorization/actions/reprepare`

- **请求参数**（Body）：

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `requestId` | string | 是 | strip 非空；**未知键一律拒绝**（仅允许 session_id/requestId/selectedActionIndexes）。待改选授权请求 |
| `selectedActionIndexes` | int[] | 是 | 非空 list；每项 int 且 0≤i<len(original_actions)；无重复。改选动作索引 |

- **返回参数**：和已选索引一致时原样返回；否则作废旧请求，用新的 `requestId` 再推一条授权。`pending` 字段同 §15.1。

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `pending` | object | 是 | 当前待授权快照，字段同 §15.1 |
- **常见错误**：`A4P_INVALID_SELECTION` / `A4P_NOT_PENDING` / `A4P_ROUTE_MISMATCH` / `A4P_REPREPARE_FAILED` / `A4P_DISABLED`。

---

## 16. 相关文档

### 16.1 链接

- [Gateway 对接管理面接口文档](./gateway对接管理面接口文档.md) — Config Receiver
- [管理面接口文档](./管理面接口文档.md) — 控制台调用的 Manager REST（端口 8765）
- [管理面配置下发生效设计](../设计文档/管理面配置下发生效设计.md) — 同一 `WEB_PORT` 上分路由挂载
- [企业租户 Skill 管理 HTTP 接口文档](./企业租户Skill管理HTTP接口文档.md) — 租户侧 Skill 目录；企业浏览器 HTTP 以**本文**为准
- `agent-gateway/docs/zh/reference/gateway-web-api.md` — WebSocket 全量与个人版 HTTP 参考；**企业 HTTP 行为以本仓库 `web_http_routes.py`、`http_routes/mapped.py` 与 `invoke.py` 写保护为准**

**维护说明**：新增或修改企业用户面 HTTP 路由时，先改代码与单测，再同步更新本文对应章节；勿仅以 `gateway-web-api.md` 或个人版描述代替企业版。

