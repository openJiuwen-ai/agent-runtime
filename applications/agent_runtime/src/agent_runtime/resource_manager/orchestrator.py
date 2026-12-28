# coding: utf-8
"""RM 编排（RM 设计 §5.2 / §5.3）：acquire / idle_consider / update_pool_config / cleanup。

acquire 决策：取暖 Pod 复用（deploy_ver 过滤）→ 无暖 Pod 未达 max_pods 选主
deploy +1 → 达上限 MaxPodsReached。deploy 走 per-scope 锁串行（防并发超配）；
他副本在 deploy 时本请求短暂等待后重跑 ACQUIRE 复用其成果；锁输家进 follower
等待室（上限 pc-1，overflow 快失败 PodsStartingUp=冷启动中，非 max_pods 封顶）。

红线：错误路径必须清 deploying 占位（防 max_pods 永久虚高）。
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from typing import Any
from uuid import uuid4

from ..containers import (
    main_health_path,
    main_sse_port,
    normalize_pod_spec,
    project_pod_spec_for_storage,
)
from ..errors import DeployFailed, InvalidParams, MaxPodsReached, PodsStartingUp
from ..link_mtls import LinkMTLSConfig
from ..spec_fields import deploy_fingerprint, with_agent_rpc_secret
from ..util import key_unsafe, now_ts
from .k8s import DEFAULT_READY_TIMEOUT, K8sPodClient
from .models import PodDeployInfo
from .state import ResourceState

logger = logging.getLogger("agent_runtime.resource_manager")

ACQUIRE_IDEM_TTL = 60          # acquire 结果幂等缓存窗口
DEPLOY_LOCK_TTL = 360          # per-scope deploy 锁（盖住 ready_timeout 300s + 余量）
DEPLOY_WAIT_ON_BUSY = 0.3      # follower 轮询间隔（原输家自旋间隔沿用）
FOLLOWER_WAIT_MARGIN = 10      # follower 等待上界 = ready_timeout + 此余量（注册开销）
NO_CONFIG_MAX_LOOPS = 5        # acquire 内 no_config 重跑上限（真异常态有界，防热自旋）
NO_CONFIG_BACKOFF_SEC = 0.2    # no_config 重跑退避（正常首见建配置后 1 次即过）
FOLLOWER_PROGRESS_LOG_SEC = 5  # follower 轮询进度 INFO 行间隔（限频）
DRAIN_SLACK_S = 60             # 排空纪元键 TTL 的崩溃兜底余量（盖住 reconcile 30s
                              # + reclaim 1s tick + 选主抖动；正常终止是 reclaim
                              # 收完主动 DEL，TTL 只防进程死透后 surge 悬挂）


def _deploy_ver(pod_spec: dict[str, Any]) -> str:
    """pod_spec 的 deploy 子集指纹（与 SM Template.deploy_ver() 同一算法/字段，
    两端必须一致——A 类版本过滤依赖它）。kubeconfig 不入指纹（B 类例外）。

    先过 normalize_pod_spec(只补 canonical 缺省键不改值):pod_spec 可能来自
    Redis pod_spec_json 缓存——未来加容器字段后旧缓存缺新键,补默认(==旧行为)
    后与新算指纹相等 → 零伪 A 类日落;行为性新键应当日落,日落正确。"""
    return deploy_fingerprint(pod_spec)


def _stored_spec_json(pod_spec: dict[str, Any]) -> str:
    # During a rolling upgrade an older autoscaler can consume the new version.
    # Cache the effective Secret reference so it can render that version too.
    spec = project_pod_spec_for_storage(pod_spec)
    if isinstance(spec.get("main_container"), dict):
        spec["main_container"] = with_agent_rpc_secret(spec["main_container"])
    return json.dumps(spec)


class ResourceOrchestrator:
    """RM 业务编排（无进程内可变状态；池状态在 Redis，物理态以 K8s 为准）。"""

    def __init__(
        self,
        rm_state: ResourceState,
        k8s: K8sPodClient,
        *,
        telemetry: Any = None,           # ScopeTelemetryBuffer(评估计数;None=旧测试)
        link_mtls_config: LinkMTLSConfig | None = None,
        deploy_mode: str = "full",       # full | routing（AGENT_RUNTIME_DEPLOY_MODE）
        sm_facade: Any = None,           # SessionManagerFacade（deregister 驱逐用;None=旧测试）
    ) -> None:
        self.state = rm_state
        self.k8s = k8s
        self.telemetry = telemetry
        self.link_mtls = link_mtls_config or LinkMTLSConfig.from_env()
        self.deploy_mode = deploy_mode
        self.sm_facade = sm_facade

    # -------------------------------------------------------------- acquire

    async def acquire(
        self,
        scope_id: str,
        pod_spec: dict[str, Any],
        pool_config: dict[str, Any],
        request_id: str = "",
    ) -> dict[str, str]:
        """SM 现有 Pod 都满时调此扩 +1。返回 {pod_id, pod_sse_url}。

        幂等：同 request_id 重试直接回放缓存结果，不重复 deploy。
        """
        if request_id and (cached := await self._idem_get(request_id)):
            logger.info("acquire idempotent replay: request=%s", request_id)
            return cached

        t0 = time.monotonic()
        no_config_loops = 0
        outcome = ""
        deploy_ver = _deploy_ver(pod_spec)

        # 首见 scope：缓存池参数 + pod_spec（autoscale 补位 deploy 时用）
        if not await self.state.has_scope_config(scope_id):
            await self.state.save_scope_config(
                scope_id,
                {
                    "min_idle_pods": int(pool_config.get("min_idle_pods", 0)),
                    "max_pods": int(pool_config.get("max_pods", 1)),
                    "pod_ttl": int(pool_config.get("pod_ttl", 300)),
                    "session_ttl": int(pool_config.get("session_ttl", 600)),
                    "pod_concurrency": int(pool_config.get("pod_concurrency", 1)),
                    "deploy_ver": deploy_ver,
                    "pod_spec_json": _stored_spec_json(pod_spec),
                },
            )

        try:
            while True:
                token = uuid4().hex
                action, pod_id, sse_url = await self.state.acquire(
                    scope_id, deploy_ver, token
                )

                if action == "reuse":
                    result = {"pod_id": pod_id, "pod_sse_url": sse_url}
                    outcome = f"reuse pod={pod_id}"
                    if request_id:
                        await self._idem_put(request_id, result)
                    return result

                if action == "max_reached":
                    await self.state.clear_deploy_token(scope_id, token)
                    outcome = "max_reached"
                    raise MaxPodsReached(f"scope {scope_id} reached max_pods")

                if action == "no_config":
                    # 首见建配置后重跑即可（上面已保证写入）；真异常态（config 键
                    # 被并发删/FLUSHDB/残缺）必须有界+退避——否则单请求热自旋到
                    # 永久卡死，排障表现为「acquire 挂死」
                    no_config_loops += 1
                    if no_config_loops >= NO_CONFIG_MAX_LOOPS:
                        raise DeployFailed(
                            f"scope {scope_id} has no pool config after "
                            f"{no_config_loops} attempts "
                            f"(config deleted or corrupt?)"
                        )
                    if no_config_loops > 1:
                        logger.warning(
                            "acquire no_config retry: scope=%s attempt=%d/%d",
                            scope_id, no_config_loops, NO_CONFIG_MAX_LOOPS,
                        )
                    await asyncio.sleep(NO_CONFIG_BACKOFF_SEC)
                    continue

                # action == need_deploy：选主串行 deploy
                if self.deploy_mode == "routing":
                    # routing 供给模式永不 deploy：走到此处 = 暖池空且未达
                    # max_pods 判定——外部供给容量已耗尽,快失败(错误路径清
                    # 占位红线保持;deploy 锁/follower 等待室语义不进入)
                    await self.state.clear_deploy_token(scope_id, token)
                    outcome = "routing_exhausted"
                    raise MaxPodsReached(
                        f"scope {scope_id} external pool exhausted "
                        f"(routing mode); register more pods")
                lock_key = self.state.k.lock_deploy(scope_id)
                lock_token = f"deploy-{token}"
                if not await self.state.try_lock(lock_key, DEPLOY_LOCK_TTL, lock_token):
                    # 输家：清占位 → 进 follower 等待室（上限 pc-1，overflow 严格
                    # 快失败），等 leader 的 Pod 注册后**直接复用**——RM 全程不读
                    # SM 的容量键（闸门归属不变），也修掉「输家自建第 2 个空 Pod」
                    # 的跨副本冷竞争浪费（见 handoff §十一.1 开放问题）
                    await self.state.clear_deploy_token(scope_id, token)
                    result = await self._follow_leader(
                        scope_id, pod_spec, pool_config, request_id)
                    outcome = f"follower_reuse pod={result.get('pod_id', '?')}"
                    if request_id:
                        await self._idem_put(request_id, result)
                    return result
                try:
                    pod_id, sse_url = await self._deploy_and_register(
                        scope_id, pod_spec, deploy_ver, token, idle_flag=False
                    )
                finally:
                    await self.state.unlock(lock_key, lock_token)

                result = {"pod_id": pod_id, "pod_sse_url": sse_url}
                outcome = f"deployed pod={pod_id}"
                if request_id:
                    await self._idem_put(request_id, result)
                return result
        finally:
            # 每次_acquire 一行结果（含失败路径；真因异常链由 handler/_follow_leader 留痕）
            logger.info(
                "acquire done: scope=%s request=%s outcome=%s duration_ms=%.1f",
                scope_id, request_id or "-", outcome or "error",
                (time.monotonic() - t0) * 1000,
            )
            if self.telemetry is not None:
                # 归一化首词(reuse/deployed/follower_reuse/max_reached;error 路径
                # outcome 空 → "error");缓冲侧再映射 HASH 字段
                self.telemetry.observe_acquire(
                    scope_id, outcome.split()[0] if outcome else "error"
                )

    async def _follow_leader(
        self,
        scope_id: str,
        pod_spec: dict[str, Any],
        pool_config: dict[str, Any],
        request_id: str,
    ) -> dict[str, str]:
        """deploy 锁输家的 follower 等待室：等 leader 的 Pod 注册后直接复用。

        设计定案（M8，讨论见 e2e-test-cases §8.2 / handoff §十一.1）：
        - 准入 = 原子闸门（ZSET+deadline），上限 ``pod_concurrency - 1``——
          leader 会话之外新 Pod 恰剩这些槽；**overflow 严格快失败**；
        - 等待有界（ready_timeout + 余量）；leader 失败（锁空闲且无进展）
          → follower **不接管**直接失败（同镜像同环境大概率也失败）；
        - 检测到新 Pod 注册（进展）→ 返回该 Pod，与 reuse 分支同构——
          SM 侧重跑仲裁即可，RM 全程不读 SM 容量键（红线不破）。
        """
        pc = max(int(pool_config.get("pod_concurrency", 1)), 1)
        max_followers = pc - 1
        ready_timeout = int(pod_spec.get("ready_timeout") or DEFAULT_READY_TIMEOUT)
        now = now_ts()
        admitted = await self.state.try_add_deploy_follower(
            scope_id, request_id, max_followers,
            now + ready_timeout + FOLLOWER_WAIT_MARGIN, now,
        )
        if not admitted:
            logger.warning(
                "follower waiting room full: scope=%s follower=%s max_followers=%d",
                scope_id, request_id, max_followers,
            )
            raise PodsStartingUp(
                f"scope {scope_id} deploy followers full ({max_followers}); "
                f"retry after leader registers")

        pods_before = set(await self.state.pod_ids(scope_id))
        deadline = time.monotonic() + ready_timeout + FOLLOWER_WAIT_MARGIN
        lock_key = self.state.k.lock_deploy(scope_id)
        logger.info(
            "follower waiting for leader deploy: scope=%s follower=%s "
            "max_followers=%d ready_timeout=%s wait_cap_s=%d",
            scope_id, request_id, max_followers, ready_timeout,
            ready_timeout + FOLLOWER_WAIT_MARGIN,
        )
        waited_log_at = started = time.monotonic()
        try:
            while True:
                await asyncio.sleep(DEPLOY_WAIT_ON_BUSY)
                now_mono = time.monotonic()
                if now_mono - waited_log_at >= FOLLOWER_PROGRESS_LOG_SEC:
                    # 进度行 INFO：ready_timeout 最长 300s，INFO 下这段等待
                    # 不能是日志空白（部署风暴期正是最需要观测的窗口）
                    logger.info(
                        "follower still waiting: scope=%s follower=%s waited_s=%.0f",
                        scope_id, request_id, now_mono - started,
                    )
                    waited_log_at = now_mono
                new_pods = [p for p in await self.state.pod_ids(scope_id)
                            if p not in pods_before]
                if new_pods:
                    for pod in new_pods:
                        info = await self.state.pod_info(pod)
                        if info.get("pod_sse_url"):
                            # 忙记账对齐 LUA_ACQUIRE 的 reuse 分支：leader 以
                            # idle_flag=True 注册的热备 Pod 被接管即转忙，须摘出
                            # idle 池——否则 autoscale 的 warm 底数把忙 Pod 数成
                            # 热备，min_idle 永不重建（2026-09-17 wangchang 实录：
                            # follower_reuse 泄漏 → 池卡 1 忙 Pod，久无补位）。
                            # 幂等：请求驱动 leader（idle_flag=False）注册时为 no-op。
                            await self.state.pop_idle(pod, scope_id)
                            logger.info(
                                "acquire follower reuses leader pod: scope=%s "
                                "pod=%s follower=%s", scope_id, pod, request_id)
                            return {"pod_id": pod,
                                    "pod_sse_url": info["pod_sse_url"]}
                    # 新 Pod 已入池但 info 尚未可见（原子脚本内不存在此窗口，
                    # 防御性兜底）：视为有进展，跳过失败判定等下一轮
                    continue
                if not await self.state.lock_held(lock_key):
                    logger.warning(
                        "follower aborts, leader deploy aborted: scope=%s "
                        "follower=%s waited_s=%.1f",
                        scope_id, request_id, now_mono - started,
                    )
                    raise DeployFailed(
                        f"scope {scope_id} leader deploy aborted; follower aborts")
                if now_mono >= deadline:
                    logger.warning(
                        "follower wait timeout: scope=%s follower=%s "
                        "waited_s=%d ready_timeout=%s",
                        scope_id, request_id,
                        ready_timeout + FOLLOWER_WAIT_MARGIN, ready_timeout,
                    )
                    raise PodsStartingUp(
                        f"scope {scope_id} follower wait timeout "
                        f"({ready_timeout + FOLLOWER_WAIT_MARGIN}s)")
        finally:
            # 错误路径双清纪律：follower 成员必须退出（防虚占 pc-1 名额）；
            # 崩溃遗留由闸门的 ZREMRANGEBYSCORE(deadline) 兜底
            await self.state.remove_deploy_follower(scope_id, request_id)

    async def _deploy_and_register(
        self,
        scope_id: str,
        pod_spec: dict[str, Any],
        deploy_ver: str,
        deploy_token: str,
        *,
        idle_flag: bool,
    ) -> tuple[str, str]:
        """create + wait Ready + REGISTER。任一步失败：清占位 + 清物理 Pod 后上抛。

        红线含 CancelledError（优雅停机会取消在飞的 autoscale/route tick）：
        except Exception 接不住 BaseException，占位泄漏会把池永久堵死
        （真环境 2026-08-26 实测：两次停机各泄一个 warm 占位 → max_pods 虚满）。
        REGISTER 同样在保护内——注册步失败（Redis 抖动/取消）不清占位一样虚占
        max_pods。物理清理：k8s.deploy 失败/取消可能在集群里留下已建 Pod
        （DeployFailed 契约携带 pod_id/namespace），此处兜底删除防孤儿；
        **register 步失败时异常不带 pod_id 属性——用已到手的 info 兜底删除**
        （物理 Pod 已建 Ready，不删就成 pods:all 之外的孤儿：watch/reconcile
        只做 Redis→K8s 单向对账，无人认领、无上界累积）。
        """
        t0 = time.monotonic()
        info: PodDeployInfo | None = None
        try:
            info = await self.k8s.deploy(pod_spec)
            if self.deploy_mode == "adx" and (
                info.newly_created is not True or not info.pod_sse_url
            ):
                raise DeployFailed("ADX registration requires new ownership and ingress URL")
            norm = normalize_pod_spec(pod_spec)
            main = norm.get("main_container")
            # subprocess 部署的 Pod 端口动态分配（本机多进程不可共用模板声明口），
            # deploy 回传实际发布口 published_port；K8s 模式恒 0 → 回退模板声明口。
            sse_port = getattr(info, "published_port", 0) or main_sse_port(main)
            sse_url = getattr(info, "pod_sse_url", "") or self.link_mtls.agentserver_url(
                pod_id=info.pod_id,
                namespace=info.namespace,
                port=sse_port,
                path=str(pod_spec.get("sse_path") or "/sse"),
                pod_ip=info.pod_ip,
            )
            health_path = main_health_path(main)
            if self.deploy_mode == "adx":
                from .adx_client import adx_health_path

                health_path = adx_health_path(health_path)
            await self.state.register_pod(
                pod_id=info.pod_id,
                scope_id=scope_id,
                pod_sse_url=sse_url,
                pod_ip=info.pod_ip,
                namespace=info.namespace,
                deploy_ver=deploy_ver,
                deploy_token=deploy_token,
                idle_flag=idle_flag,
                now=now_ts(),
                sse_port=sse_port,
                health_path=health_path,
            )
        except BaseException as exc:   # noqa: BLE001 - 占位清理红线含取消路径
            try:
                await self.state.clear_deploy_token(scope_id, deploy_token)
            except Exception:  # noqa: BLE001 - 清理失败不掩盖原始异常
                logger.exception(
                    "clear deploying token failed during aborted deploy: "
                    "scope=%s token=%s", scope_id, deploy_token,
                )
            orphan = getattr(exc, "pod_id", "") or (info.pod_id if info else "")
            orphan_ns = (getattr(exc, "namespace", "")
                         or (info.namespace if info else "") or "default")
            if self.deploy_mode == "adx" and info is not None:
                # REGISTER 可能已提交但丢失响应。只在确认未登记时补偿本次新建实例。
                orphan = ""
                if info.newly_created is True:
                    try:
                        if not await self.state.pod_info(info.pod_id):
                            orphan, orphan_ns = info.pod_id, info.namespace
                    except Exception:
                        logger.exception("ADX registration uncertain; retain for reconciliation: %s",
                                         info.pod_id)
            if orphan:
                try:
                    await self.k8s.delete(orphan, orphan_ns)
                except Exception:  # noqa: BLE001 - 尽力而为，孤儿交由运维 cleanup
                    logger.exception(
                        "orphan pod cleanup failed: pod=%s", orphan,
                    )
            if isinstance(exc, DeployFailed):
                logger.warning(
                    "deploy failed: scope=%s duration_ms=%.1f detail=%s",
                    scope_id, (time.monotonic() - t0) * 1000, exc,
                )
                raise
            if isinstance(exc, asyncio.CancelledError):
                logger.warning(
                    "deploy cancelled (shutdown?), token cleared: scope=%s "
                    "duration_ms=%.1f", scope_id, (time.monotonic() - t0) * 1000,
                )
                raise
            logger.exception(
                "deploy error (mapped to DeployFailed): scope=%s duration_ms=%.1f",
                scope_id, (time.monotonic() - t0) * 1000,
            )
            raise DeployFailed(f"deploy error for scope {scope_id}: {exc}") from exc
        logger.info(
            "deployed pod: scope=%s pod=%s ip=%s namespace=%s idle_flag=%s url=%s "
            "duration_ms=%.1f",
            scope_id, info.pod_id, info.pod_ip, info.namespace, idle_flag, sse_url,
            (time.monotonic() - t0) * 1000,
        )
        return info.pod_id, sse_url

    # -------------------------------------------------------------- idle_consider

    async def idle_consider(self, pod_id: str, scope_id: str) -> dict[str, bool]:
        """该 scope 在该 Pod 上已无会话 → 转 idle 暖池（幂等）。"""
        transitioned = await self.state.release(pod_id, scope_id, now_ts())
        if transitioned:
            await self.state.redis.hset(self.state.k.pod_info(pod_id), "phase", "idle")
        logger.info("idle_consider: scope=%s pod=%s transitioned=%s",
                    scope_id, pod_id, transitioned)
        return {"transitioned_to_idle": transitioned}

    # -------------------------------------------------------------- update_pool_config

    async def update_pool_config(
        self,
        scope_id: str,
        pool_config: dict[str, Any],
        pod_spec: dict[str, Any] | None = None,
    ) -> dict[str, bool]:
        """config_sync/refresh 主动刷新（场景 M）：HSET 覆盖（幂等），立即生效。

        A 类变更附带 pod_spec：同时刷新 deploy_ver / pod_spec_json →
        autoscale 补位的新暖 Pod 用新 deploy 字段。mapping 永不含 generation
        ——代次只经 bump_generation 单调递增，config_sync 推送不重置。
        session_ttl 进 config 供排空 deadline 计算与后续读点。
        """
        mapping: dict[str, Any] = {
            "min_idle_pods": int(pool_config.get("min_idle_pods", 0)),
            "max_pods": int(pool_config.get("max_pods", 1)),
            "pod_ttl": int(pool_config.get("pod_ttl", 300)),
            "session_ttl": int(pool_config.get("session_ttl", 600)),
            # 退役标记（2026-11）：config_sync 扩散③（被删 scope 推 min_idle=0）
            # 置 1，扩散①/refresh 的正常下发恒置 0（复活即清）。reconcile 的空壳
            # 回收只认这个标记——**不能用 min_idle==0 代替**：按需供给的生效
            # scope 合法地 min_idle=0 且静息时零 Pod，误删它的 config 会让下一次
            # route 的 acquire 拿到 no_config 而冷启失败。
            "retired": 1 if pool_config.get("retired") else 0,
        }
        if pod_spec is not None:
            mapping["deploy_ver"] = _deploy_ver(pod_spec)
            mapping["pod_spec_json"] = _stored_spec_json(pod_spec)
        await self.state.save_scope_config(scope_id, mapping)
        # ---- 日落排空纪元戳记（2026-09-17 优雅排空）：
        # 本次推送后仍有版本(A 类 sync)或代次(refresh / 路由性排除已先 bump)
        # 落后的注册 Pod
        # → 它们已被/将被软摘出候选集,戳 drain_until = now + session_ttl;
        # 期间容量上限 +SURGE_MARGIN(reclaim 对应延后回收)。**纪元已活跃则不
        # 重戳**——首因下发(refresh 的 bump / A 类的换版)定窗口,后续不改变
        # ver/gen 的下发(B 类纯池参数)不延长;排空中的 refresh 本就被闸门 409
        # 拦住到不了这里。无落后 Pod 不戳(空 scope/B 类不得激活 surge)。
        # 检出读注册表不读候选集,与软摘除的先后顺序无关。
        if (await self.state.drain_until(scope_id) is None
                and await self.state.has_lagged_pods(scope_id)):
            ttl = int(pool_config.get("session_ttl", 600))
            deadline = now_ts() + ttl
            await self.state.set_drain_until(
                scope_id, deadline, ttl + DRAIN_SLACK_S)
            logger.info(
                "sunset drain epoch: scope=%s drain_until=%d window=%ds "
                "(lagged pods keep serving sessions until deadline)",
                scope_id, deadline, ttl,
            )
        logger.info("update_pool_config: scope=%s fields=%s", scope_id, sorted(mapping))
        return {"updated": True}

    async def bump_generation(self, scope_id: str) -> int:
        """config_refresh 的代次日落（facade 出口）：scope 代次 +1，返回新代次。

        效果：现有 Pod 的 generation 全部落后于 config → LUA_ACQUIRE 不再复用、
        _current_version_idle 判 stale（reclaim 按排空窗口延后回收、autoscale
        重建；排空纪元由随后的 update_pool_config 推送戳记）。
        """
        generation = await self.state.bump_generation(scope_id)
        logger.info("bump_generation: scope=%s generation=%d", scope_id, generation)
        return generation

    async def sunset_pending_pods(self, scope_id: str) -> list[str]:
        """日落中间态判定（config_refresh 前置闸门）：scope 注册 Pod 中代次
        落后于当前配置代次的，按 pod_id 排序返回。

        判据是 **generation** 而非 deploy_ver——refresh 不改配置值，上一轮
        refresh 日落的老代 Pod 只能按代次识别（版本判定对它们失明）。busy
        排空中与 idle 待回收一并计入；info 已缺失的幽灵无法归因，不计入。
        两侧代次同为缺省（""）视为一致——从未 refresh 过的 scope 零行为变化。
        注意调用方（config_store._config_refresh_locked）会再过滤掉仍在 SM
        候选集内的 Pod——日落 ZREM 与并发 follower REGISTER 竞态重入集的
        老代 Pod 还在合法服务，不等它（2026-09-15 e2e 实测 409 连坐病理）。
        """
        current = (await self.state.load_scope_config(scope_id)).get("generation") or ""
        declared = set(await self.state.declared_names(scope_id))
        pending: list[str] = []
        for pod_id in await self.state.pod_ids(scope_id):
            if pod_id in declared:
                # 外部 Pod 代次无关(routing 模式):不豁免则空闲外部 Pod 不在
                # SM 候选集、调用方的候选集过滤救不了它,refresh 永久 409
                continue
            info = await self.state.pod_info(pod_id)
            if not info:
                continue
            if (info.get("generation") or "") != current:
                pending.append(pod_id)
        return sorted(pending)

    # -------------------------------------------------------------- cleanup

    async def cleanup(self, namespace: str | None, label_selector: str | None) -> int:
        """运维批删（灾难恢复 / 重部署 / 清孤儿）。不操作 Redis 编排态；
        被删 Pod 由 watch/reconcile 兜底发现（NotFound → PURGE + notify_pod_dead），
        清完后 autoscale 重建 min_idle_pods。"""
        if self.deploy_mode == "adx":
            raise InvalidParams("cleanup is disabled in adx deploy mode")
        if self.deploy_mode == "routing":
            # routing 模式下 Pod 是客户资产且 SA 无 delete 权限——按 label 批删
            # 既不可达也绝不该发生;显式拒绝优于让 list_pods 撞 403
            raise InvalidParams(
                "cleanup is disabled in routing deploy mode (pods are "
                "customer-managed; deregister via deregister_pods instead)")
        from .models import POD_LABEL_SELECTOR

        ns = namespace or self.k8s.default_namespace
        selector = label_selector or POD_LABEL_SELECTOR
        try:
            pods = await self.k8s.list_pods(ns, selector)
        except Exception as exc:  # noqa: BLE001
            # namespace 不存在（404）→ 无可清资源，返回 0（与 cluster 级
            # 凭据下「list 不存在 ns 得空列表」的行为对齐）；
            # 403（RBAC 越权）等仍快速失败——静默清零会掩盖部署配错。
            # 用 getattr(exc, "status") 判定，避免 local 模式引入 kubernetes_asyncio 依赖。
            if getattr(exc, "status", None) == 404:
                pods = []
            else:
                raise
        cleaned = 0
        for info in pods:
            await self.k8s.delete(info.pod_id, ns)
            cleaned += 1
            # 逐 Pod 留痕：批删中途中断（单个 delete 失败上抛）时能看到删到哪；
            # 低频运维操作，无刷屏风险（k8s.delete 自身明细在 DEBUG）
            logger.info("cleanup deleted pod: pod=%s namespace=%s", info.pod_id, ns)
        logger.warning("cleanup: namespace=%s selector=%s cleaned=%d", ns, selector, cleaned)
        return cleaned

    # -------------------------------------------------------------- 外部供给（routing 模式）

    async def _external_contract(self, scope_id: str) -> dict[str, Any]:
        """从 scope:config 推导外部 Pod 的探测/编址契约（routing 模式）。

        端口/路径不入注册载荷——模板即 agent-server 运行契约（客户 StatefulSet
        须与之一致）；scope 无模板（无 pod_spec_json / 缺 main_container）→ 400。
        推导出的参数在注册时烘焙进 pod:info，存量外部 Pod 的探测契约不随
        后续模板变更漂移（与 full 模式 A 类变更同语义）。
        """
        cfg = await self.state.load_scope_config(scope_id)
        try:
            pod_spec = json.loads(cfg.get("pod_spec_json") or "{}")
        except ValueError:
            pod_spec = {}
        main = pod_spec.get("main_container") if isinstance(pod_spec, dict) else None
        if not isinstance(main, dict):
            raise InvalidParams(
                f"scope {scope_id} has no template (pod_spec missing); cannot "
                f"derive external pod probe contract — config_sync first")
        return {
            "sse_port": main_sse_port(main),
            "health_path": main_health_path(main),
            "sse_path": str(pod_spec.get("sse_path") or "/sse"),
            "namespace": str(pod_spec.get("namespace") or "")
            or self.k8s.default_namespace,
            "deploy_ver": cfg.get("deploy_ver") or "",
        }

    async def _adopt_one(
        self, scope_id: str, name: str, host: str, contract: dict[str, Any],
    ) -> tuple[bool, str]:
        """单外部 Pod 收养内核：HTTP 探测通过即注册入池（注册/收养共用）。

        探测 = GET http://{host}:{sse_port}{health_path}（probe_pod_health 纯
        HTTP 路径，零 K8s 权限——客户环境无任何 pods 权限，这是唯一存活信号）。
        host 兼任 pod_ip 语义：烘焙进 pod:info，健康探测/SSE 编址同源。
        """
        ok = await self.k8s.probe_pod_health(
            pod_id=name, namespace=contract["namespace"], pod_ip=host,
            sse_port=contract["sse_port"], health_path=contract["health_path"],
        )
        if not ok:
            return False, ""
        sse_url = self.link_mtls.agentserver_url(
            pod_id=name, namespace=contract["namespace"],
            port=contract["sse_port"], path=contract["sse_path"], pod_ip=host,
        )
        await self.state.register_pod(
            pod_id=name, scope_id=scope_id, pod_sse_url=sse_url, pod_ip=host,
            namespace=contract["namespace"], deploy_ver=contract["deploy_ver"],
            deploy_token="", idle_flag=True, now=now_ts(),
            sse_port=contract["sse_port"],
            health_path=contract["health_path"], external=True,
        )
        logger.info("external pod adopted: scope=%s pod=%s host=%s url=%s",
                    scope_id, name, host, sse_url)
        return True, sse_url

    async def register_pods(
        self, scope_id: str, pods: list[dict[str, Any]] | None,
    ) -> dict[str, Any]:
        """POST /api/session/register_pods（routing 模式专用）。

        声明持久化（先写后注册，未就绪/崩溃由 adopt 循环自愈）+ 逐个探测：
        通过 → REGISTER(external=1, idle_flag=True) 入暖池；不通 → pending。
        幂等：已注册 Pod 跳过（防在用 Pod 被 idle_flag=1 重放误标空闲）；
        同名重注册 = 覆盖声明（host 变更即更新）。
        """
        if self.deploy_mode != "routing":
            raise InvalidParams(
                "register_pods is only available in routing deploy mode "
                "(AGENT_RUNTIME_DEPLOY_MODE=routing)")
        if not scope_id or key_unsafe(scope_id) or ":" in scope_id:
            raise InvalidParams(f"invalid scope_id: {scope_id!r}")
        entries: list[tuple[str, str]] = []
        seen: set[str] = set()
        for item in pods or []:
            record = item if isinstance(item, dict) else {}
            name = str(record.get("name") or "").strip()
            host = str(record.get("host") or "").strip()
            if not name or not host:
                raise InvalidParams(
                    f"each pods entry requires non-empty name and host, got {item!r}")
            if key_unsafe(name) or ":" in name:
                raise InvalidParams(f"pod name unsafe for redis keys: {name!r}")
            if "/" in host or any(c.isspace() for c in host):
                raise InvalidParams(
                    f"host must be a bare hostname (no spaces/slashes): {host!r}")
            if name in seen:
                continue
            seen.add(name)
            entries.append((name, host))
        if not entries:
            raise InvalidParams("pods must be a non-empty list")
        contract = await self._external_contract(scope_id)
        now = now_ts()
        await self.state.add_declared(scope_id, {
            name: json.dumps({"host": host, "declared_ts": now},
                             ensure_ascii=False)
            for name, host in entries
        })
        registered_ids = set(await self.state.pod_ids(scope_id))
        registered: list[dict[str, str]] = []
        already: list[str] = []
        pending: list[dict[str, str]] = []
        for name, host in entries:
            info = await self.state.pod_info(name)
            if name in registered_ids and info and info.get("scope_id") == scope_id:
                already.append(name)
                continue
            ok, sse_url = await self._adopt_one(scope_id, name, host, contract)
            if ok:
                registered.append({"pod": name, "pod_sse_url": sse_url})
            else:
                pending.append({"pod": name, "reason": "probe_failed"})
        logger.info(
            "register_pods: scope=%s declared=%d registered=%d "
            "already=%d pending=%d",
            scope_id, len(entries), len(registered), len(already), len(pending))
        return {
            "scope_id": scope_id,
            "registered": registered,
            "already_registered": already,
            "pending": pending,
        }

    async def deregister_pods(
        self, scope_id: str, pods: list[str] | None,
    ) -> dict[str, Any]:
        """POST /api/session/deregister_pods：驱逐会话并注销（绝不物理删）。

        注销是显式管理动作：Pod 上活跃会话直接驱逐（gateway 重路由），无
        force 参数/无 POD_IN_USE 拒绝分支——响应回报驱逐数。
        """
        if self.deploy_mode != "routing":
            raise InvalidParams(
                "deregister_pods is only available in routing deploy mode "
                "(AGENT_RUNTIME_DEPLOY_MODE=routing)")
        names = [str(n or "").strip() for n in (pods or [])]
        names = [n for n in names if n]
        if not scope_id or not names:
            raise InvalidParams(
                "deregister_pods requires scope_id and non-empty pods")
        evicted: list[str] = []
        deregistered: list[str] = []
        for name in names:
            await self.state.remove_declared(scope_id, [name])
            info = await self.state.pod_info(name)
            if info and info.get("scope_id") == scope_id:
                await self.state.purge(name)
                if self.sm_facade is not None:
                    try:
                        result = await self.sm_facade.notify_pod_dead(name)
                        evicted.extend(result.get("invalidated", []))
                    except Exception:  # noqa: BLE001 - 30s reconcile 兜底重试
                        logger.exception(
                            "notify_pod_dead failed during deregister: pod=%s",
                            name)
            deregistered.append(name)
        logger.info(
            "deregister_pods: scope=%s pods=%s evicted_sessions=%d",
            scope_id, deregistered, len(evicted))
        return {"deregistered": deregistered, "evicted_sessions": len(evicted)}

    async def adopt_declared(self, scope_id: str) -> tuple[int, int]:
        """收养一拍（reconcile 调用）：declared ∖ 已注册 → 探测 → 注册。

        StatefulSet 同名重建场景：Pod 判死后被 PURGE（声明仍在），重建完成
        后 host 解析到新 IP、探测通过、本方法重新注册——全程无人工。
        返回 (adopted, pending)；scope 无模板时上抛 InvalidParams（调用方
        per-scope 隔离捕获）。
        """
        contract = await self._external_contract(scope_id)
        registered = set(await self.state.pod_ids(scope_id))
        adopted = pending = 0
        for name, raw in (await self.state.declared_entries(scope_id)).items():
            if name in registered:
                continue
            try:
                meta = json.loads(raw)
                host = str(meta.get("host") or "")
            except ValueError:
                logger.warning(
                    "declared entry corrupt, skip: scope=%s pod=%s", scope_id, name)
                continue
            if not host:
                continue
            ok, _ = await self._adopt_one(scope_id, name, host, contract)
            if ok:
                adopted += 1
            else:
                pending += 1
        return adopted, pending

    # -------------------------------------------------------------- 幂等缓存

    async def known_scope_ids(self) -> list[str]:
        """RM 已知 scope 枚举（facade 出口；config_sync drain 收敛用）。"""
        return await self.state.known_scope_ids()

    async def _idem_get(self, request_id: str) -> dict[str, str] | None:
        key = f"{self.state.prefix}idem:{request_id}"
        raw = await self.state.redis.get(key)
        if not raw:
            return None
        text = raw.decode() if isinstance(raw, (bytes, bytearray)) else raw
        try:
            value = json.loads(text)
        except ValueError:
            logger.warning(
                "idem cache corrupt, ignoring: request=%s raw_prefix=%r",
                request_id, text[:80],
            )
            return None
        # 存活校验：缓存的 Pod 可能已被 watch/reclaim 判死 PURGE——回放死 Pod
        # 会在 SM 侧复活注册并持续喂死地址给重试客户端。判死则弃缓存走全新
        # acquire（成功后覆盖写回）。
        pod_id = value.get("pod_id", "")
        if pod_id and not await self.state.pod_info(pod_id):
            logger.warning(
                "acquire idem cache stale (pod purged), ignoring: request=%s pod=%s",
                request_id, pod_id,
            )
            await self.state.redis.delete(key)
            return None
        # 命中即续期（重试窗口内反复回放）
        await self.state.redis.expire(key, ACQUIRE_IDEM_TTL)
        return value

    async def _idem_put(self, request_id: str, result: dict[str, str]) -> None:
        await self.state.redis.set(
            f"{self.state.prefix}idem:{request_id}",
            json.dumps(result), ex=ACQUIRE_IDEM_TTL,
        )


def monotonic_now() -> float:  # 供 sweeper 测试注入时间
    return time.monotonic()
