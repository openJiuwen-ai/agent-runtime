---
id: README
title: agent_runtime 模块规格（spec）索引与架构速览
type: S
author: wangmingqi
author_email: wangmingqi@huawei.com
modules:
  - applications/agent_runtime
files: []
author_note: 由 2026-08-24 文档重组时建立的 spec/README.md 迁入；作者取首次提交者
---

# agent_runtime 模块规格（spec）索引与架构速览

- 读者：AI / 维护工程师。本目录回答「**代码在哪、怎么协作、改哪里**」。
- 完整文档清单由 `sync_documents.py` 自动生成，见 [INDEX.md](../INDEX.md) 的 `agent_runtime` 分组；本文只保留阅读顺序与一页纸架构。
- 开发论证与 Lua 全文在 [`designs/archive/`](../../designs/archive/)；每次改动的原因在 [`features/`](../../features/)。
- **语义冲突时以 [Agent-Runtime-HLD](../../designs/archive/Agent-Runtime-HLD.md) 为准**。

## 阅读顺序

| 顺序 | 文档 | 何时读 |
|---|---|---|
| 1 | 本文 | 先读：架构一页纸 + 键前缀总览 |
| 2 | [service-core.md](service-core.md) | 改装配、配置（`AGENT_RUNTIME_*`）、错误契约、可视化端点、部署 |
| 3 | [session-manager.md](session-manager.md) | 改会话编排 / 配置层 / 路由（route/touch/rebind/config_sync/config_refresh） |
| 4 | [resource-manager.md](resource-manager.md) | 改 Pod 池 / 扩缩容 / 清理 / 供给模式（K8s、routing、subprocess） |
| — | [evaluation.md](evaluation.md) | 改自评估 / 趋势 / 报告 |
| — | [link-mtls.md](link-mtls.md) | 改内部链路认证、证书材料或 Pod 注入 |
| — | [config-plane-api.md](config-plane-api.md) | 给调用方（Manager / 运维 / 可视化前端）交付接口契约，含 Memory Pod 的发布、对账与优雅重启 |
| — | [link-mtls-contract.md](link-mtls-contract.md) | 对接 Gateway、Manager 或 AgentServer 的 mTLS 契约 |
| — | [e2e-test-cases.md](e2e-test-cases.md) | 写或跑 e2e：每个用例的场景 / 输入 / 预期输出 |
| — | [load-test.md](load-test.md) | 跑压测 / 浸泡，或给 `scripts/load_test.py` 加场景与判定 |

## 一页纸架构

一个进程、一个 App（`/api/session`，端口 8091）、两个模块：

```
gateway ──route/touch──► agent-runtime(uvicorn)
claw mgr ──config_sync──►   ├─ session_manager   持 App,HTTP handler
运维    ──config_refresh─►  └─ resource_manager  无 App,纯 Facade + 后台任务
       └─cleanup───────►      两模块共享同一 Redis(前缀隔离)+ 同一 DB,互调只走进程内 Facade
数据面(本服务全程旁路):gateway ◄──SSE──► AgentServer Pod(route 返回 pod_sse_url)
```

- **scope 由 config_sync 全量下发**（`{templates, scopes}` 快照式；scope = scope_id / index / 引用模板 / 路由规则集，scope↔模板多对一）。route 按 `(index ASC, scope_id ASC)` **first-fit** 匹配：`routing_rules` 是布尔表达式**字符串**，条件 `user_id|bot_id|group_id in/not in (...)` 经 `and` / `or` 与括号任意组合；空规则 = 通配兜底；`expires_at` 已过期的 scope 视为不命中。匹配读 Redis 单键**路由快照**（`routing:snapshot`，config_sync 原子覆盖）。权威定义见 `session_manager/routing.py` 模块 docstring 与 [session-manager.md](session-manager.md)。
- **无请求预热**：config_sync 对每个存活 scope 主动写 RM 池配置（带 pod_spec）→ autoscale（1s）即预热 `min_idle` 热备 Pod；scope 被删 → `min_idle=0` 自然排空。
- 状态分层：**编排态在 Redis**（键前缀见下）、**配置在 DB**（`service_config_template` / `routing_scope` 表）、**Pod 物理态以 K8s 为唯一真相源**。
- 多副本无状态；后台任务经 Redis 选主锁（`agent_runtime:job:*`）全局单副本执行写操作。
- 所有编排态变更走 Lua（EVAL 原子）；脚本不传 KEYS，`ARGV[1]` 为键前缀，键名在脚本内拼——调用统一经各模块 `state.py` 的 `eval()`。`AGENT_RUNTIME_REDIS_LUA=off` 时分派到 WATCH/MULTI/EXEC 等价实现，键名与语义不变。

## Redis 键前缀总览（逐键明细见各模块 spec）

```
{session_manager}:…    SM 编排态(会话四处/scope 闸门/候选集/注册表/路由快照)
{resource_manager}:…   RM 编排态(per-scope Pod 池/idle 暖池/deploy 占位/follower 等待室/选主锁/scope 索引集合)
{agent_runtime:eval}:… 自评估域(per-scope 计数 HASH/趋势采样 ZSET/评估报告;见 evaluation.md)
agent_runtime:job:…    后台任务选主执行锁(main.py:_build_jobs 注册)
{agent_runtime:job:…}:winner/candidates:…  选主抽签键(与执行锁同底,hash tag 同槽)
```

> 前缀带 `{}` = Redis Cluster **hash tag**：模块键域同槽，多键 Lua 在 cluster 下保持原子；单实例下无语义。背景见 [2026-08-redis-cluster](../../features/2026-08-redis-cluster.md)。

## 测试与部署（速查）

```bash
cd applications/agent_runtime
uv sync --extra local && uv run pytest   # fakeredis+SQLite+FakeK8s
./scripts/integration_smoke.sh           # 真环境冒烟(场景 A–L;FLUSHDB 目标库,有防误刷)
./scripts/deploy_replicas.sh 2 .env.production.local 8091   # 宿主机双进程
./deploy/render_and_apply.sh deploy/agent_runtime.env --nodeport  # K8s 生产形态
```

用例分层表、多副本 e2e、压测入口与全部前置红线见 [e2e-test-cases.md](e2e-test-cases.md) 与 [service-core.md](service-core.md) §部署。
