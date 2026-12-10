"""agent-runtime 服务组装（唯一可运行壳的核心）。

一个进程、一个 App（prefix /api/session）、两个模块：
- session_manager（持 App，注册 5 个 HTTP handler）
- resource_manager（无 App/端口/prefix，纯进程内 Facade + 后台任务）

两个 SystemContext 指向**同一 Redis + 同一 DB**，仅 key_prefix 不同：
- sm_sysctx（session_manager）—— OrchestratorSystemContext 子类，其
  start()/stop() 一并拉起/停止 rm_sysctx、两 Facade 互绑与全部后台任务
  （后台任务生命周期经 SystemContext 注入，不改 App）。
- rm_sysctx（resource_manager）

App 的 lifespan 只认一个 ctx_factory——返回 sm_sysctx，其余生命周期由其
子类 start()/stop() 级联（开发交接文档 §七「框架/环境」约定）。
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from fastapi import Request
from fastapi.responses import JSONResponse
from openjiuwen_runtime.service import App, SystemContext
from openjiuwen_runtime.service.config import ServiceConfig
from openjiuwen_runtime.service.context import redis_compat

from . import errors as app_errors
from . import redis_lua_mode
from .config import (
    SERVICE_PREFIX,
    AgentRuntimeConfig,
    job_lock_key,
    rm_key_prefix,
    sm_key_prefix,
)
from .evaluation.collector import (
    FLUSH_INTERVAL_SEC,
    FLUSH_TIMEOUT_SEC,
    EvaluationCollector,
    ScopeTelemetryBuffer,
)
from .evaluation.evaluator import Evaluator
from .evaluation.llm import LLMClient
from .evaluation.state import EvaluationState
from .identity_auth import (
    build_identity_auth_middleware,
    get_identity_center_verifier,
    identity_center_url,
    is_internal_control_path,
)
from .link_binding_state import (
    LINK_BINDING_STATE_TABLE_DEF,
    sync_local_link_binding_state,
)
from .link_mtls import LinkMTLSConfig, LinkMTLSError, LinkMTLSMode
from .metrics import MetricsRegistry, request_metrics_middleware
from .resource_manager.facade import ResourceManagerFacade
from .resource_manager.k8s import FakeK8sPodClient, RealK8sPodClient
from .resource_manager.orchestrator import ResourceOrchestrator
from .resource_manager.state import ResourceState
from .resource_manager.sweeper import (
    AUTOSCALE_TICK_TIMEOUT,
    RECLAIM_TICK_TIMEOUT,
    RECONCILE_TICK_TIMEOUT,
    WATCH_TICK_TIMEOUT,
    ResourceSweeper,
)
from .session_manager.config_store import (
    ROUTING_SCOPE_TABLE_DEF,
    SERVICE_CONFIG_CONTAINER_TABLE_DEF,
    SERVICE_CONFIG_TEMPLATE_TABLE_DEF,
    ConfigStore,
)
from .session_manager.facade import SessionManagerFacade
from .session_manager.handlers import register_handlers
from .session_manager.orchestrator import SessionOrchestrator
from .session_manager.periodic_refresh import (
    PERIODIC_REFRESH_INTERVAL_SEC,
    PeriodicRefresher,
)
from .session_manager.state import SessionState
from .session_manager.sweeper import SessionSweeper
from .visualization_api import register_visualization_api

logger = logging.getLogger("agent_runtime")

# 业务错误码 → HTTP 状态注册（幂等）
app_errors.register_codes()

# 各后台 job 单次 tick 上限（防 redis/k8s IO 抖动挂死 _run_forever 循环；
# 正常 tick 远低于这些值，超时取消本拍记日志、下一拍重试）：
# - sm_sweep：到期 evict（≤1000/拍）+ 空 Pod 扫描，纯 redis 快操作；
# - rm_* 四项：取 sweeper 的权威常量（tick 级执行锁 TTL 由同一组常量派生，
#   两处各写一份必漂移——2026-11 事故里 reclaim 的锁 TTL=2s 而单拍上限 60s）。
TICK_TIMEOUTS = {
    "sm_sweep": 30,
    "rm_autoscale": AUTOSCALE_TICK_TIMEOUT,
    "rm_reclaim": RECLAIM_TICK_TIMEOUT,
    "rm_watch": WATCH_TICK_TIMEOUT,
    "rm_reconcile": RECONCILE_TICK_TIMEOUT,
    # sys_sample：逐 scope 单键读写,快操作
    "sys_sample": 30,
    # sys_eval：LLM timeout(默认 60s,eval_llm_timeout 可调但须小于此值)
    # + 规则计算 + 采样窗口读,120 留余量
    "sys_eval": 120,
    # periodic_refresh：按模板日落可能逐 scope bump + soft-remove
    "periodic_refresh": 300,
}


def build_resources(
    settings: ServiceConfig,
    arc: AgentRuntimeConfig,
    link_mtls: LinkMTLSConfig | None = None,
) -> tuple[Any, Any, Any]:
    """构造共享物理资源（redis client / db handler / k8s client）。

    server 模式：真 Redis（from_url）+ MySQL + kubernetes_asyncio；
    local 模式：进程内 fakeredis + SQLite + FakeK8s（仅供开发调试）。
    """
    if arc.mode == "local":
        import os

        from fakeredis.aioredis import FakeRedis
        from openjiuwen_runtime.foundation.db import SQLiteHandler

        redis_client = FakeRedis()
        # 文件型 SQLite（:memory: 在连接池下会丢表；local 模式仅供开发调试）
        db = SQLiteHandler(
            os.getenv("AGENT_RUNTIME_SQLITE_PATH", "./agent_runtime_local.db")
        )
        if arc.deploy_mode == "subprocess":
            # 轻量单机形态：进程级拉起 AgentServer（无 K8s 依赖）
            from .resource_manager.subprocess_client import SubprocessPodClient

            k8s: Any = SubprocessPodClient(default_namespace=arc.default_namespace)
        else:
            k8s = FakeK8sPodClient(default_namespace=arc.default_namespace)
        return redis_client, db, k8s

    from openjiuwen_runtime.service.bootstrap import (
        build_db_handler,
        build_redis_client,
    )

    redis_client = build_redis_client(settings)
    db = build_db_handler(settings)
    if db is None:
        raise RuntimeError(
            "agent-runtime server 模式必须配置 DB"
            "（OPENJIUWEN_SERVICE_DB_TYPE=mysql|postgresql）"
        )
    if arc.deploy_mode == "subprocess":
        from .resource_manager.subprocess_client import SubprocessPodClient

        k8s = SubprocessPodClient(default_namespace=arc.default_namespace)
    else:
        k8s = RealK8sPodClient(
            kubeconfig=arc.kubeconfig,
            default_namespace=arc.default_namespace,
            link_mtls_config=link_mtls,
            health_probe_timeout=arc.health_probe_timeout,
        )
    return redis_client, db, k8s


class OrchestratorSystemContext(SystemContext):
    """SM 侧 SystemContext：级联管理 RM ctx + Facade + 后台任务的生命周期。"""

    def __init__(
        self,
        *,
        redis_client: Any,
        db: Any,
        k8s: Any,
        settings: ServiceConfig,
        arc: AgentRuntimeConfig,
        link_mtls: LinkMTLSConfig | None = None,
        instance_id: str | None = None,
        owns_resources: bool = True,
    ) -> None:
        super().__init__(
            redis=redis_client,
            db=db,
            settings=settings,
            key_prefix=sm_key_prefix(),
            table_definitions=[
                SERVICE_CONFIG_TEMPLATE_TABLE_DEF,
                SERVICE_CONFIG_CONTAINER_TABLE_DEF,
                ROUTING_SCOPE_TABLE_DEF,
                LINK_BINDING_STATE_TABLE_DEF,
            ],
            instance_id=instance_id,
            _owns_db=owns_resources,
            _owns_redis=owns_resources,
        )
        # RM ctx：共享 redis/db（不重复持有），仅前缀不同。_owns_db=False 必须
        # 显式传：框架缺省语义是「传了 db 即拥有」——不传则 start() 会对共享
        # DB handler 二次 init_database()+connect()（重建 engine、旧池泄漏一条
        # 连接），stop() 会 dispose 掉 SM ctx 还在用的共享 engine。
        self.rm_sysctx = SystemContext(
            redis=redis_client,
            db=db,
            settings=settings,
            key_prefix=rm_key_prefix(),
            instance_id=self.instance_id,
            logger=self.logger,
            _owns_db=False,
            _owns_redis=False,
        )
        self.arc = arc
        self.link_mtls = link_mtls or LinkMTLSConfig.from_env()
        self.k8s = k8s
        self._jobs: list[Any] = []
        self._bind_modules()

    # -------------------------------------------------------------- 组装

    def _bind_modules(self) -> None:
        """两模块互绑（先构造后绑定破解循环引用）。"""
        sm_state = SessionState(self.redis)
        rm_state = ResourceState(self.redis)

        # 评估域:计数缓冲(热路径内存)+ 采集器 + 评估器(键前缀独立 hash tag)
        eval_state = EvaluationState(self.redis)
        telemetry = ScopeTelemetryBuffer()

        self.sm_facade = SessionManagerFacade(sm_state)

        rm_orchestrator = ResourceOrchestrator(
            rm_state, self.k8s, telemetry=telemetry, link_mtls_config=self.link_mtls,
            deploy_mode=self.arc.deploy_mode, sm_facade=self.sm_facade,
        )
        self.rm_facade = ResourceManagerFacade(rm_orchestrator)

        self.sm_config_store = ConfigStore(
            self.db,
            sm_state,
            push_pool_config=self.rm_facade.update_pool_config,
            known_rm_scopes=self.rm_facade.known_scope_ids,
            bump_generation=self.rm_facade.bump_generation,
            sunset_pending_pods=self.rm_facade.sunset_pending_pods,
            declared_pods=self.rm_facade.declared_pods,
            drop_declared=self.rm_facade.drop_declared,
        )
        self.sm_orchestrator = SessionOrchestrator(
            sm_state,
            self.sm_config_store,
            self.rm_facade,
            default_session_ttl=self.arc.default_session_ttl,
            telemetry=telemetry,
            deploy_mode=self.arc.deploy_mode,
        )
        self.sm_sweeper = SessionSweeper(sm_state, self.rm_facade)
        self.periodic_refresher = PeriodicRefresher(
            self.sm_config_store, sm_state)
        self.rm_sweeper = ResourceSweeper(
            rm_state,
            self.k8s,
            self.sm_facade,
            orchestrator=rm_orchestrator,
            event_sink=eval_state.bump_event,
            deploy_mode=self.arc.deploy_mode,
        )
        self.eval_state = eval_state
        self.eval_telemetry = telemetry
        self.eval_collector = EvaluationCollector(
            eval_state=eval_state,
            sm_state=sm_state,
            rm_state=rm_state,
        )
        self.evaluator = Evaluator(
            collector=self.eval_collector,
            llm=LLMClient.from_arc(self.arc),
            state=eval_state,
            arc=self.arc,
            instance_id=self.instance_id,
        )
        self._telemetry_task: asyncio.Task | None = None
        self._reindex_task: asyncio.Task | None = None

    def _build_jobs(self) -> list[Any]:
        """全部后台任务（tick 级选主锁；多副本全局单副本执行写操作）。"""
        arc = self.arc
        jobs = [
            self.create_single_leader_job(
                name="sm_sweep",
                on_tick=self.sm_sweeper.sweep_once,
                interval_sec=arc.sweep_interval,
                lock_key=job_lock_key("sm_sweep"),
                tick_timeout_sec=TICK_TIMEOUTS["sm_sweep"],
            ),
            self.rm_sysctx.create_single_leader_job(
                name="rm_autoscale",
                on_tick=self.rm_sweeper.autoscale_once,
                interval_sec=arc.autoscale_interval,
                lock_key=job_lock_key("rm_autoscale"),
                tick_timeout_sec=TICK_TIMEOUTS["rm_autoscale"],
            ),
            self.rm_sysctx.create_single_leader_job(
                name="rm_reclaim",
                on_tick=self.rm_sweeper.reclaim_once,
                interval_sec=arc.reclaim_interval,
                lock_key=job_lock_key("rm_reclaim"),
                tick_timeout_sec=TICK_TIMEOUTS["rm_reclaim"],
            ),
            self.rm_sysctx.create_single_leader_job(
                name="rm_watch",
                on_tick=self.rm_sweeper.watch_once,
                interval_sec=arc.watch_interval,
                lock_key=job_lock_key("rm_watch"),
                tick_timeout_sec=TICK_TIMEOUTS["rm_watch"],
            ),
            self.rm_sysctx.create_single_leader_job(
                name="rm_reconcile",
                on_tick=self.rm_sweeper.reconcile_once,
                interval_sec=arc.reconcile_interval,
                lock_key=job_lock_key("rm_reconcile"),
                tick_timeout_sec=TICK_TIMEOUTS["rm_reconcile"],
            ),
            # 系统自评估(sys_eval 全局单副本产报告,任意副本可读):
            self.create_single_leader_job(
                name="sys_sample",
                on_tick=self.eval_collector.sample_once,
                interval_sec=max(arc.eval_sample_interval, 5),
                lock_key=job_lock_key("sys_sample"),
                tick_timeout_sec=TICK_TIMEOUTS["sys_sample"],
            ),
            self.create_single_leader_job(
                name="sys_eval",
                on_tick=self.evaluator.evaluate_once,
                interval_sec=max(arc.eval_interval, 30),
                lock_key=job_lock_key("sys_eval"),
                tick_timeout_sec=TICK_TIMEOUTS["sys_eval"],
            ),
            # 模板级定期重建：始终注册，无启用模板时 refresh_once 空转
            self.create_single_leader_job(
                name="periodic_refresh",
                on_tick=self.periodic_refresher.refresh_once,
                interval_sec=PERIODIC_REFRESH_INTERVAL_SEC,
                lock_key=job_lock_key("periodic_refresh"),
                tick_timeout_sec=TICK_TIMEOUTS["periodic_refresh"],
            ),
        ]
        return jobs

    # -------------------------------------------------------------- 生命周期

    async def start(self) -> None:
        # routing 供给模式组合校验（fail-fast，2026-10）：link mTLS enforce 需要
        # 向 Pod 注入证书物料（_inject_link_mtls），外部预建 Pod 做不到——该
        # 组合静默启动会在首个探测/编址处以晦涩的 https/证书错误暴露
        if self.arc.deploy_mode == "routing" and self.link_mtls.enforced:
            raise ValueError(
                "AGENT_RUNTIME_DEPLOY_MODE=routing 与 link mTLS enforce 不兼容:"
                "外部预建 Pod 无法注入 mTLS 物料(客户 StatefulSet 自管形态)")
        # subprocess 供给模式同理（fail-fast）：本机进程形态没有 K8s link 物料
        # 注入通道，enforce 组合会在首个探测/编址处晦涩报错。
        if self.arc.deploy_mode == "subprocess" and self.link_mtls.enforced:
            raise ValueError(
                "AGENT_RUNTIME_DEPLOY_MODE=subprocess 与 link mTLS enforce 不兼容:"
                "本机进程形态无法注入 mTLS 物料")
        # 无 Lua 模式先行置位（off 为显式声明，禁 EVAL 环境不发任何探测命令）：
        # - 进程级默认 → State 门面首次 eval 惰性固化；
        # - 框架层 memo → TickLock/选主/锁后端直接走 WATCH 路径，免首拍撞墙。
        redis_lua_mode.set_default(self.arc.redis_lua)
        redis_compat.mark_eval_disabled(self.redis, disabled=not self.arc.redis_lua)
        if not self.arc.redis_lua:
            self.logger.info(
                "redis no-lua mode enabled (AGENT_RUNTIME_REDIS_LUA=off): "
                "SM/RM state + framework locks run on WATCH/MULTI/EXEC"
            )
        await super().start()
        await sync_local_link_binding_state(self.db, self.link_mtls)
        await self.rm_sysctx.start()
        # 启动即重建路由快照（消除首次 route 的冷启动窗口；失败降级到首次 route 重建）
        try:
            await self.sm_config_store.ensure_snapshot()
        except Exception:
            self.logger.exception(
                "routing snapshot rebuild failed at startup (defer to first route)"
            )
        try:
            await self.k8s.start()
        except Exception:
            self.logger.exception(
                "kubernetes client start failed (scale in/out degraded)"
            )
        self._jobs = self._build_jobs()
        interval_by_name = self._job_intervals()
        for job in self._jobs:
            await job.start()
            self.logger.info(
                "background job registered: name=%s interval_sec=%s tick_timeout_sec=%s",
                job.name,
                interval_by_name.get(job.name, "?"),
                TICK_TIMEOUTS.get(job.name),
            )
        # RM scope 索引回填（存量库一次性迁移,2026-11）：常态枚举读索引集合,
        # 本任务是「索引建立前的存量 scope」的唯一来源。**必须后台跑**——公用
        # 大库上这一次全库 SCAN 可达数分钟(现网 113 万键实测 390s),阻塞 start
        # 会把就绪探针拖死。多副本由 Redis 租约互斥,完成后标记永久生效。
        self._reindex_task = asyncio.create_task(
            self._reindex_rm_scopes(), name="rm-scope-reindex"
        )
        # 计数缓冲 flusher:每副本独立(选主 job 会漏非 leader 副本的缓冲),
        # drain → 同槽 HINCRBY 批量聚合;失败留到下轮(计数只延后不丢)
        self._telemetry_task = asyncio.create_task(
            self._telemetry_flush_loop(), name="eval-telemetry-flush"
        )
        self.logger.info(
            "config summary: mode=%s deploy_mode=%s namespace=%s sweep=%ss "
            "autoscale=%ss reclaim=%ss watch=%ss reconcile=%ss "
            "default_session_ttl=%ss eval_sample=%ss eval=%ss eval_llm=%s "
            "kubeconfig=%s",
            self.arc.mode,
            self.arc.deploy_mode,
            self.arc.default_namespace,
            self.arc.sweep_interval,
            self.arc.autoscale_interval,
            self.arc.reclaim_interval,
            self.arc.watch_interval,
            self.arc.reconcile_interval,
            self.arc.default_session_ttl,
            self.arc.eval_sample_interval,
            self.arc.eval_interval,
            "enabled"
            if (self.arc.eval_llm_base_url and self.arc.eval_llm_model)
            else "disabled",
            "set" if self.arc.kubeconfig else "in-cluster",
        )
        self.logger.info(
            "agent-runtime started: instance=%s mode=%s port=%s",
            self.instance_id,
            self.arc.mode,
            getattr(self.settings, "port", "?"),
        )
        self.logger.info(
            "link mTLS: mode=%s mtls_deployment_id=%s mtls_binding_id=%s epoch=%s",
            self.link_mtls.mode.value,
            self.link_mtls.identity.mtls_deployment_id
            if self.link_mtls.identity
            else "-",
            self.link_mtls.identity.mtls_binding_id if self.link_mtls.identity else "-",
            self.link_mtls.identity.mtls_binding_epoch
            if self.link_mtls.identity
            else "-",
        )

    def _job_intervals(self) -> dict[str, int]:
        """诊断用：job 名 → 调度间隔（arc）。"""
        return {
            "sm_sweep": self.arc.sweep_interval,
            "rm_autoscale": self.arc.autoscale_interval,
            "rm_reclaim": self.arc.reclaim_interval,
            "rm_watch": self.arc.watch_interval,
            "rm_reconcile": self.arc.reconcile_interval,
            "sys_sample": self.arc.eval_sample_interval,
            "sys_eval": self.arc.eval_interval,
            "periodic_refresh": PERIODIC_REFRESH_INTERVAL_SEC,
        }

    async def _telemetry_flush_loop(self) -> None:
        """每副本一个:route/acquire 计数缓冲 → Redis 聚合(5s 批量)。"""
        while True:
            await asyncio.sleep(FLUSH_INTERVAL_SEC)
            try:
                await asyncio.wait_for(
                    self._flush_telemetry_once(), timeout=FLUSH_TIMEOUT_SEC
                )
            except asyncio.CancelledError:
                raise
            except Exception:
                self.logger.exception("telemetry flush failed, retry next round")

    async def _flush_telemetry_once(self) -> None:
        drained = self.eval_telemetry.drain()
        for scope_id, deltas in drained.items():
            if deltas:
                await self.eval_state.bump_counters(scope_id, deltas)

    async def _reindex_rm_scopes(self) -> None:
        """RM scope 索引回填（后台一次性；``AGENT_RUNTIME_RM_SCOPE_REINDEX``）。

        - ``auto``（缺省）：无完成标记才扫，一个 Redis 只付一次；
        - ``off``：永不扫（索引靠 config_sync 下发自建——**存量库上会让
          autoscale/reclaim 在首次 config_sync 前看不到任何 scope**，仅在
          确知索引已建好或库大到不能扫时使用）；
        - ``force``：无条件重扫（运维修索引漂移）。
        """
        mode = self.arc.rm_scope_reindex
        if mode == "off":
            self.logger.info(
                "rm scope reindex skipped (AGENT_RUNTIME_RM_SCOPE_REINDEX=off)")
            return
        try:
            count = await self.rm_sweeper.state.reindex_scopes(
                force=(mode == "force"))
        except asyncio.CancelledError:
            raise
        except Exception:
            self.logger.exception(
                "rm scope reindex failed (steady-state enumeration still reads "
                "the index set; retry on next start or set "
                "AGENT_RUNTIME_RM_SCOPE_REINDEX=force)")
            return
        if count < 0:
            self.logger.debug("rm scope reindex not needed (already seeded)")

    async def jobs_snapshot(self) -> list[dict[str, Any]]:
        """诊断用：7 个后台任务的间隔/超时/计数器/当前 leader（/visualization/overview）。"""
        intervals = self._job_intervals()
        out: list[dict[str, Any]] = []
        for job in self._jobs:
            entry: dict[str, Any] = dict(job.snapshot())
            entry["interval_sec"] = intervals.get(job.name)
            entry["tick_timeout_sec"] = TICK_TIMEOUTS.get(job.name)
            # leader 身份：选主锁值 "{name}:{instance_id}:{uuid4}"（TTL=interval，
            # tick 间隙可能瞬时缺 key → leader=None 属正常）
            lock_key = job_lock_key(job.name)
            token = await self.redis.get(lock_key)
            if token:
                token = (
                    token.decode()
                    if isinstance(token, (bytes, bytearray))
                    else str(token)
                )
                leader = token.removeprefix(f"{job.name}:").rsplit(":", 1)[0]
                entry["leader"] = {
                    "instance_id": leader,
                    "is_local": leader == self.instance_id,
                    "ttl_sec": int(await self.redis.ttl(lock_key) or 0),
                }
            else:
                entry["leader"] = None
            out.append(entry)
        return out

    async def stop(self) -> None:
        # 逐步兜底：任一组件停机失败只留痕，不阻断其余资源回收（滚动重启时
        # 连接泄漏比单点报错更难排查）。顺序：jobs（先停调度）→ k8s → rm → sm
        # （sm 持有共享 redis/db 的正主生命周期）。
        for job in self._jobs:
            try:
                await job.stop()
            except Exception:
                self.logger.exception("job stop failed: %s", job)
        self._jobs = []
        if self._telemetry_task is not None:
            self._telemetry_task.cancel()
            try:
                await self._telemetry_task
            except asyncio.CancelledError:
                pass
            except Exception:
                self.logger.exception("telemetry flush task failed on cancel")
            self._telemetry_task = None
        if self._reindex_task is not None:
            self._reindex_task.cancel()
            try:
                await self._reindex_task
            except asyncio.CancelledError:
                pass
            except Exception:
                self.logger.exception("rm scope reindex task failed on cancel")
            self._reindex_task = None
        # 终结 drain:停机前把缓冲余量尽量落 Redis(失败只留痕,计数延后无害)
        try:
            await asyncio.wait_for(
                self._flush_telemetry_once(), timeout=FLUSH_TIMEOUT_SEC
            )
        except Exception:
            self.logger.exception("final telemetry drain failed")
        try:
            await self.k8s.close()
        except Exception:
            self.logger.exception("kubernetes client close failed")
        try:
            await self.rm_sysctx.stop()
        except Exception:
            self.logger.exception("rm sysctx stop failed")
        try:
            await super().stop()
        except Exception:
            self.logger.exception("sm sysctx stop failed")
        self.logger.info("agent-runtime stopped: instance=%s", self.instance_id)


def create_app(
    settings: ServiceConfig,
    arc: AgentRuntimeConfig,
    *,
    resources: tuple[Any, Any, Any] | None = None,
    instance_id: str | None = None,
    own_resources: bool = True,
    link_mtls_config: LinkMTLSConfig | None = None,
) -> App:
    """构造唯一 App（/api/session）并注册 5 个对外 handler。

    resources / instance_id / own_resources 供多实例测试注入共享物理资源
    （同一 redis/db/k8s、显式 instance_id、不重复持有资源生命周期）；
    生产路径不传，行为与原先完全一致。
    """

    link_mtls = link_mtls_config or LinkMTLSConfig.from_env()

    def ctx_factory() -> OrchestratorSystemContext:
        if resources is not None:
            redis_client, db, k8s = resources
        else:
            redis_client, db, k8s = build_resources(settings, arc, link_mtls)
        return OrchestratorSystemContext(
            redis_client=redis_client,
            db=db,
            k8s=k8s,
            settings=settings,
            arc=arc,
            link_mtls=link_mtls,
            instance_id=instance_id,
            owns_resources=own_resources,
        )

    app = App(
        ctx_factory, prefix=SERVICE_PREFIX, enable_ws=False, title="agent-runtime"
    )

    @app.asgi.middleware("http")
    async def _link_binding_guard(request: Request, call_next):
        try:
            link_mtls.authorize_request(request)
        except LinkMTLSError as exc:
            logger.warning("link binding rejected: %s", exc)
            return JSONResponse(
                status_code=403,
                content={
                    "ok": False,
                    "error_code": "LINK_BINDING_MISMATCH",
                    "error_message": str(exc),
                },
            )
        return await call_next(request)

    if identity_center_url():
        # 严格验签：配置了 GATEWAY_IDENTITY_CENTER_URL 即启用（未配置 = 原行为不变）。
        # 豁免：探针 /healthz 与只读观测 /visualization/*（K8s 探活、内部监控无用户凭据）；
        # /api/session 控制面 8 个端点（gateway Runtime client 的 route/touch/rebind，
        # Manager config-push 的 config_sync/config_refresh/cleanup/register_pods/
        # deregister_pods）由内部服务认证（link binding/mTLS）承担，不做用户验签。
        # 安全前提：link mTLS enforce 或网络隔离——未 enforce 时启动即告警。
        if link_mtls.mode is not LinkMTLSMode.ENFORCE:
            logger.warning(
                "identity auth: GATEWAY_IDENTITY_CENTER_URL enabled but link mTLS is %s; "
                "internal /api/session control endpoints have no mTLS protection — "
                "production requires JIUWENSWARM_LINK_MTLS_MODE=enforce or network isolation",
                link_mtls.mode.value,
            )
        _identity_verifier = get_identity_center_verifier()
        _inner = build_identity_auth_middleware(verifier=_identity_verifier)

        @app.asgi.middleware("http")
        async def _identity_auth_guard(request: Request, call_next):
            path = request.url.path
            if (
                path == "/healthz"
                or path.startswith("/visualization/")
                or is_internal_control_path(path)
            ):
                return await call_next(request)
            return await _inner(request, call_next)

    # 请求汇总日志 + 指标（touch/cleanup 从此每请求一行；registry 供 /visualization/stats）
    registry = MetricsRegistry()
    app.use(request_metrics_middleware(registry))
    app.asgi.state.metrics = registry
    _register_healthz(app)
    register_visualization_api(app, registry=registry)
    register_handlers(app)
    if link_mtls.mode is LinkMTLSMode.OBSERVE:
        logger.info("link mTLS observe preflight complete; data path remains HTTP")
    return app


def _register_healthz(app: App) -> None:
    """GET /healthz：进程就绪探针（K8s 探针 / 多进程就绪轮询 / Manager 探活）。

    lifespan 完成即 sysctx 就绪（启动期 fail-fast：Redis/DB 不可用直接起不来），
    因此「state.sysctx 存在」== 进程可服务；未就绪返回 503。
    附带 instance_id / namespace / pod_name，供 Manager 手动绑定回写（不下发 cluster_id）。

    注：main.py 顶部有 ``from __future__ import annotations``，字符串注解经
    ``get_type_hints`` 用**模块全局**解析 —— Request 必须顶层导入，函数内
    局部导入会被 FastAPI 当成 query 参数（422）。
    """

    @app.asgi.get("/healthz", summary="liveness/readiness probe")
    async def _healthz(request: Request):
        sysctx = getattr(request.app.state, "sysctx", None)
        if sysctx is None:
            return JSONResponse(status_code=503, content={"ok": False})
        return {
            "ok": True,
            "instance_id": sysctx.instance_id,
            "service_type": "runtime",
            **_collect_runtime_identity(),
        }


def _collect_runtime_identity() -> dict[str, Any]:
    """采集 Runtime 所在 K8s namespace 与当前 Pod 名（非 K8s 时 namespace=default）。"""
    import os

    ns = (os.getenv("NAMESPACE") or os.getenv("POD_NAMESPACE") or "").strip()
    if not ns:
        sa_ns = "/var/run/secrets/kubernetes.io/serviceaccount/namespace"
        try:
            with open(sa_ns, encoding="utf-8") as f:
                ns = f.read().strip()
        except OSError:
            ns = ""
    if not ns:
        ns = "default"
    pod = (os.getenv("HOSTNAME") or "").strip()
    return {
        "namespace": ns,
        "pod_name": [pod] if pod else [],
        "hostname": pod or None,
    }
