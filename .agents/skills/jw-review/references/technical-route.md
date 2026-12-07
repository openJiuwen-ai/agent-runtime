# agent-runtime 技术定位与模块检视参考

依据本仓 `16cb64177373e65bdccc3ce98c7a60e3073fff0b` 的模块指令、spec 与主要入口整理（2026-12-04）。
这是检视导航，不是全仓代码审计，也不替代模块维护的权威规约。待审版本发生变化时重新读取实际文件；不要硬编码本文未列出的字段、默认值或阈值。

## 仓库定位

Python 范围以 `applications/agent_runtime/pyproject.toml` 为准；当前为 `>=3.11.4`。
本仓实现**会话编排服务**（旁路式）：gateway 直连 AgentServer Pod，服务只做控制面——路由与亲和、Pod 池供给、配置下发与强制刷新。
数据面（SSE）不经过本服务。JiuwenSwarm（Manager / Gateway / AgentServer）是上游配置来源与下游消费者，不在本仓复制产品渠道或 UI。
框架层（`service/`、`foundation/`）是跨应用共享的，改动须核对 `manager`、`a2a_service` 等其他消费者。

## 模块与依据导航

表中路径均为当前真实存在的入口。先读变更所在模块及祖先规则，再向下读取实际影响的子目录。
集中 spec 只覆盖 `agent_runtime`；其他模块找不到规约时记录缺口，使用真实代码、README 和测试，不虚构规范。

| 模块 | 技术职责与需审视的边界 | 规则与契约入口 |
|---|---|---|
| `session_manager`（SM） | 持唯一 App（`/api/session`:8091）。route/touch/rebind/config_sync/config_refresh/cleanup/register_pods 等 handler、路由匹配（first-fit + 布尔表达式）、配置层落库与扩散、老化 sweeper。**不直读 RM Redis 键**，互调只走进程内 Facade。 | [根规则](../../../../AGENTS.md)；[模块规则](../../../../applications/agent_runtime/AGENTS.md)；[SM 规格](../../../agent-docs/specs/agent_runtime/session-manager.md)；[handlers](../../../../applications/agent_runtime/src/agent_runtime/session_manager/handlers.py)；[routing](../../../../applications/agent_runtime/src/agent_runtime/session_manager/routing.py) |
| `resource_manager`（RM） | 无 App/端口，纯进程内 Facade + 后台任务。acquire（取暖/选主 deploy/follower 等待室）、autoscale/reclaim/watch/reconcile、K8s 与子进程适配。**不读 SM 容量键**（per-Pod 容量闸门在 SM 侧）。 | [模块规则](../../../../applications/agent_runtime/AGENTS.md)；[RM 规格](../../../agent-docs/specs/agent_runtime/resource-manager.md)；[orchestrator](../../../../applications/agent_runtime/src/agent_runtime/resource_manager/orchestrator.py)；[k8s](../../../../applications/agent_runtime/src/agent_runtime/resource_manager/k8s.py)；[subprocess](../../../../applications/agent_runtime/src/agent_runtime/resource_manager/subprocess_client.py) |
| 状态层（SM/RM `state.py` + `lua_scripts.py` + `no_lua.py`） | 编排态在 Redis；写路径走 Lua（不传 KEYS，`ARGV[1]` 为前缀在脚本内拼键）。`AGENT_RUNTIME_REDIS_LUA=off` 时分派到 `*NoLua` 的 WATCH/MULTI/EXEC 等价实现。键前缀带 `{}` hash tag 保证 Cluster 同槽。**Lua 全文在 `lua_scripts.py` 与 design 文档双份，改时同步**。 | [SM 状态](../../../../applications/agent_runtime/src/agent_runtime/session_manager/state.py)；[RM 状态](../../../../applications/agent_runtime/src/agent_runtime/resource_manager/state.py)；[模式开关](../../../../applications/agent_runtime/src/agent_runtime/redis_lua_mode.py)；[Redis Cluster](../../../agent-docs/features/2026-08-redis-cluster.md)；[无 Lua 兼容](../../../agent-docs/features/2026-10-redis-no-lua-compat.md) |
| `service-core` 顶层 | `main.py` 组装、`cli.py`、`config.py`（`AGENT_RUNTIME_*`）、`errors.py`（错误码契约）、`spec_fields.py`（`deploy_ver` 指纹字段集）、`logsetup.py` / `metrics.py`、`visualization_api.py`（只读诊断端点）。 | [service-core 规格](../../../agent-docs/specs/agent_runtime/service-core.md)；[main](../../../../applications/agent_runtime/src/agent_runtime/main.py)；[config](../../../../applications/agent_runtime/src/agent_runtime/config.py)；[errors](../../../../applications/agent_runtime/src/agent_runtime/errors.py) |
| 容器规范形 | `containers.py`（主/sidecar 统一 canonical，15 键）、`mounts.py`（hostPath/ConfigMap/PVC/NFS 四族卷）、`container_spec.py`（wire 三段式翻译）。加容器字段只改一处；默认值与归一化变化会改 `deploy_ver` 指纹。 | [容器规范形统一](../../../agent-docs/features/2026-09-unified-container-canonical.md)；[containers](../../../../applications/agent_runtime/src/agent_runtime/containers.py)；[mounts](../../../../applications/agent_runtime/src/agent_runtime/mounts.py) |
| `evaluation` | 自评估：`collector`（route 热路径内存缓冲 5s 批量 flush）、`state`（`{agent_runtime:eval}` 单槽 tag、零 Lua）、`rules`（静态+动态规则）、`evaluator`、`llm`（默认禁用零外呼）。**只读产出，不动写通道**。 | [evaluation 规格](../../../agent-docs/specs/agent_runtime/evaluation.md)；[自评估 feature](../../../agent-docs/features/2026-09-system-self-evaluation.md)；[rules](../../../../applications/agent_runtime/src/agent_runtime/evaluation/rules.py) |
| 链路 mTLS | `link_mtls.py`（模式 off/observe/enforce、profile、请求守卫）、`link_binding_state.py`（实例绑定持久化）、AgentServer Pod 证书注入。subprocess × enforce 启动 raise。 | [mTLS 规格](../../../agent-docs/specs/agent_runtime/link-mtls.md)；[接口契约](../../../agent-docs/specs/agent_runtime/link-mtls-contract.md)；[设计](../../../agent-docs/designs/archive/http-sse-link-mtls-design.md)；[link_mtls](../../../../applications/agent_runtime/src/agent_runtime/link_mtls.py) |
| `service/`（服务框架） | `App`/`Envelope`/`SystemContext`、`bootstrap`（redis/db 构造与超时）、`config`（env 表）、`auth`、`security`、`server`。被 `agent_runtime`、`manager`、`a2a_service` 等共用。 | [bootstrap](../../../../service/openjiuwen_runtime/service/bootstrap.py)；[config](../../../../service/openjiuwen_runtime/service/config.py)；[envelope](../../../../service/openjiuwen_runtime/service/envelope.py)；[App 范式参考](../../../../applications/echo/echo_server.py) |
| `foundation/`（基础库） | `db`（MySQL/PostgreSQL/SQLite handler、`create_all` 建表——**不补列不 DROP**）、`config`、`log`、`security`、`audit`。schema 变更须手工 ALTER/DROP 并在 feature 写明顺序。 | [db](../../../../foundation/openjiuwen_runtime/foundation/db)；[网络/IO 超时兜底](../../../agent-docs/features/2026-08-network-io-timeout-hardening.md)；[PG 接入](../../../agent-docs/features/2026-08-postgresql-support-timeouts.md) |
| `management/`（SDK） | 部署与进程管理：`deployments/{docker,k8s,subprocess}`、`session`（进程内 SDK，服务化前的形态）、`security`。subprocess deploy_mode 的工艺沿用此处 `ProcessServiceHandler`。 | [session DESIGN](../../../../management/openjiuwen_runtime/management/session/DESIGN.md)；[GLOSSARY](../../../../management/openjiuwen_runtime/management/session/GLOSSARY.md) |
| `applications/manager/`（管理面 + 身份中心） | `manager_server`（配置落库、向 runtime 推目标态）、`manager_web`（Vue 前端）、`identity_center`（登录、联合身份）。**无独立 spec**，按代码与 README 检视。注意管理面先推目标态再落库的顺序（#7170）。 | [manager README](../../../../applications/manager/README.md)；[manager_server](../../../../applications/manager/manager_server/src)；[manager_web](../../../../applications/manager/manager_web/src) |
| 部署与脚本 | `deploy/agent_runtime.template.yaml` + env 渲染、`scripts/integration_smoke.sh`（HLD 场景 A–L 冒烟，会 FLUSHDB）、`scripts/load_test.py`（6 场景压测）、`e2e_multi_replica.py`。 | [load-test 规格](../../../agent-docs/specs/agent_runtime/load-test.md)；[e2e 用例](../../../agent-docs/specs/agent_runtime/e2e-test-cases.md)；[模板](../../../../applications/agent_runtime/deploy/agent_runtime.template.yaml)；[冒烟脚本](../../../../applications/agent_runtime/scripts/integration_smoke.sh) |

## 语义权威与文档分工

- [Agent-Runtime-HLD](../../../agent-docs/designs/archive/Agent-Runtime-HLD.md)：架构总览 / 接口契约 / 场景 A–N / Redis 键表。**冲突以它为准**。
- [config-plane-api](../../../agent-docs/specs/agent_runtime/config-plane-api.md)：面向调用方（Manager / 运维 / 可视化前端）的配置面接口契约。
- specs 是当前契约快照；features 解释当时为什么这样改（含被否方案）；designs 是开发前方案与论证。

## 编排契约的检视要点

- **原子性**：三重闸门（scope 满 / max_pods / 并发）、亲和持有、槽位搬移、idle 暖池、选主——必须原子。改 Lua 时同步 `no_lua.py` 等价实现与 design 文档里的全文；`test_sm/rm_state_no_lua.py` 双模式 parametrize 是回归网。
- **版本与代次**：`deploy_ver`（配置指纹）∧ `generation`（强制刷新代次）共同判定"当前版本"。日落判定基准、闸门比对对象（sync 看版本、refresh 看代次）、排空窗口（首因下发 + `session_ttl`）任一改动都影响 409 与回收语义。
- **容量**：scope 满 → 立即 503 `SCOPE_FULL`（无等待队列，2026-09 起快失败）；max_pods 排空期 +1 surge 余量；连续刷新的老代堆积受 refresh 前置闸门背压。
- **路由**：scope 按 `(index ASC, scope_id ASC)` first-fit；规则为布尔表达式字符串（and/or/括号）；亲和只认「绑定 + Pod 存活」，规则变更不迁移旧会话。匹配读单键路由快照。
- **无请求预热**：config_sync 对每个存活 scope 主动写 RM 池配置 → autoscale 预热 `min_idle`。`enabled` 字段已删，禁用 = 从载荷删除。
- **scope 枚举**：走索引集合 `resource:scopes:all` / `:declared`（SMEMBERS），不再全库 `SCAN`；`retired` 标记驱动 reconcile 删僵尸配置。判据不得用 `min_idle == 0`。

## 多部署形态

`AGENT_RUNTIME_DEPLOY_MODE`：`full`（默认，K8s 全托管）/ `routing`（外部预建 Pod，零 K8s 权限，只分配不建删）/ `subprocess`（本机进程，ee-lite 轻量单机）。非法值启动 raise。
检视时核对：三种形态下 `K8sPodClient` 契约是否仍被完整实现（orchestrator/sweeper 零分支）、routing 的版本/代次豁免是否仍以 declared 成员资格为判据、subprocess 的端口回传与工作区隔离。
形态限制的拒绝时机不同，核对是否放对了层：mTLS enforce × routing/subprocess 在 `main.py` 组装期启动 raise；
routing 下 autoscale 是每拍 skip（`sweeper.py`），cleanup 是调用期明确拒绝（`orchestrator.py`）——新增限制时应沿用「启动期能判定的 fail-fast、运行期才知的明确拒绝」这一分工，不静默降级。

## 验证和文档口径

- `cd applications/agent_runtime && uv run pytest`：fakeredis + SQLite + FakeK8s。构造 `ServiceManager` 必须传 `deploy_mode="subprocess"`（默认 k8s 会挂死测试）。
- `./scripts/integration_smoke.sh`：真环境冒烟，**会 FLUSHDB 目标 Redis DB**。**发布门禁必须用真实 AgentServer 镜像**跑，并带 `--health-path` / `--sse-path` / `--agent-env` 三件套契约参数。
- 本仓以 pytest 为验证手段；检视本身保持候选只读，文档漂移作为问题交接给开发处理。
- 接口字段、错误码、`/visualization/*`、部署模板 env 的变化，同时核对 gateway / Manager / 可视化前端等消费者；只读仓内测试不能声称跨仓端到端已验证。
