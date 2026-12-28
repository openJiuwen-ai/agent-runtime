---
id: session-manager
title: "session_manager(SM)规格"
type: S
author: wangmingqi
author_email: "wangmingqi@huawei.com"
modules:
  - applications/agent_runtime/session_manager
files:
  - applications/agent_runtime/src/agent_runtime/session_manager
created: 2026-08-24
author_note: "作者取自本文件在仓库中的首次提交（2026-08-24 18:01）；此后多位贡献者参与修订"
---

# session_manager(SM)规格

> 会话编排:route/touch HTTP 端点、配置层(config_sync 全量下发 + config_refresh 强制刷新 + 路由匹配)、老化 sweeper。
> **持唯一 App**(`/api/session`:8091),注册 5 个 handler。与 RM 互调只走进程内 Facade,**不直读 RM Redis key**。
> Lua 全文:`lua_scripts.py` 与 `../../designs/archive/session-manager-design.md` 双份,改时同步。

## 文件一览

| 文件 | 职责 |
|---|---|
| `handlers.py` | 5 个 HTTP handler(route/touch/rebind/config_sync/config_refresh/cleanup/register_pods/deregister_pods)+ 错误信封映射 |
| `orchestrator.py` | route 主循环(匹配→Lua 仲裁→acquire)+ touch |
| `state.py` | SM Redis 键 schema 唯一出口 + Lua 调用封装(`SMKeys`/`SessionState`) |
| `lua_scripts.py` | 6 个 Lua 全文 |
| `routing.py` | 路由匹配纯函数:routing_rules 表达式解析(词法+递归下降)/scope 定义、wire 校验、快照(反)序列化、first-fit 匹配 |
| `config_store.py` | template/service_config_container/routing_scope DB 持久化 + 路由快照 + config_sync 编排 |
| `container_spec.py` | 容器规范形层:K8s 形态 wire 解析/校验 + volumes×volumeMounts join + 主/sidecar 投影(SM 私有纯函数) |
| `sweeper.py` | 到期 pass + 空 Pod pass(每 tick 选主) |
| `facade.py` | `SessionManagerFacade`(RM→SM:notify_pod_dead / reconcile_pods) |
| `models.py` | `Template` dataclass(字段/派生/pod_spec) |

## handlers.py —— 对外 6 端点

| 端点 | handler | 行为 |
|---|---|---|
| POST /api/session/route | `handle_route` | 同步路由+占额度,返回 `{pod_sse_url, pod_id}`;**幂等键 = metadata.request_id**(框架 idempotency,窗口 60s,回放缓存结果) |
| POST /api/session/touch | `handle_touch` | 保活/EOS,返回 `{touched}`;False=已过期/不存在(gateway 回退重新 route)。调用方:`gateway`(轮次级保活)与 `agentserver`(Pod 内 worker 对存活 run 的会话级保活,mTLS 允许集见 link-mtls-contract §4.1) |
| POST /api/session/rebind | `handle_rebind` | session.create 临时 key 原子改绑为真实 id(2026-09-session-create-rebind):`metadata.session_id`=from,`rawdata.to`=真实 id(**空/缺省=驱逐**,create 失败立即释放槽位);返回 `{action, scope_id, pod_id, remaining}`,action ∈ noop/rubble/evicted/overtaken/rebound;**幂等由 Lua 语义保证**(from 不存在→noop,to 已有绑定→overtaken 仅清 from),不走 request_id 结果缓存——重放无副作用,且避免缓存写失败把已生效改绑变成错误响应 |
| POST /api/session/config_sync | `handle_config_sync` | 全量配置下发 `{containers, templates, scopes}`(三段式**独占**;无 containers 键的 legacy 内联载荷 → 400),委托 `ConfigStore.config_sync` |
| POST /api/session/config_refresh | `handle_config_refresh` | 强制刷新(场景 M-R,**无载荷**;rawdata 非空 → 400),委托 `ConfigStore.config_refresh` |
| POST /api/session/cleanup | `handle_cleanup` | 运维批删 Pod,委托 `rm_facade.cleanup`(handler 在 SM,逻辑在 RM) |
| POST /api/session/register_pods | `handle_register_pods` | **routing 模式**(2026-10-routing-deploy-mode):外部预建 Pod 声明+注册,委托 rm_facade;端口/路径由 scope 模板推导;幂等不走 request_id 缓存 |
| POST /api/session/deregister_pods | `handle_deregister_pods` | routing 模式:驱逐会话并注销外部 Pod(绝不物理删),委托 rm_facade |

- 入参从 `Envelope.metadata`(session_id/user_id/group_id/bot_id/request_id)与 `rawdata` 取;`group_id` 在 `metadata.extra`,**user_id/group_id/bot_id/session_id 四项均必填非空**(orchestrator 校验,缺 → 400 VALIDATION;rebind 例外——只需 `session_id`(from)非空,scope/pod 从 from 绑定哈希读取,from/to 均不得含 `{`/`}`)。
- `AgentRuntimeError` 统一捕获 → `ResponseEnvelope(ok=False, error_code, error_message, retry_after)`。
- **基础设施连接级异常 → 503 STATE_UNAVAILABLE**(2026-09 健壮性加固):`_INFRA_EXCEPTIONS`(redis ConnectionError/TimeoutError + sqlalchemy OperationalError/InterfaceError/DisconnectionError,**防御式 import**——传递依赖缺失回退空元组;有意不含 redis ResponseError/sqlalchemy ProgrammingError,那是 500 该暴露的真 bug)在各 handler 并一档 except(route 含幂等闸 acquire),经 `_infra_fail` 翻译为 `StateUnavailable(retry_after=1)`——Redis/DB 抖动是暂态,500 语义不可重试会错杀 LB/客户端重试。
- **幂等缓存写失败不吞成功响应**:route 成功后 `guard.succeed` 抛错仅 exception 留痕、照常返回结果(代价 = 60s 窗口内同 request_id 重放重跑 route,会话亲和续期本身幂等)。
- handler 无模块级可变状态;服务对象从 `sysctx` 取(`main._bind_modules` 注入)。

## orchestrator.py —— route 主循环

`SessionOrchestrator.route(request_id, session_id, group_id, bot_id, user_id)`:

**评估埋点(2026-09)**:构造器 keyword-only `telemetry=None`(main 注入
`ScopeTelemetryBuffer`);route 在 resolve 后 try/finally 记 per-scope 结果计数
(ok/error_code),need_acquire 分支单独计数——纯内存零 Redis 往返,每副本
5s 批量 flush 聚合到 `{agent_runtime:eval}:ct:scope:{sid}`(specs/agent_runtime/evaluation.md)。
touch 不分桶(无容量信号,HGET 反查 scope 热路径加一跳,不做)。

```
四参非空校验(缺 → InvalidParams 400)
→ resolve(user_id, group_id, bot_id)(config_store:读路由快照 first-fit 匹配)
   返回 (scope_id, template);无匹配 → ConfigNotFound(503)
→ **亲和持有判定(2026-09-scope-affinity-hold,#152)**:读 `session:{sid}` 哈希,
   已有绑定(scope_id+pod_id 在)→ 本次仲裁目标改为**绑定 scope**(session_ttl 取
   该 scope 当前模板,scope/模板已从快照消失则回退哈希留存的 session_ttl)——
   规则变化不即时迁移存量会话;first-fit 只决定新会话(与 rebind 后)的去处
→ 循环 { **总预算校验:total_deadline = now + template.ready_timeout
     + ROUTE_BUDGET_MARGIN_SEC(10s),每圈 monotonic 复核。
     总预算封的是 need_acquire 的无上界循环(一轮可触发完整 deploy,ready_timeout
     量级;无总预算时单请求可阻塞 max_pods×ready_timeout 且持续扩 Pod)。超预算 →
     503 NoPodAvailable(acquire 侧粗化惯例,WARNING 留真因;2026-09 场景 F 快失败
     后队列预算分量已拆除),RM acquire 照常完成并落 idem 缓存(TTL 60s),gateway
     同 request_id 重试即幂等回放**
     LUA_ROUTE_PLACE 原子仲裁 → (action, pod_id):
     refresh/placed → 读 pod:info sse_url 返回(缺失=极端竞态被清,continue 重跑;
                     refresh 分支有 info 存活守卫,下一轮惰性回收死绑定重新放置,不构成自旋)
     rebind         → 绑定已惰性回收(过期/Pod 注册消失)→ 目标切回 first-fit 结果
                     重试(曾见绑定的调用内不落放置——防向已禁用/删除 scope 重部署)
     scope_full     → 立即 raise ScopeFull(503, retry_after=1)——场景 F 快失败
                     (2026-09):不排队不订阅,Lua 闸门即唯一仲裁,被拒者毫秒级返回
     need_acquire   → rm_facade.acquire(扩+1)→ state.register_pod → 重跑(由 Lua 原子争抢空位) }
```

`acquire` 不预留会话槽位：返回的 Pod 可能在下一次放置前被其他请求占满。
一次 route 内首轮 acquire 沿用 request_id，后续已完成申请后的新一轮使用
`{request_id}:acquire:{轮次}`（从 1 开始）。同一轮在 route 重试时仍使用相同幂等键，
避免重复部署；不同轮不再永久回放已满 Pod。原有容量上限与总预算保持不变。

`_acquire_pod`:`MaxPodsReached`/`DeployFailed`/`PodsStartingUp` → 映射 `NoPodAvailable(503, retry_after=1)`。文案区分:`MaxPodsReached`→"reached max_pods={N}"(真封顶);`PodsStartingUp`→"Pod 冷启动中，暂时没有可用 Pod，请稍后再试"(deploy 在飞/follower 等待室满——非封顶,2026-09-21 wmq 实录前误标 max_pods 误导排障)。

`touch(session_id)`:LUA_TOUCH;不存在/已过期返回 False(此时 INFO `touch missed: session=…` 留痕——gateway 回退重新 route 的排障入口;命中仅 DEBUG)。

## state.py —— SM 键表(`SMKeys`,全部含 `{session_manager}:` 前缀,带 cluster hash tag)

| 键 | 类型 | 语义 |
|---|---|---|
| `session:{sid}` | HASH | 亲和绑定:scope_id/pod_id/expiry/session_ttl |
| `session_expiry` | ZSET | 到期时间戳(sweeper 到期 pass 扫它) |
| `routing:snapshot` | STRING | **路由快照**:全部 scopes(规则/index)+ templates 的 JSON;resolve 唯一读源,config_sync 原子 SET 覆盖,缺失/损坏由首次 resolve 从 DB 重建 |
| `scope:{sid}:sessions` | SET | 活跃 session;**SCARD = scope_concurrency 闸门** |
| `scope:{sid}:pods` | ZSET | first-fit 候选(score=接入序;ZREM 即退出候选——软摘除/idle 通知都用它) |
| `scope:{sid}:pod_seq` | STRING | 单调递增,pods 的 score 来源 |
| `pod:{scope}:{pod}:sessions` | SET | per-Pod 会话;**SCARD < pod_concurrency = per-Pod 容量闸门(SM 侧,RM 不强制)** |
| `pod:{scope}:{pod}:info` | HASH | sse_url / deploy_ver |
| `pod:{scope}:{pod}:idle_notified` | STR(NX EX 60) | 空 Pod 通知去重 |
| `pods:registered` | SET | 全部 `"{scope}:{pod}"`(不变量:scope:pods ⊆ pods:registered;**因此 scope_id 禁 `:`**——config_sync 入口正则校验) |
| `pods:{pod}:scopes` | SET | Pod 被哪些 scope 引用(notify_pod_dead 反查) |
| `lock:sweep` / `lock:config_sync` | STR(NX EX) | tick 级选主 / config_sync 串行化(TTL 60) |

不变量 1:一个活跃会话同时存在于四处(session HASH + scope:sessions + pod:sessions + session_expiry)——EVICT/惰性回收四处同删。

`eval()` 统一出口带异常留痕(排障):Lua 返回空表属真异常 → WARNING(`route_place` 的 scope_full 兜底会掩盖);单次 >200ms → WARNING(`lua eval slow`,即 Redis 延迟探针);常规仅 DEBUG。

**诊断只读方法**(/visualization/* 用,无业务调用方):`session_hash(sid)`、`session_expiry_score(sid)`、`scope_session_count(sid)`(SCARD)、`routing_snapshot_raw()`(快照原文)。

## lua_scripts.py —— 7 个 Lua

| 脚本 | 一句话职责 |
|---|---|
| `LUA_ROUTE_PLACE` | route 原子核心:**残骸自卫(2026-09,同 EVICT:缺 scope_id/pod_id/expiry 的半成品哈希自清两处后落穿全新放置——nil 比较/nil 拼接是 Lua runtime error,该会话 route 永久 500)**→亲和续期(**前提 pod:info 存在**——注册已被清的绑定判死,惰性回收后走重新放置;否则 notify_pod_dead 窗口内新落的会话会无限自旋且每圈续期 expiry)→**其余(过期/Pod 注册消失/scope 不匹配竞态)惰性回收旧绑定后返回 `rebind`(2026-09-scope-affinity-hold:曾见绑定的调用内不落放置,handler 换 first-fit 结果重试;传入 scope 即要维持的绑定 scope 或新会话的 first-fit 结果——曾见绑定的调用直接按传入 scope 放置会把会话部署进已禁用/删除的 scope)**→scope 闸门(SCARD)→first-fit(接入序)→达 max_pods 则 scope_full / 否则 need_acquire→原子提交四处同写(复用时清 idle_notified) |
| `LUA_EVICT` | session 移除**唯一原语**(四处同删;返回 scope/pod/remaining;幂等 noop;**残骸自卫**:哈希缺 scope/pod(外部直改键半成品)→ 自清两处返回 rubble,调用侧 WARNING——单坏键不得使到期 pass 崩溃循环) |
| `LUA_REBIND` | session.create 临时 key **原子改绑**(2026-09-session-create-rebind):四处不变量整体 from→to + TTL 刷新(session_ttl 就地读 from 哈希);返回 noop(from 不存在,幂等)/rubble(残骸自卫)/evicted(to 空驱逐 or 绑定 Pod 注册消失→仅清 from)/overtaken(to 已有自己的绑定,首条 chat 抢先→仅清 from,保留 to)/rebound(搬移成功);**from 已过期未被扫仍搬移**(慢 create 冷启动下亲和成立);复用 Pod 清 idle_notified |
| `LUA_TOUCH` | 保活续期;**残骸自卫(2026-09,同 EVICT:缺 scope_id/pod_id/expiry 自清返回 False,不得 Lua runtime error)**;已过期当场惰性 evict;ttl 就地读 session HASH(不依赖 scope:config) |
| `LUA_SWEEP_IDLE_NOTIFY` | 空 Pod 判定(SCARD==0)+ 60s NX 去重 + ZREM 退出候选(堵 reclaim 窗口内 route 直选的竞态 A) |
| `LUA_REGISTER_POD` | acquire 成功登记:三处注册(scope:pods/pod:info/pods:registered)+ 接入序 + pods:{pod}:scopes |
| `LUA_CLEANUP_POD` | notify_pod_dead 清该 (scope,pod) 全部注册(会话 evict 由调用方先行) |

约定:脚本不传 KEYS,`ARGV[1]`=键前缀,键在脚本内拼;返回扁平字符串数组(`SessionState.eval` 统一转 str)。

## no_lua.py —— 7 个 Lua 的无 Lua 等价实现(2026-10-redis-no-lua-compat)

`AGENT_RUNTIME_REDIS_LUA=off` 时 `SessionState.eval` 分派到 `SessionNoLua`(同参数、同扁平返回规约,业务层零改动)。实现范式:**read-decide-write 一律「预读 → WATCH 决策依赖键 → pipe 复读关键前提 → MULTI 写集 → EXEC」**,WatchError 全抖动退避重试(热路径 12×[0,120ms),温/冷 5 次),耗尽上抛走 503 STATE_UNAVAILABLE。逐脚本 WATCH 集与语义偏差见 `designs/archive/session-manager-design.md` 无 Lua 模式映射表。三个实现纪律:

- **判活用 HLEN/GET,不用 pipe.exists**——EXISTS 属 ClusterPipeline 可拆分多键命令,pre-MULTI 不立即执行(返回 pipeline 对象,真 cluster 实测踩坑)。
- **route 放置段有进程内 per-scope 锁**(`_placement_lock`)——每次放置提交必 SADD scope:sessions 踢掉全部竞争者 WATCH,40 路并发实测 349 次 abort/18 任务重试耗尽(乐观锁惊群);进程内串行化后 WATCH 只防跨副本竞争。
- **release 类「SADD 判首转 + SET 计时」拆两步**(SET 进 MULTI 会让重放路径也重写计时,破坏幂等)——RM 侧;崩溃窗口由 rm_reconcile 补计时自愈。

## config_store.py —— 配置层(scope 重构版)

**DB 表**(策略四列 2026-09 起与 wire 术语同名,identity 映射在 `_COLUMN_OF`;曾用 EE 兼容名,见文末 RENAME 义务):`service_config_template`(模板级:`namespace`/`node_name`/`fs_group`/`pod_name`/`sse_path`/`kubeconfig`/`ready_*` + 策略四列 `min_idle_pods`/`pod_concurrency`/`pod_ttl`/`scope_concurrency` + 三段式引用 `main_container_id`(string 100)/`sidecar_container_ids`(JSON)/`volumes`(JSON);**2026-09 起已 DROP 拆表前内联容器列**,见 `features/2026-09-drop-legacy-inline-template-columns.md`)、**`service_config_container`**(容器规格表,15 列:`container_id` unique ≤100、`name`/`image`/`image_pull_policy` 标量 + `ports`/`env`/`env_from`/`resources`/`volume_mounts`/`security_context`/`readiness_probe` 七个内部规范形 JSON 段落列;框架 init_table 自动建,无需手工 DDL)、`routing_scope`(`scope_id` unique / `match_index`(避 SQL 保留字 index) / `template_id` / `routing_rules` JSON / `expires_at` datetime 可空;`enabled` 列 2026-09 删除,生命周期=存在性+expires_at,存量库先发版后 DROP,见 `features/2026-09-drop-enabled-fields.md`)。表结构常量 `*_TABLE_DEF` 由 main 传给框架建表。旧 `routing_rule` 表已废弃(不再读写,老库残留无害)。**模板表三段式三列为后期新增:存量库须先手工 ALTER 再发版**(`ALTER TABLE service_config_template ADD COLUMN main_container_id VARCHAR(100) NULL; ADD COLUMN sidecar_container_ids JSON NULL; ADD COLUMN volumes JSON NULL;`,框架建表只 create_all 不补列)。**routing_scope 的 `expires_at` 为后期新增:存量库须** `ALTER TABLE routing_scope ADD COLUMN expires_at DATETIME NULL;`(方言类型按 MySQL/PG 调整);`enabled` 列 2026-09 起删除(先发版后 DROP,见 drop-enabled-fields)。**模板表策略四列 2026-09 改名(wire 术语统一):存量库须先手工 RENAME 再发版**(`ALTER TABLE service_config_template RENAME COLUMN min_idle_services TO min_idle_pods; RENAME COLUMN service_concurrency TO pod_concurrency; RENAME COLUMN service_ttl TO pod_ttl; RENAME COLUMN session_concurrency TO scope_concurrency;`,MySQL 8+/PG 均支持;见 `features/2026-09-template-table-runtime-terms.md`)。**legacy 内联容器列 DROP:存量库须先按 feature 篇 DROP COLUMN 再发版**(框架不 DROP)。

**`namespace` 空串语义(2026-09,跟随 runtime ns)**:显式下发 `"namespace": ""` = 继承——AgentServer 落 runtime 自身 ns(k8s 层 falsy 兜底到 `default_namespace`,= `config.own_namespace()`:`POD_NAMESPACE` env > SA 文件,见 specs/agent_runtime/service-core.md / resource-manager.md)。列 NOT NULL 允许空串,**省略仍落默认值 `"default"`**——表达继承须显式空串。deploy_ver 以空串字面量进指纹(runtime 搬家不触发日落,老 Pod 按 idle 自然回收);库与 wire 契约零改动。

**行形态单轨(2026-09 统一规范形起)**(`template_from_row(row, containers)`):模板级行列 + 容器行引用 + volumes join → 统一 canonical 水合(**任一引用容器行缺失/容器段落校验失败 → WARNING + 整模板跳过**,绝不静默丢单个 sidecar——那会隐形改 deploy_ver;引用它的 scope 视为不命中落兜底);**无 `main_container_id` 的行不再水合**(→ WARNING + None,fail-closed;wire 已三段式独占)。写行(`row_from_template_split`)只写模板级列 + 引用列 + volumes(不再写已 DROP 的内联列死值)。wire 层仍用 `_LEGACY_INLINE_CONTAINER_KEYS` 拒 mixed(template 带内联容器键 → 400)。

**containers.py(顶层共享模块,SM 校验/水合与 RM 渲染/指纹共用;与 spec_fields 同款先例;2026-09 吸收原 sidecars.py 并删除)**:单一容器 canonical 规范形(主/sidecar 同形,**15 键**全填满,role 只影响值域/默认值):`name`(必,DNS-1123 ≤63,Pod 内唯一)/`image`(必,≤512)/`image_pull_policy`(默认 IfNotPresent)/`command`/`args`(list[str]|None,None/[] 同义=走镜像入口;主/sidecar 一致渲染)/`ports`(main:恰一 `sse` + 至多一 `http`,固定序,http 端口号==sse 时丢弃;sidecar:至多一个无名端口)/`env`(str→scalar dict)/`env_from`(全键携带,值可 None——条件键机制废除)/`resources`(嵌套四键 str|None)/**七类 `*_mounts`**(hostPath/ConfigMap/Secret/PVC/NFS/emptyDir/CSI,mounts.py 规范形,排序;主/sidecar 一致开放;`csi_mounts` 2026-12 新增)/`security_context`(7 键,主/sidecar 全量一致——决策 B:主容器特权面放开,安全策略归管理面)/`readiness_probe`(5 键;main 恒 http 无 timeout,sidecar 可 tcp/http 带 timeout,period 默认 5 vs 10 不拉平)。`validate_pod_containers`(fail-fast:≤8/重名/撞名撞端口/全部挂载族 mount_path 冲突)、`normalize_container(s)`(读路径防御,main 坏值回退默认)、`find_container_conflict`(纯谓词,RM 包 DeployFailed)、`main_sse_port`/`main_health_path`(派生 helper)、`normalize_pod_spec`(指纹/渲染前置:**只补缺省不改值**——未来加容器字段后旧 pod_spec_json 缓存正规化后与新算指纹相等,零伪 A 类日落)、`default_main_container`(空镜像哨兵,同旧 agent_image="")。**指纹不变式(★)**:canonical 幂等、全键填满、capabilities 排序去重、容器间 name 升序、None/[] 统一 None——“显式给默认值”与“省略键”、下发顺序重排、DB JSON 键序重排必须同指纹(基线常量冻结在 test_containers)。

**mounts.py(顶层共享模块,主容器与 sidecar 挂载共用)**:七种卷挂载(hostPath/ConfigMap/Secret/PVC/NFS/emptyDir/CSI)的规范形/校验/归一——2026-09 统一规范形起,主容器与 sidecar 一致:挂载族就是 canonical 键(`host_path_mounts`/`configmap_mounts`/`secret_mounts`/`pvc_mounts`/`nfs_mounts`/`empty_dir_mounts`/`csi_mounts`),同一套谓词。单项 schema(规范形填满默认键 + 按 `mount_path` 升序——挂载顺序无语义):
- hostPath:`{host_path(必,绝对), mount_path(必,绝对), read_only=False, host_path_type?∈7 枚举}`;
- ConfigMap(沿老 SDK ConfigMapMount):`{config_map_name(必,k8s 资源名), mount_path(必,绝对), sub_path?(相对路径,单 key 挂到文件), items?=[{key,path}](按 key 排序), read_only=True}`;
- Secret:`{secret_name(必,k8s 资源名), mount_path(必,绝对), sub_path?, items?(按 key 排序), read_only=True(恒只读)}`;
- PVC:`{claim_name(必,k8s 资源名), mount_path(必,绝对), read_only=False}`;
- NFS(与 PVC 同构,卷源 server/path 随模板级 volumes):`{server(必,≤256), path?(≤256 或 null=导出根), mount_path(必,绝对), read_only=False}`;
- emptyDir:`{volume_name(必,=模板级卷名,Pod 级去重键), mount_path(必,绝对), read_only=False}`;
- CSI:`{driver(必,≤256), volume_attributes?(键值均 str,键排序), mount_path(必,绝对), read_only=False(缺省取卷源 csi.readOnly,fuse 落定)}`。
同一容器内 `mount_path` 不得重复(全部挂载列表一起查)→ 400。指纹不变式同 sidecars(默认 None + 空归一 None + 排序);空 `csi_mounts` 在 deploy_fingerprint 投影中省略(挂载族晚于存量 Pod 上线,补缺省不得改变旧 hash)。

**container_spec.py(SM 私有纯函数层,三段式契约的翻译层;不放顶层——顶层是 SM/RM 共享区,RM 不感知容器表)**:K8s 原生 wire(camelCase:`imagePullPolicy`/`containerPort`/`mountPath`/`periodSeconds`…;业务键 `container_id` snake)→ 内部规范形(snake,DB JSON 段落的存储形态)。要点:
- `parse_container_spec(item, where, role)`:role = 引用位置(主容器/sidecar)。主容器:ports 必有 `name="sse"`(可另有一个 `http`;无名/他名 → 400)、探针恒 httpGet(`tcpSocket`/`timeoutSeconds` → 400)、缺省落定与 `Template` 默认逐项相等(period 5);sidecar:ports 至多 1 个无名端口、探针缺省 {None, /health, 5, **10**, 3}。securityContext 主/sidecar 同一白名单(决策 B):`runAsUser/runAsGroup/privileged/capabilities/seccompProfile/appArmorProfile`(type ∈ {Unconfined→true, RuntimeDefault→false},Localhost → 400)。**不可表示即拒绝**(command/args/protocol/envFrom 双 ref 等 → 400,绝不静默丢弃)。
- **卷 join(K8s spec.volumes 同构)**:模板级 `volumes`(每卷恰一源:hostPath/configMap/secret/persistentVolumeClaim/nfs/emptyDir/csi;卷名 DNS-1123 唯一)+ 容器 `volumeMounts` 按名引用;`fuse_mounts` 重建内部 fused 挂载(mounts.py 规范形,指纹承重)。源类型规则:悬挂引用/未挂载卷 → 400;`subPath` 仅 configMap/secret/emptyDir;`readOnly` 缺省按内部规范(cm/secret→**true**、hp/pvc/nfs/ed→false、csi→卷源 `csi.readOnly` 布尔,mount 级显式值覆盖)。**NFS/PVC/CSI 同构**:卷源是模板级(pod 级)卷,主容器与 sidecar 一律按名引用挂载,条数/挂载点不限(2026-09 起废除「NFS 仅主容器单挂载」的三元组特化;CSI 卷源 2026-12 新增,`csi{driver 必填, readOnly?, volumeAttributes?}`,nodePublishSecretRef 不支持——未知键 → 400)。
- 水合出口:`build_canonical`(内部规范形 + volumes join → containers.canonical 收口)×2 → `validate_pod_containers`——读路径(`_template_from_split_row`)与写路径(`template_from_split_payload`)共用 `_hydrate_containers` 单出口。**同值必同 deploy_ver**(`test_split_contract_deploy_ver_identical_to_inline`:三段式水合 vs 手构 canonical Template 逐字节相等,承重)。

**routing.py(纯函数)**:`routing_rules` 是**布尔表达式字符串**——条件 `field in|not in ('v1', 'v2')` 经 `and`/`or` 与括号任意组合;优先级 条件 > and > or;关键字大小写不敏感,字段名固定小写枚举(user_id/group_id/bot_id);值单引号串(`''` 加倍或 `\'`/`\\` 转义);空值列表 `()` → in 恒假、not_in 恒真;不支持一元 `not`;上限长度 8000、括号嵌套 32。**空 routing_rules(null/空串/纯空白)= 通配兜底**;遍历按 `(index ASC, scope_id ASC)` **first-fit**;引用模板缺失(悬挂引用)的 scope、以及 `expires_at` 已过期(墙钟判定,`null`=永不过期)的,跳过落下一个(两级 enabled 已删 2026-09,生命周期=存在性+expires_at;残留 `enabled:false` 载荷防御性视为缺席)。通配告警只计生效中的空表达式 scope。解析器 = 词法(`_TOKEN_RE`)+ 递归下降(`_Parser`:or_expr → and_expr → primary),产物为表达式树(`MatchExpression` 叶 / `AndNode` / `OrNode`),存于 `RoutingScopeDef.rule`(与原始串 `expr` 成对,后者是 wire/DB/快照载体)。`SCOPE_ID_RE = ^[0-9A-Za-z._-]{1,128}$`(禁 `:`/`*`/空白——Redis 键与 `pods:registered` 切分依赖)。

**resolve(user_id, group_id, bot_id) → (scope_id, Template)**:读单键快照 `routing:snapshot`(1 GET;进程内按原文 memo 免重复解析)→ first-fit 匹配;快照缺失/损坏 → 从 DB 重建;无匹配 → `ConfigNotFound(503)`。

**config_sync(payload)**(场景 M,全量快照式):`{containers: [...], templates: [...], scopes: [...]}` 三段式**独占**(无 `containers` 键 → 400;旧 kind/op 协议 → 400)

```
锁外校验(纯 CPU 400):kind/op 遗迹拒绝;缺 containers 键(legacy 内联载荷,
  2026-08-31 收紧后拒绝);templates/scopes 非 list;
  模板缺 main_container_id → 400;mixed(引用键与 legacy 内联容器键并存)
  → 400,防半迁移下发静默生效;
  容器段:container_id 空/>100/同批重复/未被任何模板引用/同 id 双角色(main+sidecar)
  → 400;逐项按角色 parse_container_spec(见上);
  模板段:缺 template_id/同批重复;引用不在本批 containers;sidecar 引用重复;
  volumes join(悬挂引用/未挂载卷/多源/NFS 规则);
  int 字段严格校验(畸形 "abc" → 400,不裸抛 ValueError 成 500;
  容器级端口/runAs/探针为 K8s 严格 int——数字串不再容忍);
  策略字段下界(cc/pc/ttl ≥1、min_idle ≥0、sse_port 域)——0 值是拒绝服务配置;
  pod 落位字段校验(run_as_user/group ≥0;nodeName hostname 形态 ≤253——
  坏值 Pod 永久 Pending 挂满 ready_timeout 才暴露;空串归一 None 同未设;
  snake 双形态 node_name → 400,用 K8s 拼写 nodeName)
  scope 段同前(scope_id 字符集/index 拒 bool/引用不在本批模板集/routing_rules
  表达式串语法/expires_at ISO-8601 或 null/重复;残留 `enabled:false` 视为缺席);缺通配 scope
  → 仅 WARNING 放行(响应 wildcard_present:false;通配只计生效中的空表达式)
lock:config_sync 串行化(忙→409 CONFIG_SYNC_BUSY;基线 TTL 60 + **看门狗续期**:
  周期 TTL//3 经 SessionState.refresh_lock(Lua compare-and-EXPIRE,同 unlock 守卫
  纪律)续期,持有上限 CONFIG_SYNC_MAX_HOLD_SEC=600(防失控 sync 变永久锁);锁内
  含日落判定/全量 DB 读写/逐 scope 推送,规模大可超基线——不续期则锁过期后多副本
  并发进入,GC 可能删对方刚写的容器行;token 用 uuid(秒级时间戳会同秒撞 token
  经 compare-and-del 误删他人锁);续期发现锁丢失 → ERROR 停止续期、本批跑完
  (DB 单事务收敛);unlock 失败只记日志,不把成功变 500/不吞原异常)
→ 读 DB 旧态(containers + templates(双形态水合) + scopes)
→ diff:模板 changed_ids(_diff_class 沿用)/ 引用切换 ref_switched → affected /
  路由性排除 routing_excluded(expr 变化 / 生效→失效即 expires_at 缩到已过,
  2026-09-scope-affinity-hold;enabled 已删,关=删除走扩散③)
→ 日落中间态检查(★先于写库,拒绝时零副作用;★按版本判定,**基准=当前生效
  版本**(2026-09-15 修正,原比新载荷版本——版本变更时当前代空闲 Pod 必然
  ≠ 新版被误判遗留,而它受 min_idle 底数保护永不回收 → 永久 409,cyz 实测):
  registered∖candidates 且 deploy_ver ≠ 当前生效版本的才是真日落残留;
  ver==当前版本的离集 Pod 是 idle_consider 合法中间态,落库后由扩散②软摘+
  reclaim 即刻回收;新 scope/legacy 无版本 → 放行)
→ 写 DB(**单事务全有或全无**——`_db_session()`(=handler session_factory)+
  `_upsert_row_tx/_delete_tx`(get_table Core 原语);多步独立提交的中途失败会留
  半同步 DB,重启 ensure_snapshot 把混合态固化成路由快照;顺序:先 upsert 容器
  (模板引用永不悬挂)→ upsert/delete 模板(三段式形态行)→ upsert/delete scopes
  → GC 容器(container_id ∉ 本批 → 删;空全量 ⇒ 容器行清空);红线保持:事务
  先于快照/推送,失败上抛时零 Redis 副作用)
→ rebuild_snapshot()(DB 读回 → 原子 SET;B 类立即生效由此完成;每模板一行
  生效参数 INFO `snapshot template: id= sc= pc= min_idle= session_ttl= pod_ttl=
  max_pods=`(2026-09-08 观测增强)——「配置页 vs 运行时实际生效值」对账只看
  这行,不必从 max_followers 等间接证据反推)
→ **路由性排除日落(2026-09-scope-affinity-hold,#152)**:diff 出的
  routing_excluded(expr 变化 / 生效→失效即 expires_at 缩到已过;**不含 index 重排与引用切换**——
  重排不排除命中,零打扰;引用切换走 ver 日落)逐 scope `_bump_or_warn`(gen
  bump)+ `_soft_remove_all_pods`(候选软摘,防 drain 期新会话 first-fit 落上
  老代 Pod);**时序红线:bump 先于下方 eager 预热 push**(RM update_pool_config
  凭 gen lag 戳排空纪元,反序则永远不戳)。失败 warn 不 raise——DB 已提交,
  丢 bump 的 scope 退化为软界(会话自然结束后 pod_ttl 回收)
→ eager 预热:每个**生效中** scope 推 push(sid, pool_config, deploy_subset)——必须带
  pod_spec(RM 才落 pod_spec_json/deploy_ver;autoscale 无请求预热 min_idle 的依赖);
  过期 scope 推 min_idle=0 停预热(与被删同款;enabled 已删,「关」=从载荷删除)。
  **仍在载荷里 ⇒ 不带 `retired`**(RM 侧恒写 retired=0):过期只停预热,不是退役——
  续期后无需等下一次 sync 才能冷启
→ 候选集版本收敛(声明式,非 one-shot):对**每个生效中** scope 把 deploy_ver ≠ 当前版本的
  Pod ZREM 出候选——不由 diff 驱动,写 DB 后中途失败/同载荷重试(diff==none)也每拍
  重算,旧版 Pod 不会无限期接新流量
→ 删除处理:目标集 = **RM 已知 scope(known_rm_scopes 回调)∪ DB 旧 scope** − 本批;
  **本批新删的 scope(s∈DB 旧集)先 `_bump_or_warn` 再推** push(sid,
  {**旧模板池参数, min_idle_pods:0, **retired:1**}, None)——同款日落排空(仅首删一次,
  rm_known 里的陈年旧删每拍只重推不重复 bump);RM config 键是幻影预热的真源,只看 DB
  (删行后失忆)的话一次推送失败后 min_idle=0 永远补不上。**`retired:1`**(2026-11)是
  RM 侧 reconcile 删 config + 出 scope 索引的唯一判据——否则被删 scope 的 config 永久
  留库(每拍遍历 + 每次 sync 重推),陈年旧删只增不减;排空干净后被遗忘,此后目标集
  自然收缩(known_rm_scopes 不再含它)
→ 响应 {ok, templates_synced/deleted, **containers_synced/deleted**, scopes_synced/deleted, affected_scopes, **routing_sunset(路由性排除日落集,2026-09)**, wildcard_present}
```

full 和 adx 模式设置 `AGENT_RUNTIME_AGENT_RPC_SECRET` 后，启动时在 `lock:config_sync` 下重建快照。针对持久化的官方 AgentServer 模板，生效 scope 先将池参数和部署规格推给 RM，再按当前指纹摘除旧候选；过期 scope 仅把热备下限降为 0，不标记退役。启动迁移不改 DB、不递增 generation。重复启动沿用已有排空截止时间。普通配置同步仍按 affected scope 检查排空状态，排空期间变更可能返回 409，回收完成后可重试。

幂等重放收敛(changed 空 → affected=[]);启动期 `main.start()` 调 `ensure_snapshot()` 无条件重建(消冷启动窗口);`Template.deploy_ver()` / RM `_deploy_ver()` 同一算法(`util.fingerprint` + `DEPLOY_VER_FIELDS`)——A 类过滤两端一致的前提。

**config_refresh(rawdata)**(场景 M-R,无载荷):rawdata 非空 → `InvalidParams(400)`;**与 config_sync 共用 `lock:config_sync`**(双向互斥,忙 → 409 CONFIG_SYNC_BUSY)

```
锁内逐 DB 存活 scope(幻影 scope 归扩散③ drain;模板缺失的悬挂 scope 跳过+WARNING):
  ⓪ 前置日落中间态检查:rm_facade.sunset_pending_pods(sid)——scope 注册 Pod 中
     generation ≠ 当前配置代次的(busy 排空/idle 待回收均计;判据是代次而非
     deploy_ver——refresh 不改配置值,版本判定对 refresh 日落失明),再过滤掉
     仍在 SM 候选集内的(2026-09-15:日落 ZREM 与并发 follower REGISTER 竞态
     重入集的老代 Pod 还在合法服务,等它=等会话生命周期;在集不拦与 sync 闸门
     跳过在集 Pod 一致,放行后的全量软摘除会摘它出集交 reconcile/reclaim 收敛)。
     非空 → 409 CONFIG_SYNC_BUSY,拒绝时 DB/Redis 零副作用(回收由 reclaim
     代次感知保证收敛,闸门不会永久 409;防连续 refresh 多代日落堆积蹲占
     max_pods——2026-09-11 wangchang 环境 9 分钟 4 连刷实录)
  ① bump_generation(sid)(rm_facade → HINCRBY scope:config generation;严格,失败上抛)
  ② _push_or_warn(sid, pool_config, deploy_subset)(值未变,确保 RM 缓存就绪;失败仅告警——良性)。
     **过期 scope(is_active 纯过期判定,时间感知)只日落不保温**:推
     {**pool, min_idle_pods:0} + 无 pod_spec——否则一次强制刷新就把已停池按
     模板 min_idle 重新焐热(#154 同族半死态,2026-09-drop-enabled-fields 修)
  ③ _soft_remove_all_pods(sid)(候选集全量 ZREM,不按版本过滤;严格)
→ 响应 {ok, scopes_refreshed, pods_sunset, generations}
```

- **顺序红线 bump → ZREM**:"ZREM 而未 bump"会造出"被摘却仍是当前代次 warm"的搁浅态(min_idle 底数保护 → 永久蹲占 max_pods 且不重建);bump 在前的任何中途失败都收敛于"老 Pod 暂时继续接新流量",重试即收敛。
- 不写 DB、不动路由快照;日落收敛/重建全复用既有后台任务(reclaim 代次感知回收 + autoscale 按缓存 pod_spec 重建,见 resource-manager spec)。
- `pods_sunset` 只计 SM 候选集摘除量(未入候选的 RM 暖 Pod 不计但同样被代次日落)。
- **非幂等但收敛**(每次调用 = 一轮全量日落重建,成功后勿自动重试);config_sync 的日落中间态守卫基准=**当前生效版本**、不扩展看 generation——老代 Pod 版本与当前配置相等 → 对守卫不可见 → B 类/A 类下发均不因此 409(2026-09-15 修正;原「A 类照旧 409 到排空完成」在老代 Pod 受 min_idle 底数保护时永不放行=配置面永久 409)。A 类落库后由扩散②软摘 + reclaim **在排空窗口后**回收老代 Pod(2026-09-17 优雅排空,与 refresh 统一:窗口 = 首因下发 + session_ttl,期间已绑定会话继续服务;见 features/2026-09-sunset-drain-window.md)。
- **排空窗口对闸门的时长影响(2026-09-17)**:⓪ 的等待窗从"~一拍 reconcile+reclaim"拉长到 ≤ session_ttl + tick(有界:窗口截止后 reclaim 必收 → 放行)。两闸门判据维度不同——refresh 闸门看**代次**(对 A 类排空 Pod 失明)、sync 守卫看**版本**(对 refresh 排空 Pod 失明)——各自入口在自家排空窗口内 409,异类入口可放行(R3)。运维节奏须适配:攒完编辑再刷新。
- 构造注入:`ConfigStore(..., bump_generation=rm_facade.bump_generation)`(`main._bind_modules`)。

## sweeper.py —— 老化扫描

`SessionSweeper.sweep_once()`(tick=`sweep_interval` 1s;`lock:sweep` SET NX EX 2 选主,抢不到即跳过):
- **到期 pass**:ZRANGEBYSCORE `session_expiry` → 逐个 `LUA_EVICT`(废弃 session 的唯一回收路径)。
- **空 Pod pass**(idle_consider 的**唯一触发点**):枚举 `pods:registered` → `LUA_SWEEP_IDLE_NOTIFY` 原子判定(空+未通知过+ZREM 退出候选)→ notified=True 才 **fire-and-forget** `rm_facade.idle_consider`(失败不阻塞;60s 后 idle_notified 过期自愈重发)。统一覆盖三种空 Pod 成因:到期 evict / 惰性 evict / acquire 后从未放置的孤儿。

## facade.py —— RM→SM 入口

- `notify_pod_dead(pod_id)`(场景 G):反查 `pods:{pod}:scopes` → 逐 session `LUA_EVICT`(释放额度+唤醒等待者)→ `LUA_CLEANUP_POD` 清注册;幂等。
- `reconcile_pods(view)`(场景 L):对 RM 持有的每个 (pod, scope) 查 `scope:pods` 成员资格,非成员=SM 已不用 → stale;只读、单向。

## models.py

- `Template`:template 行业务视图。派生:`max_pods = ⌈scope_concurrency/pod_concurrency⌉`(**派生值,不存储,不配置**);`deploy_subset()`=acquire 下发 RM 的 pod_spec;`deploy_ver()`=A 类指纹;`pool_config()`={min_idle_pods, max_pods, pod_ttl, pod_concurrency}(pod_concurrency 仅供 RM follower 等待室推导上限 pc-1)。A 类 pod 落位字段 `node_name`/`run_as_user`/`run_as_group`(默认 `None`:不进指纹——存量模板 deploy_ver 不因字段引入漂移;RM 渲染侧 `None`=不绑节点/不设 securityContext,走镜像默认)。`agent_env_from`(envFrom 引用,内部规范形 `[{prefix?, secret_ref|config_map_ref: {name, optional}}]`;仅三段式契约可下发,legacy 内联不接)缺省 None 被 fingerprint 滤除——引入零扰动,带值变化 = 正确 A 类日落。`__post_init__` 归一:sse_path/health_path 补前导 `/`(缺失会拼出 `http://ip:8080api/...` 非法 URL→健康 Pod 被探死循环)、sidecars/mounts 空归一 None、agent_env_from 空列表归一 None(指纹不变式)。
- scope 定义(`RoutingScopeDef`/表达式树)在 `routing.py`,不再有 ScopeConfig(快照取代 per-scope 缓存)。

## 高频踩点

- 改键名/Lua:HLD §5 键表、`state.py`、SM 详细设计三处同步。
- config_sync 全局串行锁——e2e 脚本播种配置必须串行,并发即 409。
- scope_id 禁 `:`(Redis 键与 `pods:registered` 的 `{scope}:{pod}` 切分依赖)——入口 `SCOPE_ID_RE` 强校验,新增拼键代码时勿破坏该前提。
- config_sync 的 RM 推送**必须带 pod_spec**(eager 预热依赖 pod_spec_json;不带则 autoscale `skip_no_spec`,无请求 scope 永远不预热)。
