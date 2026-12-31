# 企业版 Skill 上传及管理设计


## 1. 需求与边界

企业版由管理员在管理面的 Agent 配置模板中维护「允许上传本地Skill」开关，控制使用该模板的 Agent 能否在用户面上传本地 `.zip` 技能包。开关默认关闭；开启后用户面显示「上传技能」入口，Gateway 在上传请求上做服务端强制校验，AgentServer 只负责执行安装。

| 要点 | 说明 |
|------|------|
| 权威 | Manager `agent_template.data.upload_local_skill`；缺失或非布尔按 `false` |
| 生效范围 | 引用该 Agent 配置模板的所有 Agent / 用户上下文共享 |
| 生效时机 | 保存模板后，用户刷新或切换 Agent 更新入口；Gateway 每次上传实时回查 Manager，不缓存 |
| 控制点 | 用户面控制「上传技能」入口显隐；Gateway 对 `skills.import_upload` 做服务端强制校验（HTTP / WS 共用入口）；AgentServer 只执行安装 |
| 失败处理 | 凭据或上下文缺失、Manager 不可达或响应异常均失败关闭，不默认放行 |

与其它能力和版本的边界：

| 能力 / 场景 | 说明 |
|-------------|------|
| 上传本地 Skill | 仅企业版且当前上下文 `allow_local_skill_upload === true` 时显示入口并放行 `skills.import_upload`（本文范围） |
| 上传本地专家包 | 由 `agent_template.data.upload_local_expert`（`allow_local_expert_upload`）独立控制，不受本开关影响 |
| 发布 Skill | 由 `agent_template.data.allow_skill_publish` 独立控制，不受本开关影响 |
| 非企业版 | 不检查模板开关，沿用原上传流程 |

非目标：不新增按用户、组织或实例的细粒度权限；不改变现有 Skill 安装、解包校验和同名覆盖规则；不把开关放进 `template_ref`；不改变非企业版上传行为；不将 `skills.import_local` 等其它 Skill 导入入口纳入本开关控制。


## 2. 整体方案


### 2.1 架构图

> 本图只画 Skill 上传开关与上传链路的模块交互。模板配置下发通用链路见[管理面配置下发生效设计](./管理面配置下发生效设计.md)。

```mermaid
flowchart LR
  Admin["管理面 Web"]
  User["用户面 Web"]
  Mgr["Manager<br/>Agent 配置模板权威"]
  DB["Manager DB<br/>agent_template.data"]
  GW["Gateway<br/>Skill 上传门禁 + 文件入口"]
  OBS["OBS<br/>临时对象"]
  AS["AgentServer<br/>校验并安装"]
  Disk["用户工作区<br/>skills"]

  Admin -->|"编辑模板<br/>upload_local_skill"| Mgr
  Mgr -->|"读写"| DB
  Mgr -->|"agent-contexts<br/>allow_local_skill_upload"| User
  User -->|"/file-api/upload-obs<br/>上传 ZIP"| GW
  GW -->|"写入 / 清理临时对象"| OBS
  User -->|"file.import_url"| GW
  GW -->|"按用户 JWT 回查<br/>agent-contexts"| Mgr
  GW -->|"转发 import_url / import_upload"| AS
  AS -->|"拉取到 session/uploads"| OBS
  AS -->|"解包安装 / 覆盖"| Disk
```


### 2.2 业务流程图

主路径：管理员开启模板开关 → 用户刷新上下文 → 用户上传并安装本地 Skill 包。

```mermaid
sequenceDiagram
  autonumber
  participant Admin as 管理面
  participant Mgr as Manager
  participant User as 用户面 Web
  participant GW as Gateway
  participant OBS as OBS
  participant AS as AgentServer

  Admin->>Mgr: 编辑 Agent 配置模板<br/>开启「允许上传本地Skill」并保存
  Mgr->>Mgr: 写入 data.upload_local_skill = true

  User->>Mgr: GET /api/v1/user-console/agent-contexts
  Mgr-->>User: contexts[].allow_local_skill_upload = true
  User->>User: 显示「上传技能」入口

  User->>GW: POST /file-api/upload-obs（ZIP base64）
  GW->>OBS: 写入临时对象
  GW-->>User: 返回预签名 url / name
  User->>GW: file.import_url（session_id + url）
  GW->>AS: 转发 file.import_url
  AS->>OBS: 拉取 ZIP 到 session/uploads
  AS-->>User: 返回 Pod 可见路径 path

  User->>GW: skills.import_upload（携带受信模板身份）
  GW->>Mgr: GET /api/v1/user-console/agent-contexts（用户 JWT）
  Mgr-->>GW: 用户可访问的上下文列表
  alt 匹配到 cluster_id + agent_template_id 且开关为 true
    GW->>AS: 转发 skills.import_upload
    AS->>AS: 校验并解包安装到工作区
    AS-->>User: 安装结果（finally 清理 OBS 临时对象）
  else 未匹配或开关为 false
    GW-->>User: 403 SKILL_UPLOAD_LOCAL_SKILL_DISABLED
  else 凭据 / 上下文缺失或 Manager 不可用
    GW-->>User: 503 SKILL_UPLOAD_POLICY_UNAVAILABLE
  end
```


## 3. 数据模型


### 3.1 `agent_template.data.upload_local_skill`

保存在 Agent 配置模板表的 `data` JSON 扩展配置列，不进入 `template_ref`。`template_ref` 存放模板 id 引用、参与引用计数与通用模板下发校验；布尔开关放进去会迫使通用校验、引用计数和下发逻辑特判，因此选择 `data`。

| 字段 | 类型 | 默认 | 说明 |
|------|------|------|------|
| `upload_local_skill` | BOOLEAN | `false` | 是否允许使用该 Agent 配置模板的 Agent 上传本地 Skill 包；仅值为 `true` 时放行 |

规则：

- 不需要数据库迁移，也不要求存量模板回填；所有读取方统一按「缺失即拒绝」处理。
- 前端保存时保留 `data` 中其他字段（如 `custom_config`、`slash_commands`），只显式写入 `upload_local_skill` 布尔值；关闭开关写 `false`，不删除字段。
- 后端 `validate_agent_template_data` 不拦截该 key，`data` 中服务端私有字段仍不可由 API 写入。
- `data` 会随模板快照和下发到运行时，只放普通配置，不放密钥等敏感信息；运行时可忽略该无关键。
- 通过模板更新 API 直接写 `data` 时是整体字段，调用方需自行保留其他键，避免误清 `custom_config` 等内容。

存量数据兼容：

| 存量数据情况 | 行为 |
|--------------|------|
| `agent_template.data` 为 `null` | `false` |
| `data` 中没有 `upload_local_skill` | `false` |
| `upload_local_skill` 为 `false` | `false` |
| `upload_local_skill` 为 `true` | `true` |
| 字段类型不是布尔（如字符串 `"true"`） | `false`，不做隐式转换 |

各读取点统一做严格布尔判断：

- 管理面编辑页：`data?.upload_local_skill === true` 才显示开启；
- Manager 用户上下文：`payload.get("upload_local_skill") is True`；
- 共享视图 `user_access_agent_resource.upload_local_skill`：SQL 按数据库方言校验 JSON 布尔类型和值；
- 用户面前端：`allow_local_skill_upload === true`；
- Gateway：只认 Manager 返回的 `allow_local_skill_upload is True`。

### 3.2 用户上下文契约

`GET /api/v1/user-console/agent-contexts` 的每个上下文新增：

| 字段 | 类型 | 说明 |
|------|------|------|
| `allow_local_skill_upload` | BOOLEAN | 由 `agent_template.data.upload_local_skill === true` 计算；缺失、模板不存在或字段非法时返回 `false` |

说明：

- Manager 侧 `UserConsoleService` 读取 `agent_template` 的 `data`（`_agent_template_flags`），严格按 `upload_local_skill is True` 计算该字段；
- 用户面服务端的共享视图 `user_access_agent_resource` 同步投影 `upload_local_skill` 列，供 `enterprise_catalog` 读取；SQL 按数据库方言校验 JSON 布尔类型和值；
- 上下文业务键包含 `cluster_id`、`agent_template_id`（以及 `bot_id` / `group_id` / `user_id`）；Gateway 回查时按 `cluster_id + agent_template_id` 匹配；
- 旧 Manager 未返回该字段时，用户面前端归一化为 `false`。

### 3.3 生效范围

```text
agent_template_id
  → 所有引用该模板的 Agent 资源 / 用户上下文
```

同一 Agent 配置模板下所有 Agent 共享开关状态；不同模板互不影响。


## 4. 管理面设计


### 4.1 页面与交互

入口：管理面 **Agent 资源 → Agent 模板** 的新建 / 编辑弹窗，以及 Agent 模板详情页的「模板详情」页签，均在「可选能力配置」中提供开关卡片。

| 项 | 内容 |
|----|------|
| 中文名称 | 允许上传本地Skill |
| 英文名称 | Allow local Skill upload |
| 类型 | 布尔开关 |
| 默认值 | 关闭 |
| 中文说明 | 开启后，使用该 Agent模板的 Agent 可以上传本地 Skill 包。 |
| 英文说明 | When enabled, Agents using this Agent template can upload local Skill packages. |
| 数据位置 | `agent_template.data.upload_local_skill` |
| 列表能力标签 | 开启时展示「允许上传本地Skill」能力标签 |
| 版本详情字段 | `upload_local_skill`，中文「允许上传本地技能」，英文 `Upload local skill` |


### 4.2 保存逻辑

- 打开编辑页时：仅 `upload_local_skill === true` 显示开启，其余一律关闭。
- 保存时保留 `data` 中其他字段，只更新 `upload_local_skill`；关闭时写入 `false`。
- `custom_config` 继续由 JSON 编辑器维护，不把布尔开关写进数组。
- 开关作用于模板级，引用该模板的 Agent 共用同一配置；保存后沿用现有模板保存 / 版本刷新与配置下发机制。
- 存量模板不回填、不自动开启，需要管理员按需手动打开。


## 5. 用户面设计


### 5.1 上传入口显隐

```text
canUploadSkill =
  isEnterprise()
  && selected.allow_local_skill_upload === true
```

- 开启（仅企业版）：在「我的技能」页签工具栏显示「上传技能」。
- 关闭：不显示。
- 切换 Agent 上下文后实时更新；企业版且开关关闭时自动关闭已打开的上传弹窗。
- 不再读取 `agent_name` 的 `test` / 「测试」前缀作为判断依据。

### 5.2 上传流程（企业版）

1. 用户点击「上传技能」，选择或拖入 `.zip` 技能包；弹窗选择阶段校验仅支持普通 `.zip`（拒绝 `.skill.zip`）且包大小不超过 50 MiB。
2. 企业版把 ZIP 读为 base64，经 `POST /file-api/upload-obs` 写入 OBS 临时对象（上传超时 300s），得到预签名 URL 与文件名；再以 `file.import_url`（超时 120s）让 AgentServer 拉取到当前会话的 `uploads/` 目录，得到 Pod 可见绝对路径。
3. 通过 `skills.import_upload`（`path`、`overwrite`）请求安装，超时按 120s 处理；无论成功或失败，前端在 `finally` 中调用 `DELETE /file-api/upload-obs` 清理临时对象（失败不影响结果，预签名 URL 10 分钟过期兜底）。
4. 同名技能冲突时，首次返回 `SKILL_ALREADY_EXISTS` / `SKILL_IMPORT_OVERWRITE_REQUIRED`，服务端保留暂存包不删除；用户确认后以 `overwrite=true` 重试，取消则提示已取消。
5. 安装成功后刷新「我的技能」列表与详情；服务端在安装完成或失败后清理已落盘的暂存 ZIP。

非企业版仍走 `/file-api/skills/upload-temp` 暂存后调用 `skills.import_upload` 的原流程，不受本文开关控制。

### 5.3 错误提示

| 错误码 | 前端行为 / 文案 |
|--------|-----------------|
| `SKILL_UPLOAD_LOCAL_SKILL_DISABLED` | 提示 `skills.errors.localSkillUploadDisabled`：当前 Agent 配置模板未开启「允许上传本地Skill」。 |
| `SKILL_UPLOAD_POLICY_UNAVAILABLE` | 提示 `skills.errors.localSkillUploadUnavailable`：无法确认当前 Agent 配置，请稍后重试。 |
| `SKILL_UPLOAD_UNAUTHORIZED` / `SKILL_UPLOAD_FORBIDDEN` | 网关返回 401 / 403；前端未单独命中时走通用上传错误提示。 |
| 其它包校验 / 安装错误 | 沿用现有 Skill 上传错误提示与 `detail_key` 本地化。 |

用户面 i18n：

| key | zh | en |
|-----|----|----|
| `skills.actions.uploadLocalSkill` | 上传技能 | Upload Skill |
| `skills.errors.localSkillUploadDisabled` | 当前 Agent 配置模板未开启「允许上传本地Skill」。 | "Allow local Skill upload" is not enabled for this Agent template. |
| `skills.errors.localSkillUploadUnavailable` | 无法确认当前 Agent 配置，请稍后重试。 | Could not verify the current Agent configuration. Please try again later. |


## 6. Gateway 校验与服务端契约


### 6.1 触发范围

- 企业版 `skills.import_upload`：HTTP `POST /api/v1/skills/actions/import-upload` 与 WebSocket 同名方法共用同一门禁入口。
- 非企业版直接放行，不查询 Manager。
- 其它方法不受本开关控制；企业版白名单内的 `skills.import_local`，以及 `/file-api/upload-obs`、`/file-api/skills/upload-temp`、`file.import_url` 均不经过本门禁。
- 残余绕过路径：用户可先经 `/file-api/upload-obs` 写入 OBS 并取得预签名 URL（或经 `/file-api/skills/upload-temp` 取得暂存路径），再调用 `skills.import_local`（`path` 支持本地绝对路径与 OBS 预签名 URL）完成安装，从而绕过 `skills.import_upload` 的模板开关校验。见 §7。

### 6.2 身份来源

- 模板 id 只取受信通道产生的 `agent_identity.agent_template_id`：
  - HTTP：信任校验通过后的 `X-Agent-Template-Id` 头；
  - WS：握手 query 的 `agent_template_id`。
- 不回退读取请求体 `params.agent_template_id`，防止客户端伪造模板 id 绕过信任边界。
- 用户 JWT 取请求 `Authorization`（须 `Bearer ` 前缀）/ WS 连接凭据；`cluster_id` 取当前请求实例上下文。
- 缺少 JWT、`cluster_id` 或 `agent_template_id` 时直接返回 `SKILL_UPLOAD_POLICY_UNAVAILABLE`（503），不查询 Manager。

### 6.3 回查 Manager 与判定

1. 调用 `GET {manager}/api/v1/user-console/agent-contexts`，透传用户 `Authorization`。
2. 超时由 `GATEWAY_MANAGER_PERMISSION_TIMEOUT` 控制，默认 5 秒；不做本地缓存，每次上传执行一次只读查询。
3. 在返回的用户可访问上下文中匹配 `cluster_id` 与 `agent_template_id` 同时相等。
4. 读取匹配项的 `allow_local_skill_upload`，仅 `is True` 视为允许；未匹配按拒绝处理。

### 6.4 结果与错误码

| 情况 | Gateway 行为 / 错误码 | HTTP 状态 |
|------|-----------------------|-----------|
| Manager 返回 401 | `SKILL_UPLOAD_UNAUTHORIZED` | 401 |
| Manager 返回 403 | `SKILL_UPLOAD_FORBIDDEN` | 403 |
| Manager 地址未配置、不可达、超时、404、非 200、非法 JSON、缺 `contexts`；或请求缺 JWT / `cluster_id` / `agent_template_id` | `SKILL_UPLOAD_POLICY_UNAVAILABLE` | 503 |
| 上下文中无匹配模板，或 `allow_local_skill_upload` 不为 `true` | `SKILL_UPLOAD_LOCAL_SKILL_DISABLED` | 403 |
| `allow_local_skill_upload = true` | 放行，转发 AgentServer | — |

### 6.5 AgentServer 安装

`handle_skills_import_upload` 只负责上传文件的校验与安装：要求路径存在且为普通文件、仅接受 `.zip`（显式拒绝 `.skill` / `.skill.zip`）、包大小不超过 50 MiB；随后解包校验 `SKILL.md` 并安装为 `origin=file-api:upload`，同名且 `overwrite=false` 时返回 `SKILL_ALREADY_EXISTS`，安装完成或失败后清理暂存 ZIP。AgentServer 不再重复校验模板开关；当前模板开关校验仅覆盖 `skills.import_upload`，由 Gateway 承担。


## 7. 边界与风险

| 风险 / 场景 | 影响 | 应对 |
|-------------|------|------|
| 存量模板没有 `upload_local_skill` 字段 | 默认拒绝 | 管理员按需开启，不自动放开 |
| 管理面关闭开关后用户页面仍显示按钮 | 用户点击后被拒绝 | Gateway 每次上传实时回查并兜底返回 403；用户刷新或切换 Agent 后入口消失 |
| `agent_template_id` 缺失或被伪造 | 无法证明模板权限 | 只取受信通道身份；请求体自报模板 id 不生效；缺失按不可用拒绝，无匹配按未开启拒绝 |
| 每次上传多一次 Manager 查询 | 上传耗时略增 | 只读查询一次、失败关闭；不缓存以避免关闭开关后仍可上传 |
| Manager 不可达或响应异常 | 无法判断开关 | 返回 503 `SKILL_UPLOAD_POLICY_UNAVAILABLE`，与「模板未开启」区分，避免误导用户 |
| 401 / 403 与开关未开启混淆 | 登录失效或无权限被当成配置问题 | 分别保留 `SKILL_UPLOAD_UNAUTHORIZED` / `SKILL_UPLOAD_FORBIDDEN`，不伪装成 `SKILL_UPLOAD_LOCAL_SKILL_DISABLED` |
| 同一模板多 Agent 共享开关 | 关闭会影响全部引用方 | 开关是模板级配置，管理员修改前需确认影响范围 |
| 直接调用模板更新 API 覆盖 `data` | 可能误清其他扩展字段 | 调用方需保留 `data` 其他键；管理面页面保存时已保留其他字段 |
| `data` 随模板下发到运行时 | 运行时多一个无关键 | 运行时忽略即可，不影响现有 schema |
| 本开关只拦 `skills.import_upload` | 关闭开关后仍可通过 `skills.import_local`（本地路径 / OBS 预签名 URL）导入，不能作为禁止一切本地包导入的安全边界 | 本设计只控制用户面「上传技能」入口；如安全上要求禁止其它入口，需另立方案统一收口 `skills.import_local` 等导入路径 |


## 8. 落点与验收


| 层 | 路径 |
|----|------|
| Manager Server | `agent-runtime/applications/manager/manager_server/src/manager_server/core/template/agent_template.py`（`data` 校验与返回）；`core/user_console/services.py`（`_agent_template_flags` → `allow_local_skill_upload`）；`routers/user_console_routers.py`（`GET /api/v1/user-console/agent-contexts`）；`core/user_console/shared_views.py`（`user_access_agent_resource.upload_local_skill` 视图投影） |
| Manager Web | `agent-runtime/applications/manager/manager_web/src/pages/templates/AgentTemplateModal.tsx`；`pages/AgentDetailPage.tsx`；`utils/agentCapabilityTags.ts`；`components/AgentVersionCompositionView.tsx`；`i18n/locales/{zh,en}.json` |
| Gateway | `agent-gateway/agent_gateway/enterprise/capabilities/skill_upload/policy.py`（Manager 回查与错误码）；`.../guard.py`（`enterprise_skill_upload_denial`）；`channel_manager/web/invoke.py` 与 `web_connect.py`（HTTP / WS 入口调用门禁）；`channel_manager/web/web_http_routes.py`（错误码映射 HTTP 状态）；`common/request_identity.py` / `client_trust.py` / `trusted_header_authenticator.py`（受信模板身份） |
| AgentServer / 用户面 | `jiuwenswarm/channels/web/frontend/src/services/enterpriseContext.tsx`、`EnterpriseEntry.tsx`；`components/SkillPanel/index.tsx`、`components/SkillPanel/skillPanelUtils.ts`；`services/enterpriseSkillUpload.ts`；`i18n/locales/{zh,en}.json`；`jiuwenswarm/channels/web/enterprise_web_server/enterprise_catalog.py`（读取共享视图）；`jiuwenswarm/server/runtime/skill/skill_manager.py`（`handle_skills_import_upload` 安装执行） |

验收清单：

- [ ] 新建 / 存量模板打开编辑页默认关闭；`data` 缺失、`null`、非布尔（如 `"true"`）均按关闭
- [ ] 开启并保存后，用户刷新或切换 Agent 在「我的技能」看到「上传技能」；关闭后隐藏并关闭已打开弹窗
- [ ] 同一模板下多个 Agent 开关状态一致；模板 A 开启、模板 B 关闭互不影响
- [ ] 开启后上传 `.zip` 技能包安装成功；同名技能按既有覆盖确认流程处理
- [ ] 关闭后直接调用 `skills.import_upload`（HTTP / WS）被拒绝并返回 `SKILL_UPLOAD_LOCAL_SKILL_DISABLED`（HTTP 403）
- [ ] 请求体伪造 `agent_template_id` 不生效；缺 JWT / `cluster_id` / `agent_template_id` 或 Manager 不可达、异常返回 503 `SKILL_UPLOAD_POLICY_UNAVAILABLE`
- [ ] Manager 返回 401 / 403 时分别返回 401 `SKILL_UPLOAD_UNAUTHORIZED` / 403 `SKILL_UPLOAD_FORBIDDEN`
- [ ] 非企业版上传、聊天产物「保存为技能」、专家包上传、发布 Skill、来源安装不受影响
- [ ] 管理面与用户面中英文文案正确

已知边界：本开关仅覆盖用户面「上传技能」入口与 `skills.import_upload`；`skills.import_local` 等其它导入入口的残余绕过风险见 §7。


## 9. 参考


- [管理面配置下发生效设计](./管理面配置下发生效设计.md)
- [Gateway 对接用户面接口文档](../接口文档/gateway对接用户面接口文档.md)
- [用户面接口文档](../接口文档/用户面接口文档.md)
- 产品文档：[技能](../../核心功能/用户使用指南/技能.md)
