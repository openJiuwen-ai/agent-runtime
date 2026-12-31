---
id: config-plane-api
title: "agent-runtime 配置面接口文档"
type: S
author: wangmingqi
author_email: "wangmingqi@huawei.com"
modules:
  - applications/agent_runtime/session_manager
  - applications/agent_runtime
  - applications/agent_runtime/resource_manager
  - applications/manager
files:
  - applications/agent_runtime/src/agent_runtime/session_manager/handlers.py
  - applications/agent_runtime/src/agent_runtime/visualization_api.py
  - applications/agent_runtime/src/agent_runtime/config_plane.py
  - applications/agent_runtime/src/agent_runtime/resource_manager/k8s.py
  - foundation/openjiuwen_runtime/foundation/config_contract/pod_config.py
  - applications/manager/manager_server/src/manager_server/core/application_config/memory_fields.py
  - applications/manager/manager_server/src/manager_server/core/application_config/memory_native.py
  - applications/manager/manager_server/src/manager_server/core/application_config/memory_service.py
  - applications/manager/manager_server/src/manager_server/core/config_version/cluster_snapshots.py
  - applications/manager/manager_server/src/manager_server/core/config_version/cluster_version_service.py
  - applications/manager/manager_server/src/manager_server/routers/application_config_routers.py
  - applications/manager/manager_server/src/manager_server/manager_config_push/client.py
created: 2026-09-04
author_note: "作者取自本文件在仓库中的首次提交（2026-09-04 11:40）；此后多位贡献者参与修订"
---

# agent-runtime 配置面接口文档

> 覆盖 runtime 服务配置平面四项能力:**配置下发**(`config_sync`)、**配置刷新**(`config_refresh`)、**可视化**(`/visualization/*` 只读观测端点)、**Memory Pod 下发**(见 §4)。
> 语义权威为 `designs/archive/Agent-Runtime-HLD.md` §3.1(冲突以它为准);本文面向调用方(Claw Manager / 运维 / 可视化前端),给出功能说明、入参出参字段表、curl 与真实返回示例。
> 示例来源:curl 载荷取自 HLD §3.1 完整示例(develop1 分支);返回示例为 local 模式真实拉起服务抓取(镜像名/命名空间等环境值以实际部署为准)。

## 0. 通用约定

### 0.1 基地址与端口

| 项 | 值 |
|---|---|
| 服务前缀 | `/api/session`(业务端点)/ `/visualization`(可视化端点,无前缀) |
| 默认端口 | 8091(`service_port`,部署形态经 Service/NodePort 暴露时以入口地址为准) |
| 认证 | `off` 保持原接口行为；`enforce` 要求 HTTPS/mTLS、允许的证书角色及绑定 Header，详见 [link-mtls-contract.md](link-mtls-contract.md)；可视化输出对 secrets 脱敏 |
| Content-Type | `application/json`(业务端点 POST) |

本文后续 curl 使用 HTTP 展示业务载荷，适用于 `off`、`observe` 模式。`enforce` 模式的调用方在相同载荷上增加客户端证书和绑定 Header，并使用 HTTPS 地址。

### 0.2 业务端点请求信封(Envelope)

`config_sync` / `config_refresh` 走框架统一信封,HTTP body 即下述 JSON:

| 字段 | 类型 | 必填 | 说明 |
|---|---|---|---|
| `type` | str | 是 | 端点名,须与 URL 路径段一致(如 `config_sync`) |
| `metadata` | object | 是 | 请求元数据 |
| `metadata.request_id` | str | 是 | 幂等键 + 链路追踪键(60s 窗口内同 id 重放回缓存结果) |
| `metadata.user_id` | str? | 否 | 操作者标识(下发方通常填 `ops`) |
| `metadata.bot_id` | str? | 否 | 机器人标识 |
| `metadata.session_id` | str? | 否 | 会话标识(配置面端点不使用,通常 `null`) |
| `metadata.extra.group_id` | str? | 否 | 分组标识 |
| `metadata.timestamp` / `trace_id` / `instance_id` / `channel` / `chat_id` | — | 否 | 透传字段,配置面不消费 |
| `rawdata` | object | 视端点 | 业务载荷:`config_sync` 为三段式配置;`config_refresh` **必须为空对象** |
| `version` | str | 否 | 信封版本,固定 `"1"` |

### 0.3 业务端点响应信封与错误码

成功响应 HTTP 2xx,业务数据在 `rawdata` 内:

```json
{
  "type": "config_sync",
  "metadata": { "request_id": "...", "...": "请求元数据回显" },
  "rawdata": { "ok": true, "…": "业务字段" },
  "ok": true,
  "error_code": null,
  "error_message": null,
  "version": "1"
}
```

失败响应(所有非 2xx)统一错误信封:

| 字段 | 类型 | 说明 |
|---|---|---|
| `ok` | bool | 固定 `false` |
| `error_code` | str | 见下表 |
| `error_message` | str | 人类可读描述(含失败原因明细) |
| `retry_after` | int?(秒) | 仅过载/暂态类错误携带(`STATE_UNAVAILABLE`、`SCOPE_QUEUE_FULL`、`SCOPE_FULL_TIMEOUT`、`NO_POD_AVAILABLE`),其余省略 |

配置面相关错误码:

| error_code | HTTP | 可重试 | 配置面含义 |
|---|---|---|---|
| `VALIDATION` | 400 | 否(改载荷) | 载荷校验失败(锁外零副作用,改后重发即可) |
| `CONFIG_SYNC_BUSY` | 409 | 稍后重试 | 上一次 config_sync/config_refresh 仍在执行(串行化锁被占),或受影响 scope 存在日落中间态待回收 |
| `STATE_UNAVAILABLE` | 503 | 是(`retry_after=1`) | Redis/DB 连接级故障(LB/客户端应重试而非放弃) |

### 0.4 可视化端点通用约定

- 全部 **GET、只读**,不写任何 Redis/DB/K8s 状态;成功响应统一包裹 `{ok: true, instance_id, generated_at, …端点载荷}`。
- 错误面:`400 {ok:false, detail}`(缺参/参数非法)、`404 {ok:false, detail}`(对象不存在)、`503 {ok:false, detail}`(sysctx 未就绪或内部异常,绝不裸 500)。
- **多副本视角差异**:经 LB 命中哪个副本就是哪个副本的数据(响应带 `instance_id` 标识应答者;要看指定副本请直连 Pod IP)。`stats.endpoints`、`recent_errors` 为**命中实例视角**;`stats.scopes`、`history`、`evaluation` 读 Redis,**全局视角**(全副本聚合)。
- 输出统一 `redact()` 脱敏:敏感 key(`password`/`secret`/`token`/`kubeconfig`/`credential`/`api_key`)→ `"***"`,URL 剥 userinfo,嵌套 JSON 字符串(如 `pod_spec_json`)深入内部脱敏。

---

## 1. 配置下发 `POST /api/session/config_sync`

### 1.1 功能说明

Claw Manager **全量配置下发**(场景 M):一次请求同时携带 `containers` / `templates` / `scopes` 三个列表,**快照式全量替换**——upsert 本批全部条目 + 删除 DB 中已消失的条目(容器以本批为集 GC)。旧 `kind/op` 增量协议与无 `containers` 键的 legacy 内联载荷均 400 拒绝(三段式契约独占)。

处理编排(全程持 `lock:config_sync` 串行化,忙 → 409):锁外校验(确定性 400、零副作用)→ 日落中间态检查 → **单事务写 DB**(全有或全无)→ 重建路由快照(原子 SET,`route` 匹配立即用新配置)→ 逐 scope 推 RM 池参数 + pod_spec(**eager 预热**:autoscale 下一拍即预热 `min_idle_pods`,从未被请求过的 scope 也生效)→ A 类软摘除老版本 Pod(不再接新会话,存量会话在**排空窗口**内继续原 Pod,窗口 = 下发时刻 + `session_ttl`)→ 被删/过期 scope 推 `min_idle=0` 并日落排空。

变更分类(服务端逐字段 diff 自动判定,无需调用方声明):

| 类别 | 触发 | 生效方式 |
|---|---|---|
| **A 类**(deploy 字段变更) | 镜像/端口/env/挂载/sidecar 等容器规格变化(`deploy_ver` 指纹不等) | 老 Pod 软摘除退出候选集,按新规格重建;存量会话排空窗口(下发 + `session_ttl`)内继续原 Pod,过窗回收 |
| **B 类**(策略字段变更) | `scope_concurrency`/`pod_concurrency`/`session_ttl`/`pod_ttl`/`min_idle_pods` | 快照覆盖 + RM 池参数重推,**立即生效**,不动存量 Pod |
| **路由性排除** | scope 的 `routing_rules` 变化 / `expires_at` 缩短到已过 | 同款日落排空:新会话立即走新规则,存量会话窗口内保持原池 |
| **删除** | 本批载荷未携带的模板/scope/容器 | DB 删行;被删 scope 停保温 + 日落排空(**「禁用」= 删除**,两级 `enabled` 字段已删) |

幂等性:同载荷重放收敛(`affected_scopes` 为空数组)。

### 1.2 入参

Envelope 外层见 §0.2;`rawdata` 为三段式配置快照:

#### `rawdata` 顶层

| 字段 | 类型 | 必填 | 说明 |
|---|---|---|---|
| `containers` | list[object] | 是 | 容器规格列表(主容器与 sidecar 同一 schema,角色由模板引用位置决定);**缺失此键 = legacy 载荷 → 400** |
| `templates` | list[object] | 是 | 模板列表(只持容器引用与 Pod 级字段) |
| `scopes` | list[object] | 是 | 路由 scope 列表 |

#### `containers[]` 字段(wire 对齐 K8s 原生 container 规范,camelCase)

| 字段 | 类型 | 必填 | 说明 |
|---|---|---|---|
| `container_id` | str | 是 | 业务键(≤100 字符,同批唯一);**未被任何模板引用 → 400**;同 id 双角色(既是主容器又是 sidecar)→ 400 |
| `name` | str | 主容器可缺省 | 容器名(DNS-1123,≤63);主容器缺省 `agent`;sidecar 必填且不得撞主容器名/兄弟 sidecar |
| `image` | str | 是 | 镜像(非空,≤512) |
| `imagePullPolicy` | str | 否 | 默认 `IfNotPresent` |
| `ports` | list | 否 | 主容器**必须有且仅有一个 `name="sse"` 端口**(gateway 直连契约,缺省 `[{"name":"sse","containerPort":8080}]`),可另有一个 `name="http"`;sidecar 至多 1 个**无名**端口(条目形如 `{"containerPort": 8321}`,不写 `name`) |
| `ports[].name` | str? | — | `"sse"` / `"http"`(主容器)或 `null`(sidecar) |
| `ports[].containerPort` | int | 是 | 1–65535 |
| `env` | list[{name, value}] | 否 | K8s 列表形态;name 重复或 value 非 str → 400 |
| `envFrom` | list | 否 | envFrom 引用注入:每项 `{prefix?, secretRef:{name, optional?}}` 或 `{prefix?, configMapRef:{name, optional?}}`(恰一 ref)。**密钥以引用名下发,值不落模板/快照/pod_spec** |
| `resources` | object | 否 | `{requests?: {cpu?, memory?}, limits?: {cpu?, memory?}}`,量纲字符串(如 `"500m"`/`"1Gi"`) |
| `volumeMounts` | list | 否 | `[{name, mountPath, subPath?, readOnly?}]`,按名引用模板 `volumes`;悬挂引用(卷未定义)→ 400;`subPath` 仅 configMap/secret/emptyDir 卷;`readOnly` 缺省按源类型(configMap/secret→true、hostPath/PVC/nfs/emptyDir→false、csi→卷源 `csi.readOnly` 布尔,mount 级显式值可覆盖) |
| `securityContext` | object | 否 | **主/sidecar 同一白名单**(决策 B,2026-09-11):`runAsUser`/`runAsGroup`(int ≥0,`null`=走镜像默认;注意不改变卷文件属主)、`privileged`(bool)、`capabilities:{add:[], drop:[]}`、`seccompProfile:{type}`、`appArmorProfile:{type}`(type ∈ {`Unconfined`, `RuntimeDefault`}) |
| `readinessProbe` | object | 否 | **主容器恒 `httpGet{path, port}`** + `initialDelaySeconds`/`periodSeconds`(缺省 5/5);`tcpSocket`/`timeoutSeconds` → 400;probe port 若给必须等于 sse 端口。sidecar 为 `tcpSocket{port}`/`httpGet{path, port}` 二选一(可整体缺省,默认 5/10/3),`timeoutSeconds` 1..300 |

> 未知键、内部表达不了的 K8s 字段(端口 `protocol` 等)→ **400,绝不静默丢弃**(防"看似配置了实际没生效")。

#### `templates[]` 字段(模板只持容器引用与 Pod 级/策略字段)

| 字段 | 类型 | 必填 | 默认 | 说明 |
|---|---|---|---|---|
| `template_id` | str | 是 | — | 模板业务键 |
| `template_name` / `description` | str | 否 | `""` | 元信息 |
| `main_container_id` | str | 是 | — | 主容器引用,必须在本批 `containers` 内 |
| `sidecar_container_ids` | list[str] | 否 | 无 | sidecar 引用列表(≤8,本批内,不得与主容器同 id、不得重复) |
| `volumes` | list[object] | 否 | 无 | **Pod 级卷定义**(K8s `spec.volumes` 同构):`[{name(DNS-1123,模板内唯一), 恰一源}]`;源 = `hostPath{path, type?}` / `configMap{name, items?}` / `persistentVolumeClaim{claimName}` / `nfs{server, path?}` / `emptyDir{}` / `csi{driver(必), readOnly?, volumeAttributes?}`(CSI 卷源如 `csi.spiffe.io` SPIRE workload API 套接字卷;`csi.readOnly` 是该卷挂载的只读缺省,实际生效面是 volumeMount 的 readOnly)。**未被任何容器挂载的卷 → 400** |
| `namespace` | str | 否 | `"default"` | K8s 命名空间(Pod 级) |
| `nodeName` | str? | 否 | `null` | 节点绑定(A 类,渲染 `V1PodSpec.nodeName` 绕过调度器点名上机);空串同 `null`;按 hostname 形态 ≤253 校验 |
| `pod_name` | str | 否 | `"agentserver"` | Pod 名前缀(pod_id = 前缀-随机后缀) |
| `sse_path` | str | 否 | `"/sse"` | SSE 路径(网关契约;真 AgentServer 为 `/api/v1/events/stream`) |
| `kubeconfig` | str? | 否 | `null` | K8s 认证(deploy 凭证,**不进 deploy_ver 指纹**,改它不触发日落) |
| `ready_timeout` | int(秒) | 否 | 300 | deploy 等 Ready 超时(下界 1) |
| `ready_poll_interval` | int(秒) | 否 | 2 | deploy 轮询间隔 |
| `scope_concurrency` | int | 否 | 3 | 该 scope 最大活跃会话数(scope 闸门,下界 1) |
| `pod_concurrency` | int | 否 | 2 | 单 Pod 最大并发(下界 1);`max_pods = ⌈scope_concurrency/pod_concurrency⌉` 为派生值 |
| `session_ttl` | int(秒) | 否 | 60 | 会话保活超时(下界 1) |
| `pod_ttl` | int(秒) | 否 | 300 | idle Pod 至 reclaim 的等待(下界 1) |
| `min_idle_pods` | int | 否 | 0 | 该 scope 最少热备 Pod 数(≥0) |

> `enabled` 字段已删(2026-09):模板生命周期 = 存在性,「禁用模板」= 从载荷删除(引用它的 scope 必须同批删除/改引用,否则 400)。残留 `enabled:false` 键 → 该模板视为缺席(被引用 → 400);`enabled:true` 残留静默忽略。
| `data` | object | 否 | `{}` | 透传扩展字段 |

> 模板级 K8s 派生字段用 K8s 拼写(`nodeName`),snake 双形态并存 → 400(防静默二义)。

#### `scopes[]` 字段

| 字段 | 类型 | 必填 | 默认 | 说明 |
|---|---|---|---|---|
| `scope_id` | str | 是 | — | 资源域标识,字符集 `[0-9A-Za-z._-]` ≤128(禁 `:` `*` 空白与非 ASCII——内嵌 Redis 键名) |
| `index` | int | 是 | — | 匹配序号;请求按 `(index 升序, scope_id 升序)` **first-fit** 首个命中即止(bool 拒绝) |
| `template_id` | str | 是 | — | 引用模板,**必须在本批模板列表内**;多个 scope 可引用同一模板 |
| `routing_rules` | str | 否 | `""` | 布尔表达式字符串;**null/空串/纯空白 = 通配兜底 scope**(命中一切);语法见下 |
| `expires_at` | str? | 否 | `null` | 可选过期时间(ISO-8601);到点后视为不生效;`null` = 永不过期。**生命周期唯一状态字段**(`enabled` 已删,「禁用」= 从载荷删除) |

> 残留 `enabled:false` 的 scope → 视为缺席剔除 + WARNING(等价于删除该 scope,服务端日落排空);`enabled:true` 残留静默忽略。

`routing_rules` 表达式语法:

```
group_id not in ('g1', 'g2') and (user_id in ('admin', 'user1') or bot_id in ('b1'))

条件     := field ('not'? 'in') '(' [值 {',' 值} [',']] ')'
表达式   := 条件经 and/or 与括号组合;优先级 条件 > and > or(同 SQL/Python)
field    := user_id | group_id | bot_id(固定小写枚举)
值        := 单引号串('' 加倍或 \' 转义引号,\\ 转义反斜杠;空列表 ():in 恒假、not_in 恒真)
关键字   := and / or / in / not(大小写不敏感);不支持一元 not
上限     := 长度 ≤ 8000,括号嵌套 ≤ 32
```

**下发方应保证含一个空表达式的通配 scope 兜底**;服务端缺失时仅 WARNING 放行,运行时无匹配 → 503 `CONFIG_NOT_FOUND`。

### 1.3 返回值(`rawdata`)

| 字段 | 类型 | 说明 |
|---|---|---|
| `ok` | bool | 固定 `true` |
| `templates_synced` | int | 本批 upsert 的模板数 |
| `templates_deleted` | int | DB 中被删除的模板数(本批未携带的) |
| `containers_synced` | int | 本批 upsert 的容器数 |
| `containers_deleted` | int | 被容器 GC 删除的容器数(不在本批引用集内的) |
| `scopes_synced` | int | 本批 upsert 的 scope 数 |
| `scopes_deleted` | int | 被删除的 scope 数 |
| `affected_scopes` | list[str] | 受影响 scope(A 类模板变更 ∪ 引用切换);幂等重放收敛为 `[]` |
| `wildcard_present` | bool | 载荷是否含生效中的通配兜底 scope |

### 1.4 curl 示例

> 完整示例(主容器 httpGet 探针 + envFrom 引用注入 + hostPath/configMap/PVC 卷;sidecar jiuwenbox 特权三件套 + tcpSocket 探针;单模板双容器;空 `routing_rules` 通配兜底 scope)。K8s Pod 内探测的脚本版本见 `scripts/config_sync_seed.sh`;同一份三段式 JSON(root 即 `rawdata` 内容)也可直接经 Manager Web「服务配置模板 → 导入」落库。

```bash
curl -s -X POST "http://127.0.0.1:8091/api/session/config_sync" \
  -H "Content-Type: application/json" \
  -d @- <<'JSON'
{
  "type": "config_sync",
  "metadata": {
    "request_id": "cfg-20260903-001",
    "user_id": "ops",
    "bot_id": "ops",
    "extra": {
      "group_id": "ops"
    }
  },
  "version": "1",
  "rawdata": {
    "containers": [
      {
        "container_id": "c-agentserver",
        "name": "jiuwenclaw-agentserver",
        "image": "swr.cn-north-4.myhuaweicloud.com/openjiuwen/jiuwenclaw-agentserver-amd64:0.0.10s",
        "imagePullPolicy": "IfNotPresent",
        "ports": [
          {
            "name": "sse",
            "containerPort": 8766
          }
        ],
        "envFrom": [
          {
            "secretRef": {
              "name": "jiuwenclaw-secret-configmap"
            }
          },
          {
            "configMapRef": {
              "name": "jiuwenclaw-agentserver-env"
            }
          }
        ],
        "securityContext": {
          "runAsUser": 0,
          "runAsGroup": 0
        },
        "readinessProbe": {
          "httpGet": {
            "path": "/api/v1/health",
            "port": 8766
          },
          "initialDelaySeconds": 5,
          "periodSeconds": 10
        },
        "volumeMounts": [
          {
            "name": "hp-code",
            "mountPath": "/app/jiuwenswarm"
          },
          {
            "name": "hp-rt-foundation",
            "mountPath": "/usr/local/lib/python3.11/site-packages/openjiuwen_runtime/foundation"
          },
          {
            "name": "hp-rt-management",
            "mountPath": "/usr/local/lib/python3.11/site-packages/openjiuwen_runtime/management"
          },
          {
            "name": "hp-openjiuwen",
            "mountPath": "/usr/local/lib/python3.11/site-packages/openjiuwen"
          },
          {
            "name": "gw-config",
            "mountPath": "/root/.jiuwenswarm/config/config.yaml",
            "subPath": "config.yaml"
          },
          {
            "name": "gw-envfile",
            "mountPath": "/root/.jiuwenswarm/config/.env",
            "subPath": ".env"
          },
          {
            "name": "data",
            "mountPath": "/root/.jiuwenswarm"
          }
        ]
      },
      {
        "container_id": "c-jiuwenbox",
        "name": "jiuwenbox",
        "image": "swr.cn-north-4.myhuaweicloud.com/openjiuwen/jiuwenclaw-sandbox-amd64:0.0.10s",
        "imagePullPolicy": "IfNotPresent",
        "ports": [
          {
            "containerPort": 8321
          }
        ],
        "env": [
          {
            "name": "JIUWENBOX_LISTEN",
            "value": "http://0.0.0.0:8321"
          },
          {
            "name": "JIUWENBOX_POLICY_PATH",
            "value": "/app/jiuwenswarm/jiuwenbox/src/jiuwenbox/configs/enterprise-policy.yaml"
          },
          {
            "name": "TZ",
            "value": "Asia/Shanghai"
          }
        ],
        "securityContext": {
          "privileged": true,
          "capabilities": {
            "add": [
              "SYS_ADMIN",
              "NET_ADMIN"
            ]
          },
          "seccompProfile": {
            "type": "Unconfined"
          },
          "appArmorProfile": {
            "type": "Unconfined"
          }
        },
        "readinessProbe": {
          "tcpSocket": {
            "port": 8321
          },
          "initialDelaySeconds": 10,
          "periodSeconds": 5
        },
        "volumeMounts": [
          {
            "name": "hp-cgroup",
            "mountPath": "/sys/fs/cgroup"
          },
          {
            "name": "hp-jiuwenbox",
            "mountPath": "/app/jiuwenswarm/jiuwenbox"
          },
          {
            "name": "data",
            "mountPath": "/home/app/.jiuwenswarm"
          }
        ]
      }
    ],
    "templates": [
      {
        "template_id": "default",
        "template_name": "default",
        "main_container_id": "c-agentserver",
        "sidecar_container_ids": [
          "c-jiuwenbox"
        ],
        "pod_name": "jiuwenclaw-agentserver",
        "namespace": "wmq",
        "nodeName": "ecs-38b3-0002",
        "sse_path": "/api/v1/events/stream",
        "scope_concurrency": 3,
        "pod_concurrency": 2,
        "session_ttl": 60,
        "pod_ttl": 3600,
        "min_idle_pods": 1,
        "ready_timeout": 240,
        "volumes": [
          {
            "name": "hp-code",
            "hostPath": {
              "path": "/root/wangxin/jiuwenswarm",
              "type": "Directory"
            }
          },
          {
            "name": "hp-rt-foundation",
            "hostPath": {
              "path": "/root/wangxin/agent-runtime/foundation/openjiuwen_runtime/foundation",
              "type": "Directory"
            }
          },
          {
            "name": "hp-rt-management",
            "hostPath": {
              "path": "/root/wangxin/agent-runtime/management/openjiuwen_runtime/management",
              "type": "Directory"
            }
          },
          {
            "name": "hp-openjiuwen",
            "hostPath": {
              "path": "/root/wangxin/agent-core/openjiuwen",
              "type": "Directory"
            }
          },
          {
            "name": "gw-config",
            "configMap": {
              "name": "jiuwenclaw-gateway-config"
            }
          },
          {
            "name": "gw-envfile",
            "configMap": {
              "name": "jiuwenclaw-gateway-envfile"
            }
          },
          {
            "name": "data",
            "persistentVolumeClaim": {
              "claimName": "jiuwenclaw-pvc"
            }
          },
          {
            "name": "hp-cgroup",
            "hostPath": {
              "path": "/sys/fs/cgroup",
              "type": "Directory"
            }
          },
          {
            "name": "hp-jiuwenbox",
            "hostPath": {
              "path": "/root/wangxin/jiuwenswarm/jiuwenbox",
              "type": "Directory"
            }
          }
        ]
      }
    ],
    "scopes": [
      {
        "scope_id": "default",
        "index": 100,
        "template_id": "default",
        "routing_rules": ""
      }
    ]
  }
}
JSON
```

### 1.5 返回值示例

成功(信封已折叠为 `rawdata` 内容,外层见 §0.3):

```json
{
  "ok": true,
  "templates_synced": 2,
  "templates_deleted": 0,
  "containers_synced": 3,
  "containers_deleted": 0,
  "scopes_synced": 2,
  "scopes_deleted": 0,
  "affected_scopes": [
    "scope-default",
    "scope-vip"
  ],
  "wildcard_present": true
}
```

失败(400,legacy 内联载荷被三段式契约拒绝;DB/Redis 零副作用):

```json
{
  "type": "config_sync",
  "metadata": { "request_id": "req-f1005268", "...": "..." },
  "rawdata": {},
  "ok": false,
  "error_code": "VALIDATION",
  "error_message": "config_sync requires the three-part contract {containers, templates, scopes}; legacy inline templates are no longer accepted",
  "version": "1"
}
```

---

## 2. 配置刷新 `POST /api/session/config_refresh`

### 2.1 功能说明

强制刷新(场景 M-R,**无载荷**端点):不改任何配置值、不写 DB、不动路由快照——把**全部存活 scope** 的现有 Pod 优雅日落并**按存量配置重建**。适用:配置漂移自愈、镜像同 tag 更新后强制重拉、运行时异常兜底重建。

每 scope 三步(顺序红线:bump 先于摘除,任何中途失败形态都收敛于"老 Pod 暂时继续接新流量",重试即收敛):

1. **代次 +1**(`generation` HINCRBY 唯一写点)——老代 Pod 即刻退出候选集,**不接新会话**;存量会话在排空窗口内继续原 Pod 服务(亲和不受影响),见 §2.2;
2. 重推池参数 + pod_spec(值未变,确保 RM 缓存/预热就绪;过期 scope 只日落不保温,min_idle=0);
3. 候选集全量软摘除——老代 Pod 保留至**排空截止 = 刷新时刻 + `session_ttl`**(优雅排空窗口)后回收,autoscale 按缓存的 pod_spec(即存量配置)重建新代暖 Pod。

与 `config_sync` 共用串行化锁:上一次操作未完成 → 409 `CONFIG_SYNC_BUSY`。非幂等但收敛:每次调用 = 一轮全量日落重建,**成功后勿自动重试**。

### 2.2 代价与操作建议(务必低峰期执行)

本端点是配置平面中**影响面最大的操作**——一次调用对**全部 scope 的全部 Pod**(含从未被请求的 `min_idle` 暖 Pod)做整体换代,代价如下,建议在业务低峰期执行:

| 代价 | 说明 |
|---|---|
| **全量冷启动** | 每个 scope 的 Pod 池整体重建,重建完成前新会话承担全额冷启动等待(真镜像实测 p50≈12s,max≈16s/Pod) |
| **瞬时容量上浮** | 排空纪元期间每个 scope 的容量上限临时 `max_pods+1`(surge 余量,给补位 Pod 让槽),瞬时物理 Pod 数可达 Σ(max_pods+1);排空收尾自动回落 |
| **存量会话有界保留,过窗硬切** | 老代 Pod 保留至 刷新时刻 + `session_ttl`;窗口内存量会话**不打断**、继续原 Pod 原配置;**窗口截止仍未结束的活跃会话将被硬切重放置**——上下文不迁移、重放置再付一次全额冷启动 |
| **配置面阻塞** | 排空窗口内再触发 `config_sync`/`config_refresh` 均可能 409 `CONFIG_SYNC_BUSY`,等待窗从"约一拍对账"拉长为 **≤ `session_ttl` + tick**——期间无法下发任何配置变更 |

操作建议:

1. **业务低峰期执行**,避开活跃会话高峰(排空窗口与 `session_ttl` 同量级,活跃会话越多、过窗硬切面越大);
2. 配置变更**优先走 `config_sync`**(A/B 类按需日落,影响面只限受影响模板引用的 scope);`config_refresh` 仅用于漂移自愈、同 tag 镜像强拉、运行时异常兜底重建;
3. **攒批一次执行、勿连续刷新**——多代日落会叠加占位,延长闸门阻塞窗;
4. 执行后经 `GET /visualization/scopes` 确认各 scope 收敛(`phase=active`、`generation` 已更新、Pod 数回落 `max_pods`)再进行其他操作。

### 2.3 入参

Envelope 外层见 §0.2;**`rawdata` 必须为空对象 `{}`**(非空 → 400 `VALIDATION`)。

### 2.4 返回值(`rawdata`)

| 字段 | 类型 | 说明 |
|---|---|---|
| `ok` | bool | 固定 `true` |
| `scopes_refreshed` | int | 完成刷新的 scope 数(悬挂引用的 scope 跳过不计) |
| `pods_sunset` | int | 被软摘除的 Pod 总数(仅统计 SM 候选集内成员;从未被 route 过的 RM 暖 Pod 不计数,但同样被代次日落) |
| `generations` | object | `{scope_id: 新代次号}` 逐 scope 返回(bump 后的 `generation` 值,单调递增) |

### 2.5 curl 示例

```bash
curl -s -X POST "http://127.0.0.1:8091/api/session/config_refresh" \
  -H "Content-Type: application/json" \
  -d '{
    "type": "config_refresh",
    "metadata": {
      "request_id": "cfg-refresh-20260904-001",
      "user_id": "ops",
      "bot_id": "ops",
      "extra": {"group_id": "ops"}
    },
    "rawdata": {}
  }'
```

### 2.6 返回值示例

成功(2 个 scope、1 个在候选集的 Pod 被日落,两 scope 代次均升到 1):

```json
{
  "ok": true,
  "scopes_refreshed": 2,
  "pods_sunset": 1,
  "generations": {
    "scope-vip": 1,
    "scope-default": 1
  }
}
```

失败(400,带了载荷):

```json
{
  "type": "config_refresh",
  "metadata": { "request_id": "req-6ceb55bc", "...": "..." },
  "rawdata": {},
  "ok": false,
  "error_code": "VALIDATION",
  "error_message": "config_refresh takes no payload; send config via config_sync",
  "version": "1"
}
```

忙(409,上一次 config_sync/config_refresh 仍在执行或受影响 scope 有日落 Pod 待回收):

```json
{
  "type": "config_refresh",
  "metadata": { "request_id": "...", "...": "..." },
  "rawdata": {},
  "ok": false,
  "error_code": "CONFIG_SYNC_BUSY",
  "error_message": "a previous config_refresh is still in progress",
  "version": "1"
}
```

---

## 2b. 外部预建 Pod 端点(routing 模式,2026-10-routing-deploy-mode)

> 仅 `AGENT_RUNTIME_DEPLOY_MODE=routing` 时可用(full 模式调用返回 400 VALIDATION)。
> 该模式下 agent-runtime 对 K8s **零 API 调用**(SA 无需任何 pods 权限):客户用
> StatefulSet(+headless service)预拉起 AgentServer,把 Pod 域名注册进来,
> runtime 只做分配;存活检测=直连域名的 HTTP 健康探测(参数取 scope 模板)。

### 2b.1 注册 `POST /api/session/register_pods`

载荷(rawdata,全必填、无可选参数):

| 字段 | 类型 | 必填 | 说明 |
|---|---|---|---|
| scope_id | string | 是 | 目标路由 scope,须已 config_sync 下发,否则 400 |
| pods | 对象数组 | 是 | 每项 `{name, host}` 均必填:name=K8s Pod 名(禁 `{`/`}`/`:`);host=Pod 稳定域名(headless service 形态,禁空白与 `/`)。数组非空、去重 |

行为:先写声明表(Redis 持久化)→ 逐个 `GET http://{host}:{sse_port}{health_path}` 探测(端口/路径由 scope 模板推导,模板须与客户 StatefulSet 一致;scope 无模板 400):通过 → 注册入池并返回 `pod_sse_url`(= `http://{host}:{sse_port}{sse_path}`,gateway 直连该域名);失败 → pending,由 30s 后台收养循环重试(StatefulSet 重建同名换 IP 后自动回池)。幂等:同名重注册=覆盖声明;已注册且探测通过的 Pod 不重复处理。

返回值(`rawdata`):

```json
{
  "scope_id": "prod-default",
  "registered": [{"pod": "agentserver-0", "pod_sse_url": "http://agentserver-0.as-svc.ns.svc:8086/sse"}],
  "already_registered": [],
  "pending": [{"pod": "agentserver-1", "reason": "probe_failed"}]
}
```

curl 示例:

```bash
curl -X POST http://runtime:8091/api/session/register_pods \
  -H 'Content-Type: application/json' \
  -d '{"metadata": {"request_id": "reg-001"},
       "rawdata": {"scope_id": "prod-default",
                   "pods": [{"name": "agentserver-0", "host": "agentserver-0.as-svc.agentserver.svc"}]}}'
```

### 2b.2 注销 `POST /api/session/deregister_pods`

| 字段 | 类型 | 必填 | 说明 |
|---|---|---|---|
| scope_id | string | 是 | 同上 |
| pods | string[] | 是 | 要注销的 Pod 名(可部分注销;非空) |

行为:驱逐该批 Pod 上全部活跃会话(gateway 自动重路由)→ 删声明 → 解注册。**绝不物理删**(缩容由客户操作 StatefulSet)。幂等。

返回值(`rawdata`):`{"deregistered": ["agentserver-1"], "evicted_sessions": 3}`

### 2b.3 错误码

| 码 | HTTP | 场景 |
|---|---|---|
| VALIDATION | 400 | 参数缺失/格式错/scope 不存在或无模板/full 模式调用 |
| STATE_UNAVAILABLE | 503 | Redis 故障(可重试) |

限制:link mTLS enforce × routing 组合启动即报错(证书物料无法注入外部 Pod);gateway 与 runtime 须能解析/直达注册域名;池空(全忙或全 pending)→ route 返回 503 NO_POD_AVAILABLE(语义=需扩 StatefulSet 并注册新地址)。

## 3. 可视化端点 `GET /visualization/*`

全部只读、用于定位问题(实例/依赖/后台任务总览、会话与 scope 池状态、DB 配置、请求统计、趋势采样、系统评估报告)。通用约定见 §0.4。辅助端点 `GET /healthz`(进程就绪探针,503 = 未就绪)返回 `{ok, instance_id, service_type: "runtime", namespace, pod_name, hostname}`。

### 3.1 `/visualization/overview` —— 实例总览

**功能**:本实例版本/配置摘要(脱敏)+ 依赖 readiness + 7 个后台任务的间隔/超时/计数器/当前 leader。排查"哪个副本在跑后台任务/依赖是否健康"入口。

**入参**:无。

**返回字段**:

| 字段 | 类型 | 说明 |
|---|---|---|
| `mode` | str | 运行模式(`local`/`server`) |
| `uptime_sec` | float | 进程存活秒数 |
| `pid` / `python` / `platform` | int/str/str | 进程号 / Python 版本 / 平台 |
| `config` | object | 脱敏配置摘要:命名空间、5 个后台任务间隔、`health_probe_timeout`、`scope_full_timeout`、`default_session_ttl`、自评估四项(sample_interval/interval/llm_enabled/pod_budget)、`kubeconfig`(脱敏 `"***"`)、服务 host/port、`redis_url`(剥凭据)、DB 类型/主机/库名 |
| `readiness` | object | 依赖就绪:`{db, redis, kubernetes, lock, cache, ready}` |
| `jobs` | list[object] | 7 个后台任务(`sm_sweep`/`rm_autoscale`/`rm_reclaim`/`rm_watch`/`rm_reconcile`/`sys_sample`/`sys_eval`)逐个:`name`、`instance_id`、`running`、`ticks`/`ok_ticks`/`error_ticks`/`aborted_ticks`/`timedout_ticks`/`lock_misses`(计数器)、`last_tick_at`(epoch 秒)、`last_duration_ms`、`last_error`、`interval_sec`、`tick_timeout_sec`、`leader`(`{instance_id, is_local, ttl_sec}` 或 `null`——tick 间隙锁瞬时缺失 → `null` 属正常) |

**curl 与返回示例**:

```bash
curl -s "http://127.0.0.1:8091/visualization/overview"
```

```json
{
  "mode": "local",
  "uptime_sec": 0.2,
  "pid": 738541,
  "python": "3.11.4",
  "platform": "Linux-5.15.0-161-generic-x86_64-with-glibc2.35",
  "config": {
    "mode": "local",
    "default_namespace": "default",
    "sweep_interval": 1,
    "autoscale_interval": 1,
    "reclaim_interval": 1,
    "watch_interval": 10,
    "reconcile_interval": 30,
    "health_probe_timeout": 3.0,
    "scope_full_timeout": 30.0,
    "default_session_ttl": 60,
    "eval_sample_interval": 30,
    "eval_interval": 300,
    "eval_llm_enabled": false,
    "eval_pod_budget": 0,
    "kubeconfig": null,
    "service_host": "0.0.0.0",
    "service_port": 8090,
    "redis_url": "redis://localhost:6379/0",
    "db_type": "none",
    "db_host": null,
    "db_name": null
  },
  "readiness": {
    "db": true,
    "redis": true,
    "kubernetes": null,
    "lock": null,
    "cache": null,
    "ready": true
  },
  "jobs": [
    {
      "name": "sm_sweep",
      "instance_id": "ecs-38b3-0002:650ec2e1",
      "running": true,
      "ticks": 1,
      "ok_ticks": 1,
      "error_ticks": 0,
      "aborted_ticks": 0,
      "timedout_ticks": 0,
      "lock_misses": 0,
      "last_tick_at": 1788490029.025,
      "last_duration_ms": 3.18,
      "last_error": null,
      "interval_sec": 1,
      "tick_timeout_sec": 30,
      "leader": null
    }
  ],
  "ok": true,
  "instance_id": "ecs-38b3-0002:650ec2e1",
  "generated_at": 1788490029.076
}
```

> `jobs` 实际返回 7 项,此处示例截断为 1 项。

### 3.2 `/visualization/scopes` —— 全部 scope 清单

**功能**:全部 scope(RM 键 ∪ 路由快照)逐行容量摘要——scope 池拓扑总览页数据源。

**入参**(query):

| 参数 | 类型 | 默认 | 说明 |
|---|---|---|---|
| `limit` | int | 100 | 返回行数上限,夹取 [1, 500](行读放大 6 读/scope,大规模部署调小) |

**返回字段**:

| 字段 | 类型 | 说明 |
|---|---|---|
| `scopes` | list[object] | 逐 scope 摘要,字段见下 |
| `total` | int | 全部 scope 总数 |
| `truncated` | bool | 是否因 `limit` 截断 |

`scopes[]` 行字段:

| 字段 | 类型 | 说明 |
|---|---|---|
| `scope_id` | str | scope 标识 |
| `phase` | str | 生效分类:`active`(正常)/ `disabled`(scope 过期或引用模板悬挂)/ `missing_rm_cfg`(快照生效但 RM 无 config 键)/ `orphan_rm`(RM 有键但不在快照) |
| `template_id` | str? | 引用模板 |
| `expires_at` | str? | 过期时间(ISO-8601) |
| `pods` / `idle` / `deploying` | int | Pod 总数 / 空闲数 / 部署中数 |
| `session_count` | int | 活跃会话数 |
| `max_pods` / `min_idle_pods` | int | Pod 上限(派生 ⌈sc/pc⌉)/ 最小热备 |
| `scope_concurrency` / `pod_concurrency` / `session_ttl` | int? | 模板策略字段(模板缺失时为 `null`) |

**curl 与返回示例**:

```bash
curl -s "http://127.0.0.1:8091/visualization/scopes?limit=100"
```

```json
{
  "scopes": [
    {
      "scope_id": "scope-default",
      "phase": "active",
      "template_id": "tpl-standard",
      "expires_at": null,
      "pods": 1,
      "idle": 0,
      "deploying": 0,
      "session_count": 1,
      "max_pods": 3,
      "min_idle_pods": 1,
      "scope_concurrency": 6,
      "pod_concurrency": 2,
      "session_ttl": 120
    },
    {
      "scope_id": "scope-vip",
      "phase": "active",
      "template_id": "tpl-vip",
      "expires_at": null,
      "pods": 0,
      "idle": 0,
      "deploying": 0,
      "session_count": 0,
      "max_pods": 2,
      "min_idle_pods": 0,
      "scope_concurrency": 3,
      "pod_concurrency": 2,
      "session_ttl": 300
    }
  ],
  "total": 2,
  "truncated": false,
  "ok": true,
  "instance_id": "ecs-38b3-0002:650ec2e1",
  "generated_at": 1788490029.076
}
```

### 3.3 `/visualization/scope` —— 单 scope 池详情

**功能**:单 scope 的 RM 池状态(逐 Pod 详情)/ SM 容量闸门与等待队列 / 路由快照内定义。

**入参**(query):

| 参数 | 类型 | 必填 | 默认 | 说明 |
|---|---|---|---|---|
| `scope_id` | str | 是 | — | scope 标识 |
| `limit` | int | 否 | 50 | 逐 Pod 详情条数上限,夹取 [1, 500] |

**返回字段**:

| 字段 | 类型 | 说明 |
|---|---|---|
| `scope_id` | str | scope 标识 |
| `phase` | str | 生效分类(同 §3.2) |
| `rm` | object | RM 池状态,字段见下 |
| `sm` | object | SM 侧状态,字段见下 |

`rm` 字段:

| 字段 | 类型 | 说明 |
|---|---|---|
| `rm.pod_count` / `idle_count` / `deploying_count` / `deploy_followers` | int | Pod 总数 / 空闲数 / 部署中数 / deploy follower 等待数 |
| `rm.scope_config` | object | RM 缓存的池配置(脱敏):`min_idle_pods`/`max_pods`/`pod_ttl`/`pod_concurrency`/`deploy_ver`/`pod_spec_json`(deploy 子集 JSON 串)/`generation` |
| `rm.pods` | list[object] | 逐 Pod:`pod_id`、`idle`、`health_fails`、`idle_since`、`scope_id`、`pod_sse_url`、`pod_ip`、`namespace`、`deploy_ver`、`phase`、`created_ts`、`sse_port`、`health_path`、`generation` |
| `rm.total_pods` / `truncated` | int/bool | 总数与是否截断 |

`sm` 字段:

| 字段 | 类型 | 说明 |
|---|---|---|
| `sm.session_count` / `candidate_pods` | int/list | 活跃会话数 / 候选集 Pod id |
| `sm.capacity` | object? | 生效容量闸门(快照无此 scope 的孤儿为 `null`):`template_id`、`expires_at`、`scope_concurrency`、`pod_concurrency`、`session_ttl`、`pod_ttl`、`min_idle_pods`、`max_pods`(派生 ⌈sc/pc⌉)、`session_utilization`(0–1)、`route_budget_sec`(= `ready_timeout + 10`) |
| `sm.routing` | object? | 快照内路由定义:`scope_id`、`index`、`template_id`、`routing_rules`、`expires_at`、`data`(不在快照为 `null`) |

**curl 与返回示例**:

```bash
curl -s "http://127.0.0.1:8091/visualization/scope?scope_id=scope-default&limit=50"
```

```json
{
  "scope_id": "scope-default",
  "phase": "active",
  "rm": {
    "pod_count": 1,
    "idle_count": 0,
    "deploying_count": 0,
    "deploy_followers": 0,
    "scope_config": {
      "min_idle_pods": "1",
      "max_pods": "3",
      "pod_ttl": "600",
      "deploy_ver": "7257231fcba16409",
      "pod_spec_json": "{\"agent_image\": \"…\", \"namespace\": \"agent-runtime-pool\", \"sse_port\": 8086, \"sse_path\": \"/sse\", \"health_path\": \"/api/v1/health\", \"agent_env\": {\"AGENT_HTTP_ENABLED\": \"true\", \"AGENT_HTTP_PORT\": \"8086\"}, \"agent_cpu_request\": \"500m\", \"…\": \"deploy 子集完整 JSON(已脱敏)\"}",
      "generation": "1"
    },
    "pods": [
      {
        "pod_id": "agentserver-yaay2tnb",
        "idle": false,
        "health_fails": 0,
        "idle_since": null,
        "scope_id": "scope-default",
        "pod_sse_url": "http://10.42.0.2:8086/sse",
        "pod_ip": "10.42.0.2",
        "namespace": "agent-runtime-pool",
        "deploy_ver": "7257231fcba16409",
        "phase": "created",
        "created_ts": "1788490029",
        "sse_port": "8086",
        "health_path": "/api/v1/health",
        "generation": ""
      }
    ],
    "total_pods": 1,
    "truncated": false
  },
  "sm": {
    "session_count": 1,
    "candidate_pods": [],
    "capacity": {
      "template_id": "tpl-standard",
      "expires_at": null,
      "scope_concurrency": 6,
      "pod_concurrency": 2,
      "session_ttl": 120,
      "pod_ttl": 600,
      "min_idle_pods": 1,
      "max_pods": 3,
      "session_utilization": 0.167,
      "route_budget_sec": 340.0
    },
    "routing": {
      "scope_id": "scope-default",
      "index": 100,
      "template_id": "tpl-standard",
      "routing_rules": "",
      "enabled": true,
      "expires_at": null
    }
  },
  "ok": true,
  "instance_id": "ecs-38b3-0002:650ec2e1",
  "generated_at": 1788490029.079
}
```

> `pod_spec_json` 为完整 deploy 子集 JSON 串,此处中段截断示意。

404 示例(RM 无键、无会话、且不在快照):

```json
{ "ok": false, "detail": "scope not found: scope-nope" }
```

### 3.4 `/visualization/session` —— 单会话状态

**功能**:单会话 HASH / 到期 / 所属 scope 等待队列 / 绑定 Pod 的 SSE 地址与版本。

**入参**(query):

| 参数 | 类型 | 必填 | 说明 |
|---|---|---|---|
| `session_id` | str | 是 | 会话标识 |

**返回字段**:

| 字段 | 类型 | 说明 |
|---|---|---|
| `session_id` | str | 会话标识 |
| `session` | object | 会话 HASH:`scope_id`、`pod_id`、`expiry`(到期 epoch 秒)、`session_ttl` |
| `expiry_score` | float? | 到期分数(epoch 秒) |
| `ttl_remaining_s` | float? | 剩余存活秒数 |
| `scope` | object? | 所属 scope(有 `scope_id` 才返回):`scope_id`、`waiters`、`session_count`、`candidate_pods` |
| `pod` | object? | 绑定 Pod(有绑定才返回):`pod_id`、`sse_url`、`deploy_ver`、`session_ids_on_pod`(同 Pod 全部会话) |

**curl 与返回示例**:

```bash
curl -s "http://127.0.0.1:8091/visualization/session?session_id=sess-7f3a2b"
```

```json
{
  "session_id": "sess-7f3a2b",
  "session": {
    "scope_id": "scope-default",
    "pod_id": "agentserver-yaay2tnb",
    "expiry": "1788490149",
    "session_ttl": "120"
  },
  "expiry_score": 1788490149.0,
  "ttl_remaining_s": 119.9,
  "scope": {
    "scope_id": "scope-default",
    "session_count": 1,
    "candidate_pods": []
  },
  "pod": {
    "pod_id": "agentserver-yaay2tnb",
    "sse_url": "http://10.42.0.2:8086/sse",
    "deploy_ver": "7257231fcba16409",
    "session_ids_on_pod": ["sess-7f3a2b"]
  },
  "ok": true,
  "instance_id": "ecs-38b3-0002:650ec2e1",
  "generated_at": 1788490029.083
}
```

### 3.5 `/visualization/config` —— DB 配置观测

**功能**:DB 现行配置(routing scopes + templates 摘要,脱敏)+ 路由快照观测 + RM Redis 缓存计数。核对"下发是否落库、快照是否一致"。

**入参**:无。

**返回字段**:

| 字段 | 类型 | 说明 |
|---|---|---|
| `routing_scopes` | list[object] | DB 全部 scope(wire 形态):`scope_id`、`index`、`template_id`、`routing_rules`、`enabled`、`expires_at` |
| `templates` | list[object] | 模板摘要(脱敏):`template_id`、`enabled`、`agent_image`、`namespace`、`scope_concurrency`、`session_ttl`、`pod_concurrency`、`max_pods`、`min_idle_pods`、`pod_ttl`、`kubeconfig`(脱敏) |
| `routing_snapshot` | object | 快照观测:`exists`、`ver`(重建时间戳)、`scope_count`、`template_count` |
| `redis` | object | `rm_scope_configs`(RM 侧 scope config 键数)、`rm_registered_pods`(注册 Pod 总数) |

**curl 与返回示例**:

```bash
curl -s "http://127.0.0.1:8091/visualization/config"
```

```json
{
  "routing_scopes": [
    {
      "scope_id": "scope-vip",
      "index": 0,
      "template_id": "tpl-vip",
      "routing_rules": "user_id in ('user-vip-1', 'user-vip-2')",
      "enabled": true,
      "expires_at": null
    },
    {
      "scope_id": "scope-default",
      "index": 100,
      "template_id": "tpl-standard",
      "routing_rules": "",
      "enabled": true,
      "expires_at": null
    }
  ],
  "templates": [
    {
      "template_id": "tpl-standard",
      "enabled": true,
      "agent_image": "swr.cn-north-4.myhuaweicloud.com/openjiuwen/jiuwenclaw-agentserver-amd64:0.3.1",
      "namespace": "agent-runtime-pool",
      "scope_concurrency": 6,
      "session_ttl": 120,
      "pod_concurrency": 2,
      "max_pods": 3,
      "min_idle_pods": 1,
      "pod_ttl": 600,
      "kubeconfig": null
    },
    {
      "template_id": "tpl-vip",
      "enabled": true,
      "agent_image": "swr.cn-north-4.myhuaweicloud.com/openjiuwen/jiuwenclaw-agentserver-amd64:0.3.1",
      "namespace": "agent-runtime-pool",
      "scope_concurrency": 3,
      "session_ttl": 300,
      "pod_concurrency": 2,
      "max_pods": 2,
      "min_idle_pods": 0,
      "pod_ttl": 900,
      "kubeconfig": null
    }
  ],
  "routing_snapshot": {
    "exists": true,
    "ver": 1788490029,
    "scope_count": 2,
    "template_count": 2
  },
  "redis": {
    "rm_scope_configs": 2,
    "rm_registered_pods": 1
  },
  "ok": true,
  "instance_id": "ecs-38b3-0002:650ec2e1",
  "generated_at": 1788490029.089
}
```

### 3.6 `/visualization/stats` —— 请求统计

**功能**:per-endpoint 请求统计(**命中实例视角**)+ per-scope 计数(**Redis 全副本聚合**,route/acquire 计数经每副本 5s 批量 flush,任意副本读到同一全局值)。

**入参**:无。

**返回字段**:

| 字段 | 类型 | 说明 |
|---|---|---|
| `started_at` / `uptime_sec` / `pid` | float/float/int | 实例启动时间(epoch)/ 存活秒数 / 进程号 |
| `latency_window` | int | 延迟分位数的滑动窗口(请求数) |
| `requests` | object | `{total, ok, error}` 汇总 |
| `endpoints` | object | 逐端点(命中实例视角):`total`、`ok`、`error`、`by_error_code`(错误码→次数)、`p50_ms`、`p95_ms`、`max_ms` |
| `scopes` | object | 逐 scope 全局计数(有值的 scope 才出现):`route_total`/`route_ok`/`route_err_scope_full_timeout`/`route_err_scope_queue_full`/`route_err_no_pod_available`/`acq_deployed`/`acq_reuse`/`acq_need_acquire`/`ev_reclaimed`/`ev_pod_dead`/`ev_autoscale_deployed` 等(单调递增累计值) |

**curl 与返回示例**:

```bash
curl -s "http://127.0.0.1:8091/visualization/stats"
```

```json
{
  "started_at": 1788490834.5,
  "uptime_sec": 1.4,
  "latency_window": 1024,
  "requests": {
    "total": 5,
    "ok": 3,
    "error": 2
  },
  "endpoints": {
    "config_refresh": {
      "total": 2, "ok": 1, "error": 1,
      "by_error_code": { "VALIDATION": 1 },
      "p50_ms": 7.6, "p95_ms": 7.6, "max_ms": 7.6
    },
    "config_sync": {
      "total": 2, "ok": 1, "error": 1,
      "by_error_code": { "VALIDATION": 1 },
      "p50_ms": 82.8, "p95_ms": 82.8, "max_ms": 82.8
    },
    "route": {
      "total": 1, "ok": 1, "error": 0,
      "by_error_code": {},
      "p50_ms": 5.5, "p95_ms": 5.5, "max_ms": 5.5
    }
  },
  "pid": 742117,
  "scopes": {
    "scope-default": {
      "acq_need_acquire": 1,
      "acq_deployed": 1,
      "route_total": 1,
      "route_ok": 1,
      "ev_autoscale_deployed": 1
    }
  },
  "ok": true,
  "instance_id": "ecs-38b3-0002:320b06dc",
  "generated_at": 1788490835.9
}
```

### 3.7 `/visualization/recent_errors` —— 最近错误

**功能**:本进程最近错误环形缓冲(新在前,单进程视角,容量 200)。

**入参**(query):

| 参数 | 类型 | 默认 | 说明 |
|---|---|---|---|
| `limit` | int | 50 | 返回条数上限,夹取 [1, 200] |

**返回字段**:

| 字段 | 类型 | 说明 |
|---|---|---|
| `errors` | list[object] | 逐条(新在前):`ts`(epoch 秒)、`endpoint`、`error_code`、`duration_ms`、`detail` |

**curl 示例**:

```bash
curl -s "http://127.0.0.1:8091/visualization/recent_errors?limit=20"
```

```json
{
  "errors": [
    {
      "ts": 1788490029.0,
      "endpoint": "config_refresh",
      "error_code": "VALIDATION",
      "duration_ms": 1.2,
      "detail": "config_refresh takes no payload; send config via config_sync"
    }
  ],
  "ok": true,
  "instance_id": "ecs-38b3-0002:650ec2e1",
  "generated_at": 1788490029.1
}
```

### 3.8 `/visualization/history` —— 单 scope 历史趋势

**功能**:单 scope 历史趋势采样(`sys_sample` job 每 `eval_sample_interval`(默认 30s)一拍;数据在 Redis,25h TTL——重启不丢、**全局一致**;新在前)。

**入参**(query):

| 参数 | 类型 | 必填 | 默认 | 说明 |
|---|---|---|---|---|
| `scope_id` | str | 是 | — | scope 标识 |
| `window_sec` | int | 否 | 3600 | 回看窗口(秒),夹取 [60, 86400] |
| `limit` | int | 否 | 240 | 点数上限,夹取 [1, 1440](超限保留最新) |

**返回字段**:

| 字段 | 类型 | 说明 |
|---|---|---|
| `scope_id` / `window_sec` | str/int | 回显 |
| `points` | list[object] | 采样点(新在前),紧凑短键见下表 |
| `counters_current` | object | 该 scope 当前累计计数(同 §3.6 `scopes.{scope_id}`) |

`points[]` 短键语义(计数项为单调累计值,相邻差分即速率):

| 键 | 含义 | 键 | 含义 |
|---|---|---|---|
| `t` | 采样时间(epoch 秒) | `rt` | route 总数累计 |
| `p` | Pod 总数 | `ef` | `SCOPE_FULL_TIMEOUT` 错误累计 |
| `i` | 空闲 Pod 数 | `eq` | `SCOPE_QUEUE_FULL` 错误累计 |
| `d` | 部署中 Pod 数 | `en` | `NO_POD_AVAILABLE` 错误累计 |
| `s` | 活跃会话数 | `ad` | acquire 新部署 Pod 累计 |
| `w` | 等待队列长度 | `ar` | acquire 复用 Pod 累计 |
| — | — | `rc` | 会话到期回收累计 |
| — | — | `dd` | Pod 死亡回收累计 |

**curl 与返回示例**:

```bash
curl -s "http://127.0.0.1:8091/visualization/history?scope_id=scope-default&window_sec=3600"
```

```json
{
  "scope_id": "scope-default",
  "window_sec": 3600,
  "points": [
    {
      "t": 1788490835, "p": 2, "i": 1, "d": 0, "s": 1, "w": 0,
      "rt": 1, "ef": 0, "eq": 0, "en": 0, "ad": 1, "ar": 0, "rc": 0, "dd": 0
    },
    {
      "t": 1788490834, "p": 1, "i": 0, "d": 0, "s": 1, "w": 0,
      "rt": 1, "ef": 0, "eq": 0, "en": 0, "ad": 1, "ar": 0, "rc": 0, "dd": 0
    }
  ],
  "counters_current": {
    "acq_need_acquire": 1,
    "acq_deployed": 1,
    "route_total": 1,
    "route_ok": 1,
    "ev_autoscale_deployed": 1
  },
  "ok": true,
  "instance_id": "ecs-38b3-0002:320b06dc",
  "generated_at": 1788490835.904
}
```

### 3.9 `/visualization/evaluation` —— 系统评估报告

**功能**:系统自评估报告(`sys_eval` job 每 `eval_interval`(默认 300s)产出;读 Redis,**全局视角**)。`latest` 为完整报告,`history` 为瘦身条目;无报告(评估间隔未到/从未跑过)`latest=null` 属正常态,不 404。LLM 段只含 status/model/latency,无凭证。

**入参**(query):

| 参数 | 类型 | 默认 | 说明 |
|---|---|---|---|
| `limit` | int | 10 | 历史条数上限,夹取 [1, 50] |

**返回字段**:

| 字段 | 类型 | 说明 |
|---|---|---|
| `latest` | object? | 完整报告(可能为 `null`),字段见下 |
| `history` | list[object] | 瘦身历史条目(新在前,去 findings 只留 summary):`generated_at`、`instance_id`、`llm`、`summary` |

`latest` 字段:

| 字段 | 类型 | 说明 |
|---|---|---|
| `generated_at` | float | 产出时间(epoch 秒) |
| `instance_id` | str | 产出报告的实例 |
| `window_sec` | int | 评估回看窗口 |
| `llm` | object | `{status: ok|error|disabled, model, latency_ms, error}`(未配置 env → `disabled`;调用失败/输出不可解析 → `error` + 原因,纯规则报告照常) |
| `llm_analysis` | object? | **仅 llm.status=ok 时存在**:`{summary(一段话总评), risk_notes: [str](逐条风险与规则评估), additional_findings: [Finding](LLM 补充建议,已逐项过策略字段白名单,`source="llm"`), confidence: low|medium|high}` |
| `summary` | object | `{scopes_total, active, findings_total, by_severity: {info, warn, critical}}` |
| `findings` | list[object] | 建议/发现清单(规则引擎 `source="rule"` + LLM 补充 `source="llm"`):`{id, severity, source, target{scope_id?, template_id?}, field, current, suggested, rationale, evidence[], change_class, rebuild_cost}` |
| `trend` | object | 逐 scope 趋势:`{pods, idle, session_count, waiters, cold_start_ratio, err_full_timeout, err_queue_full, saturation_peak, points[]}`(points 每 10 采样抽 1,含 t/s/i/p/w) |
| `service` | object | 评估时的服务参数:`scope_full_timeout`/`eval_interval`/`eval_sample_interval`/`pod_budget` |
| `caveats` | list[str] | 报告使用注意(如:建议均为 B 类策略字段、需人工审阅后经 config_sync 应用,本服务不自动改配置) |

> 启用 LLM 的部署注意(推理模型):GLM 系等推理模型的 reasoning 计入输出 token 预算,须设 `AGENT_RUNTIME_EVAL_LLM_MAX_TOKENS≈16384` 并相应抬 `AGENT_RUNTIME_EVAL_LLM_TIMEOUT`(实测默认 1024 时 content 为空、解析必败;详见 `specs/agent_runtime/evaluation.md` LLM 层一节)。

**curl 与返回示例**:

```bash
curl -s "http://127.0.0.1:8091/visualization/evaluation?limit=10"
```

> 场景:单 scope 高负载——1h 窗口 31 个采样并发恒顶格 6/6、Pod 恒 3/3 顶格、等待队列 0–10 震荡并触发 `SCOPE_QUEUE_FULL`。规则引擎产出 4 条(`source="rule"`),LLM(GLM-5.3)总评 + 3 条补充建议(`source="llm"`)。

```json
{
  "latest": {
    "generated_at": 1788492852.5,
    "instance_id": "ecs-38b3-0002:471b7c54",
    "window_sec": 86400,
    "llm": {
      "status": "ok",
      "model": "GLM-5.3",
      "latency_ms": 286555.7,
      "error": ""
    },
    "llm_analysis": {
      "summary": "scope-default 处于持续且严重的容量不足状态:3600s 观察窗口内全部 31 个采样 session_count 均为 6/6(并发饱和率 100%),pods 恒为 3/3 顶格且 idle 恒为 0,等待队列在 0–10(上限 12)间剧烈震荡并触发 3 次 SCOPE_QUEUE_FULL,容量错误速率 13.0/h 达阈值(6.0/h)的约 2.2 倍,主要风险是面向用户的会话排队超时与拒绝,其次是空闲 Pod 回收后 600s 内重建 6 次带来的部署 churn;规则产出的四条 findings 中三条 warn 收敛于同一动作(scope_concurrency 6→12),证据链相互印证、方向与幅度均合理——100% 饱和、错误率超标 2.2 倍与队列满员共同支持直接翻倍而非渐进式调整——应最优先合并执行,D-POD-TTL-CHURN 的 600→1200s …",
      "risk_notes": [
        "规则评估·优先级最高(合理):D-CONCURRENCY-SATURATION、D-CAPACITY-ERRORS、D-WAITER-PRESSURE 三条 warn 收敛于同一变更(scope_concurrency 6→12),证据互证",
        "规则评估·幅度判断(合理):在饱和率 100%、队列已出现满员的情况下直接翻倍(6→12)优于渐进(如 6→9),且 max_waiters=2×sc 联动扩至 24 可为 0→10 的突发排队留出余量;但数据无法推断真实需求上限,变更后应 …",
        "副作用与前置确认:sc 6→12 将使 max_pods 由 3 联动升至 6,pod 数翻倍;pod_budget=0 表示未设全局 pod 预算上限,但实际集群资源能否承受 6 个 pod 无法从数据确认(低置信度),建议变更前核实资源",
        "规则未覆盖的结构性问题:满载时 pod 数恰为 ⌈sc/pc⌉=max_pods,系统无余量创建空闲 pod,min_idle_pods=1 的保底目标在 31/31 采样中从未达成(idle=0)…",
        "需求形态为突发型:waiters 在相邻采样(120s 间隔)间于 0/4/10 间跳变,存在短时突发;sc=12 后瞬时排队仍可能出现属正常 …"
      ],
      "additional_findings": [
        {
          "id": "A-MIN-IDLE-UNMET", "severity": "warn", "source": "llm",
          "target": { "scope_id": "scope-default", "template_id": "tpl-standard" },
          "field": "min_idle_pods", "current": "1",
          "suggested": "2(需在 scope_concurrency 提升至 12、max_pods 联动抬升后再执行)",
          "rationale": "31/31 采样 idle=0,min_idle_pods=1 的保底从未达成:满载时 3 个 pod 恰好承载 6 会话且 max_pods=⌈sc/pc⌉ 无余量,该配置当前形同虚设;叠加 waiter 0→10 的突发形态,尖峰需求无热备 pod 只能排队或超时。当前状态下单独调高该值无效,应在 sc 扩容解除 max_pods 封顶后调至 2,保留热备缓冲以降低突发冷启动延迟。",
          "evidence": [], "change_class": "B", "rebuild_cost": "即时生效,无重建"
        },
        {
          "id": "A-POD-CONCURRENCY-FOOTPRINT", "severity": "info", "source": "llm",
          "target": { "scope_id": "scope-default", "template_id": "tpl-standard" },
          "field": "pod_concurrency", "current": "2",
          "suggested": "3(备选方案,仅在确认单 pod 资源有余量时采用)",
          "rationale": "…(备选扩容路径:pc 2→3 使 max_pods=⌈6/3⌉=2,以更少 Pod 承载同容量)…",
          "evidence": [], "change_class": "B", "rebuild_cost": "即时生效,无重建"
        },
        {
          "id": "A-SESSION-TTL-AUDIT", "severity": "info", "source": "llm",
          "target": { "scope_id": "scope-default", "template_id": "tpl-standard" },
          "field": "session_ttl", "current": "120",
          "suggested": "90(仅在审计确认会话普遍持有至 TTL 到期而非自然完成后执行)",
          "rationale": "…(缩短槽位占用以提升周转)…",
          "evidence": [], "change_class": "B", "rebuild_cost": "即时生效,无重建"
        }
      ],
      "confidence": "high"
    },
    "summary": {
      "scopes_total": 1,
      "active": 1,
      "findings_total": 7,
      "by_severity": { "info": 3, "warn": 4, "critical": 0 }
    },
    "findings": [
      {
        "id": "D-CONCURRENCY-SATURATION", "severity": "warn", "source": "rule",
        "target": { "scope_id": "scope-default", "template_id": "tpl-standard" },
        "field": "scope_concurrency", "current": "6", "suggested": "12",
        "rationale": "窗口 3600s 内并发使用率 ≥95% 的采样占 100%,容量长期顶格",
        "evidence": ["saturated_share=1.00 (threshold=0.8)", "samples=31",
                     "scope_concurrency=6"],
        "change_class": "B", "rebuild_cost": "即时生效,无重建"
      },
      {
        "id": "D-CAPACITY-ERRORS", "severity": "warn", "source": "rule",
        "target": { "scope_id": "scope-default", "template_id": "tpl-standard" },
        "field": "scope_concurrency", "current": "6", "suggested": "12",
        "rationale": "容量错误(SCOPE_FULL_TIMEOUT+SCOPE_QUEUE_FULL)速率 13.0/h 超阈值 6.0/h;pods 长期=3(顶格占比 100%),升 sc 会联动抬升 max_pods=⌈sc/pc⌉",
        "evidence": ["err_rate_per_hour=13.0", "threshold=6.0",
                     "pods_at_max_share=1.00"],
        "change_class": "B", "rebuild_cost": "即时生效,无重建"
      },
      {
        "id": "D-POD-TTL-CHURN", "severity": "info", "source": "rule",
        "target": { "scope_id": "scope-default", "template_id": "tpl-standard" },
        "field": "pod_ttl", "current": "600s", "suggested": "1200s",
        "rationale": "24h 内回收后 600s 内重建 6 次——空闲 Pod 被回收后很快又要用,pod_ttl 偏短造成部署churn",
        "evidence": ["churn_pairs=6", "threshold=3"],
        "change_class": "B", "rebuild_cost": "即时生效,无重建"
      },
      {
        "id": "D-WAITER-PRESSURE", "severity": "warn", "source": "rule",
        "target": { "scope_id": "scope-default", "template_id": "tpl-standard" },
        "field": "scope_concurrency", "current": "6", "suggested": "12",
        "rationale": "等待队列峰值 10/12 且发生 SCOPE_QUEUE_FULL 3 次——max_waiters=2×sc 联动,升 sc 同时扩队列",
        "evidence": ["peak_waiters=10", "max_waiters=12", "queue_full=3"],
        "change_class": "B", "rebuild_cost": "即时生效,无重建"
      },
      "…": "…(3 条 source=\"llm\" 的补充建议,同 llm_analysis.additional_findings)"
    ],
    "trend": {
      "scope-default": {
        "pods": 3,
        "idle": 0,
        "session_count": 6,
        "waiters": 10,
        "cold_start_ratio": 0.023,
        "err_full_timeout": 10,
        "err_queue_full": 3,
        "saturation_peak": 1.0,
        "points": [
          { "t": 1788489232, "s": 6, "i": 0, "p": 3, "w": 10 },
          { "t": 1788489352, "s": 6, "i": 0, "p": 3, "w": 4 },
          { "t": 1788489472, "s": 6, "i": 0, "p": 3, "w": 0 },
          "…": "…(共 31 点,120s 间隔)"
        ]
      }
    },
    "service": {
      "scope_full_timeout": 30.0,
      "eval_interval": 300,
      "eval_sample_interval": 30,
      "pod_budget": 0
    },
    "caveats": [
      "建议均为 B 类策略字段(即时生效,无 Pod 重建);A 类(deploy 子集)变更将触发存量 Pod 日落重建且有 409 CONFIG_SYNC_BUSY 中间态风险,本报告不涉及",
      "建议经人工审阅后由 Claw Manager 经 config_sync 下发应用;本服务不自动改配置"
    ]
  },
  "history": [
    {
      "generated_at": 1788492852.5,
      "instance_id": "ecs-38b3-0002:471b7c54",
      "llm": { "status": "ok", "model": "GLM-5.3", "latency_ms": 286555.7,
               "error": "" },
      "summary": { "scopes_total": 1, "active": 1, "findings_total": 7,
                   "by_severity": { "info": 3, "warn": 4, "critical": 0 } }
    }
  ],
  "ok": true,
  "instance_id": "ecs-38b3-0002:471b7c54",
  "generated_at": 1788492855.1
}
```

> 上例为 LLM 启用(`AGENT_RUNTIME_EVAL_LLM_*` env,模型 GLM-5.3)的真实报告,长文案处有截断省略;未配置 LLM 时 `llm.status="disabled"`、无 `llm_analysis`,`findings` 只含 `source="rule"` 条目。

---

## 4. 企业版 Memory 配置下发

以下接口以 `/api/v1/config-plane` 为前缀，服务标识为 `agentmemory`。Manager 对读取状态、下发、单 Pod 重启、滚动重启使用独立的 Bearer 令牌 `AGENT_MEMORY_MANAGER_TOKEN`。未提供或不匹配返回 `403 MANAGER_TOKEN_REQUIRED`。管理令牌未配置或与对账令牌相同时管理接口返回 `503 CONFIG_PLANE_UNAVAILABLE`。Memory 仅用 `AGENT_MEMORY_CONTROL_TOKEN` 对账，不能调用管理接口。Redis 不可用时返回 `503 CONFIG_PLANE_UNAVAILABLE`，K8s 清单不可用时返回 `503 INVENTORY_UNAVAILABLE`。如果运行模式不支持 Memory 清单查询，Runtime 在写入快照前返回该错误。仅支持清单查询的客户端可以读取状态，执行不支持的重启操作时返回 `404 WORKLOAD_NOT_FOUND`。

| 方法和路径 | 请求与响应 |
|---|---|
| POST `/dispatch` | Manager 提交 `service_kind=agentmemory`（旧调用可省略）、`release_revision` 与完整 `profiles` 数组。版本须为正整数。逐项检查非空数组中每层的 `target_type`（`cluster` 或 `pod`）、字符串 `target_key` 和已解析对象 `spec`。`pod_uid` 可选。格式错误返回 `400 INVALID_SNAPSHOT`，不改写缓存。同版相同内容可重试，旧版或同版异内容返回 409。先保存再扇出，返回逐 Pod 状态。 |
| GET `/pods` | 返回 `current_release_revision`（缓存缺失为 null）、`max_existing_revision`（快照版本与有效 Pod 已接受版本的最大值）、`expected_replicas`、只读布尔值 `rollout_in_progress` 和 `pods`。每项含名称、UID、临时标记、就绪状态、接受和生效版本、应用状态、在途请求及后台任务数。另含 `schema_hash`、`restart_required_fields`、`embedder`（仅 provider、model、dimension）、`uses_deployment_embedder` 和 `has_existing_vector_index`（未知为 null）。失联标记 `unreachable`，应用被拒绝标记 `apply_failed`。 |
| GET `/pods?include_schema=true` | 在 `/pods` 响应中附带 `schema_result`，复用同一次 K8s 清单和状态采集。失联 Pod 的历史状态仅供展示。期望副本齐全、控制面可达且版本一致时返回 `consistent=true`、`schema_hash` 和 `schema`。否则返回 `consistent=false` 和 `reason`，取值为 `missing_replicas`（无副本或少于期望数）、`mixed_versions`（哈希不一致）或 `schema_unavailable`（失联、缺少哈希或旧版未提供 Schema）。 |
| POST `/reconcile` | 校验令牌和当前 K8s 清单中的名称与 UID，失败返回 403。按 UID 刷新状态。快照缺失或落后于 Pod 已接受版本时返回 503 CONFIG_PLANE_SYNCING。同版本且已同步或待重启时返回空对象。冷启等待装配或应用失败时即使同版也返回最终快照。 |
| POST `/pods/{name}/restart` | 滚动期间，目标 Pod 为 Ready 时返回 `409 ROLLOUT_IN_PROGRESS`。未就绪副本仍可恢复性重启。允许重启时实时查询控制端口，有在途请求或后台任务返回 `409 POD_BUSY`，控制端不可用时拒绝删除。空闲时按 UID 前置条件删除并保留 330 秒优雅终止期。目标已消失返回 `404 UNKNOWN_POD`，UID 冲突或前置条件失败返回 `409 POD_CHANGED`，其他删除失败返回 `503 WORKLOAD_UNAVAILABLE`。 |
| POST `/rollout-restart` | 无策略参数。目标工作负载不存在返回 `404 WORKLOAD_NOT_FOUND`，滚动中返回 `409 ROLLOUT_IN_PROGRESS`，读取或更新失败返回 `503 WORKLOAD_UNAVAILABLE`。成功返回 `{workload_kind, restarted_at, restarting: true}`，时间为 UTC ISO 8601。 |

Runtime 在自身命名空间查询 `jiuwenswarm-agent-memory`，先读 StatefulSet，仅在 404 时改读 Deployment。期望副本数和滚动状态来自同一次工作负载读取。下表任一条件成立时 `rollout_in_progress=true`，包括升级、扩缩容或副本未就绪期间。工作负载尚无 status 时也按滚动中处理。省略 `spec.replicas` 时默认为 1，显式设置 0 时保留 0。status 中缺失的副本计数按 0 计。

| 工作负载 | 滚动中条件 |
|---|---|
| 两种工作负载 | `status.observedGeneration != metadata.generation` 或 `status.updatedReplicas < spec.replicas` |
| Deployment | `status.replicas > status.updatedReplicas`、`status.availableReplicas < spec.replicas` 或 `status.unavailableReplicas > 0` |
| StatefulSet | `status.currentRevision != status.updateRevision` 或 `status.readyReplicas < spec.replicas` |

每次重启请求重新读取工作负载。滚动重启仅发送一次 Merge Patch，写入 `spec.template.metadata.annotations["kubectl.kubernetes.io/restartedAt"]`。Kubernetes 沿用部署时的策略，包括 `maxUnavailable` 和 `maxSurge`。收到成功响应表示已提交重启，配置是否生效仍看逐 Pod 的 `apply_state` 和版本。滚动重启不做全局空闲检查，在途请求超过 330 秒终止宽限期可能中断。

推送和对账共用集群默认、单 Pod 覆盖两层合并。模型连接整组替换。StatefulSet 按名称匹配，Deployment 额外要求原 UID。最终快照包含 `pod_uid`、`release_revision`、`snapshot_hash` 和 `desired_config`。Runtime 直连 Pod 的 8138 端口访问 `/internal/v1/config/apply` 和 `/internal/v1/config/status`。外部响应不含 Pod IP 或模型连接。

Pod 的 `/apply` 返回 400 或 422 时，Runtime 记录拒绝该发布号的 Pod UID。该副本继续上报旧版本 `synced` 时，刷新与心跳仍显示 `apply_failed` 和实际生效版本，发布状态为 `partial_failed`。失联时显示 `unreachable`。副本接受该版本或更高版本后清除拒绝记录，新 UID 或新发布号不继承旧拒绝。

每次查询 Schema 均按实时 K8s 清单并发访问各 Pod 的 `:8138/internal/v1/config/status`，核对名称、UID 和 `schema_hash`。首次接管允许业务端口 8137 尚未 Ready。仅在哈希和 Pod UID 集合均未变化时复用[当前部署的 Redis Schema 缓存](service-core.md#企业版-memory-受管部署)。未命中时逐副本读取 `:8138/internal/v1/config/schema`，全部通过后写入缓存。缓存可删除重建，读写使用同槽普通 GET / SET，兼容 Redis Cluster 和关闭 Lua 的部署。

### Manager 管理员接口

前缀为 `/api/v1/{cluster_id}/memory-service`。原有 Gateway 客户端开关仍由独立的 `memory` 接口管理。当前配置、历史查询、原生配置解析及配置编辑均在访问 Runtime 前核对集群，缺失时返回 `404 CLUSTER_NOT_FOUND`。

集群工作台请求带 `X-Manager-Config-Draft: 1` 时，GET `/config` 的 `profiles` 读取当前用户集群草稿中的 `other_config_snapshot.memory_service`；PUT / DELETE / rollback 只更新该草稿，不写 `pod_config_profile`、不创建 `pod_config_release`、也不推送 Runtime。预览仍按实时 Schema 与 Pod 状态计算。集群发布把草稿中的记忆声明冻结进版本快照；集群下发把声明写回 `pod_config_profile`，声明变化时创建新的 Memory 发布并推送。旧版本快照缺少 `memory_service` 时，下发保持现网记忆声明不变。Pod 重启和滚动重启仍是即时运维操作。不带草稿头的调用保持原有立即发布行为，供心跳清理和兼容调用使用。

| 方法和路径 | 参数与语义 |
|---|---|
| GET `/config` | 返回当前声明、脱敏模板选项、版本与 Pod 状态，透传 `expected_replicas`、`rollout_in_progress`，另含 `schema_source`、`schema_hash`、`schema_consistent`、`schema_reason` 和 `publish_allowed`。离线时 `online=false`，保留最近观测的版本和状态。传 `include_fields=true` 附带 `schema`，字段定义只在 `schema.properties` 返回。`limit=0`（默认）省略发布列表。打开发布历史时传 `limit`（1～100）和 `offset`，按发布版本倒序分页。列表中的当前发布与页面顶部使用同一份实时状态。 |
| GET `/config?release_id=…` | 仅从当前集群的发布记录读取指定版本，返回 `history`（完整历史声明数组）。无匹配记录返回 404 `RELEASE_NOT_FOUND`。不访问 Runtime，也不查询模板和发布列表。 |
| PUT `/profiles/{cluster\|pod}/{key}` | JSON 包含 `expected_revision`（新建为 0）、整份本层 `spec` 和可选的高级参数对象 `advanced`。集群键为集群 ID，单 Pod 键为名称，Deployment 必须同时传当前 `pod_uid`。省略原覆盖项即恢复继承。单 Pod 合并 `spec` 与 `advanced` 后不得为空，空覆盖返回 `400 INVALID_POD_OVERRIDE`，撤销全部覆盖使用 DELETE。单 Pod 历史回填使用当前编辑版本走此接口。带草稿头时确认保存只写入集群草稿。 |
| DELETE `/profiles/pod/{key}` | 查询参数传 `expected_revision`，撤销该 Pod 全部覆盖。 |
| POST `/rollback` | JSON 传 `release_id`，替换所有配置层，忽略失效的临时 UID，按当前模板解析并校验启用态。 |
| POST `/pods/{name}/restart` | 仅重建指定 Pod。名称须符合 DNS 子域名格式且不超过 253 个字符，非法名称返回 `400 INVALID_POD_NAME`。透传 `404 UNKNOWN_POD`、`409 POD_CHANGED`、`409 POD_BUSY` 和 `409 ROLLOUT_IN_PROGRESS`，滚动期间保留未就绪副本的恢复入口。 |
| POST `/rollout-restart` | 无策略参数。调用 Runtime 同名接口，成功时 `data` 包含 `workload_kind`、`restarted_at` 和 `restarting`。透传 `409 ROLLOUT_IN_PROGRESS` 和 `404 WORKLOAD_NOT_FOUND`。 |

「记忆配置 → 实例与灰度」仅在 `online=true` 且 `expected_replicas > 1` 时展示「滚动重启」。建议先重启一个 Pod，确认已达到目标版本且状态为 `synced`，再确认全量滚动。页面刷新 Pod 列表观察收敛，关闭页面不影响 K8s 推进。副本回退至上次可用配置后即使已 Ready，仍按上报的 `apply_failed` 展示。

当前配置查询、预览与确认各自调用一次 `/pods?include_schema=true`。Manager 发出的 GET 不带请求体。查询只计算当前状态，不写发布表或触发下发。不带草稿头时，提交事务后推送。带草稿头时，确认只保存集群草稿，集群下发后再写发布表并推送。已有发布记录的集群由心跳通过普通 `/pods` 查询版本、补推和更新发布状态。没有发布记录时心跳跳过 Memory 控制面查询，管理台仍可主动读取实时 Schema 并按 Runtime 的 `max_existing_revision` 首次接管。

Schema 来源依次为 Runtime 实时查询（`runtime`）及当前 Manager 进程按数据库和集群保存的上次一致结果（`cache`）。两者均不可用时来源为 `none`，Schema 为 null，仍可查看原声明和编辑本地原生草稿。仅实时查询一致且副本在线时允许预览与保存。混跑、缺副本、`schema_result` 缺失、为 null 或格式异常 或 Runtime 离线时，手工发布返回 503，禁止使用缓存授权发布。已有模板禁用、临时 UID 清理、心跳补推与对账继续工作。

保存、撤销与整服务恢复均先传 `dry_run=true`（DELETE 用查询参数，其余用请求体）。预览不写库、不下发，返回脱敏模板解析结果 `templates`、逐 Pod 影响 `pods`、`counts` 和按配置层列出的 `diff`。每层含 `before`、`after` 和 `changes`，每项的 `action` 为 `added`、`modified`、`deleted` 或 `reset`。集群层省略原有参数时按 Schema 默认值展示「恢复默认」。替换集群层保留单 Pod 覆盖。

逐 Pod 的 `fields` 表示本次声明变化，`restart_required_fields` 表示预期仍需重启的字段。尚未首次装配的副本可直接装配。仅在接受版本等于当前发布号时沿用未变化的待重启字段。撤销或副本漏收发布时，按 `applied_release_revision` 查生效声明并合并该 Pod 的覆盖。回到已装配值时清除对应重启提示。重新纳管已运行的 Pod 时，Manager 可能没有其生效声明。部署配置可覆盖 Schema 默认值，在显式设置与继承之间切换时不能按 Schema 默认值推断重启需求。接受版本落后时，比较生效声明与候选声明的向量绑定。绑定与未绑定之间切换需重启，两者都未绑定则无需因模板重启，两者都绑定时无法用当前模板推断历史连接参数。生效声明缺失、无法确认部署默认值是否与显式值相同或无法还原历史连接参数，且没有其他确定需重启的字段时，`pods[].apply` 返回 `restart_unknown`，`counts.restart_unknown` 返回对应副本数。提交时重新计算以上结果并校验预览摘要。

| 预览值 | 正式提交回传 | 校验内容 |
|---|---|---|
| `release_revision` | `expected_release_revision` | 预览所依据的全服务发布号 |
| `schema_hash` | `expected_schema_hash` | 本次读取的实时 Schema 版本 |
| `template_versions` | `expected_template_versions` | 新旧声明涉及的模板，以 `表名/模板 ID` 为键、UTC `updated_at` 为值。DELETE 将该对象编码为 JSON 查询参数 |
| `impact_hash` | `expected_impact_hash` | 脱敏预览及目标 Pod UID 集合的摘要，防止同版本下替换请求或实例 |

确认请求沿用原声明或恢复目标。服务端重新查询实时 Schema 和 Pod 状态，在同一事务内锁定相关模板、集群与配置层并重算影响。缺少预览版本、版本或影响变化时返回 409 `REVISION_CONFLICT`，客户端重新预览并再次确认。

字段由 Memory 的 `HOST_CONFIG_SCHEMA` 定义。表单视图按 `groups` 分组展示 `display=basic` 的字段，`display=advanced` 的字段在「高级参数」中默认收起。两种视图共用草稿，YAML / JSON 按 `native_path` 导入导出。声明及历史使用扁平字段。`spec.workload_guard` 嵌套对象返回 `400 INVALID_MEMORY_FIELD`。原生 YAML / JSON 中的 `workload_guard` 仍按 `native_path` 解析。PUT 的 `advanced` 仅接受 `display=advanced` 的字段。按 JSON Schema 校验值，整数不接受布尔值和浮点数。模板由 `binding=model_template|embedding_template` 确定。单 Pod 仅允许 `pod_override=true` 的非向量字段，临时 Pod 另排除 `apply=restart_required` 的字段。

管理员调用 `POST /api/v1/clusters/{cluster_id}/memory-service/config/parse`，传入 JSON 对象，`content` 为以 `memory_api` 为根的 YAML 或 JSON 文本。粘贴与文件导入共用此入口。浏览器先移除凭据值和部署段内容，保留路径。接口只读查询生效 Schema 和模板，返回 `schema_hash`，不创建声明或发布。缺少可用 Schema 时返回 503 `MEMORY_SCHEMA_UNAVAILABLE`。

依次识别托管参数、模型绑定、部署字段、系统默认段和未知字段。保留显式填写的托管值（包括与默认相等的值）。具名实例与内联实例按相同路径解析，实例 `params` 优先于 `globals`，同级冲突时报错。`engine.default.params.retriever` 可引用默认或具名检索器，也可内联检索器。仅在引擎选用其他具名或内联检索器时跳过 `retriever.default`。其余未引用的检索实例按未知路径返回 400 `UNSUPPORTED_MEMORY_CONFIG_PATHS`。选中实例的 `params.rerank_enabled` 优先于 `globals.rerank_enabled`。省略的默认值不会写入草稿。模板 ID 与同模型连接参数互斥。

| 返回项 | 客户端处理 |
|---|---|
| `spec`、`hot_fields`、`restart_required_fields` | 映射后的整层声明和生效分类。根据 `display` 拆分 PUT 的 `spec` 和 `advanced`，预览与发布沿用原版本检查。 |
| `matched`、`unmatched`、`template_paths`、`blocked_credentials` | 模型连接仅按 `(base_url, model)` 唯一匹配启用模板，兼容地址末尾斜杠。向量模板需正整数维度，文件指定维度时须相符。未匹配须手选。原生导出仅用 `memory_api.globals.{llm_template_id,embedder_template_id}`。模型连接与密钥只返回路径。 |
| `deployment_paths` | 逐项列出跳过的部署段，确认保留部署侧管理后才能回填或预览。 |
| `ignored_defaults` | 仅包含路径和值与 `system_defaults` 均相同的未托管项。示例中的 hashing 配合 `embedder_dim=64` 可忽略，改为 128 则阻止导入。 |

格式错误或重复键返回 400 `INVALID_MEMORY_CONFIG`。未支持路径、字段类型或范围错误分别返回 400 `UNSUPPORTED_MEMORY_CONFIG_PATHS`、`INVALID_MEMORY_FIELD`，结构化错误含 `detail.code` 和 `detail.paths`。未支持路径另含 `detail.reasons`，逐项区分未知、自定义未托管、同级冲突和绑定冲突。解析失败保留输入，阻止预览。

GET 的 `embedder_template_ids[].dimension` 兼容参数 `dimensions` 和旧名 `dimension`，缺失或无效时返回 null 并禁止选择。Pod 列表展示 `embedder` 实测值和 `has_existing_vector_index`，未知索引状态单列。历史快照通过 `release_id` 只读展开，不触发预览或恢复。模板 `reference_count` 表示 Agent 模板与记忆配置引用总数，`memory_references` 包含 `cluster_id`、`cluster_name`、`target_type` 和 `target_key`。连接状态的 AgentMemory 与 AgentServer 共用 Manager 的 K8s 库存和资源用量采集。

Memory 绑定的启用态 LLM 模板在预览、确认和模板更新时校验模型名、密钥与服务地址。地址须使用 HTTP(S)，含主机名且端口合法，不允许用户信息、查询参数或片段。无效时返回 `422 UNSUPPORTED_LLM_TEMPLATE`。已禁用或本次解绑的模板若无法解析旧地址，预览中的 `endpoint` 留空，允许撤销绑定。未绑定 Memory 的模板沿用原有校验规则。

向量模型驱动固定为 `target=openai`，保留模板的 `provider` 识别向量空间。支持 OpenAI 协议模板和地址路径以 `/compatible-mode/v1` 结尾的 DashScope 模板。地址须使用 HTTP(S)，包含主机名，端口格式和范围须合法，不允许用户信息。模型名和密钥不能为空。预览、确认和已绑定模板更新时，维度无效返回 `422 EMBEDDER_DIMENSION_REQUIRED`，不支持的协议或无效连接参数返回 `422 UNSUPPORTED_EMBEDDER_TEMPLATE`。

首次创建集群声明必须核对全部副本，无法确认存量索引或所需模型身份返回 422 MEMORY_BASELINE_UNKNOWN。仅当首次接管显式绑定有效向量模板、索引明确为空且接受版本和生效版本均为 0 时，才跳过原向量身份检查。继承部署向量模型时，预览与确认均须核对所有副本的部署模型标志及身份一致性，检查失败不写入声明。重挂 PVC 后即使尚未装配，也须核对已接受配置的向量模型。向量空间由 provider、model 和 dimension 共同确定，变更身份或禁用被引用的向量模板返回 422 EMBEDDER_MODEL_CHANGE_REQUIRES_REINDEX。同模型更新地址或凭据只在集群层发布，需手动重启。重新纳管从 `max_existing_revision + 1` 分配首个版本。

仅当有效目标均为 `synced`，且接受、生效和 Runtime 快照版本均等于当前发布号，发布才成功。集群范围还须满足期望副本数。手工发布前已收敛的上一版在提交时记为 `succeeded`，即使心跳尚未刷新。上一版未收敛且新目标不能覆盖旧目标时，按全服务检查并将旧版标为 `superseded`。待重启或待同步时发布保持 `applying`，页面按实时状态分别计数。

## 附:本文档示例的生成方式

返回值示例均为真实响应(local 模式:fakeredis + SQLite + FakeK8s 拉起 `create_app`,经 ASGI 打真实 HTTP 请求捕获;`instance_id`/`pid`/epoch 时间戳等环境值以实际部署为准)。curl 载荷取自 HLD §3.1(develop1 分支 `8a4fbee9`)。§3.9 的 LLM 报告为真实调用 GLM-5.3 端点产出(推理模型须抬 `AGENT_RUNTIME_EVAL_LLM_MAX_TOKENS`,见该节部署注意)。接口行为变更时同步更新本文(与代码改动同一提交完成)。
