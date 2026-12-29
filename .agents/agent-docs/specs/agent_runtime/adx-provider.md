---
id: adx-provider
title: "ADX Provider（resource_manager/adx_client/）契约"
type: S
author: neatline
author_email: fuyipeng3@huawei.com
modules:
  - applications/agent_runtime/resource_manager
files:
  - applications/agent_runtime/src/agent_runtime/resource_manager/adx_client/__init__.py
  - applications/agent_runtime/src/agent_runtime/resource_manager/adx_client/provider.py
  - applications/agent_runtime/src/agent_runtime/resource_manager/adx_client/config.py
  - applications/agent_runtime/src/agent_runtime/resource_manager/adx_client/template.py
  - applications/agent_runtime/src/agent_runtime/resource_manager/models.py
  - applications/agent_runtime/tests/resource_manager/test_adx_client.py
  - applications/agent_runtime/tests/resource_manager/adx_fakes.py
created: 2026-12-28
---

# ADX Provider（`AdxPodClient`）契约

`AdxPodClient` 是 `K8sPodClient` 契约在 ADX（Agent DX）Environment 上的实现，
随 `AGENT_RUNTIME_DEPLOY_MODE=adx` 通用装配（装配、配置校验与 cleanup 入口由
Runtime 装配层负责，本规格只约束 Provider 自身行为）。Session/RM 状态模型、
资源池策略与会话分配逻辑不变。

## 配置（`AdxPodClient.from_env()`）

前缀 `AGENT_RUNTIME_ADX_`：

| 变量 | 必填 | 默认 | 说明 |
|---|---|---|---|
| `API_URL` | 是 | — | 管理面 HTTPS 基址；仅 https，无凭据/query/fragment |
| `INGRESS_URL` | 是 | — | 可信数据面 HTTPS 入口基址（拼 `/{env_id}/{port}{path}`） |
| `API_KEY` | 是 | — | 管理面 `X-Auth` 凭据 |
| `INGRESS_KEY` | 是 | — | 入口 `X-Auth` 凭据 |
| `NAMESPACE` | 否 | `default` | ADX Environment namespace；匹配 `[A-Za-z0-9][A-Za-z0-9._-]*`（无 `:`/`{`/`}`，Environment ID 会进 Redis 键名） |
| `NAME_PREFIX` | 否 | `agentserver` | 每次逻辑创建的名字前缀（同 token 规则），Environment 名 `{prefix}-{uuid12}` |
| `REQUEST_TIMEOUT` | 否 | `30` | 管理面单次请求超时秒（ensure 卷 / 查询 / 删除） |
| `HEALTH_PROBE_TIMEOUT` | 否 | 回退 `AGENT_RUNTIME_HEALTH_PROBE_TIMEOUT`，默认 `3` | 单次探活超时秒 |
| `VOLUME_MAP` | 否 | `{}` | claim_name → 目录卷映射 JSON，见下 |
| `EMPTY_DIR_CWD` | 否 | 未设置 | 显式允许单个与此路径完全相同的可写 emptyDir 使用 cwd。仅限已确认目录初始内容和权限的镜像 |
| `ENV_SOURCES_DIR` | 否 | 未设置 | 可信本地目录（绝对路径），解析模板 `env_from`；未设置而模板声明 `env_from` 时显式拒绝，见下 |

凭据只经 `X-Auth` 发送给对应面，不进 URL、Redis、`pod_sse_url`、日志或异常文本。
缺失/非法配置在 `from_env()`/构造期抛 `ValueError`（启动期 fail-fast）。

### `AGENT_RUNTIME_ADX_VOLUME_MAP`

```json
{"workspace-a":{"volume_id":"workspace-a","storage_domain":"sfs","path":"allocated/workspace-a","access_mode":"shared","create_if_missing":false}}
```

- 键为 `claim_name`；`storage_domain`、`path` 必填。`path` 必须是归一化相对路径
  （非空、无前导/尾随 `/`、无 `\\`、无 `.`/`..`/空段、无控制字符），**不能由根前缀
  推算**。
- `volume_id` 默认合法 `claim_name`（`[A-Za-z0-9._-]{1,256}` 且非 `.`/`..`）；
  `access_mode` ∈ `shared|exclusive` 默认 `shared`；`create_if_missing` 默认 `false`；
  `create_options` 可选，须含 `uid`/`gid`(0–4294967294) 与 `mode`(四位八进制)，且
  要求 `create_if_missing=true`。未知键、非法值、不同 claim 映射到同一 `volume_id`
  但定义不同一律拒绝。

### `AGENT_RUNTIME_ADX_ENV_SOURCES_DIR`

目录布局（部署侧只读挂载现有 ConfigMap/Secret 投影，密钥值不进模板/Redis/日志）：

```text
{root}/configmap/{config_map_ref.name}/{key}
{root}/secret/{secret_ref.name}/{key}
```

- 语义对齐 K8s `envFrom`：按 `env_from` 列表顺序合并（后列覆盖前列）；应用
  `prefix`；跳过 `.` 开头的卷投影元数据（`..data`、`..<时间戳>` 等）与非文件项；
  键或 `prefix+key` 不满足 K8s 环境变量名（`^[-._a-zA-Z][-._a-zA-Z0-9]*$`）时跳过
  并记 WARNING（不记值）。模板显式 `env` 覆盖所有 `envFrom` 结果。
- `optional=true` 的来源目录缺失跳过；必填来源缺失、目录不可列、键文件不可读或
  非 UTF-8 → `DeployFailed`（错误文本只含来源名/键名与异常类型，不含值）。
- 引用 `name` 非法（空/超长/含 `/`、`\\`、控制字符、`.`/`..`）、两个 ref 同时存在
  或都缺失、`prefix` 非法 → 模板转换阶段拒绝。
- 解析在 ensure 卷/创建等网络调用之前完成；日志只记录来源、键数量与是否带前缀。
- 部署侧建议挂载（Runtime 容器）：

```yaml
env:
  - name: AGENT_RUNTIME_ADX_EMPTY_DIR_CWD
    value: /home/app/.jiuwenswarm
  - name: AGENT_RUNTIME_ADX_ENV_SOURCES_DIR
    value: /etc/jiuwenswarm/adx-env
volumeMounts:
  - name: adx-env-configmap
    mountPath: /etc/jiuwenswarm/adx-env/configmap/jiuwenswarm-agentserver-env
    readOnly: true
  - name: adx-env-secret
    mountPath: /etc/jiuwenswarm/adx-env/secret/jiuwenswarm-secret-configmap
    readOnly: true
volumes:
  - name: adx-env-configmap
    configMap:
      name: jiuwenswarm-agentserver-env
  - name: adx-env-secret
    secret:
      secretName: jiuwenswarm-secret-configmap
```

## `deploy(pod_spec)` 语义

### 模板转换（任何网络调用之前完成，不可转换即显式 `DeployFailed`）

- 主容器镜像 `image` 必填。`env`（str→str）原样透传。
- `ports` 取主容器 `sse` 端口及其余声明端口（去重、`sse` 置首，值为十进制字符串）；
  `sse_path` 进 Ingress URL。
- 启动命令：`command`（+ 可选 `args` 拼接）→ `process.commands=[[...]]`；无
  `command`/`args` → `inheritEntrypoint=true`；仅 `args` 无 `command` 拒绝。
- `readiness_probe`（主容器恒 http）→ `readinessProbe.httpGet{port=sse_port,path}`，
  `initialDelaySeconds`（默认 5）、`periodSeconds`（默认 5），不带 `timeoutSeconds`。
- `resources`：CPU 量转整数 millicores（`500m`/`2`/`1.5`），内存量转整数 MiB
  （`512Mi`/`1.5Gi`/字节），不能精确表示或非法即拒绝；仅设 limit 时 request 跟随
  limit；request>limit 拒绝。映射为 `cpu`/`cpu_limit`/`memory`/`mem_limit`。
- `pvc_mounts` → 经 VOLUME_MAP 逐个 ensure 卷定义（`POST /api/environment/v1/volumes`）
  后生成引用挂载 `{type:bind,target:mount_path,options:[ro|rw],volume_id,volume_uid}`；
  保留 `mount_path` 与 `read_only`；同一 `volume_id` 多次挂载只 ensure 一次。
- `env_from` → 从 `ENV_SOURCES_DIR` 解析为明文 env（见上节），与显式 `env` 合并后
  进入创建请求 `env`；解析结果不写入模板/pod_spec/Redis/日志。stock 模板先应用
  上游 `with_agent_rpc_secret`（见下节），再解析 env_from。
- `empty_dir_mounts` → 仅支持**单个可写**目标：映射为 Environment 可写层内的临时
  目录，经创建请求 `cwd=mount_path` 让 Execd 在 runtime Ready 前创建该目录及缺失
  父目录（等价于随实例生命周期的临时工作目录，无独立挂载项）。`read_only=true`、
  多于一个目标、未知键、路径非法、与 pvc 目标相同、或嵌套在某个 pvc 目标之下均
  拒绝；pvc 目标嵌套在 emptyDir 目标下（企业版 `/home/app/.jiuwenswarm` +
  `/home/app/.jiuwenswarm/profile`）允许。
- `pod_labels` → `labels`。
- `security_context`：默认值单源取 upstream canonical `SECCTX_DEFAULT`（develop
  `9ab1d31d` 起共 11 键，含 `run_as_non_root`、`allow_privilege_escalation`、
  `selinux_type`、`seccomp_localhost_profile`）。全部字段等于默认值时才允许
  （视为未设置）；任一字段非默认即显式拒绝，避免新增安全字段被静默忽略。
- **显式拒绝**（不静默忽略）：`sidecars`/`init_sidecars`、
  `host_path_mounts`/`configmap_mounts`/`secret_mounts`/`nfs_mounts`/`csi_mounts`、
  未配置 `ENV_SOURCES_DIR` 时的 `env_from`、不可映射的 `empty_dir_mounts`、非默认
  `security_context`、`node_name`、`fs_group`、`main_container` 未知键。
  `pvc_mounts` 的 claim 缺 VOLUME_MAP 条目在网络调用前拒绝。
- 忽略项：`pod_name`（环境名由 Provider 生成）、`image_pull_policy`、
  `restart_policy`（K8s main 容器同样不渲染），模板级 `namespace` 不决定 ADX
  namespace（由 `AGENT_RUNTIME_ADX_NAMESPACE` 决定）。

### 卷定义冲突

ensure 返回的 `spec` 须与映射一致（id、source.type=directory、storage_domain、
path、access_mode、create_if_missing、create_options）；任何不一致按冲突拒绝且不
创建 Environment。释放只删 Environment，**绝不删 Volume/平台目录**。

### 预算、身份与重试

- `ready_timeout` 总预算：`budget = ready_timeout - min(5, 0.2*ready_timeout)`；
  ensure 卷、创建（含最多一次相同身份重试）与创建后 Ingress 就绪确认共享该预算，
  每个卷请求的超时取单次请求上限与剩余时间中的较小值。整个 Ensure 阶段到期即取消，停止后续卷请求和创建，释放部署占位。`ready_poll_interval` 控制入口就绪轮询间隔
  （钳制 0.1–5s，默认 1s）。
- 每次逻辑创建生成唯一 Environment 名（`{NAME_PREFIX}-{uuid4().hex[:12]}`）与
  `X-Request-Id: create-<uuid4>`；创建请求头为 `X-Auth`/`X-Request-Id`/`Accept`。
- 创建请求体包含 `name/namespace/image/ports/env/labels/process|inheritEntrypoint/
  readinessProbe/mounts/resources` 与 `createTimeoutSeconds`/
  `scheduleTimeoutSeconds`/`initCallTimeoutSeconds`：预算 ≥65s 时取
  `(remaining-2, 30, create-60)`，否则最小合法组合 `(31, 0, 0)`，保证服务端
  实际创建预算在客户端 HTTP 超时之前。
- 创建超时/传输失败/5xx/结构化 `OUTCOME_UNKNOWN` 等结果不明时，**同一 `name`、
  同一 `X-Request-Id`、同一请求体**至多重放一次（`retry=never` 或
  `outcome=terminal` 不重试）。两次仍不明：把 `{name,namespace,request_id,
  expected_environment_id,returned_environment_id,reason,recorded_at}` 记入
  `uncertain_creates`（按 request_id 保留最近 64 条，日志 WARNING 留痕）并抛
  `DeployFailed`，**不携带可删 ID**，不换名重建。
- 成功响应须解包管理面 Base64 JSON 信封（`data` 为 Base64 JSON；对象形式兼容）。
  仅同时满足以下条件才算归属确认并交付入池：
  `newlyCreated` 严格为布尔 `true`、`environmentId == {namespace}-{name}`、
  `requestId == 本次创建 X-Request-Id`、`status == "running"`。
  复用/缺失/类型错误/归属不明 → `DeployFailed`（不设 `pod_id`/`namespace`
  属性），记录 `uncertain_creates`，不重试、不删除。
- 归属确认后若 Ingress 就绪确认失败或被取消（含 `CancelledError`），异常上挂
  `pod_id`/`namespace` 供上层兜底补偿删除。
- 成功返回 `PodDeployInfo`：
  `pod_id=environmentId`、`namespace=配置 namespace`、`pod_ip=Ingress 主机名`、
  `published_port=sse 端口`、`pod_sse_url=https://{ingress}/{env_id}/{sse_port}{sse_path}`、
  `newly_created=true`。

## `delete(pod_id, namespace)`

- 只 `DELETE /api/environment/v1/environments/{env_id}`（`X-Auth` +
  `X-Request-Id: delete-<uuid>`）。无终止参数的 DELETE 仅接受 HTTP 200 且 JSON 信封中整数
  `code=200`、`data=null`、无错误字段，或 HTTP 404 且 `error.code=NOT_FOUND`、
  `error.environmentId` 与请求实例一致。重定向、其他状态、响应畸形及命名空间不符均抛
  `DeployFailed`。巡检保留 Redis 归属，下轮重试。成功后也不删除卷和平台目录。

## `get_pod(pod_id, namespace)`

- `GET /api/instances?instance_id={env_id}`（响应为数组，按 `id` 精确匹配）。
- **仅管理面结构化确认的 404（`error.code == "NOT_FOUND"`）返回 `None`**；非结构化
  404、空数组、无匹配项、非数组、非 JSON、非 2xx、传输失败一律抛 `DeployFailed`
  （sweeper 只计 failed，不误 purge）。
- 状态映射：`running→Running(ready)`；`pending/starting/resuming→Pending`；
  `pausing→Pausing`；`paused→Paused`；`failed→Failed`（reason 仅保留已知 RuntimeFailureReason，未知值回退 Failure，删除异常和实例状态不透传后端 message）；
  `deleting/deleted→Terminating`；未知/缺失状态抛异常。仅 `Failed`/`Terminating`
  属于 `DEAD_POD_STATUSES`。`pod_ip=Ingress 主机名`，`labels=None`。

## `list_pods` / cleanup

显式抛 `DeployFailed`：ADX 实例视图不暴露 labels，无法按 label 校验归属，禁止
批量 cleanup（避免误删同租户其他 Environment）；回收依赖资源池逐实例 `delete`。

## 探活 `probe_pod_health`

1. 先查管理面精确实例状态（只读，不唤醒）：
   - 管理面查询失败/未确认 404/未知状态 → 抛 `DeployFailed`（不累计 `health_fails`）。
   - 确认不存在（结构化 404）→ 抛 `DeployFailed`（Redis 条目由 sweeper `get_pod`
     流程回收，不计健康失败）。
   - `paused/pausing/pending/starting/resuming` → 返回 `True`（跳过主动探活，避免
     唤醒暂停实例，也不累计健康失败）。
2. `running` 时带 `X-Auth: INGRESS_KEY` 经入口 `GET {ingress}/{env_id}/{port}{health_path}`：
   - HTTP < 400 且 JSON 对象的 ok 为真 → `True`，创建后的就绪检查使用相同条件。
   - 入口可生成/来源不明状态码（400/401/403/404/409/426/429/502/503/504）或网络
     异常 → 抛 `DeployFailed`（sweeper 下拍重试，不累计健康失败）。
   - 其余健康响应不符合契约（含 200 但 ok 为假、500/501/505/204）→ `False`（确认应用不健康，累计
     `health_fails`）。
- `probe_health(...)`（无实例身份）与 namespace 不匹配的探活显式抛 `DeployFailed`。

## `models.py` 变更

`PodDeployInfo` 末尾追加 `pod_sse_url: str = ""`、`newly_created: bool = False` 与 `health_path: str = ""`
（仅 ADX 判断）；上层 `_deploy_and_register` 优先采用非空 `pod_sse_url`，空串回退
既有 `link_mtls.agentserver_url` 组装，旧模式行为不变。

## 已知边界（未改变）

- `ready_timeout` 很小（<约 65s）时，ADX 创建契约的最小总预算约 61s 可能晚于客户端
  超时；此时按结果不明记录身份待对账，不自动换名重建。
- 未配置 ADX `restartPolicy`/`failover`/`idleTimeoutSeconds`（默认禁用）：实例进程
  异常退出由管理面转为 `failed`，sweeper 回收后由资源池重建。
- 本地契约测试使用 `httpx.MockTransport`。北京单节点联调用预置运行包，未覆盖正式企业镜像。


## 装配与注册保护

local/server 显式选择 adx 时加载真实 Provider，入口只接受 HTTPS origin。/sse 默认值在 ADX 下转换为 /api/v1/events/stream，其他非标准后缀拒绝。企业版配置使用 /api/v1/health 与业务端口 8766，两端须一致。

登记只接受明确新建且有完整地址的实例。登记抛错时释放占位，回查 pod_info，确认未登记才补偿删除。已有记录或回查失败保留，需对账。进程退出与迟到写入尚无持久化恢复保证。watch 跳过未就绪实例。按标签 cleanup 在编排入口直接拒绝。

企业版模板的 `envFrom`（ConfigMap/Secret）与 `emptyDir` 需要显式配置：
`envFrom` 需部署侧配置 `AGENT_RUNTIME_ADX_ENV_SOURCES_DIR` 并只读挂载现有对象投影；
`emptyDir` 映射为 Environment 临时工作目录（单个可写目标，经 `cwd` 创建）。禁止把
凭据写入可见模板或报告。企业版模板的 `jiuwenswarm-pvc` 仍需配置 `VOLUME_MAP` 映射；
嵌套 PVC（`/home/app/.jiuwenswarm/profile`）的父目录创建顺序需在真实 ADX 上验证。

ADX 模式下，旧默认健康路径 /health 映射为 /api/v1/health，适用于创建 readiness、注册、入口就绪及存量记录巡检。其他显式健康路径保留，非 ADX 模式不变。

### agent RPC verifier / bearer 边界

启动时按部署指纹对齐已提交的标准模板和资源池，软摘除旧候选。新会话只能分配到当前版本，已绑定会话按原排空策略处理。对齐失败时启动失败。原地轮换同名 Secret 的内容不会改变部署指纹，需显式刷新。

启用校验时，指定 Secret 必须提供 64 位十六进制的 `JIUWENSWARM_AGENT_RPC_TOKEN_SHA256`。缺键、格式错误或其他来源重复定义均在卷操作前拒绝。


- 对 stock 模板（`main.name == "jiuwenswarm-agentserver"` 且 `env_from` 含
  `config_map_ref.name == "jiuwenswarm-agentserver-env"`），Provider 在模板转换时
  统一调用上游 `with_agent_rpc_secret`（与 K8s `_build_pod_body` 同源）：
  `AGENT_RUNTIME_AGENT_RPC_SECRET` 配置摘要 Secret 名（值 `jiuwenswarm-agent-rpc`
  按上游映射为 `jiuwenswarm-agent-rpc-verifier`）时，移除旧
  `jiuwenswarm-agent-rpc` bearer secret_ref 并追加 verifier secret_ref；route 与
  autoscale（Redis 缓存 `pod_spec_json`，上游 `_stored_spec_json` 保存同一引用）
  渲染出的 `env` 一致。verifier 投影 `secret/<verifier>` 缺失（或未配置
  `ENV_SOURCES_DIR`）时显式 `DeployFailed`，零远端调用。
- 禁止旧 bearer 与明文 token 传给 AgentServer：`env_from` 中 secret_ref 为
  `jiuwenswarm-agent-rpc` 一律显式拒绝（非 stock 模板或未配置 verifier 时不会被
  上游替换）；模板显式 `env` 或投影解析结果出现 `JIUWENSWARM_AGENT_RPC_TOKEN` 时
  在 ensure 卷/创建前显式拒绝。AgentServer 只接收 verifier 摘要
  `JIUWENSWARM_AGENT_RPC_TOKEN_SHA256`。
- 投影值只进入 ADX 创建请求 `env`：Redis `pod_spec_json` 仅保存 secret 引用名
  （不保存投影值），日志只记录来源/键数量/是否带前缀（不记录值）。
- 未启用 RPC 的普通模板（非 stock、无 `env_from`，或未配置 verifier 的 stock
  configmap 模板）保持兼容，不需要 verifier 投影。

## 配置边界

仅挂载允许交付给受信工作负载的键，投影根目录及其父目录必须由部署方控制并只读。引用目录禁止符号链接，投影键可指向同一引用目录内的文件。值经 HTTPS 创建请求传入 ADX 环境变量，需控制 ADX 管理面读取权限。禁止在模板及日志中展开凭据。

cwd 只确保目录存在，不隐藏镜像已有内容，不保证用户写权限，不改变 OCI WORKDIR。默认不转换 emptyDir。仅对已核实目录可写、内容符合预期的镜像设置 AGENT_RUNTIME_ADX_EMPTY_DIR_CWD。嵌套 profile 卷需独立验证。
