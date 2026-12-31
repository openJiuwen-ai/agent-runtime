# Gateway 对接管理面接口文档


## 1. 总览


本文只写 Gateway 上对接管理面的 Config Receiver。同端口对接浏览器的 HTTP/SSE 见 [Gateway 对接用户面接口文档](./gateway对接用户面接口文档.md)。


| 项 | 说明 |
| --- | --- |
| 服务 | Gateway 企业版 **Config Receiver**（挂在统一 WEB 宿主） |
| 代码位置 | `jiuwenswarm/gateway/enterprise/config/manager_config/` |
| 默认端口 | `WEB_PORT`，缺省 **19000**（与用户面 WS/HTTP 同端口；原独立 `8775` 已废弃） |
| Base URL | 实例 `gateway_host`（无尾 `/`），如 `http://gateway.sales.svc:19000` |
| 路径前缀 | `/api`；业务写接口在 `/api/v1` |
| 响应信封 | `{ "code": 200, "message": "success", "data": ... }` |
| 调用方 | **仅** Manager 经 `gateway_request`（管理控制台 / 用户面不直连） |
| 鉴权 | Link mTLS / link-binding；管理面 path 不匹配则 HTTP **403** `LINK_BINDING_MISMATCH` |


**与 Manager REST 对照**


| 维度 | Manager REST | Gateway Config Receiver |
| --- | --- | --- |
| 调用方 | 管理控制台 / 运维脚本 | Manager `gateway_request` |
| 配置权威 | 是（读以 Manager DB 为准；写先推 Gateway 再落库） | 否（下发副本，写入企业库 GDB） |
| 身份 | JWT + 本地授权表 | 内网 / TLS / Link 绑定 |
| 模板 `template_id` | 创建时由服务端生成 UUID | Body **必带**已有 `template_id`（或策略的 `policy_id` / 规则的 `rule_id`） |
| 读接口 | 有列表 / 详情 | 模板与多数应用配置 **无** GET/列表；用量等少数只读接口除外 |


配置下发与 Runtime 通知见 [配置下发及生效设计](../设计文档/配置下发及生效设计.md)。


---



## 2. 公共约定



### 2.1 鉴权

管理面 Config Receiver 路径由中间件 `link_binding_guard` 校验（`LinkMTLSConfig.from_env()`）：


| 结果 | HTTP | Body |
| --- | --- | --- |
| 通过 | 进入业务 | — |
| 绑定/证书不匹配 | **403** | `{ "ok": false, "error": { "code": "LINK_BINDING_MISMATCH", "message": "..." } }`（**非** `{code,message,data}` 信封） |


受保护前缀（`_MANAGER_PATH_PREFIXES`）包括：各类 `*-templates`、`a2a-access-policies`、`instance-agent-resources`、`instance-data-lifecycle`、`workspace-quota/`、`team-quota/`、`team-swarmflow/`、`logging`、`task-memory`、`memory`、`cron-policy`、`user-preference-default`、`model-response-language-default`、`audit-log`、`log-masking-rules`。

- `GET /api/health`、`GET /api/v1/ready` **不在**上述前缀内，可供探活。
- 业务 Body **不再**做验签/解密（`deps.py`）；历史环境变量 `GATEWAY_CONFIG_VERIFY_*` / `GATEWAY_CONFIG_DEC_*` 见设计文档，勿当作当前 Handler 行为。


### 2.2 统一响应

```json
{
  "code": 200,
  "message": "success",
  "data": null
}
```


| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `code` | int | 业务码，成功为 `200` |
| `message` | string | 文案，成功多为 `success` |
| `data` | object \| array \| null | 业务结果；删除类多为 `null` |


| HTTP | 含义 |
| --- | --- |
| 200 | 成功 |
| 400 | 业务校验失败（`detail`） |
| 403 | Link 绑定失败（见上） |
| 404 | 资源不存在（如 PATCH / 查询目标未找到；DELETE 类接口默认幂等返回 200） |
| 422 | Body Schema 校验失败（如必填缺失、类型不符、长度/范围越界） |
| 500 | 少数内部失败（如默认语言 upsert） |
| 503 | 配额用量等依赖不可用 |


探活接口直接返回对象，**不**包信封。


### 2.3 调用形态

```text
{METHOD}  {gateway_host}/api/v1/...
Content-Type: application/json
# 经 Manager gateway_request + Link mTLS
```

- Manager 客户端：`manager_config_push/client.py` → `gateway_request(cluster_id, method, path, business)`。
- 写接口 Body 为**业务字段本身**（无外层 sync 信封）；历史字段 `cluster_id` 若传入会被忽略。
- **DELETE** 与无业务字段的写接口：Body 传 `{}`（`SyncEnvelopeOnlyBody`）。
- **PATCH**：仅更新客户端**显式传入**的字段（`exclude_unset`）；未传不改；对 NOT NULL 列勿传 `null`。


### 2.4 模板类通用约定

- **形态**：仅同步写——`POST` 创建、`PATCH /{id}` 更新、`DELETE /{id}` 删除；**无**列表/详情。
- **ID**：创建 Body **必须**带 Manager 已生成的 `template_id`（A2A 访问策略为 `policy_id`）。
- **路径参数**：`template_id` / `policy_id` / `rule_id` / `resource_id` 长度 1–100（规则 ID 上限 64）。
- **副作用**：多数写成功后 `trigger_runtime_config_update()`，通知 Runtime `config_refresh`；**例外**：`cron-policy`、`user-preference-default`、`model-response-language-default`、配额策略/用量、`instance-data-lifecycle` 不走该通知（或按各自服务约定）。工作区配额策略 `PUT` / `DELETE` 成功后，Gateway 向本集群已知 AgentServer 广播 `workspace.quota_policy.refresh`，见 §18.1、§18.2。


| 操作 | 方法 | 路径模式 |
| --- | --- | --- |
| 创建 / 全量 upsert | `POST` 或 `PUT` | `/api/v1/{collection}` |
| 更新 | `PATCH` | `/api/v1/{collection}/{id}` |
| 删除 | `DELETE` | `/api/v1/{collection}/{id}`（Body `{}`） |


### 2.5 下发流程（Manager → Gateway）

```text
Manager REST 写
  → 组装 business JSON（含已有 template_id 等）
  → gateway_request(jid, METHOD, "/api/v1/...", business)
       → Link mTLS 访问实例 gateway_host
       → 解析响应 data
  → 成功后再写 Manager DB
```


---



## 3. 系统



### 3.1 健康检查

- **接口名称**：健康检查
- **请求方法**：`GET`
- **请求路径**：`/api/health`
- **鉴权**：无（不在管理面 path 守卫内）
- **请求参数**：无
- **返回参数**：


| 字段名 | 类型 | 说明 |
| --- | --- | --- |
| `status` | string | 固定 `ok` |


- **返回示例**：

```json
{ "status": "ok" }
```

说明：Manager 实例探活使用本路径；**不**包 `{code,message,data}` 信封。



### 3.2 就绪检查

- **接口名称**：就绪检查
- **请求方法**：`GET`
- **请求路径**：`/api/v1/ready`
- **鉴权**：无
- **返回参数**：


| 字段名 | 类型 | 说明 |
| --- | --- | --- |
| `status` | string | 固定 `ready` |


- **返回示例**：

```json
{ "status": "ready" }
```


---



## 4. 模型模板（`/api/v1/model-templates`）

写成功后触发 Runtime 配置刷新。



### 4.1 创建模型模板

- **接口名称**：创建模型模板
- **请求方法**：`POST`
- **请求路径**：`/api/v1/model-templates`
- **请求参数**（Body）：


| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `template_id` | string | 是 | Manager 已生成，1–100 |
| `template_name` | string | 是 | 1–128 |
| `api_base` | string | 是 | 1–512 |
| `api_key` | string | 是 | 1–4096 |
| `model_id` | string | 是 | 1–128 |
| `model_provider` | string | 是 | 1–64 |
| `description` | string | 否 | ≤512 |
| `model_type` | string[] | 否 | — |
| `parameters` | object | 否 | 推理参数 |
| `timeout` | int | 否 | `>=1` |
| `retry_count` | int | 否 | `>=0` |
| `verify_ssl` | bool | 否 | — |
| `enabled` | bool | 否 | — |
| `data` | object | 否 | 可含 `headers`（对象，键值均为字符串；最多 50 项） |


- **返回参数**：`data` 为创建结果
- **请求示例**：

```json
{
  "template_id": "a1000001-0000-4000-8000-0000000000m1",
  "template_name": "兜底-经济型",
  "description": "Fallback Agent 使用",
  "model_type": ["default"],
  "api_base": "https://api.openai.com/v1",
  "api_key": "sk-demo-global",
  "model_id": "gpt-4o-mini",
  "model_provider": "openai",
  "parameters": { "temperature": 0.7, "max_tokens": 4096 },
  "verify_ssl": true,
  "enabled": true,
  "data": {}
}
```

- **返回示例**：

```json
{
  "code": 200,
  "message": "success",
  "data": {
    "template_id": "a1000001-0000-4000-8000-0000000000m1",
    "template_name": "兜底-经济型",
    "enabled": true
  }
}
```



### 4.2 更新模型模板

- **接口名称**：更新模型模板
- **请求方法**：`PATCH`
- **请求路径**：`/api/v1/model-templates/{template_id}`
- **路径参数**：`template_id`
- **请求参数**（Body）：与创建相同业务字段，**均可选**（partial）；不可改 `template_id`
- **返回参数**：`data` 多为 `null`
- **请求示例**：

```json
{
  "template_name": "兜底-经济型-改",
  "enabled": false
}
```



### 4.3 删除模型模板

- **接口名称**：删除模型模板
- **请求方法**：`DELETE`
- **请求路径**：`/api/v1/model-templates/{template_id}`
- **请求参数**（Body）：`{}`
- **返回参数**：`data` 为 `null`
- **返回示例**：

```json
{
  "code": 200,
  "message": "success",
  "data": null
}
```


---



## 5. Embedding 模板（`/api/v1/embedding-templates`）



### 5.1 创建 Embedding 模板

- **请求方法**：`POST`
- **请求路径**：`/api/v1/embedding-templates`
- **请求参数**（Body）：


| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `template_id` | string | 是 | 1–100 |
| `template_name` | string | 是 | 亦接受别名 `name` |
| `api_base` | string | 是 | — |
| `api_key` | string | 是 | — |
| `model_id` | string | 是 | — |
| `model_provider` | string | 是 | — |
| `description` | string | 否 | ≤512 |
| `parameters` | object | 否 | — |
| `client_config` | object | 否 | — |
| `enabled` | bool | 否 | — |
| `data` | object | 否 | — |


- **请求示例**：

```json
{
  "template_id": "e1000001-0000-4000-8000-0000000000e1",
  "template_name": "默认 Embedding",
  "api_base": "https://api.openai.com/v1",
  "api_key": "sk-embed",
  "model_id": "text-embedding-3-small",
  "model_provider": "openai",
  "enabled": true
}
```



### 5.2 更新 / 删除

- **更新**：`PATCH /api/v1/embedding-templates/{template_id}`，Body 为 partial 业务字段
- **删除**：`DELETE /api/v1/embedding-templates/{template_id}`，Body `{}`


---



## 6. 扩展配置模板（`/api/v1/extension-config-templates`）



### 6.1 创建扩展配置模板

- **请求方法**：`POST`
- **请求路径**：`/api/v1/extension-config-templates`
- **请求参数**（Body）：


| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `template_id` | string | 是 | — |
| `template_name` | string | 是 | — |
| `component` | string | 是 | 1–32 |
| `hook_type` | string | 是 | 1–32 |
| `hook_config` | object | 是 | 见下表 |
| `description` | string | 否 | — |
| `custom_config` | object | 否 | — |
| `enabled` | bool | 否 | — |
| `data` | object | 否 | — |


`hook_config`：


| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `handler` | string | 是 | 兼容字段。接口仍要求非空字符串，Gateway 不会调用它。 |
| `params` | object | 否 | — |
| `schedule` | string | 条件 | `hook_type=schedule` 时必填；合法 cron（5/6/7 段） |
| `data` | object | 否 | — |


- **请求示例**：

```json
{
  "template_id": "x1000001-0000-4000-8000-0000000000x1",
  "template_name": "定时清理",
  "component": "agent",
  "hook_type": "schedule",
  "hook_config": {
    "handler": "cleanup",
    "schedule": "0 */5 * * *"
  },
  "enabled": true
}
```



### 6.2 更新 / 删除

- **更新**：`PATCH /api/v1/extension-config-templates/{template_id}`
- **删除**：`DELETE /api/v1/extension-config-templates/{template_id}`，Body `{}`


---



## 7. 预置 Skill 模板（`/api/v1/skill-prebuilt-templates`）



### 7.1 创建预置 Skill 模板

- **请求方法**：`POST`
- **请求路径**：`/api/v1/skill-prebuilt-templates`
- **请求参数**（Body）：


| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `template_id` | string | 是 | — |
| `template_name` | string | 是 | — |
| `skill_id` | string | 是 | 1–512 |
| `description` | string | 否 | — |
| `package_url` | string | 否 | 合法 http(s) URL，≤2048；空串视为未填 |
| `source_id` | string | 否 | ≤64 |
| `version_id` | string | 否 | ≤128 |
| `enabled` | bool | 否 | — |
| `data` | object | 否 | — |


- **请求示例**：

```json
{
  "template_id": "s1000001-0000-4000-8000-0000000000s1",
  "template_name": "代码审阅 Skill",
  "skill_id": "code-review",
  "package_url": "https://skillhub.example.com/packages/code-review.zip",
  "enabled": true
}
```



### 7.2 更新 / 删除

- **更新**：`PATCH /api/v1/skill-prebuilt-templates/{template_id}`
- **删除**：`DELETE /api/v1/skill-prebuilt-templates/{template_id}`，Body `{}`


---



## 8. 源配置模板（`/api/v1/source-config-templates`）

写成功后触发 Runtime 配置刷新。技能源、连接器源、插件源共用本接口，用 `kind` 区分。Manager 在 Agent 模板引用该模板、或已引用模板发生变更时推送。


### 8.1 创建源配置模板

- **请求方法**：`POST`
- **请求路径**：`/api/v1/source-config-templates`
- **请求参数**（Body）：


| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `template_id` | string | 是 | Manager 已生成，1–100 |
| `template_name` | string | 是 | 1–128 |
| `kind` | string | 是 | `skill` / `connector` / `plugin` |
| `source_entry` | object | 是 | 须含非空 `source_id`、`provider_type`。Gateway 不要求 `options.display_name` 与 `download_policy.allowed_hosts`；Manager 下发时会带上这两项 |
| `description` | string | 否 | ≤512 |
| `enabled` | bool | 否 | 缺省 `true` |
| `data` | object | 否 | — |


- **请求示例**：

```json
{
  "template_id": "sc100001-0000-4000-8000-00000000hub1",
  "template_name": "企业技能广场",
  "kind": "skill",
  "enabled": true,
  "source_entry": {
    "source_id": "customer-hub",
    "provider_type": "swarmskillhub",
    "endpoint_ref": "https://skills.example.com",
    "options": {
      "display_name": "企业技能广场"
    },
    "download_policy": {
      "allowed_hosts": [
        "skills.example.com",
        "artifacts.example.com"
      ]
    }
  }
}
```



### 8.2 更新 / 删除

- **更新**：`PATCH /api/v1/source-config-templates/{template_id}`
- **删除**：`DELETE /api/v1/source-config-templates/{template_id}`，Body `{}`
- **说明**：目标不存在时 HTTP `404`。


---


## 9. 专家包模板（`/api/v1/expert-package-templates`）



### 9.1 创建专家包模板

- **请求方法**：`POST`
- **请求路径**：`/api/v1/expert-package-templates`
- **请求参数**（Body）：


| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `template_id` | string | 是 | — |
| `template_name` | string | 是 | — |
| `packages` | array | 是 | 至少 1 项，见下表 |
| `description` | string | 否 | — |
| `enabled` | bool | 否 | — |


`packages[]`：


| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `kind` | string | 是 | `agent_template` / `agent_group` |
| `asset_id` | string | 是 | 1–128 |
| `version` | string | 否 | ≤64，默认 `""` |


- **请求示例**：

```json
{
  "template_id": "p1000001-0000-4000-8000-0000000000p1",
  "template_name": "销售专家包",
  "packages": [
    { "kind": "agent_template", "asset_id": "agent-sales", "version": "1.0.0" }
  ],
  "enabled": true
}
```



### 9.2 更新 / 删除

- **更新**：`PATCH /api/v1/expert-package-templates/{template_id}`；`packages` 可整表替换（至少 1 项）
- **删除**：`DELETE /api/v1/expert-package-templates/{template_id}`，Body `{}`


---



## 10. 安全护栏模板（`/api/v1/permissions-templates`）



### 10.1 创建安全护栏模板

- **请求方法**：`POST`
- **请求路径**：`/api/v1/permissions-templates`
- **请求参数**（Body）：


| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `template_id` | string | 是 | — |
| `template_name` | string | 是 | — |
| `body` | object | 是 | 完整 `permissions` 段，结构对齐 `config.yaml::permissions` |
| `description` | string | 否 | — |
| `enabled` | bool | 否 | — |
| `data` | object | 否 | — |


- **请求示例**：

```json
{
  "template_id": "perm-0001",
  "template_name": "默认护栏",
  "body": {
    "default": "deny",
    "rules": []
  },
  "enabled": true
}
```



### 10.2 更新 / 删除

- **更新**：`PATCH /api/v1/permissions-templates/{template_id}`
- **删除**：`DELETE /api/v1/permissions-templates/{template_id}`，Body `{}`


---



## 11. MCP 模板（`/api/v1/mcp-templates`）

企业模板仅允许**远程** MCP；本地 stdio 不开放。



### 11.1 创建 MCP 模板

- **请求方法**：`POST`
- **请求路径**：`/api/v1/mcp-templates`
- **请求参数**（Body）：


| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `template_id` | string | 是 | — |
| `template_name` | string | 是 | — |
| `mcp_entry` | object | 是 | 见下；条目级 `enabled` 会被丢弃（开关只认模板行） |
| `description` | string | 否 | — |
| `enabled` | bool | 否 | — |
| `data` | object | 否 | — |


`mcp_entry`：


| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `name` | string | 是 | 非空 |
| `transport` | string | 是 | `sse` / `http` / `streamable-http` / `streamable_http`；`http` 与 `streamable_http` 存盘归一为 `streamable-http` |
| `url` | string | 是 | 远程 URL |


- **请求示例**：

```json
{
  "template_id": "mcp-0001",
  "template_name": "文档 MCP",
  "mcp_entry": {
    "name": "docs",
    "transport": "streamable-http",
    "url": "https://mcp.example.com/docs"
  },
  "enabled": true
}
```



### 11.2 更新 / 删除

- **更新**：`PATCH /api/v1/mcp-templates/{template_id}`
- **删除**：`DELETE /api/v1/mcp-templates/{template_id}`，Body `{}`


---



## 12. Agent 模板（`/api/v1/agent-templates`）



### 12.1 创建 Agent 模板

- **请求方法**：`POST`
- **请求路径**：`/api/v1/agent-templates`
- **请求参数**（Body）：


| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `template_id` | string | 是 | — |
| `template_name` | string | 是 | — |
| `template_ref` | object | 否 | `dict[str, list[str]]`，缺省 `{}`；服务端会规范化。可含 `a2ui`、`recommendation` 等槽位，单值槽最多一条 |
| `description` | string | 否 | — |
| `enabled` | bool | 否 | — |
| `data` | object | 否 | — |


- **请求示例**：

```json
{
  "template_id": "agent-0001",
  "template_name": "销售助手",
  "template_ref": {
    "model": ["a1000001-0000-4000-8000-0000000000m1"],
    "mcp": ["mcp-0001"]
  },
  "enabled": true
}
```



### 12.2 更新 / 删除

- **更新**：`PATCH /api/v1/agent-templates/{template_id}`
- **删除**：`DELETE /api/v1/agent-templates/{template_id}`，Body `{}`


---



## 13. A2A 出站模板（`/api/v1/a2a-outbound-templates`）

`credential.operation=replace` 时会按 `data.network_policy` 做网络目标校验；失败 **400**（`A2A credential sync blocked by network access settings`）。



### 13.1 创建 A2A 出站模板

- **请求方法**：`POST`
- **请求路径**：`/api/v1/a2a-outbound-templates`
- **请求参数**（Body）：


| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `template_id` | string | 是 | 1–100 |
| `template_name` | string | 是 | — |
| `source_url` | string | 是 | 合法 http(s) URL |
| `card_path` | string | 是 | 同源绝对路径（如 `/.well-known/agent-card.json`），禁止 `..` / query / fragment |
| `agent_card` | object | 是 | 须含非空 `name` |
| `card_fingerprint` | string | 是 | 1–128 |
| `card_revision` | int | 是 | `>=1` |
| `selected_interface` | object | 是 | 须含 `protocol_binding`、`protocol_version`、合法 `url` |
| `connect_timeout_seconds` | float | 是 | `>0` |
| `sync_wait_seconds` | float | 是 | `>0` |
| `enabled` | bool | 是 | — |
| `credential` | object | 是 | 见下；创建时 **禁止** `operation=keep` |
| `updated_at` | datetime | 是 | — |
| `description` | string | 否 | — |
| `data` | object | 否 | 可含 `network_policy` |


`credential`：


| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `operation` | string | 是 | `keep` / `replace` / `clear` |
| `value` | string | 条件 | 仅 `replace` 时必填；禁止 `ENC:v1:` 前缀 |


- **请求示例**：

```json
{
  "template_id": "a2a-out-0001",
  "template_name": "外部客服 Agent",
  "source_url": "https://partner.example.com",
  "card_path": "/.well-known/agent-card.json",
  "agent_card": { "name": "partner-agent", "description": "demo" },
  "card_fingerprint": "fp-abc",
  "card_revision": 1,
  "selected_interface": {
    "protocol_binding": "JSONRPC",
    "protocol_version": "0.3",
    "url": "https://partner.example.com/a2a"
  },
  "connect_timeout_seconds": 10,
  "sync_wait_seconds": 30,
  "enabled": true,
  "credential": { "operation": "replace", "value": "token-plain" },
  "updated_at": "2026-10-29T08:00:00+00:00",
  "data": { "network_policy": {} }
}
```



### 13.2 更新 A2A 出站模板

- **请求方法**：`PATCH`
- **请求路径**：`/api/v1/a2a-outbound-templates/{template_id}`
- **请求参数**（Body）：业务字段均可选；`credential` 为 `null`/省略表示不改凭证；`operation=keep` 在更新时合法



### 13.3 删除 A2A 出站模板

- **请求方法**：`DELETE`
- **请求路径**：`/api/v1/a2a-outbound-templates/{template_id}`
- **请求参数**（Body）：`{}`


---



## 14. A2A 访问策略（`/api/v1/a2a-access-policies`）

路径参数名为 `{template_id}`（工厂统一），业务主键字段为 **`policy_id`**。



### 14.1 创建访问策略

- **请求方法**：`POST`
- **请求路径**：`/api/v1/a2a-access-policies`
- **请求参数**（Body）：


| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `policy_id` | string | 是 | 1–100 |
| `policy_name` | string | 是 | — |
| `mode` | string | 是 | `allowlist` / `denylist` |
| `member_template_ids` | string[] | 否 | 默认 `[]`；服务端去重保序 |
| `enabled` | bool | 是 | — |
| `revision` | int | 是 | `>=1` |
| `updated_at` | datetime | 是 | — |
| `description` | string | 否 | — |
| `data` | object | 否 | — |


- **请求示例**：

```json
{
  "policy_id": "a2a-pol-0001",
  "policy_name": "销售出站白名单",
  "mode": "allowlist",
  "member_template_ids": ["a2a-out-0001"],
  "enabled": true,
  "revision": 1,
  "updated_at": "2026-10-29T08:00:00+00:00"
}
```



### 14.2 更新 / 删除

- **更新**：`PATCH /api/v1/a2a-access-policies/{template_id}`（路径 ID 即 `policy_id`）
- **删除**：`DELETE /api/v1/a2a-access-policies/{template_id}`，Body `{}`


---



## 15. 实例 Agent 资源（`/api/v1/instance-agent-resources`）

按 `resource_id` **upsert**；写成功后触发 Runtime 刷新。



### 15.1 Upsert 实例 Agent 资源

- **接口名称**：Upsert 实例 Agent 资源
- **请求方法**：`POST`
- **请求路径**：`/api/v1/instance-agent-resources`
- **请求参数**（Body）：


| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `resource_id` | string | 是 | 1–100 |
| `ref_template_id` | string | 是 | 引用的 Agent 模板 ID |
| `resource_name` | string | 是 | 1–128 |
| `resource_desc` | string | 否 | ≤512 |
| `match_expr` | any | 否 | 选路表达式；须通过 Gateway `validate_match_expr` |
| `granted_by` | string | 否 | ≤64 |
| `enabled` | bool | 否 | 默认 `true` |
| `expires_at` | datetime | 否 | — |
| `data` | object | 否 | — |


说明：`created_at` / `updated_at` 由服务层写入，不在 Body 中。

- **请求示例**：

```json
{
  "resource_id": "iar-0001",
  "ref_template_id": "agent-0001",
  "resource_name": "销售 Bot",
  "match_expr": [],
  "enabled": true
}
```



### 15.2 删除实例 Agent 资源

- **请求方法**：`DELETE`
- **请求路径**：`/api/v1/instance-agent-resources/{resource_id}`
- **请求参数**（Body）：`{}`
- **返回参数**：`data` 为 `null`


---



## 16. 实例数据生命周期（`/api/v1/instance-data-lifecycle`）



### 16.1 Purge 本机实例数据

- **接口名称**：实例数据生命周期
- **请求方法**：`POST`
- **请求路径**：`/api/v1/instance-data-lifecycle`
- **请求参数**（Body）：


| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `op` | string | 否 | 仅支持 `"purge"`（默认）；其它值 **400** |


- **行为**：清空本 Gateway 企业库中的实例级配置与相关表（不可逆；每网关独立 DB）。涵盖模板、实例资源、工作区/团队配额、SwarmFlow 策略、日志脱敏、内容脱敏、logging/task-memory/memory/audit/cron/user_preference 等；细节见 `InstanceDataLifecycleService`。
- **副作用**：**不**调用 `trigger_runtime_config_update`
- **请求示例**：

```json
{ "op": "purge" }
```

- **返回示例**：

```json
{
  "code": 200,
  "message": "success",
  "data": {
    "op": "purge",
    "purged": true
  }
}
```

说明：`data` 形态以服务返回为准。Manager 删除实例时经 `gateway_request` 调用本接口。


---



## 17. 应用配置



### 17.1 Logging（`/api/v1/logging`）

#### 写入/更新

- **请求方法**：`PUT`
- **请求路径**：`/api/v1/logging`
- **请求参数**（Body）：


| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `level` | string | 否 | 默认 `INFO`，1–16 |
| `console_level` | string | 否 | — |
| `gateway` | string | 否 | — |
| `channel` | string | 否 | — |
| `agent_server` | string | 否 | — |
| `full` | string | 否 | — |


- **副作用**：触发 Runtime 刷新
- **请求示例**：

```json
{
  "level": "INFO",
  "console_level": "WARNING",
  "gateway": "INFO",
  "channel": "INFO",
  "agent_server": "DEBUG",
  "full": null
}
```

#### 删除

- **请求方法**：`DELETE`
- **请求路径**：`/api/v1/logging`
- **请求参数**（Body）：`{}`



### 17.2 Task Memory（`/api/v1/task-memory`）

#### 写入/更新

- **请求方法**：`PUT`
- **请求路径**：`/api/v1/task-memory`
- **请求参数**（Body）：


| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `enabled` | bool | 否 | 默认 `false` |
| `llm_model` | string | 否 | ≤256 |
| `embedding_model` | string | 否 | ≤256 |
| `api_key` | string | 否 | ≤512 |
| `api_base` | string | 否 | ≤1024 |
| `retrieval_algo` | string | 否 | ≤64 |
| `summary_algo` | string | 否 | ≤64 |


- **副作用**：触发 Runtime 刷新

#### 删除

- **请求方法**：`DELETE` `/api/v1/task-memory`，Body `{}`



### 17.3 Memory（`/api/v1/memory`）

#### 写入/更新

- **请求方法**：`PUT`
- **请求路径**：`/api/v1/memory`
- **请求参数**（Body）：


| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `body` | object | 是 | 对齐 `config.yaml::memory`（`mode` / `engine` / `forbidden_memory_definition` / `external` 等） |


- **副作用**：触发 Runtime 刷新
- **请求示例**：

```json
{
  "body": {
    "mode": "local",
    "engine": {}
  }
}
```

#### 删除

- **请求方法**：`DELETE` `/api/v1/memory`，Body `{}`



### 17.4 Cron Policy（`/api/v1/cron-policy`）

界面同时运行中的定时任务上限；**不**触发 Runtime `config_refresh`。

#### 写入/更新

- **请求方法**：`PUT`
- **请求路径**：`/api/v1/cron-policy`
- **请求参数**（Body）：


| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `max_jobs_per_user` | int | 是 | `>=0`；`0` 表示不能再从界面启用 |


- **请求示例**：

```json
{ "max_jobs_per_user": 10 }
```

#### 删除

- **请求方法**：`DELETE` `/api/v1/cron-policy`，Body `{}`



### 17.5 用户偏好默认语言（`/api/v1/user-preference-default`）

写入 Gateway `user_preference` 的 `__default__` 行；**不**触发 Runtime 刷新。

- **请求方法**：`PUT`
- **请求路径**：`/api/v1/user-preference-default`
- **请求参数**（Body）：


| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `preferred_language` | string | 是 | `zh` / `en` |
| `extras` | object \| null | 否 | 未传=不覆盖；显式 `null`=清空；对象=覆盖 |


- **请求示例**：

```json
{
  "preferred_language": "zh",
  "extras": {}
}
```

说明：无对应 DELETE；内部失败可能 **500**。



### 17.5.1 默认模型回复语言（`/api/v1/model-response-language-default`）

写入 Gateway `model_response_language_preference` 的 `__default__` 行；**不**触发 Runtime 刷新。

- **请求方法**：`PUT`
- **请求路径**：`/api/v1/model-response-language-default`
- **请求参数**（Body）：


| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `model_response_language` | string | 是 | `auto` / `zh` / `en` |


- **请求示例**：

```json
{
  "model_response_language": "auto"
}
```

说明：无对应 DELETE；非法取值 **422**，内部失败可能 **500**。



### 17.6 Audit Log（`/api/v1/audit-log`）

#### 写入/更新

- **请求方法**：`PUT`
- **请求路径**：`/api/v1/audit-log`
- **请求参数**（Body）：


| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `body` | object | 是 | 完整可下发 audit-log payload |
| `schema_version` | string | 否 | ≤32 |
| `otel_enabled` | bool | 否 | — |
| `otel_endpoint` | string | 否 | ≤512 |
| `otel_protocol` | string | 否 | ≤16 |
| `data_center` | string | 否 | ≤32 |
| `system_code` | string | 否 | ≤64 |
| `node` | string | 否 | ≤128 |
| `ntp_servers` | array | 否 | — |
| `ntp_sync_interval` | string | 否 | ≤32 |
| `ntp_max_offset_ms` | int | 否 | — |
| `ntp_failover` | bool | 否 | — |
| `source` | string | 否 | 默认 `manager` |
| `revision` | int | 否 | 默认 `1` |


- **副作用**：触发 Runtime 刷新

#### 删除

- **请求方法**：`DELETE` `/api/v1/audit-log`，Body `{}`



### 17.7 日志脱敏规则（`/api/v1/log-masking-rules`）

#### 创建

- **请求方法**：`POST`
- **请求路径**：`/api/v1/log-masking-rules`
- **请求参数**（Body）：


| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `rule_id` | string | 是 | 1–64 |
| `rule_name` | string | 是 | 1–128 |
| `pattern` | string | 是 | 正则，1–512 |
| `description` | string | 否 | ≤512 |
| `replacement` | string | 否 | ≤64；省略/null 时服务层默认 `******` |
| `priority` | int | 否 | 默认 `0` |
| `with_fingerprint` | bool | 否 | 默认 `false` |
| `source` | string | 否 | `builtin` / `custom`，默认 `custom` |
| `enabled` | bool | 否 | 默认 `true` |
| `data` | object | 否 | — |


- **副作用**：触发 Runtime 刷新
- **请求示例**：

```json
{
  "rule_id": "lmr-custom-phone",
  "rule_name": "手机号脱敏",
  "description": "匹配 11 位手机号",
  "pattern": "1\\d{10}",
  "replacement": "******",
  "priority": 10,
  "source": "custom",
  "enabled": true
}
```

#### 更新

- **请求方法**：`PATCH`
- **请求路径**：`/api/v1/log-masking-rules/{rule_id}`
- **请求参数**（Body）：业务字段均可选（partial）

#### 删除

- **请求方法**：`DELETE`
- **请求路径**：`/api/v1/log-masking-rules/{rule_id}`
- **请求参数**（Body）：`{}`


---



## 18. 工作区配额（`/api/v1/workspace-quota`）

一套 Gateway 对应一个集群；策略表**不含** `cluster_id`。详细选路与阈值语义见 [用户空间配额管理设计](../设计文档/用户空间配额管理设计.md)。投影写入或删除成功后，Gateway 通知本集群已知 AgentServer 强制重载进程内策略缓存。通知失败只记日志，不回滚已写入的 Gateway 策略，投影接口仍返回成功。单次超时 5 秒，最多 3 次，只重试失败目标。没有在线 AgentServer 时同样记日志；Pod 启动后会再从库加载。导入等路径在通知未到达时按 60 秒 TTL 再读 Gateway 库。



### 18.1 Upsert 工作区配额策略

- **接口名称**：Upsert 工作区配额策略
- **调用方**：Manager `gateway_request`
- **请求方法**：`PUT`
- **请求路径**：`/api/v1/workspace-quota/policies`
- **请求参数**（Body）：


| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `policy_id` | string | 是 | 1–64 |
| `policy_name` | string | 是 | 1–128，去空白后非空 |
| `priority` | int | 是 | 越小越优先 |
| `limit_bytes` | int | 是 | `>=-1`；`-1` 无限制，`0` 零配额 |
| `enabled` | bool | 是 | — |
| `policy_desc` | string | 否 | ≤512 |
| `match_expr` | any | 否 | 选路；`[]` 为全匹配 |
| `soft_percent` | int | 否 | 0–100，默认 `80`；须 **小于** `hard_percent` |
| `hard_percent` | int | 否 | 0–100，默认 `100` |
| `source` | string | 否 | `manual` / `approval`，默认 `manual` |
| `source_order_num` | string | 否 | 仅 `source=approval` 时保留 |


- **返回参数**：`data` 为 `null`
- **副作用**：不触发 Runtime `config_refresh`。写入成功后向本集群已知 AgentServer 广播 `workspace.quota_policy.refresh`（AgentServer `POST /api/v1/workspace/quota-policies/refresh`）。通知失败不影响本接口成功响应。
- **请求示例**：

```json
{
  "policy_id": "qp_01",
  "policy_name": "销售组个人额度",
  "policy_desc": "销售组织下个人写作者的配额",
  "match_expr": [],
  "priority": 10,
  "limit_bytes": 21474836480,
  "soft_percent": 80,
  "hard_percent": 100,
  "source": "manual",
  "enabled": true
}
```



### 18.2 删除工作区配额策略

- **请求方法**：`DELETE`
- **请求路径**：`/api/v1/workspace-quota/policies/{policy_id}`
- **请求参数**（Body）：`{}`
- **返回参数**：`data` 为 `null`
- **副作用**：不触发 Runtime `config_refresh`。删除成功后同样广播 `workspace.quota_policy.refresh`。目标行已不存在时仍返回成功。通知失败不影响本接口成功响应。



### 18.3 查询本集群用量缓存

- **接口名称**：查询本集群用量
- **请求方法**：`GET`
- **请求路径**：`/api/v1/workspace-quota/usage`
- **鉴权**：Link mTLS（path 在守卫前缀内）
- **说明**：只读 Gateway `workspace_quota_usage` 缓存，**不**访问 Agent；`limit_bytes` / `source_policy_id` / `status` 按本集群策略现算，不写回用量表
- **请求参数**（Query）：


| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `user_id` | string | 否 | 过滤用户 |
| `group_id` | string | 否 | 有则过滤；无组织行可传空串 |
| `bot_id` | string | 否 | 过滤 Bot |
| `limit` | int | 否 | 默认 `20`，1–100；按 `used_bytes` 降序 |


- **返回参数**（`data.items[]`）：`user_id`、`group_id`、`bot_id`、`used_bytes`、`limit_bytes`、`source_policy_id`、`status`、`reported_at`
- **请求示例**：`GET /api/v1/workspace-quota/usage?limit=20`
- **返回示例**：

```json
{
  "code": 200,
  "message": "success",
  "data": {
    "items": [
      {
        "user_id": "u_123",
        "group_id": "g_sales",
        "bot_id": "bot_writer",
        "used_bytes": 5368709120,
        "limit_bytes": 21474836480,
        "source_policy_id": "qp_01",
        "status": "ok",
        "reported_at": "2026-03-17T10:05:00Z"
      }
    ]
  }
}
```


---



## 19. 团队配额（`/api/v1/team-quota`）

本章为 Manager 向目标部署集群 Gateway 下发配置及查询占用的接口。策略与集群的关联由管理面 `PUT /api/v1/instances/{cluster_id}/team-quota/policy` 完成；Gateway 无额外绑定接口，也不提供策略列表接口。管理面列表、删除和用量接口见[管理面接口文档第25章：团队配额](./管理面接口文档.md#team-quota)。



### 19.1 Upsert 团队配额策略

- **请求方法**：`PUT`
- **请求路径**：`/api/v1/team-quota/policies`
- **请求参数**（Body）：


| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `policy_id` | string | 是 | 1–64 |
| `policy_name` | string | 否 | 默认 `team-quota` |
| `policy_desc` | string | 否 | — |
| `match_expr` | string \| string[] \| null | 否 | 身份匹配表达式；空数组表示无条件匹配，非法语法返回 400 |
| `priority` | int | 否 | 默认 `0` |
| `max_teams_per_user` | int | 否 | 1–2147483647，默认 `2147483647`（2147483647=不限制） |
| `max_teammates_per_team` | int | 否 | 1–2147483647，默认 `2147483647`（2147483647=不限制） |
| `max_teams_per_org` | int | 否 | 0–2147483647，默认 `2147483647`（2147483647=不限制；`0` 为旧「不限制」写法，落库前归一为 `2147483647`） |
| `source` | string | 否 | 默认 `manual` |
| `enabled` | bool | 否 | 默认 `true` |

- **错误说明**：
  - Body Schema 校验失败返回 **422**，例如缺少必填 `policy_id`、字段类型不匹配、`policy_id` 超过 64 字符、数值超出字段表范围。
  - 业务校验失败返回 **400**，例如 `match_expr` 语法/引用非法。

- **返回参数**：`data` 为策略行
- **请求示例**：

```json
{
  "policy_id": "tq_01",
  "policy_name": "默认团队配额",
  "max_teams_per_user": 5,
  "max_teammates_per_team": 10,
  "max_teams_per_org": 0,
  "enabled": true
}
```



### 19.2 删除团队配额策略

- **请求方法**：`DELETE`
- **请求路径**：`/api/v1/team-quota/policies/{policy_id}`
- **请求参数**（Body）：`{}`
- **返回参数**：`data` 为 `null`
- **说明**：按 `policy_id` 删除，幂等；目标不存在时仍返回 `200 {"code":200,"message":"success","data":null}`，不返回 404。本接口为内部配置下发幂等接口，不代表管理面 `DELETE /api/v1/instances/{cluster_id}/team-quota/policies/{policy_id}` 的语义（见[管理面接口文档第25章](./管理面接口文档.md#team-quota)）。
- **可观测性**：因删除幂等，HTTP 状态码无法区分「Manager 已同步删除」与「目标原本不存在」；验证 Manager→Gateway 同步结果请检查 Gateway 策略表或同步日志/审计记录。



### 19.3 查询团队用量

- **请求方法**：`GET`
- **请求路径**：`/api/v1/team-quota/usage`
- **请求参数**：无
- **返回参数**：`data` 为本集群团队占用；依赖不可用时 **503**。

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `items` | array | 按 `user_id + group_id + bot_id` 汇总的用户占用 |
| `items[].user_id` / `group_id` / `bot_id` | string | 占用归属身份 |
| `items[].used` / `limit` / `default` | int | 已用团队数、上限、默认值 |
| `items[].teams` | array | 团队明细：`team_id`、`used`（成员占用，含 Leader）、`limit` |
| `count` | int | 用户占用行数 |
| `orgs` | array | 组织汇总，每项为 `group_id`、`used`、`limit`；组织上限 2147483647 表示不限制 |

- **请求示例**：`GET /api/v1/team-quota/usage`
- **返回示例**：`{"code":200,"message":"success","data":{"items":[],"count":0,"orgs":[]}}`


---



## 20. 团队 SwarmFlow 策略（`/api/v1/team-swarmflow/policies`）

集群维度管控 SwarmFlow（动态工作流）的企业策略：能力开关、并行工作流数、Agent 并发与总量上限、Token 预算。管理面「配额管理 → Swarmflow 配置」页新建、编辑、启停、删除策略时，与团队配额同顺序——**先推 Gateway 再落 Manager DB**；网关不可达时整个操作失败。鉴权同 §2.1 管理面 path 守卫（与 `team-quota` 同为 Manager 专用配额接口）。用户文档见 [Swarmflow 配置](../../核心功能/统一管理平台/集群管理/配额管理/Swarmflow配置.md)。

- **落库**：Gateway 共享企业库 `team_swarmflow_policy` 表（要求企业库；未启用共享 team store 时内部失败）。
- **生效方式**：策略解析（match_expr 命中、priority 仲裁）由 AgentServer 进程内在团队启动 / 编排发起时消费，**不**触发 Runtime `config_refresh`。
- **仲裁规则**：已启用且匹配当前身份（user_id / group_id / bot_id）的策略中 `priority` **大者生效**；同优先级时 `updated_at` 新者生效；全部未命中回落到无条件（`match_expr` 为空）的已启用策略，仍无则按引擎默认——用户面不开放动态工作流。

### 20.1 Upsert 团队 SwarmFlow 策略

- **请求方法**：`PUT`
- **请求路径**：`/api/v1/team-swarmflow/policies`
- **请求参数**（Body）：按 `policy_id` 全量 upsert，同 id 覆盖。


| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `policy_id` | string | 是 | 1–64 |
| `policy_name` | string | 否 | 1–128，默认 `team-swarmflow` |
| `policy_desc` | string \| null | 否 | ≤512；null 清空 |
| `match_expr` | any | 否 | 选路表达式，按身份匹配 user_id / group_id / bot_id；`[]` 或缺省为集群默认（无条件全匹配） |
| `priority` | int | 否 | 默认 `0`；**越大越优先**，32 位整数 |
| `swarmflow` | object \| null | 否 | 策略载荷，见下表；null 表示未配置（回落默认） |
| `source` | string | 否 | ≤32，默认 `manual` |
| `enabled` | bool | 否 | 默认 `true`；停用等价于暂不参与仲裁 |


`swarmflow` 载荷（未知键拒绝，返回 400）：


| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `allowed` | bool | 否 | 默认 `true`。允许使用 Swarmflow；false 时用户面不显示启用入口 |
| `default_enabled` | bool | 否 | 默认 `false`。新会话默认启用状态 |
| `max_workflows` | int | 否 | 1–10000，默认 `16`。同时运行工作流上限 |
| `agents_per_run` | int \| null | 否 | 1–10000。单工作流 Agent 数上限；缺省/null 由 Manager 归一为 `8` 后下发 |
| `max_agents_total` | int \| null | 否 | 1–100000。Agent 总量硬上限；缺省/null 由 Manager 归一为 `32` 后下发。须 ≥ `agents_per_run`（Manager 侧在实际修改这两项时校验） |
| `swarmflow_budget` | int \| null | 否 | 1–10000000。本会话 SwarmFlow 运行的总 Token 预算；null 未设置（不下发该键即无专项上限）。注意管理面侧放行到 int32，超出本接口上限时此处 400、保存整体失败 |


- **返回参数**：`data` 为策略行。

| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `policy_id` | string | 是 | 策略 id |
| `policy_name` | string | 是 | 策略名 |
| `match_expr` | any | 是 | 归一后的选路表达式 |
| `priority` | int | 是 | 优先级 |
| `swarmflow` | object \| null | 是 | 策略载荷，结构同请求 |
| `enabled` | bool | 是 | 是否启用 |

- **请求示例**：

```json
{
  "policy_id": "sf_01",
  "policy_name": "默认 Swarmflow 策略",
  "policy_desc": "全员可用",
  "match_expr": [],
  "priority": 10,
  "swarmflow": {
    "allowed": true,
    "default_enabled": false,
    "max_workflows": 16,
    "agents_per_run": 8,
    "max_agents_total": 32,
    "swarmflow_budget": 200000
  },
  "source": "manual",
  "enabled": true
}
```

- **返回示例**：

```json
{
  "code": 200,
  "message": "success",
  "data": {
    "policy_id": "sf_01",
    "policy_name": "默认 Swarmflow 策略",
    "match_expr": [],
    "priority": 10,
    "swarmflow": {
      "allowed": true,
      "default_enabled": false,
      "max_workflows": 16,
      "agents_per_run": 8,
      "max_agents_total": 32,
      "swarmflow_budget": 200000
    },
    "enabled": true
  }
}
```

- **常见错误**：字段越界 / `swarmflow` 含未知键 / `match_expr` 非法为 400（`detail`）；未启用共享企业库时 500。


### 20.2 删除团队 SwarmFlow 策略

- **请求方法**：`DELETE`
- **请求路径**：`/api/v1/team-swarmflow/policies/{policy_id}`
- **请求参数**（Body）：`{}`
- **返回参数**：`data` 为 `null`
- **常见错误**：`policy_id` 为空（strip 后）时 400。删除不存在的 id 同样成功（幂等）。


---

## 21. A2UI 配置模板（`/api/v1/a2ui-templates`）

`enabled` 是配方是否启用，`a2ui_enabled` 才是界面开关。`protocol_version` 只允许 `0.8`。Gateway 与 Manager 一样，会把 `stream_validation_enabled` 固定为 `true`，把 `dev_smoke_tools_enabled` 固定为 `false`。


### 21.1 创建 A2UI 配置模板

- **请求方法**：`POST`
- **请求路径**：`/api/v1/a2ui-templates`
- **请求参数**（Body）：


| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `template_id` | string | 是 | Manager 已生成，1–100 |
| `template_name` | string | 是 | 1–128 |
| `description` | string | 否 | ≤512 |
| `enabled` | bool | 否 | 默认启用 |
| `a2ui_enabled` | bool | 否 | 默认 `false` |
| `protocol_version` | string | 否 | 默认 `0.8` |
| `stream_validation_enabled` | bool | 否 | 可传，落库固定为 `true` |
| `dev_smoke_tools_enabled` | bool | 否 | 可传，落库固定为 `false` |
| `data` | object | 否 | 扩展 |


- **请求示例**：

```json
{
  "template_id": "44083394-2e65-4306-a0d9-6f3fc54cab31",
  "template_name": "客服报名表单",
  "enabled": true,
  "a2ui_enabled": true,
  "protocol_version": "0.8"
}
```


### 21.2 更新 / 删除

- **更新**：`PATCH /api/v1/a2ui-templates/{template_id}`，Body 为 partial 业务字段
- **删除**：`DELETE /api/v1/a2ui-templates/{template_id}`，Body `{}`


---


## 22. 推荐配置模板（`/api/v1/recommendation-templates`）

Gateway 落库时只校验 `model` 是字符串且不超过 128 字，缺省或空字符串也会写入。这只是副本接口的宽松校验，不表示可以不配推荐模型。

管理面创建、更新推荐配置时，Manager 仍要求 `model` 是已存在的模型模板 ID，正常下发时 Body 会带上该 ID。运行面按这个模型生成话题推荐和提示词。如果 Gateway 里的 `model` 为空，或对应模型当前不可用，话题推荐不会生成内容，提示词推荐也不会出现。


### 22.1 创建推荐配置模板

- **请求方法**：`POST`
- **请求路径**：`/api/v1/recommendation-templates`
- **请求参数**（Body）：


| 字段名 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `template_id` | string | 是 | Manager 已生成，1–100 |
| `template_name` | string | 是 | 1–128 |
| `description` | string | 否 | ≤512 |
| `enabled` | bool | 否 | 默认启用 |
| `topic_enabled` | bool | 否 | 默认 `false` |
| `prompt_enabled` | bool | 否 | 默认 `true` |
| `model` | string | 否 | 模型模板 `template_id`，最长 128。Gateway 允许空字符串，但空模型时话题推荐和提示词推荐都不会生效。正常应由 Manager 下发已校验过的模型模板 ID |
| `data` | object | 否 | 扩展 |


- **请求示例**：

```json
{
  "template_id": "ee19310c-5cd1-4acb-8baa-e6fe4c2bd6fb",
  "template_name": "欢迎页话题推荐",
  "topic_enabled": true,
  "prompt_enabled": true,
  "model": "d7375c51-ba15-42ea-9c99-69894cafc279",
  "enabled": true
}
```


### 22.2 更新 / 删除

- **更新**：`PATCH /api/v1/recommendation-templates/{template_id}`，Body 为 partial 业务字段
- **删除**：`DELETE /api/v1/recommendation-templates/{template_id}`，Body `{}`


---


## 23. 接口速查


| 方法 | 路径 | 说明 |
| --- | --- | --- |
| `GET` | `/api/health` | 探活 |
| `GET` | `/api/v1/ready` | 就绪 |
| `POST` / `PATCH` / `DELETE` | `/api/v1/model-templates[/{id}]` | 模型模板 |
| `POST` / `PATCH` / `DELETE` | `/api/v1/embedding-templates[/{id}]` | Embedding |
| `POST` / `PATCH` / `DELETE` | `/api/v1/extension-config-templates[/{id}]` | 扩展配置 |
| `POST` / `PATCH` / `DELETE` | `/api/v1/skill-prebuilt-templates[/{id}]` | 预置 Skill |
| `POST` / `PATCH` / `DELETE` | `/api/v1/source-config-templates[/{id}]` | 源配置（技能源 / 连接器源） |
| `POST` / `PATCH` / `DELETE` | `/api/v1/expert-package-templates[/{id}]` | 专家包 |
| `POST` / `PATCH` / `DELETE` | `/api/v1/permissions-templates[/{id}]` | 安全护栏 |
| `POST` / `PATCH` / `DELETE` | `/api/v1/mcp-templates[/{id}]` | MCP |
| `POST` / `PATCH` / `DELETE` | `/api/v1/a2ui-templates[/{id}]` | A2UI 配置 |
| `POST` / `PATCH` / `DELETE` | `/api/v1/recommendation-templates[/{id}]` | 推荐配置 |
| `POST` / `PATCH` / `DELETE` | `/api/v1/agent-templates[/{id}]` | Agent |
| `POST` / `PATCH` / `DELETE` | `/api/v1/a2a-outbound-templates[/{id}]` | A2A 出站 |
| `POST` / `PATCH` / `DELETE` | `/api/v1/a2a-access-policies[/{id}]` | A2A 访问策略 |
| `POST` / `DELETE` | `/api/v1/instance-agent-resources[/{id}]` | 实例 Agent 资源 |
| `POST` | `/api/v1/instance-data-lifecycle` | Purge |
| `PUT` / `DELETE` | `/api/v1/logging` | 日志级别 |
| `PUT` / `DELETE` | `/api/v1/task-memory` | Task Memory |
| `PUT` / `DELETE` | `/api/v1/memory` | Memory |
| `PUT` / `DELETE` | `/api/v1/cron-policy` | Cron 上限 |
| `PUT` | `/api/v1/user-preference-default` | 默认界面语言 |
| `PUT` | `/api/v1/model-response-language-default` | 默认模型回复语言 |
| `PUT` / `DELETE` | `/api/v1/audit-log` | 审计日志 |
| `POST` / `PATCH` / `DELETE` | `/api/v1/log-masking-rules[/{id}]` | 日志脱敏 |
| `PUT` / `DELETE` | `/api/v1/workspace-quota/policies[/{id}]` | 工作区配额策略 |
| `GET` | `/api/v1/workspace-quota/usage` | 工作区用量缓存 |
| `PUT` / `DELETE` | `/api/v1/team-quota/policies[/{id}]` | 团队配额策略 |
| `GET` | `/api/v1/team-quota/usage` | 团队用量 |
| `PUT` / `DELETE` | `/api/v1/team-swarmflow/policies[/{policy_id}]` | 团队 SwarmFlow 策略 |


---



## 24. 相关文档

- [Gateway 对接用户面接口文档](./gateway对接用户面接口文档.md) — 同端口浏览器 HTTP/SSE（会话、聊天等）
- [管理面接口文档](./管理面接口文档.md) — Manager REST；写路径经 `gateway_request` 调用本文接口
- [配置下发及生效设计](../设计文档/配置下发及生效设计.md) — 统一 `WEB_PORT`、GDB、Runtime notify
- [用户空间配额管理设计](../设计文档/用户空间配额管理设计.md) — 配额策略与用量字段细节
- [Swarmflow 配置](../../核心功能/统一管理平台/集群管理/配额管理/Swarmflow配置.md) — 配额管理页用户文档；策略保存先推 Gateway 再落管理面
