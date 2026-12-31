---
id: resource-manager
title: "resource_manager(RM)规格"
type: S
author: wangmingqi
author_email: "wangmingqi@huawei.com"
modules:
  - applications/agent_runtime/resource_manager
files:
  - applications/agent_runtime/src/agent_runtime/resource_manager
created: 2026-08-24
author_note: "作者取自本文件在仓库中的首次提交（2026-08-24 18:01）；此后多位贡献者参与修订"
---

# resource_manager(RM)规格

> Pod 池管理:acquire(扩容决策)、后台任务(autoscale/reclaim/watch/reconcile)、K8s 适配。
> **无 App/端口/prefix**,纯进程内 Facade + 后台任务。**不读 SM 的容量键**(per-Pod 容量闸门在 SM 侧)。
> Lua 全文:`lua_scripts.py` 与 `../../designs/archive/resource-manager-design.md` 双份,改时同步。

## OCP Lite 动态 Pod 身份

在管理员已批准 Lite 且目标 sidecar 通过镜像、命名空间和安全字段校验后，Runtime 固定使用 `jiuwenbox-lite-sa`，禁止自动挂载 API 令牌。由准入流程继承该 SA 的镜像拉取凭据，模板不能自行选择账号。无受管 sidecar 时保持原有身份行为。

## 文件一览

| 文件 | 职责 |
|---|---|
| `facade.py` | `ResourceManagerFacade`(SM→RM 进程内入口,薄封装) |
| `orchestrator.py` | acquire(取暖/选主 deploy/follower 等待室)+ idle_consider + update_pool_config + cleanup + 幂等缓存 |
| `state.py` | RM Redis 键 schema 唯一出口(`RMKeys`/`ResourceState`) |
| `lua_scripts.py` | 7 个 Lua 全文 |
| `k8s.py` | `K8sPodClient` 接口 + `RealK8sPodClient`(kubernetes_asyncio)+ `FakeK8sPodClient` |
| `adx_client/` | `AdxPodClient`(ADX Environment 实现,`deploy_mode=adx`;契约见 [adx-provider](adx-provider.md)) |
| `sweeper.py` | 四个后台任务(各自带选主锁) |
| `models.py` | `PodInfo`/`PodDeployInfo`/判死枚举/label 常量 |

## facade.py —— SM→RM 契约

| 方法 | 返回/异常 |
|---|---|
| `acquire(scope_id, pod_spec, pool_config, request_id)` | `{pod_id, pod_sse_url}`;失败抛 `MaxPodsReached`/`DeployFailed`(SM 映射 503 NO_POD_AVAILABLE) |
| `idle_consider(pod_id, scope_id)` | `{transitioned_to_idle}`,幂等 |
| `update_pool_config(scope_id, pool_config, pod_spec?)` | `{updated}`(config_sync/refresh push 触发;mapping **永不含 generation**;含 session_ttl;**含 `retired`**=1 当且仅当载荷里 `pool_config.retired` 为真[扩散③ 被删 scope],其余下发恒写 0——复活即清,2026-11;检出落后 Pod 时戳记排空纪元 `scope:drain_until`,2026-09-17) |
| `bump_generation(scope_id)` | `generation: int`(代次日落:HINCRBY 原子自增,唯一写点;调用方=config_refresh 全量 + config_sync 路由性排除变更[2026-09-scope-affinity-hold]) |
| `sunset_pending_pods(scope_id)` | `list[str]`(config_refresh 前置闸门:scope 注册 Pod 中 `generation ≠ 当前配置代次` 者,忙排空/idle 待回收均计;非空 → SM 侧 409 CONFIG_SYNC_BUSY,见 session-manager spec ⓪ 步) |
| `cleanup(namespace?, label_selector?)` | `cleaned: int`(运维批删) |
| `known_scope_ids()` | RM 已知 scope 枚举(**SMEMBERS `resource:scopes:all` 索引集合,一次往返,与库大小无关**,2026-11-scope-index-no-scan;config_sync 的被删 scope drain 收敛用——RM config 键是幻影预热的真源)。**禁止退化为 SCAN**:`SCAN MATCH` 的代价 ∝ 整库键数而非命中数,公用 Redis(现网 DBSIZE=113 万)实测单次 390s;回填/诊断路径 `scan_scope_ids()` 仍保留 scan_iter 纪律(cluster 游标是 `{节点: 游标}` dict,须逐节点标量续扫,手写回传 dict 即 DataError,issue #4581) |
| `register_pods(scope_id, pods)` | routing 模式专用(2026-10-routing-deploy-mode):声明+逐个 HTTP 探测,通过即 REGISTER(external=1) 入 idle 池;失败转 pending 由 adopt 收养;full 模式 400 VALIDATION |
| `deregister_pods(scope_id, pods)` | routing 模式:驱逐会话 + HDEL declared + PURGE(绝不物理删);幂等 |
| `declared_pods(scope_id)` | 该 scope 声明的外部 Pod 名(SM `_soft_remove_stale_pods` 豁免查询;full 模式恒空) |
| `drop_declared(scope_id)` | 清声明表(config_store scope 删除路径;外部 Pod 失去版本豁免→回归既有 gen-lag 日落) |

## orchestrator.py —— acquire 决策树

```
幂等缓存(request_id,键 {resource_manager}:idem:{rid},TTL 60,命中续期;
  ★存活校验:缓存 Pod 已被 PURGE(watch/reclaim 判死)→ 弃缓存清键走全新
  acquire——回放死 Pod 会在 SM 侧复活注册并持续喂死地址给重试客户端)
→ 首见 scope:缓存池参数 + pod_spec_json 到 resource:scope:{sid}:config
→ 循环 { LUA_ACQUIRE → (action, pod_id, sse_url):
     reuse        → 直接返回(deploy_ver+generation 过滤后的暖 Pod,已弹出 idle 池)
     max_reached  → 清占位 → MaxPodsReached
     no_config    → 退避 0.2s 重跑;有界(NO_CONFIG_MAX_LOOPS=5,超限 DeployFailed
                    ——config 被并发删/残缺的真异常态不得热自旋挂死)
     need_deploy  → [routing 模式:清占位 → MaxPodsReached(外部供给池耗尽,永不 deploy)]
                    抢 lock:rm:deploy:{scope}(TTL 360,盖住 ready_timeout 300+余量):
                    赢家 → _deploy_and_register(idle_flag=False)
                    输家 → 清占位 → _follow_leader(follower 等待室) }
```

`_deploy_and_register`:`k8s.deploy(pod_spec)`(create+wait Ready)→ 拼 `pod_sse_url = http://{pod_ip}:{sse_port}{sse_path}`(sse_port 优先取 `PodDeployInfo.published_port`(subprocess 模式动态分配的实际 SSE 口,2026-11;K8s 模式恒 0)回退 `main_container` 声明口,health_path 取自 `main_container`(经 `normalize_pod_spec` 正规化 + `containers.main_sse_port/main_health_path` 单源读取)→ `LUA_REGISTER`(带 sse_port/health_path,Pod 烘焙自己的探测契约)。**deploy 与 REGISTER 都在 `except BaseException` 保护内**(红线:占位清理含取消路径;REGISTER 步失败不清占位一样虚占 max_pods);孤儿兜底删除**两级推导**——异常携带 pod_id/namespace(k8s.deploy 契约)优先,**否则用已到手的 `info`**(REGISTER 步的 Redis 异常/取消不带该属性,但物理 Pod 已建 Ready,不删就成 pods:all 之外的孤儿)。

`_follow_leader`(M8,deploy 锁输家的等待室):
- 准入走 `LUA_DEPLOY_FOLLOWER_GATE` 原子闸门,上限 `pod_concurrency - 1`(leader 会话之外新 Pod 恰剩这些槽);overflow 严格快失败 `PodsStartingUp`(冷启动中,非 max_pods 封顶;2026-09-21 前误挂 MaxPodsReached,客户端文案误导排障)。
- 等待有界:`ready_timeout + 10s` 余量;轮询 `resource:scope:{sid}:pods` 出现新 Pod 且 pod:info 有 sse_url → `LUA_POP_IDLE` 忙记账(SREM idle + DEL idle_since,与 reuse 分支对齐;幂等)→ **直接复用返回**(与 reuse 分支同构,SM 侧重跑仲裁即可)。不摘则 autoscale(leader=补位路径,idle_flag=True 注册)的热备被接管后仍占 warm 底数 → 恒 skip_warm 不补位,池卡 1 忙 Pod(2026-09-17 wangchang follower_reuse 泄漏实录)。
- leader 失败判定:deploy 锁空闲且无新 Pod → `DeployFailed`(**follower 不接管**——同镜像同环境大概率也失败);deadline 到 → `PodsStartingUp`(同冷启动语义)。
- 等待期进度行:每 `FOLLOWER_PROGRESS_LOG_SEC`(5s)一条 INFO `follower still waiting: scope= follower= waited_s=`——ready_timeout 最长 300s,INFO 下不留日志空白(部署风暴期的观测窗口);复用成功另有一条 INFO `acquire follower reuses leader pod`。
- 错误路径双清:占位 + follower 成员都进 finally;崩溃遗留由闸门 `ZREMRANGEBYSCORE(deadline)` 兜底。

`idle_consider`:`LUA_RELEASE` 转 idle 暖池(起 pod_ttl 计时)+ pod:info.phase=idle;幂等。
`update_pool_config`:HSET 覆盖池参数(含 `session_ttl`,排空 deadline 计算用);A 类变更附带 pod_spec 时同时刷 deploy_ver/pod_spec_json(autoscale 补位用新 deploy 字段);**mapping 永不含 generation——代次只经 `bump_generation` 单调递增,推送永不重置**。**日落排空纪元戳记(2026-09-17)**:推送后注册表存在版本(A 类)或代次(refresh / config_sync 路由性排除已先 bump)落后的 Pod 且纪元未活跃 → SET `scope:drain_until = now + session_ttl`(EX 同值 + DRAIN_SLACK_S=60 崩溃兜底);期间容量上限 +SURGE_MARGIN(见 LUA_ACQUIRE/autoscale),reclaim 对 stale 延后到截止后回收。**首因下发定窗**:纪元已活跃则不重戳(B 类纯池参数下发不延长);排空中的 refresh 本就被闸门 409 拦住(候选集内老代 Pod 放行的竞态形态除外,见 R8)。
`bump_generation`:HINCRBY `scope:config.generation`;现有 Pod 代次全部落后 → LUA_ACQUIRE 过滤 / `_current_version_idle` 判 stale / autoscale 重建(场景 M-R,SM 的 config_refresh 触发)。"当前版本"判定 = **deploy_ver 相等 ∧ generation 相等**;两侧同缺(空串)视为一致——从未刷新过的 scope 零行为变化。
官方 AgentServer 的 RPC 摘要 Secret 引用参与部署指纹。首次 acquire 和 update_pool_config 都把渲染时使用的摘要引用写入 `pod_spec_json`，替换旧明文引用。滚动升级时，共享该缓存的旧副本也能按新版本规格补热备。缓存不含 Token 或摘要值。

**routing 供给模式方法(2026-10-routing-deploy-mode)**:`_external_contract(scope_id)` 从 scope:config 的 pod_spec_json 推导探测/编址契约(main_sse_port/main_health_path/sse_path/namespace/deploy_ver;scope 无模板 400);`_adopt_one` 单 Pod 收养内核(HTTP 探测通过→REGISTER external=1 入 idle);`register_pods` 先 HSET declared 再逐个探测(通过入池/失败 pending;已注册跳过防 idle 重放;同名覆盖声明);`deregister_pods` HDEL declared→PURGE→notify_pod_dead(驱逐会话,绝不物理删;幂等);`adopt_declared(scope_id)` 收养一拍(reconcile 调用,declared ∖ 已注册→探测→注册)。探测=直连 host 的 HTTP GET(probe_pod_health 纯 HTTP 路径,零 K8s 权限);host 兼任 pod_ip 语义烘焙进 info。
`cleanup`:K8s list+delete,**不操作 Redis 编排态**(routing 模式入口即 400 拒绝——Pod 是客户资产且 SA 无权限)(被删 Pod 由 watch/reconcile 兜底发现);ns 404 容忍为 cleaned=0,**403 保持 fail-fast**(静默清零会掩盖部署配错);逐 Pod 一条 INFO `cleanup deleted pod: pod= namespace=`(批删中途中断时可见删到哪;k8s.delete 自身明细在 DEBUG)+ 结尾 WARNING 聚合。

## state.py —— RM 键表(`RMKeys`,前缀 `{resource_manager}:`,业务键再带 `resource:` 段)

| 键 | 类型 | 语义 |
|---|---|---|
| `resource:scope:{sid}:pods` | ZSET | 该 scope 全部 Pod(in_use ∪ idle);**ZCARD+deploying SCARD 参与 max_pods 判定** |
| `resource:scope:{sid}:idle` | SET | idle 暖池;acquire 从此取暖 Pod |
| `resource:scope:{sid}:config` | HASH | min_idle_pods/max_pods/pod_ttl/**session_ttl**(排空窗口用,2026-09-17)/pod_concurrency/deploy_ver/pod_spec_json/**generation**(config_refresh 的代次日落标记,**唯一写点 = HINCRBY**,config_sync 推送永不重置)。**config_sync 对每个存活 scope 主动写入/刷新(带 pod_spec)——无请求 scope 的 min_idle 预热依赖它**;首 acquire 兜底写入;被删 scope 推 min_idle=0 停预热自然排空 + **`retired`=1**(退役标记,reconcile 排空后据此删键,2026-11;**判据不得用 min_idle==0 代替**——按需供给的生效 scope 合法地 min_idle=0 且静息零 Pod,误删其 config 会让下次 route 的 acquire 拿 no_config 冷启失败)。**本键原先无任何删除点**(无 TTL),被删 scope 永久留库:每拍遍历 + 每次 sync 重推 |
| `resource:scope:{sid}:deploying` | ZSET | deploy 占位 token→deadline 秒级 score(计入 max_pods,防并发超配;闸门/autoscale 按 deadline 原子清崩溃遗留——硬崩后进程内清理不存在,占位不得永久虚占容量) |
| `resource:scope:{sid}:deploy_followers` | ZSET | follower 等待室(request_id→deadline 秒级 score;闸门按 deadline 原子清过期) |
| `resource:scope:{sid}:drain_until` | STR | 日落排空截止时间戳(秒);存在 ⟺ 排空纪元活跃 → 容量上限 +SURGE_MARGIN / stale 回收延后到截止。写点=update_pool_config(首因下发,不重戳);正常终止=reclaim 收完落后 Pod 主动 DEL;EX=window+60s 为崩溃兜底(2026-09-17) |
| `resource:pod:{pod}:info` | HASH | scope_id/pod_sse_url/pod_ip/namespace/phase/created_ts/deploy_ver/**sse_port/health_path**(Pod 自己烘焙的探测契约;A 类变更后 scope 当前配置已换代,watch 探测必须用 Pod 自己的参数,否则存量老 Pod 被探错路径误杀)/**generation**(注册时刻代次烙印,REGISTER 服务端读 scope:config——与 bump 原子排队,deploy 中途刷新不误伤晚注册的新 Pod) |/**external**(=1 ⟺ 外部预建 Pod,routing 模式;purge 跳过物理删/watch 跳 K8s 相位检查)
| `resource:pod:{pod}:idle_since` | STR | idle 起始(reclaim 计时);存在 ⟺ 在 idle 池 |
| `resource:pod:{pod}:health_fails` | STR | 健康探测连续失败次数(场景 N) |
| `resource:scope:{sid}:declared` | HASH | **routing 模式外部 Pod 声明表**(pod 名→JSON{host,declared_ts};2026-10-routing-deploy-mode)。**成员资格 = 版本/代次豁免唯一判据**(LUA_ACQUIRE 复用过滤/reclaim/has_lagged_pods/sunset_pending_pods/SM 软摘除五点共用):scope 删除 DEL 本键→外部 Pod 失去豁免→回归既有日落回收。写点=register_pods(先声明后注册,崩溃由 adopt 自愈)/deregister/drop_declared;枚举读 `resource:scopes:declared` 索引集合(同 known_scope_ids,2026-11) |
| `resource:pods:all` | SET | 全部 pod_id(watch/reconcile 枚举) |
| `resource:scopes:all` | SET | **全部已知 scope_id —— `known_scope_ids()` 的唯一常态枚举源**(2026-11-scope-index-no-scan)。写点 = `save_scope_config`/`bump_generation`(与 config 哈希同槽单事务 SADD),删点 = `forget_scope`(reconcile 空壳回收);漂移由 config_sync 每次对全部存量 scope 重新 SADD 自愈,存量库由启动期 `reindex_scopes()` 一次性回填 |
| `resource:scopes:declared` | SET | 有外部声明表的 scope_id(`declared_scope_ids()` 枚举源,同上;add/remove/drop_declared 维护) |
| `resource:scopes:reindexed` | STR | 索引回填完成标记(无 TTL;一个 Redis 只付一次全库 SCAN) |
| `resource:scopes:reindex_lease` | STR(NX EX 1800) | 回填互斥租约(多副本同启只有一个扫库;崩溃不留完成标记 → 租约过期后重试) |
| `lock:rm:deploy:{sid}` | STR(NX EX 360) | per-scope deploy 选主串行 |
| `lock:rm:autoscale\|reclaim\|watch\|reconcile` | STR(NX EX) | 后台任务 tick 级选主。**TTL 必须 ≥ 对应单拍上限**(=`TICK_TIMEOUTS`+10s,与 sweeper 的 `*_TICK_TIMEOUT` 同源派生,2026-11):autoscale 380 / reclaim 70 / watch 310 / reconcile 310。改前 autoscale、reclaim 写死 2s 而实跑 60~185s → 锁早过期,另一副本可并发进同一拍(reclaim 侧无 lock_deploy 兜底)。代价仅为「进程被 SIGKILL 后该 job 最多停一个 TTL」 |
| `idem:{request_id}` | STR | acquire 结果幂等缓存(TTL 60) |

计数全部派生自 SCARD/ZCARD,无独立计数器。

`eval()` 统一出口带异常留痕(同 SM:空表异常 WARNING、>200ms 慢 eval WARNING、常规 DEBUG)。**诊断只读方法**:`health_fails(pod_id)`(/visualization/scope 用)。

## lua_scripts.py —— 7 个 Lua

| 脚本 | 一句话职责 |
|---|---|
| `LUA_ACQUIRE` | 取暖 Pod 复用(**跳过 deploy_ver 或 generation 不匹配**——A 类变更后老版本、config_refresh 后老代次暖 Pod 不外发,由 reclaim 版本/代次感知回收;**declared 成员豁免过滤**:HEXISTS scope:declared 命中即跳过比对,routing 模式外部 Pod 版本无关,2026-10-routing-deploy-mode)→ 无匹配判容量(ZCARD pods + ZCARD deploying;**排空纪元活跃(EXISTS scope:drain_until)→ 上限 +SURGE_MARGIN=1**,2026-09-17 优雅排空)→ 占位 ZADD deploying(score=deadline,先清过期) → need_deploy |
| `LUA_PLACEHOLDER` | autoscale 专用占位(判容量 + ZADD,**不碰 idle 池**——补位不该消耗暖 Pod;同款 deadline 自清;同款排空 surge +1) |
| `LUA_REGISTER` | deploy 成功登记:pod:info(含 sse_port/health_path + **generation 服务端烙印**——读注册时刻 scope:config 当前代次)/ scope:pods / pods:all 同写,清占位;idle_flag=1(热备)入 idle 池;external=1 时 info 落 external 标记(routing 模式注册,token 传空串 ZREM 为 no-op) |
| `LUA_RELEASE` | idle_consider:转 idle 暖池,**仅首次转入(SADD=1)起 pod_ttl 计时**;周期重放(reconcile stale/idle_consider 去重重发)不刷新计时——否则空闲 Pod 永不回收;acquire 弹出后再转 idle 重新计时;**已 PURGE 的 Pod(info 已清)no-op**(防 TOCTOU 幽灵成员) |
| `LUA_POP_IDLE` | 忙占用摘出 idle 暖池(SREM idle + DEL idle_since;幂等,非 idle 成员/请求驱动 leader 的 idle_flag=False 注册均 no-op)——`_follow_leader` follower 接管 leader 热备 Pod 的忙记账,与 LUA_ACQUIRE reuse 分支对齐(2026-09-17 修复) |
| `LUA_PURGE` | Pod 死亡/reclaim 后清全部 RM key(返回其 scope_id;幂等) |
| `LUA_DEPLOY_FOLLOWER_GATE` | follower 等待室原子准入:先 `ZREMRANGEBYSCORE` 清过期 → ZADD 先行 → ZCARD 超限自退(纪律同 LUA_WAITER_GATE,禁止先查后加) |

约定同 SM:不传 KEYS,`ARGV[1]`=前缀,返回扁平字符串数组。

## no_lua.py —— 7 个 Lua 的无 Lua 等价实现(2026-10-redis-no-lua-compat)

`AGENT_RUNTIME_REDIS_LUA=off` 时 `ResourceState.eval` 分派到 `ResourceNoLua`(同参数、同扁平返回规约)。逐脚本 WATCH 集与语义偏差见 `designs/archive/resource-manager-design.md` 无 Lua 模式映射表;实现纪律同 SM 侧(HLEN/GET 判活、两段 WATCH、全抖动退避)。RM 特有:acquire 的过期占位清理(ZREMRANGEBYSCORE)为 WATCH 前独立命令,清理与复读之间新过期使 total 偏保守(下拍自愈,安全向);release 的「EXEC(SADD) 响应==1 才独立 SET idle_since」保留幂等,**唯一新增崩溃窗口**(SADD 与 SET 之间进程死 → idle 成员无计时)由 `reconcile_once` 步 0 的 idle_since 补计时检测项自愈(`set_idle_since_if_absent`,SET NX 不刷新既有计时)。

## k8s.py —— K8s 适配层

`K8sPodClient` 抽象(Real/Fake 同签名):`start/close/deploy/delete/get_pod/list_pods/probe_health`。

**RealK8sPodClient**(kubernetes_asyncio):
- `start()`:先 `load_incluster_config()`(**同步函数,不可 await**——await 会 TypeError→in-cluster 必挂,M7 修复),ConfigException 再 `await load_kubeconfig()`;整段持 `asyncio.Lock` + 锁内双检 `_core is not None`——并发冷启动只建一个 ApiClient(无锁时其一泄漏连接/fd)。
- **单次调用超时(2026-09 健壮性加固)**:create/read/list/delete 一律传 `_request_timeout`(常量 `CREATE_TIMEOUT=30`/`READ_TIMEOUT=10`/`LIST_TIMEOUT=15`/`DELETE_TIMEOUT=60`)——kubernetes_asyncio 不传时 aiohttp ClientTimeout 全 None(连库默认都覆盖),API server/网络挂起会无限悬挂并逐级拖死 deploy 与上层 route。超时异常走既有 except 链归一 DeployFailed(契约不变)。
- **生命周期并发(同批加固)**:`close()` 锁内只做引用摘除(快照+置空+复位 `_loaded`),网络收尾 `api_client.close()` 放锁外(持锁等网络会饿死 start);在飞调用持旧引用,各调用点(`deploy/get_pod/list_pods/delete/_read`)在 start 后快照 `self._core`,None 即 `DeployFailed("k8s client closed")`(不裸抛 AttributeError);close 后的惰性调用(`_loaded=False`)经 `start()` 自愈重建。
- `deploy(pod_spec)`:pod_id = `{pod_name}-{随机10}-{随机5}`(**K8s 随机 Pod 名,严禁业务 id 当实例 id——历史死锁根因**);409 名字冲突重命名重试至多 3 次;`_wait_ready` 轮询至 Ready+有 podIP(每 30s 一条 INFO 进度行,终态/超时 WARNING 带 waited_s),终态(Failed/Succeeded)/消失/超时 → DeployFailed;**create 之后的任何失败/取消先 best-effort 删除该 Pod 再抛,DeployFailed 携带 pod_id/namespace 属性供上层兜底**(契约:失败路径不留孤儿物理 Pod——未 REGISTER 的 Pod 不在 pods:all,watch/reconcile 只做 Redis→K8s 单向对账,孤儿无人认领);`get_pod`/`list_pods`/`delete` 带 DEBUG 耗时;`probe_health` 异常原因 DEBUG 留痕(调用方 sweeper 同节奏 WARNING)。
- **namespace 解析(2026-09 跟随自身 ns)**:`deploy`/`_build_pod_body` 取 `pod_spec.get("namespace") or self.default_namespace`——模板显式 ns 优先,**空串 = 继承语义**落 `default_namespace`(= `config.own_namespace()`:`POD_NAMESPACE` env > SA namespace 文件 > `"default"`,Real/Fake 同款)。Pod 记录存的 namespace 是**解析后**值(register_pod),回收/删除跨 ns 无歧义。不带 ns 的 `cleanup` 兜底同链——集群内默认目标从 `"default"` 变为 runtime 自身 ns,"空目标必须无匹配 label_selector"红线继续适用。
- `_build_pod_body`(2026-09 统一规范形):入口 `normalize_pod_spec`(补缺省键)→ shape 探测(缺 `main_container` = 旧扁平缓存 → **DeployFailed**,防渲染空镜像 Pod)→ `find_container_conflict` fail-fast(撞容器名/撞端口,防 agent 经 127.0.0.1 连错进程)→ **单一 `_build_container(c, cont, role, idx, pvc_seen, nfs_seen)` 渲染主/sidecar**,role 分支仅两处:ports 有名(sse/http)vs 无名声明、探针恒 httpGet 打 sse 端口无 timeout vs 可选 tcp/http 带 timeout。securityContext/command/args/挂载四族/env/envFrom/resources 主/sidecar 一致渲染(决策 B:securityContext 全量,apparmor 走 Pod annotation;全默认 → None 走镜像默认;command/args 缺省走镜像 ENTRYPOINT/CMD)。label `{jiuwenclaw-component: agentserver, app: pod_id}`;资源 requests/limits;**容器 env 注入**(真 AgentServer 需 `AGENT_HTTP_ENABLED/HOST/PORT` 开 HTTP 入口);**envFrom 引用 → `envFrom`(`_render_env_from`:secretRef/configMapRef/prefix/optional 逐字段透传;缺省 None 不设;脏缓存坏项跳过;值不落模板/快照,只传引用名——密钥不再明文)**;restart_policy=Always。`probe_health`(场景 N)与 readiness 同源取主容器探针 path(sweeper 从 scope:config 的 pod_spec_json 读,legacy 形回退旧扁平键)。
- **多容器(pod_spec.sidecars,canonical 见 containers.py)**:`normalize_pod_spec` 兜底(pod_spec 可能来自 Redis 缓存脏数据,坏项静默丢弃);sidecar 经同一 `_build_container` 渲染(端口纯声明性**无名**、独立 resources、security_context(privileged/caps/seccomp/run_as)、apparmor unconfined 落 **Pod annotation**、tcp/http readiness 探针);`containers=[主容器, *sidecars]`,无 sidecars 时 annotations=None、单容器——**与历史逐字节一致**。sidecar readiness 参与 Pod Ready → `_wait_ready` 天然等 sidecar 就绪(慢启动 sidecar 需调大模板 ready_timeout)。
- **卷挂载渲染(`mounts.py` 规范形,主容器与 sidecar 共用 `_render_volume_mounts`)**:hostPath/ConfigMap/Secret/PVC/NFS/emptyDir/CSI 七种(挂载族在 canonical `*_mounts` 键,主/sidecar 一致);卷名 `_scoped_volume_name(prefix, 容器名净化, 容器idx, 挂载idx)`,前缀 `hp-`/`cm-`/`pvc-`/`nfs-`/`csi-`,≤63 防撞;**PVC 同 claim 跨容器去重**(`pvc_seen` 登记簿)、**NFS 同共享(server+path)跨容器去重**(`nfs_seen` 同款)与 **CSI 同 (driver, volumeAttributes) 跨容器去重**(`csi_seen` 同款)——同源只建**一个**共享卷(卷名取首现容器,主容器先渲染),后继容器的 volumeMount 复用该卷名(防 kubelet 挂第二个同源卷死锁/超时);卷级 `read_only` 取首现值(kubelet 语义:卷源 ro 压 mount 级 rw;CSI 卷渲染 `V1CSIVolumeSource`,read_only/volumeAttributes 逐字段透传——SPIRE workload API 套接字卷 main+sidecar 共挂同一卷);ConfigMap 支持 `sub_path` 与 `items`(V1KeyToPath);RM 入口 `normalize_mounts` 兜底脏缓存;无挂载时零增量(与历史一致)。
- `_build_pod_body` **pod 落位字段**:模板 `node_name` → `V1PodSpec.node_name`(绕调度器点名绑节点,`None`/空串不设);`run_as_user`/`run_as_group` → 主容器 `securityContext.runAsUser/runAsGroup`(canonical security_context,给了才设);模板级 `fs_group`(wire `fsGroup`)→ `V1PodSecurityContext.fsGroup`(kubelet 卷属主修正——NFS 卷属主问题的官方修法;None 不设)。
- `normalize_phase`:deletion→Terminating;容器 waiting reason(ImagePullBackOff/CrashLoopBackOff/…)优先于 phase。

**FakeK8sPodClient**(local/单测):deploy 立即 Ready;可编程 `unready_pods`/`dead_pods`/`unhealthy_pods`/`deploy_failures`(create 前失败,无物理残留)/`fail_after_create`(create 成功但永不 Ready——Pod 留在集群、DeployFailed 携带 pod_id,考验上层兜底删除)/`delete_failures`(连续 delete 失败,非 404 形态——考验 PURGE 的 delete 门槛)模拟异常分支;`deployed_specs` 录制每次 deploy 收到的 pod_spec(断言 pod_spec 端到端透传,如 sidecars)。

`probe_health(pod_ip, sse_port, health_path="/health", *, timeout=HEALTH_PROBE_TIMEOUT)`:`GET http://{pod_ip}:{sse_port}{health_path}`,默认 3s 超时(env `AGENT_RUNTIME_HEALTH_PROBE_TIMEOUT` 经 `RealK8sPodClient(health_probe_timeout=...)` 构造注入,2026-10 起可配;AgentServer 慢启动/高负载被误杀半死时调大,判死时延≈`HEALTH_FAIL_THRESHOLD(2)×watch_interval`),非 200/异常即不健康(K8sPodClient 基类默认实现,Real/Fake 共用;调用方 sweeper 按 Pod 自己的 info 参数传,回退 scope 当前配置)。

## adx_client/ —— ADX Environment 适配层

`AdxPodClient` 实现 `K8sPodClient` 契约(`start/close/deploy/delete/get_pod/list_pods/probe_pod_health`),
契约细则(配置、模板转换拒绝面、卷映射 ensure/冲突拒绝、创建身份/归属/重试、
状态映射、探活分类、delete 幂等且保留卷、`list_pods` 显式拒绝)见
[adx-provider.md](adx-provider.md)。要点:`pod_id` = Environment ID,
`pod_sse_url` = `https://{ingress}/{env_id}/{sse_port}{sse_path}`,
`pod_ip` = Ingress 主机名;仅 `newlyCreated is true` 且请求/环境归属确认才交付入池,
否则抛不带可删 ID 的 `DeployFailed` 并记录 `uncertain_creates`。

## models.py

- `DEAD_POD_STATUSES`:Terminating/Failed/CrashLoopBackOff/ImagePullBackOff/ErrImagePull/InvalidImageName。**Pending 不判死**(deploy 靠 ready_timeout 兜)。
- `POD_LABEL_SELECTOR = "jiuwenclaw-component=agentserver"`(cleanup 默认 selector)。
- `PodDeployInfo`(deploy 产物物理信息;末尾 `pod_sse_url`/`newly_created`/`health_path` 供 ADX Provider 使用,空串/False 回退旧行为)/`PodInfo`(get/list 状态视图:归一化 phase+ready+reason)。

## sweeper.py —— 四个后台任务

均 per-scope 操作、不读 SM Redis key、各自带 tick 级选主锁(调度由 main 注入)。**逐项异常隔离(2026-09 健壮性加固)**:autoscale/reclaim 的 per-scope 循环、watch/reconcile 的 per-Pod 循环各自 try/except(记日志 + failed/scope_error 计数,下拍重试)——`known_scope_ids`/`all_pod_ids` 均为 sorted 确定序,单点异常上抛会使排序靠后的 scope/Pod 永远得不到处理(半死 Pod 探测盲区);`sm_facade.reconcile_pods` 整体失败本拍跳过。CancelledError 不在隔离范围(停机语义)。

**评估事件埋点(2026-09)**:`ResourceSweeper`/`ResourceOrchestrator` 构造器 keyword-only `event_sink=None`/`telemetry=None`(main 注入 EvaluationState.bump_event / ScopeTelemetryBuffer)。状态变迁事件直写 `{agent_runtime:eval}:ct:scope:{sid}`:`ev_autoscale_deployed`/`ev_autoscale_deploy_error`(autoscale 两返回点)、`ev_reclaimed`(_reclaim_pod)、`ev_pod_dead`(watch 判死/半死探测/reconcile 孤儿三处调用点,**不在 _purge_and_notify 内发**——reclaim 也走它,防重复计数);skip_* 不写。acquire 的 per-request outcome(reuse/deployed/follower_reuse/max_reached/error)走内存缓冲(高频)。埋点 try/except 包裹绝不反噬业务;RM 不感知 eval 键名(对齐 ConfigStore(push_pool_config=…) 回调注入先例)。RM 自身键表**无变化**。

| 任务 | 周期/锁 | 逻辑 |
|---|---|---|
| `autoscale_once`(场景 H) | 1s / lock:rm:autoscale | **routing 模式整拍跳过(无创建权,min_idle 语义不存在)**;full 模式:先 `reap_expired_deploying`(崩溃遗留占位自愈)再遍历 `known_scope_ids()`(读 scope 索引集合,2026-11):**当前版本+代次** idle < min_idle_pods(`_current_version_idle`:deploy_ver ∧ generation 均与 scope:config 一致——A 类变更后旧版、config_refresh 后老代次 idle Pod 永不可能被复用,不能拿来满足 min_idle,否则暖池被旧版钉死)且 pods+deploying < 容量上限(max_pods;**排空纪元活跃 +SURGE_MARGIN=1**,与 Lua 闸门同步,2026-09-17)→ `LUA_PLACEHOLDER` 占位 → 抢 deploy 锁 → `_deploy_and_register(idle_flag=True)` 热备入池;pod_spec 取 scope:config 缓存(A 类变更后为新值;刷新后同值仅换代)。**config_sync 会主动写每个存活 scope 的 config(带 pod_spec)→ 从未被请求过的 scope 也会被预热(eager,下发即预备热备)** |
| `reclaim_once`(场景 K) | 1s / lock:rm:reclaim | excess = 旧版本/老代次 idle Pod(**恒为 excess**——acquire want_ver+generation 过滤后永不可复用,若受底数保护则暖池钉死旧版+蹲占 max_pods)+ 当前版本代次 idle 超出 min_idle 的部分(按转 idle 先后);**两级回收(2026-09-17 优雅排空,取代 2026-09-15 免老化即刻)**:stale(旧版本/老代次)在**排空窗口截止后回收**——`scope:drain_until` 存在且 `now < 截止` 则跳过(窗口 = 首因下发 + session_ttl;期间已绑定会话继续服务:route 亲和/touch 只查 pod:info 不查候选集);**键缺失(过期/残局)兜底立即回收**,闸门收敛保证不破坏;当前版本超额仍须 `aged ≥ pod_ttl`(抗复用抖动,真镜像冷启动 p50≈12s)→ `_purge_and_notify`(K8s delete → LUA_PURGE → notify_pod_dead);底数只保护当前版本代次最早入 idle 的 min_idle 个(保底热备)。**排空收尾**:本拍收过 stale 且注册表已无落后 Pod(`has_lagged_pods`)→ DEL drain_until 精确终止 surge。**scope 被删除/禁用/失权时 config_sync 先 bump 再推 min_idle=0(2026-09-scope-affinity-hold)→ 其 Pod 走同款日落排空:存量会话窗口内继续原 Pod,过窗回收后 rebind 落新规则;窗口内会话停止活跃即回收(与 refresh 日落同语义)** |
| `watch_once`(场景 J/N) | 10s / lock:rm:watch(TTL 310) | 遍历 pods:all:**external Pod(info.external=1)跳过 get_pod 相位检查,routing 模式 HTTP 探测是唯一存活信号**;其余:get_pod 为 None 或 phase∈DEAD → 清理;Running 但 `probe_health` **连续 2 次失败**(health_fails 阈值,防瞬时抖动误杀)→ 半死清理;成功清零计数。**探测参数优先取 Pod 自己 info 烘焙的 sse_port/health_path**(A 类变更后存量老 Pod 用旧契约探测;旧 Pod 无字段时回退 scope:config 的 pod_spec_json) |
| `reconcile_once`(场景 L) | 30s / lock:rm:reconcile(TTL 310) | ⓪.2 **空壳 scope 回收(2026-11)**:`retired=1` 且候选集/占位/idle/声明表全空 → `forget_scope`(删 config+drain_until+三个池键,SREM 两个索引)——此后 config_sync 不再重推它、各 job 不再遍历它;只要还有任何 Pod 痕迹就留着(存量会话仍在其上服务,排空后下一拍再收);⓪.5 **外部收养(routing 模式)**:declared_scope_ids(读声明索引集合)→declared ∖ 已注册→逐个 HTTP 探测→通过即注册(StatefulSet 同名重建的自愈路径:判死 PURGE 后声明仍在,重建完成 host 解析新 IP 探测通过回池;恢复时窗≈判死 20s+重建+本拍+服务启动);scope config 缺失只告警不动声明(等 config_sync;scope 删除的清权在 config_store drop_declared);⓪ **idle 计时自愈(2026-10-redis-no-lua-compat)**:idle 成员存在但 idle_since 缺失(info 在)→ `set_idle_since_if_absent` 补 SET NX——无 Lua 模式 release 的 EXEC(SADD)与 SET idle_since 之间崩溃留下的无计时成员,reclaim 的 aged=0 恒 falsy 永不到龄(槽位永久虚占),在此重启计时;Lua 模式该窗口不存在,NX 恒空过,对齐冒烟阶段 11b「idle_since 存在」不变量;① Redis 有 K8s 无 → PURGE+notify;② RM 持有但 SM 候选集已无的 stale Pod(经 `sm_facade.reconcile_pods`,Facade 单向)→ `LUA_RELEASE` 转 idle 按 pod_ttl 回收 |

`_purge_and_notify(pod_id)` 三步(K8s delete 若还在 → LUA_PURGE → notify_pod_dead);全幂等。**external Pod 跳过 K8s delete(deregister-only:routing 模式无权限亦不该删,403 会触发「本拍放弃」卡死解注册)**。**delete 非 404 失败 → 本拍整体放弃**(记录留在 pods:all,watch/reconcile 下拍重试——若继续 PURGE,存活物理 Pod 脱离 Redis 枚举源成孤儿:对账只做 Redis→K8s 单向);PURGE/notify 失败仅记录(下拍兜底);PURGE 失败 `logger.exception` + 成功 INFO `pod purged`(三步可审计)。

日志纪律:四个 `*_once` 每拍一条 DEBUG 汇总(计数聚合 + duration,如 `autoscale tick: scopes=N skip_warm=N deployed=N`),仅真正动作用 INFO;**决策留痕(2026-09-08 观测增强)**:autoscale 每 scope 决策标签**变化时**(含首拍,进程内 `_autoscale_state` 去重)一条 INFO `autoscale decision: scope= -→skip_warm warm=N min_idle=N idle_total=N`(skip_max/deployed 另带 `total=/max_pods=`;稳态零输出,skip_warm↔skip_max↔deployed 翻转全程可回放);reclaim excess 成员变化一条 INFO `reclaim pending: scope= excess=N pending=N oldest_age=Ns pod_ttl=Ns pods=`,清空后下一拍收敛 `excess=0`——「为什么没补位/没回收」只看日志,不必重推。`_health_probe` 数据缺失(pod_ip/sse_port 空 → 探测被静默跳过)按 pod 去重 WARNING(`_probe_gap_warned`,仅诊断用进程内集合)。

## 高频踩点

- 错误路径必须清占位(deploy/REGISTER 任一步失败 → ZREM deploying,保护含 CancelledError);follower 路径还要清 deploy_followers 成员;k8s.deploy 失败若已建 Pod → 兜底物理删除——**三清纪律(占位/成员/物理 Pod)**。
- 跨副本冷竞争:follower 等待室保证并发冷启动「恰好 1 次部署」;测试断言「窗口零重叠 + Pod ≤ max_pods」,多后端冷突发 NO_POD_AVAILABLE 快失败属预期。
- cleanup 空目标必须用**无匹配 label_selector**(业务 ns 同 label 会误删真实 AgentServer;不存在 ns 在 in-cluster SA 下 403 而非空列表)。
- 框架 `load_incluster_config` 是同步函数(已修);`kubernetes_asyncio` 仅 server extra 依赖,local 模式不得 import(判定用 `getattr(exc, "status")`)。


ADX 模式的注册补偿、暂停跳过和批量清理限制见 [ADX Provider](adx-provider.md#装配与注册保护)。
