# coding: utf-8
"""Session Manager route/touch 编排（SM 设计 §5.2 / §5.3）。

route 主循环：幂等回放（handler 层）→ resolve + 亲和持有判定 → LUA_ROUTE_PLACE
原子仲裁 →
- refresh/placed：读 pod sse_url 返回 gateway（数据面直连，SM 旁路）；
- rebind：绑定已被惰性回收（过期/Pod 注册消失）→ 换 first-fit 结果重试；
- scope_full：场景 F 快失败——立即 503 SCOPE_FULL + retry_after，不排队不订阅
  （有界等待 2026-09 已整体拆除：redis-py asyncio RedisCluster 无 pubsub 实现，
  见 .agents/agent-docs/features/2026-09-scope-full-fastfail.md；背压 = gateway 指数退避）；
- need_acquire：调 rm_facade.acquire 扩 +1 Pod → register_pod 登记候选集 → 重跑。

**scope 亲和保持**（2026-09-scope-affinity-hold，#152）：已有绑定的会话维持绑定
scope，不按重算规则即时迁移；重排零打扰，禁用/失权经 RM 排空窗口有界回收。

**单次 route 总预算**：need_acquire 分支一轮可触发完整 deploy（ready_timeout
默认 300s），无总预算时单请求可阻塞 max_pods×ready_timeout 且期间持续扩
Pod——主循环以**推导式总预算**（`template.ready_timeout + 余量`）每圈校验，
超则 503（粗化 NoPodAvailable，WARNING 留真因）。冷启动相容性：超预算后 RM
acquire 仍在后台完成并落 idem 缓存（TTL 60s），gateway 同 request_id 重试即
幂等回放结果。
"""

from __future__ import annotations

import logging
import time
from typing import Any

from ..errors import (
    AgentRuntimeError,
    DEFAULT_RETRY_AFTER,
    DeployFailed,
    InvalidParams,
    MaxPodsReached,
    NoPodAvailable,
    PodsStartingUp,
    ScopeFull,
)
from ..util import key_unsafe, now_ts
from .config_store import ConfigStore
from .state import SessionState

logger = logging.getLogger("agent_runtime.session_manager")

# 过载参数（SM 设计 §7 默认表；可被 settings 覆盖）
ROUTE_BUDGET_MARGIN_SEC = 10.0        # 总预算推导余量（acquire 收尾/仲裁重跑）

# routing 供给模式（AGENT_RUNTIME_DEPLOY_MODE=routing）的 route_place 判满
# 哨兵：LUA_ROUTE_PLACE 第 7 步按 SM 候选集 ZCARD(#pods) 与 max_pods 比较判
# scope_full，而空闲 Pod 被 LUA_SWEEP_IDLE_NOTIFY ZREM 出候选集（候选数 ≈ 忙
# Pod 数）——外部注册数超过派生 max_pods(⌈sc/pc⌉) 时会假判满且永不出
# need_acquire，idle 外部 Pod 被搁死。routing 模式容量治理移交声明表（注册
# 多少可用多少），此检查旁路；scope_concurrency/pod_concurrency 两级闸门
# 照常生效，RM LUA_ACQUIRE 的 max 检查照旧兜底（全忙无 idle → max_reached）
ROUTING_MAX_PODS_SENTINEL = 10**9


class SessionOrchestrator:
    """route / touch 业务编排（无进程内状态；全部状态在 Redis）。"""

    def __init__(
        self,
        sm_state: SessionState,
        config_store: ConfigStore,
        rm_facade: Any,                      # ResourceManagerFacade（进程内）
        *,
        default_session_ttl: int = 60,
        telemetry: Any = None,               # ScopeTelemetryBuffer(评估计数;None=旧测试)
        deploy_mode: str = "full",           # full | routing（AGENT_RUNTIME_DEPLOY_MODE）
    ) -> None:
        self.state = sm_state
        self.config = config_store
        self.rm = rm_facade
        self.default_session_ttl = default_session_ttl
        self.telemetry = telemetry
        self.deploy_mode = deploy_mode

    # -------------------------------------------------------------- route

    async def route(
        self,
        request_id: str,
        session_id: str,
        group_id: str,
        bot_id: str,
        user_id: str | None = None,
        *,
        new_turn: bool = False,
    ) -> dict[str, str]:
        """同步路由 + 占额度（关键路径）。返回 {pod_sse_url, pod_id}。"""
        if not (session_id and group_id and bot_id and user_id):
            raise InvalidParams(
                f"route requires session_id/group_id/bot_id/user_id, got "
                f"session_id={session_id!r} group_id={group_id!r} "
                f"bot_id={bot_id!r} user_id={user_id!r}"
            )
        if key_unsafe(session_id):
            # session_id 进键名（session:{sid}）：含 {/} 会破坏 hash tag 同槽性
            raise InvalidParams(
                f"session_id must not contain '{{' or '}}': {session_id!r}"
            )
        # 路由匹配：按 (index, scope_id) 序 first-fit 命中下发 scope（快照求值）
        scope_id, template = await self.config.resolve(user_id, group_id, bot_id)
        # scope 亲和保持（2026-09-scope-affinity-hold，#152）：已有绑定则维持绑定
        # scope（Pod 存活在 Lua 内原子判定），不按每请求重算的 first-fit 即时迁移
        # 存量会话——优先级重排对旧会话零打扰；禁用/失权/删 scope 由 config_sync
        # 触发 gen bump → RM 排空窗口有界回收，Pod 消失后 ROUTE_PLACE 返回
        # rebind，届时才按新规则重新放置。first-fit 只决定新会话（与 rebind 后）
        # 的去处。refresh 分支只消费 expiry/session_ttl，闸门参数走不进去。
        binding = await self.state.session_hash(session_id)
        target_scope = scope_id
        sttl = template.session_ttl
        if binding and binding.get("scope_id") and binding.get("pod_id"):
            target_scope = binding["scope_id"]
            if target_scope != scope_id:
                _, btpl = await self.config.scope_template(target_scope)
                if btpl is not None:
                    sttl = btpl.session_ttl
                else:
                    # scope/模板已从快照消失：回退绑定哈希留存的 session_ttl
                    stored = str(binding.get("session_ttl") or "").strip()
                    if stored.isdigit() and int(stored) > 0:
                        sttl = int(stored)
        # total_deadline（总预算）：扩容 + 重仲裁全链 = ready_timeout + 余量。
        # 封的是 need_acquire 无上界循环（一轮可触发完整 deploy），非冷启动
        # 本身；超预算 503 后 RM acquire 照常完成并落 idem 缓存，同
        # request_id 重试幂等回放（见模块 docstring）。
        total_budget = (
            float(template.ready_timeout or 0) + ROUTE_BUDGET_MARGIN_SEC
        )
        total_deadline = time.monotonic() + total_budget
        t0 = time.monotonic()

        # per-scope 评估计数(resolve 之后 scope 已知;纯内存,绝不反噬业务)
        route_ok = False
        route_code: str | None = None
        acquire_round = 0
        # routing：本请求已向 RM 要过、试过的 pod_id。peer-reuse 可能反复
        # 交回同一台已满机——只有「又拿到已试过的同一台」才快失败；换机 /
        # 刚回暖拿到新 pod_id 仍允许再 acquire（细于 acquire_round>=1）。
        tried_pods: set[str] = set()
        try:
            while True:
                # 总预算：need_acquire 一轮可触发完整 deploy（ready_timeout 量级），
                # 无总预算时单请求可阻塞 max_pods×ready_timeout 且持续扩 Pod。
                if time.monotonic() >= total_deadline:
                    # 对外粗化 NO_POD_AVAILABLE（acquire 侧惯例，映射前留真因）——
                    # 预算只在 need_acquire 路径耗尽，语义即「预算内未扩出 Pod」
                    logger.warning(
                        "route: total budget exhausted: scope=%s request_id=%s "
                        "budget=%.0fs (ready_timeout=%ss + margin %.0fs)",
                        scope_id, request_id, total_budget,
                        template.ready_timeout, ROUTE_BUDGET_MARGIN_SEC,
                    )
                    raise NoPodAvailable(
                        f"scope {scope_id} route budget exhausted "
                        f"({total_budget:.0f}s = ready_timeout "
                        f"{template.ready_timeout}s + margin, acquire included)",
                        retry_after=DEFAULT_RETRY_AFTER,
                    )
                now = now_ts()
                action, pod_id = await self.state.route_place(
                    session_id=session_id,
                    scope_id=target_scope,
                    expiry_ts=now + sttl,
                    session_ttl=sttl,
                    scope_concurrency=template.scope_concurrency,
                    pod_concurrency=template.pod_concurrency,
                    # routing 模式旁路派生 max_pods 判满（见 ROUTING_MAX_PODS_
                    # SENTINEL 注释）；full 模式行为不变
                    max_pods=(
                        ROUTING_MAX_PODS_SENTINEL
                        if self.deploy_mode == "routing" else template.max_pods
                    ),
                    now=now,
                    new_turn=new_turn,
                )

                if action == "rebind":
                    # 绑定已被惰性回收（过期/Pod 注册消失）：换 first-fit 结果重试。
                    # 曾见绑定的调用内不落放置（防向已禁用/删除 scope 重部署）
                    if target_scope != scope_id:
                        target_scope = scope_id
                        sttl = template.session_ttl
                    continue

                if action in ("refresh", "placed"):
                    sse_url = await self.state.pod_sse_url(target_scope, pod_id)
                    if not sse_url:
                        # 极端竞态：Pod 刚被 notify_pod_dead 清理。ROUTE_PLACE 的
                        # refresh 分支有 info 存活守卫，下一轮会惰性回收死绑定并
                        # 重新放置（continue 不构成自旋）
                        logger.warning(
                            "route: pod info missing, retrying: scope=%s pod=%s "
                            "session=%s action=%s", target_scope, pod_id, session_id, action,
                        )
                        continue
                    logger.info(
                        "route: session=%s scope=%s pod=%s action=%s "
                        "request_id=%s duration_ms=%.1f",
                        session_id, target_scope, pod_id, action,
                        request_id, (time.monotonic() - t0) * 1000,
                    )
                    route_ok = True
                    return {"pod_sse_url": sse_url, "pod_id": pod_id}

                if action == "scope_full":
                    # 场景 F 快失败：Lua 闸门即唯一仲裁，被拒者毫秒级返回。
                    # DEBUG 足矣——metrics 中间件每请求已带 error_code=SCOPE_FULL
                    # 的 INFO 汇总，过载风暴下此处再 INFO 会双份刷屏
                    logger.debug(
                        "route: scope full, fast-fail: scope=%s request=%s "
                        "scope_concurrency=%d",
                        target_scope, request_id, template.scope_concurrency,
                    )
                    raise ScopeFull(
                        f"scope {target_scope} at concurrency limit "
                        f"({template.scope_concurrency})",
                        retry_after=DEFAULT_RETRY_AFTER,
                    )

                # action == "need_acquire"：现有 Pod 全满且未达 max_pods → RM 扩 +1
                if target_scope != scope_id:
                    # 防御：hold 态不该到达此处（仅 hash 被并发 DEL 的缝隙）——
                    # 先归位再扩容，避免把 resolved 模板的 pod_spec 推进持有
                    # scope 的 RM 配置
                    target_scope = scope_id
                    sttl = template.session_ttl
                if self.telemetry is not None:
                    self.telemetry.observe_acquire(target_scope, "need_acquire")
                # acquire is not a session-slot reservation. Another route may
                # fill the returned Pod before our next placement. Reusing its
                # idem key here would replay that full Pod forever. Give each
                # completed allocation its own deterministic key, so retries
                # of the same route still replay rather than duplicate deploys.
                acquire_id = (
                    request_id if acquire_round == 0 or not request_id
                    else f"{request_id}:acquire:{acquire_round}"
                )
                pod_id, sse_url = await self._acquire_pod(
                    target_scope, template, acquire_id
                )
                # routing：RM 不读 SM 闸门，peer-reuse 可能交回已满机。
                # 同一 pod_id 再交回 → 真耗尽（防同机空转）；新 pod_id 放行。
                if self.deploy_mode == "routing" and pod_id in tried_pods:
                    logger.warning(
                        "route: routing re-acquired tried pod → exhausted: "
                        "scope=%s request=%s pod=%s tried=%s",
                        target_scope, request_id, pod_id, sorted(tried_pods),
                    )
                    raise NoPodAvailable(
                        f"scope {target_scope} 外部供给池已耗尽（routing 模式），"
                        f"请扩容 StatefulSet 并注册新 Pod",
                        retry_after=DEFAULT_RETRY_AFTER,
                    )
                if self.deploy_mode == "routing":
                    tried_pods.add(pod_id)
                acquire_round += 1
                await self.state.register_pod(
                    target_scope, pod_id, sse_url, template.deploy_ver()
                )
                # 重跑 ROUTE_PLACE：由 Lua 原子争抢空位，不假设 acquire 预留了容量。
        except AgentRuntimeError as exc:
            route_code = exc.code
            raise
        finally:
            if self.telemetry is not None:
                self.telemetry.observe_route(target_scope, route_ok, route_code)

    # -------------------------------------------------------------- 内部

    async def _acquire_pod(
        self, scope_id: str, template: Any, request_id: str
    ) -> tuple[str, str]:
        """调 RM 扩 +1 Pod；RM 异常映射为对外 NO_POD_AVAILABLE(503)。"""
        t0 = time.monotonic()
        try:
            acquired = await self.rm.acquire(
                scope_id=scope_id,
                pod_spec=template.deploy_subset(),
                pool_config=template.pool_config(),
                request_id=request_id,
            )
        except PodsStartingUp as exc:
            # 冷启动中：deploy 在飞 + follower 等待室满/超时——新 Pod 稍后即有，
            # 非 max_pods 封顶。文案按冷启动措辞（客户端可见），真因进
            # mapped_from 日志（2026-09-21 wmq 实录：pc=1 时此类被误标
            # "reached max_pods=400"，而实际 total 远未达上限，误导排障）
            logger.warning(
                "acquire mapped to NO_POD_AVAILABLE: scope=%s mapped_from=%s "
                "request_id=%s detail=%s",
                scope_id, exc.code, request_id, exc,
            )
            raise NoPodAvailable(
                f"scope {scope_id} Pod 冷启动中，暂时没有可用 Pod，请稍后再试",
                retry_after=DEFAULT_RETRY_AFTER,
            ) from exc
        except MaxPodsReached as exc:
            # 达 max_pods：总容量已 ≥ scope 预算，只能等额度释放。
            # 对外错误码粗化为 NO_POD_AVAILABLE——映射前留真因，客户端侧不可见。
            # routing 模式换外部供给措辞（容量到顶需扩 StatefulSet 注册新地址，
            # 非「等部署」——语义对调用方排障至关重要）
            logger.warning(
                "acquire mapped to NO_POD_AVAILABLE: scope=%s mapped_from=%s "
                "request_id=%s detail=%s",
                scope_id, exc.code, request_id, exc,
            )
            if self.deploy_mode == "routing":
                raise NoPodAvailable(
                    f"scope {scope_id} 外部供给池已耗尽（routing 模式），"
                    f"请扩容 StatefulSet 并注册新 Pod",
                    retry_after=DEFAULT_RETRY_AFTER,
                ) from exc
            raise NoPodAvailable(
                f"scope {scope_id} reached max_pods={template.max_pods}",
                retry_after=DEFAULT_RETRY_AFTER,
            ) from exc
        except DeployFailed as exc:
            logger.warning(
                "acquire mapped to NO_POD_AVAILABLE: scope=%s mapped_from=%s "
                "request_id=%s detail=%s",
                scope_id, exc.code, request_id, exc,
            )
            raise NoPodAvailable(
                f"deploy failed for scope {scope_id}: {exc}",
                retry_after=DEFAULT_RETRY_AFTER,
            ) from exc
        logger.info(
            "route acquired pod: scope=%s pod=%s duration_ms=%.1f",
            scope_id, acquired["pod_id"], (time.monotonic() - t0) * 1000,
        )
        return acquired["pod_id"], acquired["pod_sse_url"]

    # -------------------------------------------------------------- rebind

    async def rebind(
        self, request_id: str, from_session_id: str, to_session_id: str | None,
    ) -> dict[str, str]:
        """session.create 真实 id 回填：把临时 key 的槽位原子搬给真实 id。

        gateway 在把 create 响应交还调用方**之前**调用（时序保证：客户端拿到
        真实 id 时改绑已完成，chat.send 不可能抢先）。``to_session_id`` 为空 =
        驱逐（create 失败立即释放槽位，不等 session_ttl）。

        幂等性由 Lua 语义保证（from 不存在 → noop；to 已有绑定 → overtaken
        仅清 from），不依赖 request_id 缓存——单次 EVAL 无副作用重放风险。
        """
        if not from_session_id:
            raise InvalidParams("rebind requires from_session_id")
        if key_unsafe(from_session_id):
            raise InvalidParams(
                f"from_session_id must not contain '{{' or '}}': {from_session_id!r}"
            )
        to_sid = str(to_session_id or "").strip()
        if to_sid and key_unsafe(to_sid):
            # to 同样进键名（session:{to}），必须过同槽性校验
            raise InvalidParams(
                f"to_session_id must not contain '{{' or '}}': {to_sid!r}"
            )
        result = await self.state.rebind(
            from_session_id, to_sid, now_ts(), self.default_session_ttl,
        )
        # 生命周期事件（非热路径），INFO 供排障对齐 gateway 侧 create 日志
        logger.info(
            "rebind: action=%s from=%s to=%s scope=%s pod=%s remaining=%s "
            "request_id=%s",
            result["action"], from_session_id, to_sid or "(evict)",
            result["scope_id"] or "-", result["pod_id"] or "-",
            result["remaining"], request_id,
        )
        return result

    # -------------------------------------------------------------- touch

    async def touch(self, session_id: str) -> bool:
        """保活 / EOS：刷新老化计时；已过期/不存在返回 False（gateway 回退重新 route）。"""
        if not session_id:
            raise InvalidParams("touch requires session_id")
        if key_unsafe(session_id):
            raise InvalidParams(
                f"session_id must not contain '{{' or '}}': {session_id!r}"
            )
        touched, _ = await self.state.touch(
            session_id, now_ts(), self.default_session_ttl
        )
        if touched:
            logger.debug("touch: session=%s touched=%s ttl=%d",
                         session_id, touched, self.default_session_ttl)
        else:
            # 未命中=会话已过期/不存在，gateway 将回退重新 route——生产 INFO 下
            # 必须可见（过期风暴的排障入口）；命中路径保持 DEBUG 防保活刷屏
            logger.info("touch missed: session=%s ttl=%d",
                        session_id, self.default_session_ttl)
        return touched
