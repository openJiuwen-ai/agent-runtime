---
id: D-20261229-1454-memory-deployment-redis-lkg
title: "无 PVC Memory Deployment 共享 Redis 集群级 LKG 离线自救设计"
slug: memory-deployment-redis-lkg
status: draft
stage: proposals
author: robin1217
author_email: "chenruikai@huawei.com"
reviewers: []
created: 2026-12-29
updated: 2026-12-29
domain: config
modules:
  - applications/agent_runtime
  - foundation/openjiuwen_runtime/foundation/config_contract
tags:
  - memory
  - config-plane
  - deployment
  - redis
  - lkg
scope: "agent-runtime 配置面 Header 透传与 agent-memory 无 PVC Deployment 共享 Redis 集群级 LKG 离线自救"
related:
  - D-20261223-1018-pod-level-config-delivery
type: D
files: []
---

# 无 PVC Memory Deployment 共享 Redis 集群级 LKG 离线自救设计

## 1. 设计定位与阅读说明

本文为前置设计 [D-20261223-1018-pod-level-config-delivery](../../active/D-20261223-1018-pod-level-config-delivery/design.md) 的后续演进提案，面向未来企业版正式启用「无 PVC 多副本 Deployment + Memory 共享 Redis」时的离线冷启自救需求。本文为开发前方案，不改变当前已合入实现；管理字段在 frontmatter 唯一维护。

## 2. 背景、目标与范围

### 2.1 背景与问题

在 [D-20261223-1018-pod-level-config-delivery](../../active/D-20261223-1018-pod-level-config-delivery/design.md) 落地后：

- **StatefulSet + PVC**（`AGENT_MEMORY_PVC=true`）：Memory Pod 将加密的 `desired` / `last_known_good` / `last_known_good_embedder` 持久化到本地卷 `.host/snapshot`；Runtime 失联超过 15s 时通过 `host.restore_last_good()` 冷启就绪。
- **无 PVC Deployment**（`AGENT_MEMORY_PVC=false`）：无持久卷，现有实现不落盘 LKG。若在 Agent Runtime 失联期间发生新扩容或节点漂移重建，新建的空白 Pod 无法完成对账，会一直卡在 Not Ready，直至 Runtime 恢复。

### 2.2 目标与关键场景

| 场景 / 触发条件 | 当前行为 | 目标行为 / 可观察变化 |
| --- | --- | --- |
| `AGENT_MEMORY_PVC=false` 且 Memory 已配置共享 Redis，Runtime 失联期间新扩/重建空白 Pod | 空白 Pod 持续等待 Runtime，卡在 Not Ready | Pod 启动时预读共享 Redis 中的集群级 LKG；15s 连不上 Runtime 后经现有 `restore_last_good()` 拉起 `:8137` 服务 Ready，上报对应 `applied_release_revision` |
| Runtime 恢复在线 | 30s 定时对账拉取最新快照 | 30s 对账自动追平最新 `release_revision`，并在集群级配置完全健康生效后锁外 CAS 刷新共享 Redis LKG |
| 对单台 Pod 下发单 Pod 覆盖（灰度参数/灰度模型） | 仅该 Pod 生效 | Runtime 不附带集群级标记 Header，Memory 不覆写共享 Redis 集群 LKG，避免污染其他冷启副本 |
| 共享 Redis 短暂抖动、超时或凭据轮换 | 不涉及 | 写 Redis 在 `HostSnapshots.lock` 外 best-effort 执行，失败仅记 warning，不阻塞 `:8138` 探活与 `:8137` 业务请求，不回滚已生效配置 |

### 2.3 本次范围与非目标

- **本次包含**：
  - `agent-runtime`：在配置面 Push 请求头与 Reconcile 响应头上按需附带可选 HTTP Header `X-Config-Cluster-Scoped: 1`（不修改 JSON Body 4 字段契约）。
  - `agent-memory`：在 `AGENT_MEMORY_PVC=false` 且部署 YAML 配置了具备隔离前缀的共享 Redis 时，启用单 Key 加密集群级 LKG 的启动预读与锁外单调 CAS 写入。
- **本次不包含（明确不做）**：
  - 不改变配置唯一真源（仍在 Manager MariaDB），不提供直接写 Redis 的管理接口，不引入 Redis Pub/Sub 替代 Runtime Push/Reconcile。
  - 不在 Redis 按 `pod_uid` 存储单 Pod 覆盖（Deployment 重建即换 UID，不继承单 Pod 覆盖）。
  - 不新增独立 Redis 实例、环境变量或加密主密钥 Secret。
  - 不在 `AGENT_MEMORY_PVC=true` 时双写 PVC + Redis（二选一不叠加）。
  - 不修改 Manager Server、Manager Web、MariaDB 表结构与 Runtime 现有 3 个 `{config_plane}:*` Redis Key。

## 3. 设计约束、假设与待决问题

- **已确认约束与依赖**：
  - `agent-memory` 现有 `docker/jiuwenswarm-ee/serve.py` 中 `_apply_remote_snapshot` 校验 `body.keys() != {"release_revision", "snapshot_hash", "desired_config", "pod_uid"}`，因此严禁通过修改 JSON Body 字段破坏旧版 `agent-memory` 兼容。
  - `agent-memory` 现有 `jiuwen_memory/config/host_snapshot.py` 中 `_persist()` 在持 `self.lock` 期间且位于 `publish_host` 回调内同步执行，因此严禁把 Redis 网络 I/O 放进 `_persist()` 或 `self.lock` 内。
  - `agent-memory` 主依赖已包含 `cryptography>=42`（含 `common/security/cryptography` AEAD 原语），后端依赖已包含 `redis>=5`，无需新增第三方包。
  - 企业版托管 Redis 可能禁用 Lua（`EVAL`）或部署为 Redis Cluster，并发写入必须基于单 Key `WATCH / MULTI / EXEC`。
- **关键假设**：
  - 多副本无 PVC Deployment 已按 [service-core.md](../../../specs/agent_runtime/service-core.md) 要求配置共享业务存储与共享 Redis，且多套集群共用同一 Redis 时通过 YAML `key_prefix` 或 `POD_NAMESPACE` 隔离。
- **待决问题**：无（当前暂缓开发，待企业版正式落地「无 PVC 多副本 Deployment + 共享 Redis」场景时启动实现）。

## 4. 总体方案与设计取舍

### 4.1 方案概览

```mermaid
flowchart LR
    RT["Agent Runtime\nconfig_plane.py"]
    MEM["Agent Memory Pod\n(pvc=false, Deployment)"]
    RED["Memory Shared Redis\n1 Key: <prefix>:host:lkg:cluster"]

    RT -->|"Push / Reconcile\n4-field JSON + Header:\nX-Config-Cluster-Scoped: 1"| MEM
    MEM -->|"1. Startup preload (best-effort)\nAEAD decrypt + rev check"| RED
    MEM -->|"2. After lock release (best-effort)\nWATCH/MULTI/EXEC monotonic CAS"| RED
```

### 4.2 关键决策

#### D-01 用 HTTP Header（而非 JSON Body 字段）传递集群级作用域标记

- **选择与依据**：在 Push 请求头和 Reconcile 响应头上附带可选 Header `X-Config-Cluster-Scoped: 1`，缺省按 `False`（fail-closed）处理，保持 JSON Body 4 字段契约原封不动。
- **代价与成立条件**：依赖内网 HTTP 链路透传自定义 Header（Runtime 与 Memory `:8138` 直连，无代理剥离）。
- **实现体现**：`pod_config.py` 新增 `is_cluster_scoped()`，`config_plane.py` 注入 Header，`serve.py` 读取 Header 透传给 `apply_host_snapshot(..., cluster_scoped=...)`。
- **相关候选**：排除 R-01（JSON Body 新增 `has_pod_override`）。

#### D-02 锁外 Best-Effort 写 Redis，不抽象统一 `SnapshotStore`

- **选择与依据**：PVC 文件落盘要求锁内同步原子提交，而共享 Redis LKG 是离线兜底缓存，必须在释放 `self.lock` 后以短超时（1～2s）best-effort 执行，失败仅记 warning，绝不回滚已激活配置或阻塞业务入站。两者失败语义不同，保留现有 `pvc=True` 文件逻辑不动，仅在 `pvc=False` 时向 `HostSnapshots` 注入可选的 `load_cluster_lkg` / `save_cluster_lkg` 回调。
- **代价与成立条件**：进程在刚激活成功且尚未完成锁外写 Redis 的毫秒窗口内崩溃时，该次 LKG 未写入 Redis（由同集群其余副本或下次 30s 对账补齐）。
- **相关候选**：排除 R-02（统一 `SnapshotStore` 协议在 `_persist()` 内同步调用）。

#### D-03 复用 `AGENT_MEMORY_CONTROL_TOKEN` + 现有 AEAD 原语并绑定 Key 与版本号

- **选择与依据**：以 `SHA256("memory-lkg-v1\0" + token)` 派生 32 字节密钥，复用 `agent-memory` 现有 `common/security/cryptography` AEAD 加密，并将完整 Redis Key 作为 AAD context 绑定；读取解密后强校验 `outer["release_revision"] == decrypted["last_known_good"]["release_revision"]`。
- **代价与成立条件**：轮换 `AGENT_MEMORY_CONTROL_TOKEN` 后旧密文无法解密，启动时安全忽略，待联网对账成功一次后用新密钥自动覆写自愈。

### 4.3 替代方案与排除理由

| 候选 / 关联决策 | 候选目的与关键差异 | 拒绝或暂缓原因 | 重新评估条件 |
| --- | --- | --- | --- |
| R-01 / D-01 在 `pod_config.py` JSON Body 增加 `has_pod_override` | 直接在 JSON 载荷携带覆盖标志 | 破坏现有 `serve.py` 的严格 `body.keys()` 校验，导致新旧升级/回滚强耦合，且 `has_pod_override` 缺省 `False` 在混跑期有灰度污染风险 | 无（Header 方案零破坏且 fail-closed） |
| R-02 / D-02 抽统一 `SnapshotStore` 在 `_persist()` 内同步写 Redis | 统一 PVC 与 Redis 存储抽象 | `_persist()` 处于 `self.lock` 内且抛异常会回滚已启动 server 或令 `/apply` 返回 400，Redis 抖动会拖垮数据面与探活 | 无 |
| R-03 / — 在 Redis 按 `pod_uid` 存单 Pod 覆盖或引入 Pub/Sub | 支持离线恢复单 Pod 灰度或实时广播 | Deployment 重建即换 UID 无需继承单 Pod 覆盖；Pub/Sub 引入双分发通道状态机与丢消息问题 | 明确出现跨重启保留临时 Pod 灰度需求时 |

## 5. 详细设计

### 5.1 模块责任与关键不变量

- **不变量 I-1（无灰度污染）**：仅当 `X-Config-Cluster-Scoped: 1` 且本次应用完全健康收敛（无待重启项，`self.good is self.desired`）时，才允许写入共享 Redis 集群 LKG。
- **不变量 I-2（单调防倒退）**：共享 Redis 仅当 Key 不存在或 `new_revision > stored_revision` 时通过 `WATCH/MULTI/EXEC` 更新；旧版或同版直接跳过。
- **不变量 I-3（故障隔离）**：任何 Redis 连接错误、超时、密文损坏、版本错配或令牌轮换失败均不得阻塞 `:8138` 控制面启动、不得阻塞 `self.lock`、不得回滚已激活的 `:8137` 服务。
- **不变量 I-4（零明文落盘）**：明文配置与模型 API Key 仅存在于 AEAD 密文中，外层 JSON 仅暴露 `release_revision` 与 `ciphertext`。

### 5.2 接口与数据契约

#### 5.2.1 `agent-runtime` 侧新增辅助函数与 Header

- `foundation/openjiuwen_runtime/foundation/config_contract/pod_config.py`：
  - `merge_pod_desired_config(snapshot, pod)`：返回 4 字段不变。
  - 新增 `is_cluster_scoped(snapshot, pod) -> bool`：按与 `merge_pod_desired_config` 完全相同的 `pod` 匹配规则检查是否存在匹配当前 `pod` 的 `target_type == "pod"` 配置层；无匹配返回 `True`，有匹配返回 `False`。
- `applications/agent_runtime/src/agent_runtime/config_plane.py`：
  - `ConfigPlane.contact(..., snapshot=...)`：向 `:8138/internal/v1/config/apply` 发送 POST 时，若 `is_cluster_scoped(snapshot, pod)` 为 `True`，附带请求头 `X-Config-Cluster-Scoped: 1`。
  - `reconcile()`：返回合并后目标快照时，若 `is_cluster_scoped(snapshot, pod)` 为 `True`，通过 `JSONResponse` 附带响应头 `X-Config-Cluster-Scoped: 1`。

#### 5.2.2 Redis Key 与 Value 格式（`agent-memory` 侧）

- **连接复用**：`serve.py:main()` 在 `AGENT_MEMORY_PVC != "true"` 时从部署 YAML 检查 `lock.default` / `kv_store.default` 是否配置 `target == "redis"`，复用 `common/_support.py` 对 `rediss://` TLS、证书与 URL query 的既有安全解析逻辑，构造独立同步 `redis.Redis` 短超时客户端（`socket_connect_timeout=1`, `socket_timeout=2`）。
- **Key 隔离**：
  - 优先 `<yaml_key_prefix>:host:lkg:cluster`；
  - 若 YAML 未配 `key_prefix` 且存在环境变量 `POD_NAMESPACE`，使用 `jiuwenswarm:<POD_NAMESPACE>:host:lkg:cluster`；
  - 两者均缺失时禁用共享 Redis LKG 并记 warning，防止多套集群共享同一 Redis 互相覆盖。
- **Value 结构**：
  ```json
  {
    "release_revision": 12,
    "ciphertext": "<base64 AEAD 密文，AAD=完整 Redis Key>"
  }
  ```
  密文明文与现有 PVC `.host/snapshot` 结构完全一致：`{"desired": ..., "last_known_good": ..., "last_known_good_embedder": ...}`。

### 5.3 正常执行与冷启恢复流程

1. **冷启预读**：`HostSnapshots.__init__` 在 `not self.pvc` 且传入 `load_cluster_lkg` 时读取并解密校验 LKG，填充 `self.desired`、`self.good`、`self.embedder`；异常时记 warning 并保持空态继续启动。
2. **优先对账与 15s 兜底**：复用 `serve.py:reconcile()` 现有逻辑（无需修改循环条件）：前 15s 优先向 Runtime 对账；若 15s 仍失联且 `host.good` 非空，自动调用 `host.restore_last_good()` 拉起 `:8137` 服务 Ready。
3. **联网生效与锁外 CAS 刷新**：收到 Push 或 Reconcile 快照后，`apply_host_snapshot(..., cluster_scoped=...)` 在持锁期间完成配置校验、服务激活和内存状态切换；释放 `self.lock` 后，若 `not self.pvc and cluster_scoped and applied_complete`，以 best-effort 方式执行单 Key `WATCH → GET → 校验 stored_revision < new_revision → MULTI → SET → EXEC`（`WatchError` 最多重试 3 次），任何失败仅记 warning。

## 6. 影响面与实施设计

| 实施项 | 仓库与文件 | 修改内容 | 前置与验证 |
| --- | --- | --- | --- |
| I-01 | `agent-runtime`: `foundation/.../pod_config.py`, `applications/agent_runtime/src/agent_runtime/config_plane.py` | 新增 `is_cluster_scoped()` 并在 Push/Reconcile 附带 `X-Config-Cluster-Scoped: 1` | 零前置；补 `test_config_plane.py` 单测 |
| I-02 | `agent-memory`: `jiuwen_memory/config/host_snapshot.py`, `docker/jiuwenswarm-ee/serve.py` | 新增锁外 `load_cluster_lkg` / `save_cluster_lkg` 回调、读取 Header 与同步 Redis AEAD+CAS 实现 | 零前置；补 `test_host_snapshot.py` / `test_ee_config.py` 单测 |
| I-03 | `agent-runtime`: `.agents/agent-docs/specs/agent_runtime/config-plane-api.md`、`service-core.md` | 实现落库时同步更新部署与清理边界说明（原地重装清理 `<prefix>:host:lkg:cluster`） | 随 I-01 / I-02 同步 |

## 7. 兼容与迁移

- **双向零顺序约束**：因不改动 JSON Body 4 字段，旧版 `agent-memory` 自动忽略未知 Header，新版 `agent-memory` 在缺失 Header 时 fail-closed 不写 Redis LKG。升级顺序任意（先升 `agent-runtime` 或先升 `agent-memory` 均可），回滚顺序亦任意。
- **存量部署零影响**：`AGENT_MEMORY_PVC=true` 走原有本地文件逻辑；无 Redis 配置或未装 `redis` 客户端的部署自动退回现行无 LKG 行为；Manager Server（仅消费 `merge_pod_desired_config(...)["desired_config"]`）、Manager Web 与 MariaDB 零改动。
- **重装残留运维边界**：原地重装（清空业务数据/重建向量库，但沿用原 `AGENT_MEMORY_CONTROL_TOKEN` 且未清共享 Redis）时，需同步删除 `<prefix>:host:lkg:cluster`，避免 15s 兜底拉起废弃部署的旧快照并锁死旧 `embedder` 基线。

## 8. 验证设计与通过条件

| 验证 ID | 场景 / 前置状态与输入 | 操作或验证入口 | 预期结果 / 通过条件 | 验证层级与环境 |
| --- | --- | --- | --- | --- |
| LKG-V-01 | `pvc=False` + 共享 Redis 已有 v12 集群 LKG，Runtime 失联 | 启动空白 Pod 并等待超过 15s，随后恢复 Runtime（v13） | 15s 后 `restore_last_good()` 拉起 `:8137` Ready 并上报 `applied=12`；Runtime 恢复后 30s 对账追平 v13 并 CAS 刷新 Redis | `agent-memory` 单测 + 本地回环 E2E（fakeredis 禁 Lua） |
| LKG-V-02 | 对 Pod-A 下发单 Pod 覆盖 vs 集群默认下发 | 检查 `agent-runtime` Push/Reconcile Header 与 Redis Key 内容 | 单 Pod 覆盖不带 `X-Config-Cluster-Scoped: 1`，Redis LKG 不被覆盖；无覆盖集群发布带 Header `1`，健康生效后更新 Redis | `test_config_plane.py` + `test_host_snapshot.py` |
| LKG-V-03 | v12 与 v13 并发写 Redis（注入 `WatchError`） | 并发触发 `save_cluster_lkg` | 仅保留 v13，v12 不覆盖 v13 | `agent-memory` 单测（fakeredis） |
| LKG-V-04 | Redis 超时/断连、损坏密文、外层 `release_revision` 被篡改、令牌轮换 | 启动预读与热更新写入 | 启动不阻塞、篡改/损坏密文被拒并忽略、热更新仍返回 200 且不回滚已生效服务，令牌轮换后首次联网对账自动覆写自愈 | `agent-memory` 单测 |
| LKG-V-05 | 新旧版本双向混跑（旧 Runtime + 新 Memory；新 Runtime + 旧 Memory） | 模拟发 4 字段无 Header 与带 Header 请求 | 双向均 200 生效，无 `400 CONFIG_APPLY_FAILED`、无灰度污染 | `test_config_plane.py` + `test_ee_config.py` |

## 9. 设计风险与已知限制

- **已知限制**：带 `restart_required` 字段且同时禁用 LLM 的发布在 Pod 重启前 `good is not desired`，不会刷新集群 LKG（沿用前置设计已确认的最终一致禁用契约）；原地重装未清 Redis 且未轮换控制令牌时需手工清理 LKG Key。

## 10. 按日期记录的评审与设计修订

| 日期 | 评审人 / 确认方 | 评审或修订主题 | 结论 | 修改与依据 |
| --- | --- | --- | --- | --- |
| 2026-12-29 | robin1217 | 初稿定型：HTTP Header 零破坏传递与锁外 best-effort CAS 写 Redis | 形成提案草案，暂缓开发，待无 PVC 多副本场景落地时按本方案实施 | 基于 `serve.py:366` 严格键校验与 `host_snapshot.py` 持锁 `_persist()` 源码核查收敛 |

## 11. 参考与交接

- 关联设计：[D-20261223-1018-pod-level-config-delivery](../../active/D-20261223-1018-pod-level-config-delivery/design.md)
- 关联规约：[config-plane-api.md](../../../specs/agent_runtime/config-plane-api.md)、[service-core.md](../../../specs/agent_runtime/service-core.md)
- 关联实施归档：尚无（待后续独立 PR 落地时归档至 `features/`）
