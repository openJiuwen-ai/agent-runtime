# coding: utf-8
"""Resource Manager Redis 键 schema + 状态门面（HLD §5.2 / RM 设计 §3）。

前缀 ``{resource_manager}:``，业务键再带 ``resource:`` 段。所有计数派生自
SET/ZSET（SCARD/ZCARD），无独立计数器。

前缀整体包在花括号里 = Redis Cluster **hash tag**：RM 全部键落同一 slot，
多键 Lua 的原子语义在 cluster 分片下保持成立；单实例/哨兵/fakeredis 下
``{}`` 无语义，同一套键名兼容两种部署（对齐 SM 侧 session_manager.state）。
"""

from __future__ import annotations

import hashlib
import logging
import time
from typing import Any

from openjiuwen_runtime.service.context.redis_compat import watch_cas

from .. import redis_lua_mode
from ..config import rm_key_prefix
from ..util import now_ts, s, to_int
from . import lua_scripts as lua
from . import no_lua

logger = logging.getLogger("agent_runtime.resource_manager")

# deploying 占位 deadline（对齐 orchestrator 的 DEPLOY_LOCK_TTL=360：
# 盖住 ready_timeout 300s + 余量；崩溃遗留经此窗口自愈）
DEPLOY_TOKEN_TTL = 360

# 单次 Lua eval 超过该时长告警（即 Redis 延迟探针；正常 <1ms）
_SLOW_EVAL_MS = 200.0

# scope 索引回填（存量迁移/人工修复）的全库 SCAN 页大小。**只在 reindex 路径
# 使用**——常态枚举走索引集合 SMEMBERS，不扫库（2026-11 现网事故：公用 Redis
# DBSIZE=113 万时一次 `SCAN MATCH` 全库遍历耗时 390s，见
# .agents/agent-docs/features/2026-11-scope-index-no-scan.md）。页大小从 200 提到 2000：
# 回填往返数降一个数量级，单页服务端耗时仍在亚毫秒级。
_REINDEX_SCAN_COUNT = 2000

# 回填互斥租约 TTL（防多副本同时扫库；崩溃后经此窗口可重试）
_REINDEX_LEASE_TTL = 1800


def _script_tag(script: str) -> str:
    """Lua 源 → 常量名（诊断用；未知源返回 8 字符指纹）。"""
    for name, value in vars(lua).items():
        if name.startswith("LUA_") and value == script:
            return name
    return hashlib.md5(script.encode()).hexdigest()[:8]


class RMKeys:
    """RM Redis 键构造器（全部返回含前缀的完整键名）。"""

    def __init__(self, prefix: str | None = None) -> None:
        # 缺省构造时求值（用户级前缀 env 在进程启动后不变）；显式入参优先
        self.prefix = rm_key_prefix() if prefix is None else prefix

    # ---- per-scope Pod 池
    def scope_pods(self, scope_id: str) -> str:
        """ZSET: pod_id → 创建序（该 scope 全部 Pod = in_use ∪ idle）。ZCARD 参与 max_pods 判定。"""
        return f"{self.prefix}:resource:scope:{scope_id}:pods"

    def scope_idle(self, scope_id: str) -> str:
        """SET: idle pod_id。SCARD = idle Pod 数；acquire 从此取暖 Pod。"""
        return f"{self.prefix}:resource:scope:{scope_id}:idle"

    def scope_config(self, scope_id: str) -> str:
        """HASH: min_idle_pods / max_pods / pod_ttl / pod_spec(json) / deploy_ver /
        generation（config_refresh 的代次日落标记，唯一写点 = bump_generation）。"""
        return f"{self.prefix}:resource:scope:{scope_id}:config"

    def scope_deploying(self, scope_id: str) -> str:
        """ZSET: deploy 占位 token → deadline（秒级时间戳）。

        计入 max_pods（防并发超配）；score=deadline 供闸门原子清理崩溃遗留
        （进程硬崩后进程内清理不存在，占位不得永久虚占 max_pods）。
        """
        return f"{self.prefix}:resource:scope:{scope_id}:deploying"

    def scope_deploy_followers(self, scope_id: str) -> str:
        """ZSET: deploy follower（request_id → deadline 秒级时间戳）。

        deploy 锁输家的等待室：ZCARD ≤ pod_concurrency-1（leader 会话之外
        新 Pod 恰剩这些槽）；score=deadline 供闸门原子清理崩溃遗留。
        """
        return f"{self.prefix}:resource:scope:{scope_id}:deploy_followers"

    def scope_drain_until(self, scope_id: str) -> str:
        """STRING: 日落排空截止时间戳（秒）。存在 ⟺ 排空纪元活跃。

        update_pool_config 检出版本/代次落后 Pod 时戳记（值 = now +
        session_ttl，EX 同值 + DRAIN_SLACK_S 崩溃兜底）；期间 LUA_ACQUIRE /
        LUA_PLACEHOLDER 的容量上限 +SURGE_MARGIN、reclaim 对 stale Pod 延后
        到截止后才回收；全部 stale Pod 收完后由 reclaim 主动 DEL（TTL 只是
        崩溃兜底，非正常终止路径）。
        """
        return f"{self.prefix}:resource:scope:{scope_id}:drain_until"

    def scope_declared(self, scope_id: str) -> str:
        """HASH: routing 模式外部 Pod 声明表（pod 名 → JSON{host, declared_ts}）。

        声明持久化（register_pods 先写声明后注册，崩溃由 adopt 循环自愈）；
        **成员资格是版本/代次豁免的唯一判据**（LUA_ACQUIRE 复用过滤、reclaim、
        has_lagged_pods、sunset_pending_pods、SM 软摘除五点共用）——scope 删除/
        路由性排除时 DEL 本键，外部 Pod 即失去豁免、回归既有 gen-lag 日落回收
        （purge 仍跳过物理删，与 full 模式删除行为对齐）。键在 {resource_manager}
        tag 内与其他 per-scope 键同槽。
        """
        return f"{self.prefix}:resource:scope:{scope_id}:declared"

    # ---- Pod 级
    def pod_info(self, pod_id: str) -> str:
        """HASH: scope_id / pod_sse_url / pod_ip / namespace / phase / created_ts /
        deploy_ver / sse_port / health_path / generation（注册时刻代次烙印）。"""
        return f"{self.prefix}:resource:pod:{pod_id}:info"

    def pod_idle_since(self, pod_id: str) -> str:
        """STRING: idle 起始时间戳（reclaim 计时）。存在 ⟺ 在 scope:idle。"""
        return f"{self.prefix}:resource:pod:{pod_id}:idle_since"

    def pod_health_fails(self, pod_id: str) -> str:
        """STRING: 健康探测连续失败次数（场景 N；成功清零，purge 时清）。"""
        return f"{self.prefix}:resource:pod:{pod_id}:health_fails"

    def pods_all(self) -> str:
        """SET: 全部 pod_id（孤儿对账 / 枚举）。"""
        return f"{self.prefix}:resource:pods:all"

    # ---- scope 索引（2026-11：取代全库 SCAN 枚举）
    def scopes_index(self) -> str:
        """SET: 全部已知 scope_id —— ``known_scope_ids`` 的唯一常态枚举源。

        写点 = ``save_scope_config`` / ``bump_generation``（与 config 哈希同
        一事务 SADD），删点 = ``forget_scope``。**不得退化为 SCAN 枚举**：
        公用 Redis 上 `SCAN MATCH` 的代价 ∝ 整库键数（现网 113 万键实测单次
        390s），而 autoscale/reclaim 是 1s 一拍。索引漂移（人工删键/回填中断）
        由 config_sync 每次下发对全部存量 scope 重新 SADD 自愈。
        """
        return f"{self.prefix}:resource:scopes:all"

    def declared_index(self) -> str:
        """SET: 有外部声明表的 scope_id（``declared_scope_ids`` 枚举源，同上）。"""
        return f"{self.prefix}:resource:scopes:declared"

    def scopes_reindexed(self) -> str:
        """STRING: 索引已回填完成标记（一个 Redis 只付一次全库 SCAN）。"""
        return f"{self.prefix}:resource:scopes:reindexed"

    def scopes_reindex_lease(self) -> str:
        """STRING: 回填互斥租约（多副本同时启动只有一个扫库；带 TTL 可重试）。"""
        return f"{self.prefix}:resource:scopes:reindex_lease"

    # ---- 选主锁（deploy per-scope；autoscale / reclaim / watch / reconcile tick 级）
    def lock_deploy(self, scope_id: str) -> str:
        return f"{self.prefix}:lock:rm:deploy:{scope_id}"

    def lock_autoscale(self) -> str:
        return f"{self.prefix}:lock:rm:autoscale"

    def lock_reclaim(self) -> str:
        return f"{self.prefix}:lock:rm:reclaim"

    def lock_watch(self) -> str:
        return f"{self.prefix}:lock:rm:watch"

    def lock_reconcile(self) -> str:
        return f"{self.prefix}:lock:rm:reconcile"


class ResourceState:
    """RM 运行态读写门面：键 schema + Lua 调用唯一出口。"""

    def __init__(self, redis: Any, keys: RMKeys | None = None,
                 *, use_lua: bool | None = None) -> None:
        self.redis = redis
        self.k = keys or RMKeys()
        # None → 首次 eval 读进程级默认并固化（同 SessionState 语义）
        self._use_lua = use_lua
        self._no_lua = no_lua.ResourceNoLua(self.redis, self.k)

    @property
    def prefix(self) -> str:
        return self.k.prefix + ":"

    def _lua_enabled(self) -> bool:
        """模式决议（惰性固化）：显式入参 > 进程级默认 > lua。"""
        if self._use_lua is None:
            default = redis_lua_mode.get_default()
            self._use_lua = True if default is None else default
        return self._use_lua

    async def eval(self, script: str, *args: Any) -> list[str]:
        """统一 EVAL 出口（含异常留痕，见 session_manager.state.eval 同款策略）。

        无 Lua 模式下分派到 ``no_lua.ResourceNoLua`` 的 WATCH/MULTI/EXEC
        等价实现——同参数、同扁平返回规约（详见 session_manager 侧注释）。

        RM 各 Lua 正常必返回非空表，None/False 属真异常 → WARNING（acquire 的
        no_config 兜底会掩盖它）；单次超 _SLOW_EVAL_MS → WARNING；常规仅 DEBUG。
        """
        t0 = time.monotonic()
        if self._lua_enabled():
            # KEYS[1] 声明 prefix 作路由锚（cluster 路由到 tag 归属节点），脚本
            # 体内仍取 ARGV[1]——同 session_manager.state.eval 的实测结论
            result = await self.redis.eval(script, 1, self.prefix, self.prefix, *args)
        else:
            result = await self._no_lua.dispatch(script, args)
        duration_ms = (time.monotonic() - t0) * 1000
        if duration_ms > _SLOW_EVAL_MS:
            logger.warning(
                "lua eval slow: script=%s duration_ms=%.1f arg0=%s",
                _script_tag(script), duration_ms, args[0] if args else "-",
            )
        if result is None or result is False:
            logger.warning(
                "lua returned empty (anomaly): script=%s arg0=%s",
                _script_tag(script), args[0] if args else "-",
            )
            return []
        if logger.isEnabledFor(logging.DEBUG):
            logger.debug("lua eval: script=%s duration_ms=%.1f argc=%d",
                         _script_tag(script), duration_ms, len(args))
        if isinstance(result, (list, tuple)):
            return [s(item) for item in result]
        return [s(result)]

    # -------------------------------------------------------------- acquire 链路

    async def acquire(
        self, scope_id: str, deploy_ver: str, deploy_token: str
    ) -> tuple[str, str, str]:
        """LUA_ACQUIRE：返回 (action, pod_id, pod_sse_url)。

        action ∈ reuse（取暖 Pod）/ need_deploy（已占位）/ max_reached / no_config。
        占位 deadline = now + DEPLOY_TOKEN_TTL（对齐 deploy 锁窗口，崩溃遗留
        由下一次闸门 ZREMRANGEBYSCORE 自清）。
        """
        now = now_ts()
        ret = await self.eval(
            lua.LUA_ACQUIRE, scope_id, deploy_ver, deploy_token,
            now + DEPLOY_TOKEN_TTL, now,
        )
        return (
            ret[0] if ret else "no_config",
            ret[1] if len(ret) > 1 else "",
            ret[2] if len(ret) > 2 else "",
        )

    async def register_pod(
        self,
        pod_id: str,
        scope_id: str,
        pod_sse_url: str,
        pod_ip: str,
        namespace: str,
        deploy_ver: str,
        deploy_token: str,
        idle_flag: bool,
        now: int,
        *,
        sse_port: int | None = None,
        health_path: str = "",
        external: bool = False,
    ) -> None:
        """LUA_REGISTER：deploy 成功后登记（清 deploying 占位；idle_flag=热备入 idle 池）。

        sse_port/health_path 随 Pod 烘焙进 info——健康探测按 Pod 自己的契约
        参数进行（A 类变更后 scope 当前配置已换代，不能拿新参数探老 Pod）。
        external=True：routing 供给模式的外部预建 Pod（info 落 external=1，
        purge 跳过物理删 / watch 跳 K8s 相位检查）；deploy_token 传空串即可
        （ZREM 不存在成员是 no-op）。
        """
        await self.eval(
            lua.LUA_REGISTER, pod_id, scope_id, pod_sse_url, pod_ip,
            namespace, deploy_ver, deploy_token, "1" if idle_flag else "0", now,
            int(sse_port) if sse_port else "", health_path,
            "1" if external else "0",
        )

    async def release(self, pod_id: str, scope_id: str, now: int) -> bool:
        """LUA_RELEASE（idle_consider）：转 idle 暖池，起 pod_ttl 计时。幂等。"""
        ret = await self.eval(lua.LUA_RELEASE, pod_id, scope_id, now)
        return bool(ret and ret[0] == "true")

    async def pop_idle(self, pod_id: str, scope_id: str) -> None:
        """LUA_POP_IDLE：忙占用摘出 idle 暖池 + 清 idle_since。幂等。

        follower 接管 leader 热备 Pod 时用——与 LUA_ACQUIRE 的 reuse 分支
        记账对齐（release 的逆操作，不起计时而是清计时）。
        """
        await self.eval(lua.LUA_POP_IDLE, pod_id, scope_id)

    async def purge(self, pod_id: str) -> str:
        """LUA_PURGE：清该 Pod 全部 RM key。返回其 scope_id（空串=本就不存在）。"""
        ret = await self.eval(lua.LUA_PURGE, pod_id)
        return ret[1] if len(ret) > 1 else ""

    async def deploy_placeholder(self, scope_id: str, deploy_token: str) -> str:
        """LUA_PLACEHOLDER：autoscale 专用占位（不碰 idle 池；deadline 同 acquire）。"""
        now = now_ts()
        ret = await self.eval(
            lua.LUA_PLACEHOLDER, scope_id, deploy_token,
            now + DEPLOY_TOKEN_TTL, now,
        )
        return ret[0] if ret else "no_config"

    async def clear_deploy_token(self, scope_id: str, token: str) -> None:
        """deploy 失败/放弃时清占位（错误路径必须清，防 max_pods 永久虚高）。"""
        await self.redis.zrem(self.k.scope_deploying(scope_id), token)

    async def reap_expired_deploying(self, scope_id: str) -> int:
        """清过期的 deploying 占位（score ≤ now）：崩溃遗留自愈，返回清除数。"""
        return to_int(await self.redis.zremrangebyscore(
            self.k.scope_deploying(scope_id), "-inf", now_ts()
        ))

    # -------------------------------------------------------------- follower 等待室

    async def try_add_deploy_follower(
        self, scope_id: str, follower_id: str,
        max_followers: int, deadline: int, now: int,
    ) -> bool:
        """LUA_DEPLOY_FOLLOWER_GATE：原子准入（先清过期 → ZADD → 超限自退）。"""
        ret = await self.eval(
            lua.LUA_DEPLOY_FOLLOWER_GATE,
            scope_id, follower_id, max_followers, deadline, now,
        )
        return bool(ret and ret[0] == "true")

    async def remove_deploy_follower(self, scope_id: str, follower_id: str) -> None:
        """follower 退出等待室（错误路径必须清，防虚占 pc-1 名额）。"""
        await self.redis.zrem(self.k.scope_deploy_followers(scope_id), follower_id)

    async def deploy_follower_count(self, scope_id: str) -> int:
        return to_int(await self.redis.zcard(self.k.scope_deploy_followers(scope_id)))

    # -------------------------------------------------------------- 池参数缓存

    async def load_scope_config(self, scope_id: str) -> dict[str, str]:
        raw = await self.redis.hgetall(self.k.scope_config(scope_id))
        return {s(k_): s(v) for k_, v in raw.items()}

    async def save_scope_config(self, scope_id: str, mapping: dict[str, Any]) -> None:
        """写池参数缓存 **并把 scope 登记进索引集合**（同槽单事务，一次往返）。

        索引先 SADD 后 HSET（同事务无中间态；退化到非事务客户端时也保证
        「有 config 必在索引里」这个方向——反向的索引多余成员无害：
        ``load_scope_config`` 空 → min_idle=0 → autoscale/reclaim 跳过）。
        """
        async with self.redis.pipeline(transaction=True) as pipe:
            pipe.sadd(self.k.scopes_index(), scope_id)
            pipe.hset(
                self.k.scope_config(scope_id),
                mapping={k_: str(v) for k_, v in mapping.items()},
            )
            await pipe.execute()

    async def bump_generation(self, scope_id: str) -> int:
        """scope 代次 +1（HINCRBY 原子自增），返回新代次。

        config_refresh 的日落标记唯一写点：save_scope_config 的 mapping 永不含
        generation（config_sync 推送不重置代次，只单调递增）。缺省键从 1 起。
        HINCRBY 会建 config 哈希（refresh 先 bump 后 push），故同样补索引 SADD。
        """
        async with self.redis.pipeline(transaction=True) as pipe:
            pipe.sadd(self.k.scopes_index(), scope_id)
            pipe.hincrby(self.k.scope_config(scope_id), "generation", 1)
            resp = await pipe.execute()
        return to_int(resp[-1])

    async def forget_scope(self, scope_id: str) -> bool:
        """彻底遗忘一个已退役且空壳的 scope（reconcile 的空壳回收，2026-11）。

        删 config / drain_until / 占位 ZSET / 候选 ZSET / idle SET 并 SREM 两个
        索引——**调用方必须先确认该 scope 无 Pod、无占位、无声明**（见
        ``ResourceSweeper._sweep_retired_scopes``）。不删 declared（声明表非空
        的 scope 不在回收条件内，整键删除语义见 ``drop_declared``）。

        存在性：config 键无 TTL、原先也无任何删除点，被删 scope 的 config 会
        永久留在库里——每次 config_sync 对它重推 min_idle=0、autoscale 每拍
        遍历它（现网 6 个 scope 里 5 个是这种僵尸）。
        """
        async with self.redis.pipeline(transaction=True) as pipe:
            pipe.delete(
                self.k.scope_config(scope_id),
                self.k.scope_drain_until(scope_id),
                self.k.scope_deploying(scope_id),
                self.k.scope_pods(scope_id),
                self.k.scope_idle(scope_id),
            )
            pipe.srem(self.k.scopes_index(), scope_id)
            pipe.srem(self.k.declared_index(), scope_id)
            await pipe.execute()
        return True

    async def drain_until(self, scope_id: str) -> int | None:
        """排空截止时间戳；None = 无活跃排空纪元（或已过期，兜底语义 = 立即回收）。"""
        raw = await self.redis.get(self.k.scope_drain_until(scope_id))
        return to_int(raw) if raw is not None else None

    async def set_drain_until(self, scope_id: str, deadline: int, ttl: int) -> None:
        """戳记排空纪元（EX=ttl 崩溃兜底；正常终止走 clear_drain_until）。"""
        await self.redis.set(self.k.scope_drain_until(scope_id), deadline, ex=ttl)

    async def clear_drain_until(self, scope_id: str) -> None:
        await self.redis.delete(self.k.scope_drain_until(scope_id))

    async def has_lagged_pods(self, scope_id: str) -> bool:
        """注册表中是否存在版本或代次落后于 scope 当前配置的 Pod。

        排空纪元的统一判据（update_pool_config 戳记 / reclaim 收尾终止共用）：
        读注册表（scope:pods + pod:info），不读 SM 候选集——与软摘除的先后
        顺序无关。幽灵成员（info 已清）不构成落后。**declared 成员豁免**：
        外部 Pod 版本/代次无关（客户 StatefulSet 自管形态），不构成落后——
        否则外部 Pod 会虚假触发排空纪元（routing 供给模式）。
        """
        cfg = await self.load_scope_config(scope_id)
        ver = cfg.get("deploy_ver") or ""
        gen = cfg.get("generation") or ""
        declared = set(await self.declared_names(scope_id))
        for pod_id in await self.pod_ids(scope_id):
            if pod_id in declared:
                continue
            info = await self.pod_info(pod_id)
            if info and (
                    (info.get("deploy_ver") or "") != ver
                    or (info.get("generation") or "") != gen):
                return True
        return False

    # -------------------------------------------------------------- 外部声明表（routing 模式）

    async def add_declared(self, scope_id: str, entries: dict[str, str]) -> None:
        """写声明（HSET 覆盖幂等；name → JSON 串，见 RMKeys.scope_declared）。

        同事务 SADD 声明索引（``declared_scope_ids`` 的枚举源）。
        """
        if entries:
            async with self.redis.pipeline(transaction=True) as pipe:
                pipe.sadd(self.k.declared_index(), scope_id)
                pipe.hset(self.k.scope_declared(scope_id), mapping=entries)
                await pipe.execute()

    async def declared_entries(self, scope_id: str) -> dict[str, str]:
        """全部声明：pod 名 → JSON{host, declared_ts}（解码 s() 同池读惯例）。"""
        raw = await self.redis.hgetall(self.k.scope_declared(scope_id))
        return {s(k_): s(v) for k_, v in raw.items()}

    async def declared_names(self, scope_id: str) -> list[str]:
        """声明的 pod 名列表（sorted 确定序）。"""
        names = await self.redis.hkeys(self.k.scope_declared(scope_id))
        return sorted(s(n) for n in names)

    async def remove_declared(self, scope_id: str, names: list[str]) -> int:
        """注销部分声明（deregister_pods）；返回实际删除数。

        删空则 SREM 声明索引（残留空成员本身无害——``declared_entries`` 为空
        时 adopt 循环空转——但不留它更干净）。
        """
        if not names:
            return 0
        removed = to_int(await self.redis.hdel(
            self.k.scope_declared(scope_id), *names))
        if removed and not await self.redis.exists(self.k.scope_declared(scope_id)):
            await self.redis.srem(self.k.declared_index(), scope_id)
        return removed

    async def drop_declared(self, scope_id: str) -> int:
        """清空该 scope 声明表（scope 删除/路由性排除；返回删除 field 数）。

        语义后果：外部 Pod 失去版本/代次豁免 → 既有 gen-lag 日落回收接管
        （purge 仍不物理删）。HDEL 逐项 vs DEL 整键：DEL 更彻底（含未知残留
        field），且 declared 键无 TTL 语义，整删安全。索引同步 SREM。
        """
        entries = await self.declared_entries(scope_id)
        if entries:
            async with self.redis.pipeline(transaction=True) as pipe:
                pipe.delete(self.k.scope_declared(scope_id))
                pipe.srem(self.k.declared_index(), scope_id)
                await pipe.execute()
        else:
            await self.redis.srem(self.k.declared_index(), scope_id)
        return len(entries)

    async def declared_scope_ids(self) -> list[str]:
        """有外部声明表的 scope（adopt 循环的遍历源）——读索引集合，不扫库。

        见 ``RMKeys.declared_index`` / ``known_scope_ids`` 的同款论证。
        """
        members = await self.redis.smembers(self.k.declared_index())
        return sorted(s(m) for m in members)

    async def has_scope_config(self, scope_id: str) -> bool:
        return to_int(
            await self.redis.hlen(self.k.scope_config(scope_id))
        ) > 0

    # -------------------------------------------------------------- 枚举 / 对账

    async def all_pod_ids(self) -> list[str]:
        members = await self.redis.smembers(self.k.pods_all())
        return sorted(s(m) for m in members)

    async def pod_scope(self, pod_id: str) -> str:
        return s(await self.redis.hget(self.k.pod_info(pod_id), "scope_id"))

    async def pod_info(self, pod_id: str) -> dict[str, str]:
        raw = await self.redis.hgetall(self.k.pod_info(pod_id))
        return {s(k_): s(v) for k_, v in raw.items()}

    async def idle_pods(self, scope_id: str) -> list[str]:
        members = await self.redis.smembers(self.k.scope_idle(scope_id))
        return sorted(s(m) for m in members)

    async def idle_since(self, pod_id: str) -> int:
        return to_int(await self.redis.get(self.k.pod_idle_since(pod_id)))

    async def set_idle_since_if_absent(self, pod_id: str, now: int) -> bool:
        """reconcile 自愈：idle_since 缺失才补 SET NX（不刷新既有计时）。

        无 Lua 模式 release 的 EXEC(SADD) 与 SET idle_since 之间崩溃留下的
        「无计时 idle 成员」在此重启计时（reclaim 恢复到龄回收）；与在途
        release 竞态无害（NX 先落则 release 覆盖为同时刻值）。
        """
        ok = await self.redis.set(self.k.pod_idle_since(pod_id), int(now), nx=True)
        return bool(ok)

    async def pod_count(self, scope_id: str) -> int:
        return to_int(await self.redis.zcard(self.k.scope_pods(scope_id)))

    async def pod_ids(self, scope_id: str) -> list[str]:
        """该 scope 全部 pod_id（follower 检测 leader 注册进展用）。"""
        members = await self.redis.zrange(self.k.scope_pods(scope_id), 0, -1)
        return [s(m) for m in members]

    async def deploying_count(self, scope_id: str) -> int:
        return to_int(await self.redis.zcard(self.k.scope_deploying(scope_id)))

    async def known_scope_ids(self) -> list[str]:
        """RM 已知的全部 scope（autoscale / reclaim / reconcile / 评估的遍历源）。

        **读索引集合 SMEMBERS，一次往返，与库大小无关。** 2026-11 前这里是
        ``SCAN MATCH {prefix}resource:scope:*:config``——代价 ∝ 整库键数而非
        命中数，现网公用 Redis（DBSIZE=113 万）实测单次 390s 命中 6 个；6 个
        调用点（autoscale/reclaim 1s 一拍、reconcile 两遍、sys_sample、
        sys_eval、config_sync 扩散③）常态并发扫库，互相拖慢到每拍必超时：
        reclaim/sys_sample 连续 1000+ 拍一次没跑完（超时即从游标 0 重来，
        自持风暴），并把普通命令延迟抬高 100 倍。详见
        .agents/agent-docs/features/2026-11-scope-index-no-scan.md。

        索引缺失的存量库由 ``reindex_scopes``（启动期一次性、互斥租约）回填；
        漂移由 config_sync 每次下发重新 SADD 自愈。
        """
        members = await self.redis.smembers(self.k.scopes_index())
        return sorted(s(m) for m in members)

    async def scan_scope_ids(self) -> list[str]:
        """全库 SCAN 枚举 scope（**仅回填/诊断用**，常态走 known_scope_ids）。

        分页续扫交由客户端 ``scan_iter`` 驱动：cluster 的 SCAN 默认扫全部
        主节点，游标返回 {节点: 游标} dict（单实例/fakeredis 为 int），续扫
        必须逐节点传标量游标——redis-py 的 scan_iter 内置该语义。手写循环
        曾把整个 dict 当游标回传，键空间一页扫不完即 DataError，配置查询/
        autoscale/reclaim 全断（2026-09-20 issue #4581）。
        """
        return await self._scan_suffix("config")

    async def scan_declared_scope_ids(self) -> list[str]:
        """全库 SCAN 枚举声明表 scope（仅回填/诊断用，同 scan_scope_ids）。"""
        return await self._scan_suffix("declared")

    async def _scan_suffix(self, suffix: str) -> list[str]:
        pattern = f"{self.prefix}resource:scope:*:{suffix}"
        scope_ids: list[str] = []
        async for key in self.redis.scan_iter(
                match=pattern, count=_REINDEX_SCAN_COUNT):
            # {resource_manager}:resource:scope:{scope_id}:<suffix> → scope_id
            parts = s(key).split(":")
            scope_ids.append(parts[-2])
        return sorted(set(scope_ids))

    async def reindex_scopes(self, *, force: bool = False) -> int:
        """存量迁移：全库 SCAN 一次，把既有 scope 回填进索引集合。

        返回回填的 scope 数；``-1`` = 本次跳过（已回填过，或另一副本正持租约）。

        - 幂等且**一个 Redis 只付一次**（完成标记无 TTL）；多副本同时启动由
          租约（TTL ``_REINDEX_LEASE_TTL``）互斥，中途崩溃不留完成标记 → 租约
          过期后下次启动重试。
        - ``force=True`` 跳过标记与租约（运维手工修复索引漂移用）。
        - 调用方应**后台跑**：公用大库上这一次扫描可达数分钟，不得阻塞就绪。
        """
        if not force:
            if await self.redis.get(self.k.scopes_reindexed()):
                return -1
            if not await self.redis.set(
                    self.k.scopes_reindex_lease(), "1",
                    nx=True, ex=_REINDEX_LEASE_TTL):
                return -1
        t0 = time.monotonic()
        config_ids = await self.scan_scope_ids()
        declared_ids = await self.scan_declared_scope_ids()
        async with self.redis.pipeline(transaction=True) as pipe:
            if config_ids:
                pipe.sadd(self.k.scopes_index(), *config_ids)
            if declared_ids:
                pipe.sadd(self.k.declared_index(), *declared_ids)
            pipe.set(self.k.scopes_reindexed(), "1")
            await pipe.execute()
        logger.info(
            "rm scope index rebuilt from full scan: scopes=%d declared=%d "
            "duration_ms=%.0f force=%s (one-off migration; steady state reads "
            "the index set)",
            len(config_ids), len(declared_ids),
            (time.monotonic() - t0) * 1000, force,
        )
        return len(config_ids)

    # -------------------------------------------------------------- 健康探测（场景 N）

    async def bump_health_fail(self, pod_id: str) -> int:
        """连续失败 +1，返回当前次数。"""
        return to_int(await self.redis.incr(self.k.pod_health_fails(pod_id)))

    async def reset_health_fail(self, pod_id: str) -> None:
        await self.redis.delete(self.k.pod_health_fails(pod_id))

    async def health_fails(self, pod_id: str) -> int:
        """诊断只读：当前连续失败次数（/visualization/scope 用）。"""
        return to_int(await self.redis.get(self.k.pod_health_fails(pod_id)))

    # -------------------------------------------------------------- 选主锁

    async def try_lock(self, key: str, ttl: int, token: str) -> bool:
        ok = await self.redis.set(key, token, nx=True, ex=ttl)
        return bool(ok)

    async def lock_held(self, key: str) -> bool:
        """锁是否被持有（follower 判 leader 已放弃/失败：锁空闲且无进展）。"""
        return bool(await self.redis.get(key))

    async def unlock(self, key: str, token: str) -> None:
        """释放锁（仅持有者，防误删他人锁）。no-Lua 模式经 watch_cas 等价。"""
        if self._lua_enabled():
            await self.redis.eval(
                "if redis.call('GET', KEYS[1]) == ARGV[1] then "
                "return redis.call('DEL', KEYS[1]) else return 0 end",
                1, key, token,
            )
            return
        await watch_cas(self.redis, key, token, lambda p: p.delete(key))
