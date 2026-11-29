# coding: utf-8
"""定期强制刷新：每日在配置的各时刻触发一轮全量日落重建 AgentServer。

复用 ``config_refresh``（manager 下发配置后触发 agentserver 重建的同一条
链路）：到点调用 ``ConfigStore.config_refresh``——全 scope 代次 +1，老 Pod
即刻退出候选集不再接新会话，存量会话照常排空，空 Pod 过排空窗口后被回收，
autoscale 再按各 scope 的 min_idle 用缓存 pod_spec 重建。效果 = 一轮优雅的
滚动重建（新 Pod 先补位、老 Pod 排空后退役），不动存量会话。

支持**每日多个触发时刻**（如 ``"01:00,13:00"``）：每个时刻独立持有
「今日已执行」标记（Redis HASH，field=时刻，value=ISO 日期，TTL 2 天），
互不影响——单拍至多执行一次（首个到点未执行的时刻），其余时刻由后续拍
在各自窗口内自行触发；两个时刻配得很近时，后到者会撞上前者日落的排空
（409 忙）而逐拍重试，超窗放弃当次。

调度形态：main 经 ``create_single_leader_job`` 注册（tick 级选主，多副本 /
单副本每拍全局只有一个执行者）；本类只提供 ``refresh_once``，默认每
``PERIODIC_REFRESH_INTERVAL_SEC`` 一拍：

- 未到当日该时刻 → 跳过该时刻；
- 已到时刻且标记显示今日未执行 → 调一次 config_refresh，**成功才落标记**
  ——标记跨副本/跨进程重启共享（选主漂移或 runtime 自身重启都不重跑）；
- 忙（上一轮日落的 Pod 仍在排空等待回收，409）或其它失败 → 不落标记，
  窗口内逐拍重试；
- 超过该时刻 + ``PERIODIC_REFRESH_MAX_DELAY_SEC`` → 放弃当次（定时动作
  拖离计划时刻太远，执行意义下降），记一条 WARNING，次日再试。窗口按
  **归属日**计算：23:00 后的时刻其 1h 窗口跨零点，重试归属前一日（标记
  与告警的日期键均为 fire_at 的日期）——不会在零点被截断，也不会把次日
  自己的触发误判「已执行」。

时刻语义：``HH:MM`` 为 ``tz_name`` 时区的墙钟时间（默认 Asia/Shanghai）。
禁用 = trigger 空串（main 不注册本 job，构造也不解析时区）。
"""

from __future__ import annotations

import logging
from datetime import date, datetime, timedelta, timezone, tzinfo
from typing import TYPE_CHECKING, Any, Callable
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from ..errors import ConfigSyncBusy
from ..util import s

if TYPE_CHECKING:
    from .config_store import ConfigStore
    from .state import SessionState

logger = logging.getLogger("agent_runtime.session_manager")

# job tick 间隔（选主锁 TTL 同值）：决定到点后的开火粒度与忙重试节奏
PERIODIC_REFRESH_INTERVAL_SEC = 60
# 到点后的容忍窗口：窗口内忙/失败逐拍重试，超窗放弃当次
PERIODIC_REFRESH_MAX_DELAY_SEC = 3600
# 「各时刻今日已执行」标记 TTL：盖过昨天即可（任意触发时区下都够），无需永存
_RUNS_TTL_SEC = 2 * 86400


def resolve_tz(name: str) -> tzinfo | None:
    """触发时区名 → tzinfo（构造期一次解析，失败即启动错误）。

    - ``local``/空 → ``None``：容器本地墙钟（未配 TZ 的容器即 UTC）；
    - ``UTC`` → ``timezone.utc``：零依赖，任何镜像可用；
    - IANA 名（如 Asia/Shanghai）→ ``ZoneInfo``。镜像缺 tzdata 时仅对默认
      时区 Asia/Shanghai 退固定 UTC+8（该时区无夏令时，二者常年等价），
      其余时区一律 raise——静默换时区会让触发点整体漂移。
    """
    text = (name or "").strip()
    if not text or text.lower() == "local":
        return None
    if text.upper() == "UTC":
        return timezone.utc
    try:
        return ZoneInfo(text)
    except (ZoneInfoNotFoundError, ValueError):
        if text == "Asia/Shanghai":
            logger.warning(
                "ZoneInfo('Asia/Shanghai') unavailable (image lacks tzdata); "
                "using fixed UTC+8 instead (equivalent: no DST in this zone)"
            )
            return timezone(timedelta(hours=8))
        raise RuntimeError(
            f"periodic refresh tz {name!r} cannot be resolved: install tzdata "
            f"in the image, or set AGENT_RUNTIME_PERIODIC_REFRESH_TZ=local|UTC"
        ) from None


def _parse_slots(raw: str) -> tuple[tuple[int, int], ...]:
    """触发时刻串 ``"HH:MM[,HH:MM...]"`` → 升序去重 (hour, minute) 元组。

    空串（禁用）→ 空元组。格式已由 ``config._env_periodic_time`` 在启动期
    校验，此处只拆分（防御：单条坏值 ValueError 上抛即启动错误）。
    """
    slots: set[tuple[int, int]] = set()
    for part in (raw or "").split(","):
        text = part.strip()
        if not text:
            continue
        hour_s, minute_s = text.split(":", 1)
        slots.add((int(hour_s), int(minute_s)))
    return tuple(sorted(slots))


def _slot_label(slot: tuple[int, int]) -> str:
    """时刻的规范名（Redis 标记 field / 日志口径），如 ``01:00``。"""
    return "%02d:%02d" % slot


class PeriodicRefresher:
    """每日各配置时刻一次的 config_refresh 定时触发器（on_tick 形态）。

    幂等由 Redis 的各时刻「今日已执行」标记承担；``trigger`` 空串 = 禁用
    （``refresh_once`` 恒空转，main 也不会注册对应 job，构造期不解析
    时区）。``now_fn`` 仅测试注入用。
    """

    def __init__(
        self,
        config_store: "ConfigStore",
        sm_state: "SessionState",
        *,
        trigger: str,
        tz_name: str,
        now_fn: Callable[[], datetime] | None = None,
    ) -> None:
        self._config_store: Any = config_store
        self._state: Any = sm_state
        self._slots = _parse_slots(trigger)
        self._disabled = not self._slots
        self._tz: tzinfo | None = (
            None if self._disabled else resolve_tz(tz_name))
        self._now = now_fn or (lambda: datetime.now(self._tz))
        # 进程内日志去重（执行幂等仍以 Redis 标记为准）：
        # - 超窗放弃：每 (归属日, 时刻) 至多一条 WARNING（按归属日清理防无界）
        # - 忙重试：每 (归属日, 时刻) 首次 WARNING、后续 DEBUG
        self._missed_logged: set[tuple[date, str]] = set()
        self._busy_logged: set[tuple[date, str]] = set()

    async def refresh_once(self) -> None:
        """单 leader job 每拍：逐时刻判定 → 触发 config_refresh → 落标记。"""
        if self._disabled:
            return
        now = self._now()
        for slot in self._slots:
            fire_at = now.replace(
                hour=slot[0], minute=slot[1], second=0, microsecond=0)
            # 归属日判定：时刻尚未到（now < fire_at）时，前一日同槽位可能仍在
            # 重试窗口内（23:xx 失败跨零点后 1h 内）——归属到前一日继续走
            # 触发/超窗判定；前一日也超窗则本拍无事可做（超窗告警由超窗拍
            # 打出）。**标记/告警的日期键一律用 fire_at 的日期（归属日）**：
            # 若用 now 的日期，00:1x 的跨零点重试会把当日自己的触发误判
            # 「已执行」，把隔天漏跑固化。
            if now < fire_at:
                fire_at -= timedelta(days=1)
            day = fire_at.date()
            if (now - fire_at).total_seconds() > PERIODIC_REFRESH_MAX_DELAY_SEC:
                await self._log_missed_once(day, slot)
                continue
            if await self._ran_slot(slot, day):
                continue
            try:
                result = await self._config_store.config_refresh(None)
            except ConfigSyncBusy as exc:
                # 上一轮日落仍在排空回收（或并发 config_sync 在飞）——不落
                # 标记，窗口内逐拍重试；忙是全局的，本拍其余时刻一并等下拍
                self._log_busy(day, slot, exc)
                return
            except Exception:  # noqa: BLE001 - 失败不落标记,窗口内下一拍重试
                logger.exception("periodic refresh failed, will retry next tick")
                return
            await self._mark_ran(slot, day)
            logger.info(
                "periodic refresh ok: slot=%s scopes_refreshed=%s "
                "pods_sunset=%s",
                _slot_label(slot),
                result.get("scopes_refreshed"), result.get("pods_sunset"),
            )
            return  # 单拍至多执行一次（其余时刻由自己的窗口驱动）

    # -------------------------------------------------------------- 内部

    def _log_busy(self, day: date, slot: tuple[int, int], exc: Exception) -> None:
        """忙重试留痕：每 (归属日, 时刻) 首次 WARNING、后续 DEBUG。

        1h 窗口内逐拍重试可达 ~60 拍，多副本 leader 漂移还会各打一份——
        首条足够定位，其余降噪。归属日跨零点稳定（23:45 失败与次日 00:1x
        重试同属一日），天然只告警一次。
        """
        label = _slot_label(slot)
        message = ("periodic refresh busy (previous sunset still draining or "
                   "a config_sync in flight), retrying next tick: %s" % exc)
        if (day, label) in self._busy_logged:
            logger.debug(message)
            return
        self._busy_logged.add((day, label))
        logger.warning(message)

    async def _log_missed_once(self, day: date, slot: tuple[int, int]) -> None:
        """该时刻超窗放弃当日执行：每 (归属日, 时刻) 至多一条 WARNING。"""
        key = (day, _slot_label(slot))
        if key in self._missed_logged:
            return
        self._missed_logged.add(key)
        # 去重键按归属日清理（长跑进程防无界累积；跨零点归属日可能为昨日，
        # 保留 ≥ 当日归属的全部键）
        self._missed_logged = {
            k for k in self._missed_logged if k[0] >= day}
        if not await self._ran_slot(slot, day):
            logger.warning(
                "periodic refresh window (slot %s + %ss) passed without a "
                "successful run; giving up this slot until tomorrow: date=%s",
                _slot_label(slot), PERIODIC_REFRESH_MAX_DELAY_SEC, day,
            )

    async def _ran_slot(
        self, slot: tuple[int, int], today: date
    ) -> bool:
        raw = s(await self._state.redis.hget(
            self._state.k.periodic_refresh_runs(), _slot_label(slot)))
        return raw == today.isoformat()

    async def _mark_ran(self, slot: tuple[int, int], today: date) -> None:
        key = self._state.k.periodic_refresh_runs()
        await self._state.redis.hset(
            key, _slot_label(slot), today.isoformat())
        await self._state.redis.expire(key, _RUNS_TTL_SEC)
