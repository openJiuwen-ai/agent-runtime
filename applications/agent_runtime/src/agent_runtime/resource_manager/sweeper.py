# coding: utf-8
"""RM 后台任务（RM 设计 §5.4）：autoscale / reclaim / 死Pod+健康探测 / 孤儿对账。

每个任务一个 ``*_once`` 方法（自身带 tick 级选主锁），调度由 main 经
SystemContext.create_single_leader_job 注入。均 per-scope 操作，不读 SM 模块
Redis key（跨模块数据只走 Facade）：

- autoscale（场景 H）：idle < min_idle_pods 且未达 max_pods → 占位 deploy 热备。
- reclaim（场景 K）：idle 池 excess 两级回收——旧版本/旧代次（ver/gen ≠ 当前
  配置，acquire 过滤判死零复用价值）**免老化即刻回收**；当前版本超额（超
  min_idle 底数）aged ≥ pod_ttl（抗复用抖动）后回收。均 K8s delete + PURGE +
  notify_pod_dead。安全性靠 SM 侧 ZREM 契约，不读 SM。
- watch（场景 J/N，10s）：死 Pod 轮询（判死枚举）+ AgentServer /health 健康探测
  （连续 2 次失败判半死）→ 按死 Pod 清理。
- reconcile（场景 L，30s）：Redis↔K8s 孤儿对账 + RM↔SM stale Pod 对账（经 Facade）。
"""

from __future__ import annotations

import json
import logging
import time
from uuid import uuid4

from ..containers import main_health_path, main_sse_port
from ..util import now_ts, to_int
from .k8s import K8sPodClient
from .models import DEAD_POD_STATUSES, POD_LABEL_SELECTOR
from .orchestrator import ResourceOrchestrator, _deploy_ver
from .state import ResourceState

logger = logging.getLogger("agent_runtime.resource_manager")

HEALTH_FAIL_THRESHOLD = 2   # 连续失败判半死（防瞬时抖动误杀，场景 N）

# 各 job 的单拍上限（main.TICK_TIMEOUTS 由此构造，禁止两处各写一份而漂移）与
# tick 级执行锁 TTL。**锁 TTL 必须 ≥ 单拍上限**（2026-11 现网事故：autoscale/
# reclaim 的锁 TTL 写死 2s，而实跑 60~185s → 锁早过期，另一副本可并发进同一拍，
# reclaim 侧无 lock_deploy 兜底）。runner 在每拍结束必 release，故长 TTL 只影响
# 「进程被 SIGKILL 后该 job 最多停一个 TTL」的故障窗口，常态交接不受影响。
AUTOSCALE_TICK_TIMEOUT = 370   # 最重路径 = deploy 等 Ready（ready_timeout 300s）
RECLAIM_TICK_TIMEOUT = 60
WATCH_TICK_TIMEOUT = 300
RECONCILE_TICK_TIMEOUT = 300
_LOCK_TTL_SLACK = 10           # 盖住「取消本拍 → finally unlock」的收尾往返
AUTOSCALE_LOCK_TTL = AUTOSCALE_TICK_TIMEOUT + _LOCK_TTL_SLACK
RECLAIM_LOCK_TTL = RECLAIM_TICK_TIMEOUT + _LOCK_TTL_SLACK
WATCH_LOCK_TTL = WATCH_TICK_TIMEOUT + _LOCK_TTL_SLACK
RECONCILE_LOCK_TTL = RECONCILE_TICK_TIMEOUT + _LOCK_TTL_SLACK

DRAIN_SURGE_MARGIN = 1      # 排空纪元活跃时的容量上限加成（暂写死，2026-09-17
                            # 优雅排空决策；与 lua_scripts 两闸门内的 +1 对齐——
                            # 改动须三处同步）


class ResourceSweeper:
    """RM 自治任务集（业务状态在 Redis；进程内仅存诊断去重集 _probe_gap_warned）。"""

    def __init__(
        self,
        rm_state: ResourceState,
        k8s: K8sPodClient,
        sm_facade,                    # SessionManagerFacade（进程内）
        *,
        orchestrator: ResourceOrchestrator | None = None,
        health_fail_threshold: int = HEALTH_FAIL_THRESHOLD,
        event_sink=None,             # 评估事件上报 async (scope_id, field, by=1);None=旧测试
        deploy_mode: str = "full",   # full | routing（AGENT_RUNTIME_DEPLOY_MODE）
    ) -> None:
        self.state = rm_state
        self.k8s = k8s
        self.sm = sm_facade
        self.orchestrator = orchestrator or ResourceOrchestrator(rm_state, k8s)
        self.health_fail_threshold = health_fail_threshold
        self.event_sink = event_sink
        self.deploy_mode = deploy_mode
        # routing 模式 adopt 阶段的 per-scope 告警去重（仅日志）
        self._adopt_scope_warned: set[str] = set()
        # 数据缺失告警去重（仅影响日志，不参与业务判定）
        self._probe_gap_warned: set[str] = set()
        # 决策留痕状态记忆（仅影响日志）：per-scope 上一拍决策标签 / 待回收
        # excess 签名。状态变化才 INFO——稳态每秒重复判定零噪音
        self._autoscale_state: dict[str, str] = {}
        self._reclaim_state: dict[str, tuple] = {}

    async def _emit(self, scope_id: str, field: str) -> None:
        """状态变迁事件上报(扩缩容/判死;低频直写)。埋点绝不反噬业务。"""
        if self.event_sink is None:
            return
        try:
            await self.event_sink(scope_id, field)
        except Exception:  # noqa: BLE001
            logger.exception("eval event sink failed: scope=%s field=%s",
                             scope_id, field)

    # -------------------------------------------------------------- autoscale（H）

    async def autoscale_once(self) -> None:
        if self.deploy_mode == "routing":
            # routing 模式：无创建权，min_idle 预热无从谈起（外部供给容量 =
            # 声明表，客户扩 StatefulSet + register_pods）。job 保留注册
            # （visualization 可见），tick 空转留痕
            logger.debug("autoscale skipped (routing deploy mode)")
            return
        token = uuid4().hex
        if not await self.state.try_lock(
                self.state.k.lock_autoscale(), AUTOSCALE_LOCK_TTL, token):
            return
        t0 = time.monotonic()
        outcomes: dict[str, int] = {}
        try:
            for scope_id in await self.state.known_scope_ids():
                # per-scope 隔离：单 scope 瞬时异常（Redis/内部错误）不中止整拍，
                # 其余 scope 照常补位（否则遍历顺序靠后者被饿死）
                try:
                    outcome = await self._autoscale_scope(scope_id)
                except Exception:  # noqa: BLE001 - per-scope 隔离，下拍重试
                    logger.exception("autoscale scope failed: scope=%s", scope_id)
                    outcome = "scope_error"
                outcomes[outcome] = outcomes.get(outcome, 0) + 1
        finally:
            await self.state.unlock(self.state.k.lock_autoscale(), token)
        logger.debug(
            "autoscale tick: scopes=%d %s duration_ms=%.0f",
            sum(outcomes.values()),
            " ".join(f"{k}={v}" for k, v in sorted(outcomes.items())),
            (time.monotonic() - t0) * 1000,
        )

    async def _autoscale_scope(self, scope_id: str) -> str:
        """单 scope 补位判定；返回结果标签（聚合进 tick 汇总日志）。"""
        label, ctx = await self._autoscale_decide(scope_id)
        # 决策留痕：仅状态变化（含首拍）INFO——排障时 skip_warm↔skip_max↔
        # deployed 的翻转全程可回放，稳态每秒重复判定零噪音
        prev = self._autoscale_state.get(scope_id)
        if prev != label:
            logger.info(
                "autoscale decision: scope=%s %s→%s %s",
                scope_id, prev or "-", label, ctx,
            )
            self._autoscale_state[scope_id] = label
        return label

    async def _autoscale_decide(self, scope_id: str) -> tuple[str, str]:
        """补位判定主体；返回 (结果标签, 观测上下文 k=v 串)。"""
        await self.state.reap_expired_deploying(scope_id)   # 崩溃遗留占位自愈
        cfg = await self.state.load_scope_config(scope_id)
        min_idle = to_int(cfg.get("min_idle_pods"))
        max_pods = to_int(cfg.get("max_pods"), 1)
        if min_idle <= 0:
            return "skip_min_idle0", f"min_idle={min_idle}"
        # 暖池计数**只认当前版本+代次**：A 类变更后旧版本、config_refresh 后
        # 旧代次的 idle Pod 永不可能被 acquire 复用（want_ver+generation 过滤），
        # 不能用它满足 min_idle——否则暖池被旧版钉死，新流量每波冷部署
        # （旧版/旧代 Pod 由 reclaim 按版本/代次感知回收）
        idle = await self.state.idle_pods(scope_id)
        warm = await self._current_version_idle(scope_id, cfg, idle)
        if len(warm) >= min_idle:
            return "skip_warm", (
                f"warm={len(warm)} min_idle={min_idle} idle_total={len(idle)}"
            )
        total = await self.state.pod_count(scope_id) + await self.state.deploying_count(scope_id)
        # 排空纪元活跃 → 容量上限 +SURGE_MARGIN：日落老 Pod 在 drain_until 前
        # 占槽不清，无余量则新代补位 Pod 无处部署（与 Lua 两闸门同步加成）
        cap = max_pods
        if await self.state.drain_until(scope_id) is not None:
            cap += DRAIN_SURGE_MARGIN
        if total >= cap:
            return "skip_max", (
                f"warm={len(warm)} min_idle={min_idle} total={total} max_pods={max_pods}"
                + (f" cap={cap}(drain)" if cap != max_pods else "")
            )
        # 热备 deploy 用缓存的 pod_spec（config_sync A 类变更后为新值）。
        # shape 探测:缺 main_container = 统一规范形前的旧扁平缓存(渲染会
        # 拿到空镜像)→ 跳过,下次 config_sync/config_refresh 覆写后收敛
        try:
            pod_spec = json.loads(cfg.get("pod_spec_json") or "{}")
        except ValueError:
            logger.warning("autoscale: scope=%s has invalid pod_spec_json, skip", scope_id)
            return "skip_bad_spec", ""
        if not pod_spec:
            return "skip_no_spec", ""
        if not isinstance(pod_spec.get("main_container"), dict):
            logger.warning(
                "autoscale: scope=%s pod_spec_json is legacy flat-form "
                "(no main_container), skip until re-pushed", scope_id)
            return "skip_legacy_spec", ""
        deploy_ver = cfg.get("deploy_ver") or _deploy_ver(pod_spec)
        lock_key = self.state.k.lock_deploy(scope_id)
        lock_token = f"autoscale-{uuid4().hex}"
        token = f"warm-{uuid4().hex}"
        # 占位（计入 max_pods，不碰 idle 池——补位不该消耗既有暖 Pod）→
        # 选主 deploy → REGISTER(idle_flag=True)
        action = await self.state.deploy_placeholder(scope_id, token)
        if action != "need_deploy":
            await self.state.clear_deploy_token(scope_id, token)
            return f"skip_{action}", f"warm={len(warm)} min_idle={min_idle}"
        if not await self.state.try_lock(lock_key, 360, lock_token):
            await self.state.clear_deploy_token(scope_id, token)
            return "skip_lock_busy", f"warm={len(warm)} min_idle={min_idle}"
        try:
            await self.orchestrator._deploy_and_register(
                scope_id, pod_spec, deploy_ver, token, idle_flag=True
            )
        except Exception:  # noqa: BLE001 - sweeper 自愈路径，记录不中断
            logger.exception("autoscale deploy failed: scope=%s", scope_id)
            await self._emit(scope_id, "ev_autoscale_deploy_error")
            return "deploy_error", f"warm={len(warm)} min_idle={min_idle}"
        finally:
            await self.state.unlock(lock_key, lock_token)
        await self._emit(scope_id, "ev_autoscale_deployed")
        return "deployed", (
            f"warm={len(warm)} min_idle={min_idle} total={total} max_pods={max_pods}"
        )

    # -------------------------------------------------------------- reclaim（K）

    async def _current_version_idle(
        self, scope_id: str, cfg: dict[str, str], idle: list[str]
    ) -> list[str]:
        """idle 池中 deploy_ver 且 generation 均与 scope 当前配置一致的 Pod（真热备）。

        配置无 deploy_ver（legacy/手写）时视全部为当前版本（保守兼容）；
        generation 两侧同为缺省（空串）亦视为一致——从未刷新过的 scope 零行为
        变化。config_refresh 后老代次 idle Pod 恒为 excess（reclaim 回收），
        autoscale warm 底数归零（触发重建）。
        """
        current = cfg.get("deploy_ver") or ""
        if not current:
            return idle
        generation = cfg.get("generation") or ""
        warm: list[str] = []
        for pod_id in idle:
            info = await self.state.pod_info(pod_id)
            if info.get("deploy_ver") == current and (
                info.get("generation") or ""
            ) == generation:
                warm.append(pod_id)
        return warm

    async def reclaim_once(self) -> None:
        token = uuid4().hex
        if not await self.state.try_lock(
                self.state.k.lock_reclaim(), RECLAIM_LOCK_TTL, token):
            return
        t0 = time.monotonic()
        scopes = reclaimed = 0
        try:
            now = now_ts()
            for scope_id in await self.state.known_scope_ids():
                scopes += 1
                try:
                    cfg = await self.state.load_scope_config(scope_id)
                    min_idle = to_int(cfg.get("min_idle_pods"))
                    pod_ttl = to_int(cfg.get("pod_ttl"), 300)
                    idle = await self.state.idle_pods(scope_id)
                    if self.deploy_mode == "routing":
                        # 外部 Pod 不进回收分类：既非 stale（版本/代次无关）
                        # 也非 excess（声明表即容量，idle 超龄回收不适用、
                        # min_idle 底数不占用）；失去声明资格的（scope 删除
                        # drop_declared 后）自动回到下方既有 stale 通道排空
                        declared = set(await self.state.declared_names(scope_id))
                        idle = [p for p in idle if p not in declared]
                    # 版本+代次感知的 excess：min_idle 底数只保护「当前版本且当前
                    # 代次」的 idle Pod（按转 idle 先后取最早 min_idle 个）；旧版本/
                    # 旧代次 idle Pod 永不可复用（acquire want_ver+generation 过滤），
                    # 恒为 excess——否则 A 类变更或 config_refresh 后旧暖 Pod 被底数
                    # 永久保护，暖池钉死旧版且蹲占 max_pods 槽位
                    warm = await self._current_version_idle(scope_id, cfg, idle)
                    stale_set = set(idle) - set(warm)
                    stale = sorted(stale_set)
                    if not stale and len(idle) <= min_idle:
                        # 回到稳态：上一拍还有 excess 时打一条收敛留痕
                        if self._reclaim_state.get(scope_id):
                            logger.info(
                                "reclaim pending: scope=%s excess=0", scope_id)
                            self._reclaim_state[scope_id] = ()
                        continue
                    aged = {p: await self.state.idle_since(p) for p in idle}
                    ranked_warm = sorted(warm, key=lambda p: aged[p])
                    excess = stale + ranked_warm[min_idle:]
                    # 排空纪元（优雅排空，2026-09-17）：日落 Pod（ver/gen 落后，
                    # 已被软摘出候选集）在 drain_until 前不回收——期间已绑定
                    # 会话继续在其上服务（route 亲和/touch 只查 pod:info 不查
                    # 候选集），窗口给到 session_ttl 让停活跃的会话自然结束；
                    # 键缺失（过期/旧版本遗留）兜底为立即可收，闸门收敛不破坏
                    drain = await self.state.drain_until(scope_id)
                    # 待回收留痕：excess 成员变化才 INFO（30s tick，稳定成员
                    # 不重复）；到龄即回收的走 _reclaim_pod 自有日志
                    sig = tuple(excess)
                    if self._reclaim_state.get(scope_id) != sig:
                        ages = [now - aged[p] for p in excess if aged.get(p)]
                        overflow = ranked_warm[min_idle:]
                        due = sum(
                            1 for p in stale
                            if drain is None or now >= drain
                        ) + sum(
                            1 for p in overflow
                            if aged.get(p) and now - aged[p] >= pod_ttl
                        )
                        drain_ctx = (
                            f" drain_wait={max(0, drain - now)}s"
                            if drain is not None and any(
                                p in stale_set for p in excess) else "")
                        logger.info(
                            "reclaim pending: scope=%s excess=%d pending=%d "
                            "oldest_age=%ds pod_ttl=%ds%s pods=%s",
                            scope_id, len(excess), len(excess) - due,
                            max(ages) if ages else 0,
                            pod_ttl, drain_ctx, ",".join(excess),
                        )
                        self._reclaim_state[scope_id] = sig
                    # 两级回收：stale（ver/gen 落后）排空到龄回收（drain 缺失
                    # 兜底立即——acquire 的 want_ver+generation 过滤已判死刑，
                    # 零复用价值，蹲着只白占 max_pods 槽位并拖长 config_sync/
                    # refresh 日落闸门的等待）；当前版本超额保留 pod_ttl 老化，
                    # 抗「马上会被复用」的抖动（真镜像冷启动 p50≈12s）。
                    reclaimed_stale = 0
                    for pod_id in excess:
                        if (pod_id in stale_set and (
                                drain is None or now >= drain)) or (
                                pod_id not in stale_set and
                                aged.get(pod_id)
                                and now - aged[pod_id] >= pod_ttl):
                            await self._reclaim_pod(pod_id, scope_id)
                            reclaimed += 1
                            if pod_id in stale_set:
                                reclaimed_stale += 1
                    # 排空收尾：本拍收过 stale 且注册表已无任何落后 Pod →
                    # 纪元结束，DEL drain_until 精确终止 surge（不留 TTL 悬挂
                    # 的超额窗口）；仍有落后 Pod（含未释放的带会话者）则续期等待
                    if reclaimed_stale and not await self.state.has_lagged_pods(
                            scope_id):
                        await self.state.clear_drain_until(scope_id)
                        logger.info(
                            "sunset drain epoch done: scope=%s (lagged pods all "
                            "reclaimed, surge released)", scope_id)
                except Exception:  # noqa: BLE001 - per-scope 隔离，下拍重试
                    logger.exception("reclaim scope failed: scope=%s", scope_id)
        finally:
            await self.state.unlock(self.state.k.lock_reclaim(), token)
        logger.debug("reclaim tick: scopes=%d reclaimed=%d duration_ms=%.0f",
                     scopes, reclaimed, (time.monotonic() - t0) * 1000)

    async def _reclaim_pod(self, pod_id: str, scope_id: str) -> None:
        logger.info("reclaim idle pod: scope=%s pod=%s", scope_id, pod_id)
        await self._purge_and_notify(pod_id)
        await self._emit(scope_id, "ev_reclaimed")

    # -------------------------------------------------------------- watch（J/N）

    async def watch_once(self) -> None:
        """死 Pod 轮询 + 健康探测（同把选主锁，10s tick）。"""
        token = uuid4().hex
        if not await self.state.try_lock(self.state.k.lock_watch(), WATCH_LOCK_TTL, token):
            return
        t0 = time.monotonic()
        pods = dead = failed = 0
        try:
            for pod_id in await self.state.all_pod_ids():
                pods += 1
                # per-Pod 隔离：单 Pod 的 get_pod/info 异常不中止整拍——
                # all_pod_ids 是 sorted 确定序，上抛会使排序在后的 Pod
                # 永远得不到健康探测（半死 Pod 盲区）
                try:
                    info = await self.state.pod_info(pod_id)
                    if not info:
                        continue
                    if info.get("external") == "1":
                        # 外部 Pod（routing 模式）：零 K8s 权限，跳过相位
                        # 检查，HTTP 健康探测是唯一存活信号（StatefulSet 重建
                        # 的中间态由探测的连续失败阈值天然覆盖）
                        await self._health_probe(pod_id, info)
                        continue
                    pod = await self.k8s.get_pod(
                        pod_id, info.get("namespace", "default"))
                    if pod is None or pod.phase in DEAD_POD_STATUSES:
                        logger.warning(
                            "dead pod detected: pod=%s phase=%s reason=%s",
                            pod_id, pod.phase if pod else "NotFound",
                            pod.reason if pod else "",
                        )
                        dead += 1
                        await self._purge_and_notify(pod_id)
                        await self._emit(info.get("scope_id", ""), "ev_pod_dead")
                        continue
                    if self.deploy_mode == "adx" and not pod.ready:
                        # 入口探活会唤醒暂停实例，也不应重置连续失败计数。
                        continue
                    await self._health_probe(pod_id, info)
                except Exception:  # noqa: BLE001 - per-Pod 隔离，下拍重试
                    failed += 1
                    logger.exception("watch probe failed: pod=%s", pod_id)
        finally:
            await self.state.unlock(self.state.k.lock_watch(), token)
        logger.debug("watch tick: pods=%d dead=%d failed=%d duration_ms=%.0f",
                     pods, dead, failed, (time.monotonic() - t0) * 1000)

    async def _health_probe(self, pod_id: str, info: dict[str, str]) -> None:
        """场景 N：K8s Running/Ready 但 SSE hang 死只能靠此探测发现。

        探测参数**优先取 Pod 自己烘焙的**（REGISTER 时随 Pod 落 info）；
        A 类变更后 scope 当前配置已换代，拿新参数探老 Pod 会把带活跃会话的
        存量 Pod 误判半死（违背日落承诺）。旧 Pod（info 无这些字段）回退
        scope 当前配置。
        """
        pod_ip = info.get("pod_ip", "")
        if not pod_ip:
            self._warn_probe_gap(pod_id, "pod_ip", info.get("scope_id", ""))
            return
        # Pod 自有契约参数 → 回退 scope 当前配置（pod:info 未记 sse_port/health_path 的存量 Pod）
        sse_port = to_int(info.get("sse_port")) or await self._scope_sse_port(
            info.get("scope_id", ""))
        if not sse_port:
            self._warn_probe_gap(pod_id, "sse_port", info.get("scope_id", ""))
            return
        health_path = info.get("health_path") or await self._scope_health_path(
            info.get("scope_id", ""))
        self._probe_gap_warned.discard(pod_id)
        if await self.k8s.probe_pod_health(
            pod_id=pod_id,
            namespace=info.get("namespace", "default"),
            pod_ip=pod_ip,
            sse_port=sse_port,
            health_path=health_path,
        ):
            await self.state.reset_health_fail(pod_id)
            return
        fails = await self.state.bump_health_fail(pod_id)
        logger.warning(
            "health probe failed: pod=%s ip=%s consecutive=%d", pod_id, pod_ip, fails,
        )
        if fails >= self.health_fail_threshold:
            logger.warning("half-dead pod judged dead: pod=%s fails=%d", pod_id, fails)
            await self._purge_and_notify(pod_id)
            await self._emit(info.get("scope_id", ""), "ev_pod_dead")

    def _warn_probe_gap(self, pod_id: str, missing: str, scope_id: str) -> None:
        """探测数据缺失（探测被静默跳过的隐患）：按 pod 去重告警一次。"""
        key = f"{pod_id}:{missing}"
        if key in self._probe_gap_warned:
            return
        self._probe_gap_warned.add(key)
        logger.warning(
            "health probe skipped (missing data): pod=%s missing=%s scope=%s "
            "-- 该 Pod 的 SSE 健康探测未执行",
            pod_id, missing, scope_id or "-",
        )

    async def _scope_sse_port(self, scope_id: str) -> int | None:
        if not scope_id:
            return None
        cfg = await self.state.load_scope_config(scope_id)
        try:
            pod_spec = json.loads(cfg.get("pod_spec_json") or "{}")
        except ValueError:
            return None
        # 统一规范形:主容器 ports 的 name=sse 项;legacy 扁平缓存 → None(回退)
        main = pod_spec.get("main_container")
        if isinstance(main, dict):
            return main_sse_port(main)
        return to_int(pod_spec.get("sse_port")) or None

    async def _scope_health_path(self, scope_id: str) -> str:
        """健康探测路径(与 readiness 同源,主容器探针 path;缺省 /health)。"""
        if not scope_id:
            return "/health"
        cfg = await self.state.load_scope_config(scope_id)
        try:
            pod_spec = json.loads(cfg.get("pod_spec_json") or "{}")
        except ValueError:
            return "/health"
        main = pod_spec.get("main_container")
        if isinstance(main, dict):
            return main_health_path(main)
        return str(pod_spec.get("health_path") or "/health")

    # -------------------------------------------------------------- reconcile（L）

    async def reconcile_once(self) -> None:
        token = uuid4().hex
        if not await self.state.try_lock(self.state.k.lock_reconcile(), RECONCILE_LOCK_TTL, token):
            return
        t0 = time.monotonic()
        healed = orphans = stale = failed = forgotten = 0
        view: list[dict[str, str]] = []
        try:
            # 0. idle 计时自愈（无 Lua 模式的唯一崩溃窗口，时长 < 一个 reconcile
            #    周期）：release 的 EXEC(SADD idle) 成功后、SET idle_since 前
            #    进程死亡 → idle 成员无计时，reclaim 的 aged=0 恒 falsy 永不到
            #    龄（槽位永久虚占）。补 SET NX 重启计时；对 Lua 模式无害
            #    （该窗口不存在，NX 恒空过）。
            for scope_id in await self.state.known_scope_ids():
                try:
                    now0 = now_ts()
                    for pod_id in await self.state.idle_pods(scope_id):
                        try:
                            if await self.state.idle_since(pod_id):
                                continue
                            if not await self.state.pod_info(pod_id):
                                continue  # info 已清：不复活已 PURGE 记账
                            if await self.state.set_idle_since_if_absent(pod_id, now0):
                                healed += 1
                                logger.warning(
                                    "reconcile healed missing idle_since: "
                                    "pod=%s scope=%s", pod_id, scope_id)
                        except Exception:  # noqa: BLE001 - per-Pod 隔离
                            failed += 1
                            logger.exception(
                                "reconcile idle_since heal failed: pod=%s", pod_id)
                except Exception:  # noqa: BLE001 - per-scope 隔离
                    failed += 1
                    logger.exception(
                        "reconcile idle heal scope failed: scope=%s", scope_id)

            # 0.2 空壳 scope 回收（2026-11）：已退役（config_sync 扩散③ 推过
            #     retired=1）且已排空干净的 scope → 删 config + 出索引。
            #     config 键原先无 TTL 也无任何删除点，被删 scope 的池参数会
            #     永久留库：每次 config_sync 对它重推 min_idle=0、autoscale/
            #     reclaim 每拍遍历它（现网 6 个 scope 里 5 个是这种僵尸）。
            #     判据只认 retired 标记 + 彻底空壳，见 state.forget_scope。
            forgotten += await self._sweep_retired_scopes()

            # 0.5 外部收养（routing 模式）：declared ∖ 已注册 → HTTP 探测 → 注册。
            #     StatefulSet 同名重建的自动恢复路径（判死 PURGE 后声明仍在，
            #     重建完成 host 解析新 IP、探测通过即回池）；30s 拍 = 恢复时窗
            #     下界（判死 10s + 重建 + 本拍 + 服务启动，量级一分钟出头）。
            if self.deploy_mode == "routing":
                for scope_id in await self.state.declared_scope_ids():
                    try:
                        if not await self.state.has_scope_config(scope_id):
                            # config 键缺失（FLUSHDB/极端态）：不动声明（误删
                            # 客户声明不可逆），告警一次等 config_sync 恢复
                            if scope_id not in self._adopt_scope_warned:
                                self._adopt_scope_warned.add(scope_id)
                                logger.warning(
                                    "adopt skipped, scope config missing: "
                                    "scope=%s", scope_id)
                            continue
                        adopted, pending = await self.orchestrator.adopt_declared(
                            scope_id)
                        if adopted or pending:
                            logger.info(
                                "adopt tick: scope=%s adopted=%d pending=%d",
                                scope_id, adopted, pending)
                    except Exception:  # noqa: BLE001 - per-scope 隔离,下拍重试
                        failed += 1
                        logger.exception("adopt scope failed: scope=%s", scope_id)

            # 1. Redis↔K8s：Redis 记录的 Pod 在 K8s 已不存在 → 清理（Watch 兜底）
            for pod_id in await self.state.all_pod_ids():
                # per-Pod 隔离（同 watch_once：sorted 确定序，单点异常不得饿死后续）
                try:
                    info = await self.state.pod_info(pod_id)
                    if not info:
                        continue
                    if info.get("external") == "1":
                        # 外部 Pod 零 K8s 权限：无 get 对账可言，存活判据
                        # 全在 watch 的 HTTP 探测；purge 后由 adopt 循环收养
                        continue
                    pod = await self.k8s.get_pod(
                        pod_id, info.get("namespace", "default"))
                    if pod is None:
                        logger.warning("orphan pod (absent in k8s): pod=%s", pod_id)
                        orphans += 1
                        await self._purge_and_notify(pod_id)
                        await self._emit(info.get("scope_id", ""), "ev_pod_dead")
                except Exception:  # noqa: BLE001 - per-Pod 隔离，下拍重试
                    failed += 1
                    logger.exception("reconcile orphan check failed: pod=%s", pod_id)

            # 2. RM↔SM：RM 持有但 SM 已不 route 的 stale Pod → 转 idle（按 pod_ttl 回收）
            for pod_id in await self.state.all_pod_ids():
                try:
                    scope_id = await self.state.pod_scope(pod_id)
                except Exception:  # noqa: BLE001 - per-Pod 隔离
                    failed += 1
                    logger.exception("reconcile pod_scope failed: pod=%s", pod_id)
                    continue
                if scope_id:
                    view.append({"pod_id": pod_id, "scope_id": scope_id})
            if not view or self.sm is None:
                return
            try:
                result = await self.sm.reconcile_pods(view)
            except Exception:  # noqa: BLE001 - Facade 整体失败：本拍跳过，下拍重试
                logger.exception("reconcile_pods (sm facade) failed, skip this tick")
                return
            now = now_ts()
            for entry in result.get("stale", []):
                try:
                    await self.state.release(entry["pod_id"], entry["scope_id"], now)
                    stale += 1
                    logger.info("reconcile stale pod → idle: pod=%s scope=%s",
                                entry["pod_id"], entry["scope_id"])
                except Exception:  # noqa: BLE001 - per-Pod 隔离
                    failed += 1
                    logger.exception("reconcile stale release failed: pod=%s",
                                     entry.get("pod_id"))
        finally:
            await self.state.unlock(self.state.k.lock_reconcile(), token)
            logger.debug(
                "reconcile tick: pods=%d healed=%d orphans=%d stale=%d "
                "forgotten=%d failed=%d duration_ms=%.0f",
                len(view), healed, orphans, stale, forgotten, failed,
                (time.monotonic() - t0) * 1000,
            )

    async def _sweep_retired_scopes(self) -> int:
        """退役且空壳的 scope → forget（返回回收数；per-scope 隔离）。

        空壳判据四件齐备：候选集 / 占位 / idle 池 / 外部声明表全空。只要还有
        任何 Pod 痕迹就留着（存量会话还在其上服务，排空后下一拍再收）。
        """
        forgotten = 0
        for scope_id in await self.state.known_scope_ids():
            try:
                cfg = await self.state.load_scope_config(scope_id)
                if cfg.get("retired") != "1":
                    continue
                if await self.state.pod_count(scope_id):
                    continue
                if await self.state.deploying_count(scope_id):
                    continue
                if await self.state.idle_pods(scope_id):
                    continue
                if await self.state.declared_names(scope_id):
                    continue
                await self.state.forget_scope(scope_id)
                forgotten += 1
                logger.info(
                    "retired scope forgotten: scope=%s (no pods/deploying/"
                    "idle/declared left; config_sync will no longer re-push it)",
                    scope_id,
                )
            except Exception:  # noqa: BLE001 - per-scope 隔离，下拍重试
                logger.exception(
                    "retired scope sweep failed: scope=%s", scope_id)
        return forgotten

    # -------------------------------------------------------------- 清理

    async def _purge_and_notify(self, pod_id: str) -> None:
        """三步清理：K8s delete（若还在）→ LUA_PURGE → notify_pod_dead（触发场景 G）。

        幂等：PURGE / delete(NotFound) / notify 都是幂等操作。**delete 非 404
        失败时本拍整体放弃**（记录留在 pods:all，watch/reconcile 下拍重试）——
        若继续 PURGE，存活的物理 Pod 会脱离 Redis 枚举源，而对账只做 Redis→K8s
        单向，之后没有任何任务会重试删它（孤儿无上界累积）。

        外部 Pod（info.external=1，routing 模式）跳过 K8s delete——物理生死
        归客户 StatefulSet 管，SA 也无 delete 权限（403 会触发上面的「本拍
        放弃」把解注册卡死）；直接 PURGE + notify，StatefulSet 同名重建后由
        adopt 循环收养。
        """
        info = await self.state.pod_info(pod_id)
        if info and info.get("external") != "1":
            try:
                await self.k8s.delete(pod_id, info.get("namespace", "default"))
            except Exception:  # noqa: BLE001 - 本拍放弃，下拍重试（见 docstring）
                logger.exception(
                    "k8s delete failed during purge, skip this tick: pod=%s", pod_id)
                return
        try:
            scope_id = await self.state.purge(pod_id)
        except Exception:  # noqa: BLE001 - PURGE 失败：watch/reconcile 下拍兜底重试
            logger.exception("redis purge failed: pod=%s", pod_id)
            return
        logger.info("pod purged: pod=%s scope=%s", pod_id, scope_id or "-")
        if self.sm is not None:
            try:
                await self.sm.notify_pod_dead(pod_id)
            except Exception:  # noqa: BLE001 - 30s reconcile 会兜底重试
                logger.exception("notify_pod_dead failed: pod=%s", pod_id)

    # label selector 常量导出（cleanup 默认值，测试引用）
    _POD_LABEL_SELECTOR = POD_LABEL_SELECTOR
