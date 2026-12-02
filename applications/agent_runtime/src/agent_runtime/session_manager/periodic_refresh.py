# coding: utf-8
"""定期强制刷新：按运行时模板配置的多时刻 + IANA 时区，日落该模板下 AgentServer。

配置权威在 Manager 下发的 ``service_config_template``（经 config_sync 入
快照）；本模块不读 env。到点调用 ``ConfigStore.config_refresh_template``——
仅 bump / soft-remove 该 ``template_id`` 的 scopes，复用日落链路但不走无过滤
的全量 ``config_refresh``。

调度：main 经 ``create_single_leader_job`` 注册（始终注册、无启用模板时空转）；
每 ``PERIODIC_REFRESH_INTERVAL_SEC`` 一拍，单拍至多执行一个（模板, 时刻）。
幂等标记 Redis HASH field=``{template_id}|{HH:MM}``，value=归属日 ISO。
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
    from .models import Template
    from .state import SessionState

logger = logging.getLogger("agent_runtime.session_manager")

PERIODIC_REFRESH_INTERVAL_SEC = 60
PERIODIC_REFRESH_MAX_DELAY_SEC = 3600
_RUNS_TTL_SEC = 2 * 86400


def resolve_tz(name: str) -> tzinfo:
    """IANA / UTC → tzinfo。缺 tzdata 时对非 UTC 名 raise（不静默漂移）。"""
    text = (name or "").strip()
    if not text or text.lower() == "local":
        raise RuntimeError(
            f"periodic refresh tz {name!r} is not allowed; use IANA or UTC"
        )
    if text.upper() == "UTC":
        return timezone.utc
    try:
        return ZoneInfo(text)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise RuntimeError(
            f"periodic refresh tz {name!r} cannot be resolved: install tzdata"
        ) from exc


def _parse_slots(times: list[str]) -> tuple[tuple[int, int], ...]:
    slots: set[tuple[int, int]] = set()
    for text in times or []:
        part = str(text).strip()
        if not part or ":" not in part:
            continue
        hour_s, minute_s = part.split(":", 1)
        slots.add((int(hour_s), int(minute_s)))
    return tuple(sorted(slots))


def _slot_label(slot: tuple[int, int]) -> str:
    return "%02d:%02d" % slot


def _run_field(template_id: str, slot: tuple[int, int]) -> str:
    return f"{template_id}|{_slot_label(slot)}"


class PeriodicRefresher:
    """按模板配置触发 config_refresh_template 的定时器（on_tick 形态）。"""

    def __init__(
        self,
        config_store: "ConfigStore",
        sm_state: "SessionState",
        *,
        now_fn: Callable[[tzinfo | None], datetime] | None = None,
    ) -> None:
        self._config_store: Any = config_store
        self._state: Any = sm_state
        # now_fn(tz) → aware datetime；测试注入固定时钟
        self._now = now_fn or (lambda tz: datetime.now(tz))
        self._missed_logged: set[tuple[str, date, str]] = set()
        self._busy_logged: set[tuple[str, date, str]] = set()

    async def refresh_once(self) -> None:
        """单 leader job 每拍：扫描模板 → 到点按模板刷新 → 落标记。"""
        try:
            snapshot = await self._config_store.routing_snapshot_view()
        except Exception:  # noqa: BLE001 - 快照不可用时跳过本拍
            logger.exception("periodic refresh: load snapshot failed")
            return
        templates: list[Template] = sorted(
            snapshot.templates.values(), key=lambda t: t.template_id)
        for tpl in templates:
            if not tpl.periodic_refresh_enabled:
                continue
            slots = _parse_slots(tpl.periodic_refresh_times)
            if not slots:
                continue
            try:
                tz = resolve_tz(tpl.periodic_refresh_timezone)
            except RuntimeError:
                logger.exception(
                    "periodic refresh skip template=%s: bad timezone %r",
                    tpl.template_id, tpl.periodic_refresh_timezone,
                )
                continue
            now = self._now(tz)
            for slot in slots:
                fire_at = now.replace(
                    hour=slot[0], minute=slot[1], second=0, microsecond=0)
                if now < fire_at:
                    fire_at -= timedelta(days=1)
                day = fire_at.date()
                if (now - fire_at).total_seconds() > PERIODIC_REFRESH_MAX_DELAY_SEC:
                    await self._log_missed_once(tpl.template_id, day, slot)
                    continue
                if await self._ran_slot(tpl.template_id, slot, day):
                    continue
                try:
                    result = await self._config_store.config_refresh_template(
                        tpl.template_id)
                except ConfigSyncBusy as exc:
                    self._log_busy(tpl.template_id, day, slot, exc)
                    return
                except Exception:  # noqa: BLE001 - 失败不落标记,窗口内下一拍重试
                    logger.exception(
                        "periodic refresh failed template=%s slot=%s, "
                        "will retry next tick",
                        tpl.template_id, _slot_label(slot),
                    )
                    return
                await self._mark_ran(tpl.template_id, slot, day)
                logger.info(
                    "periodic refresh ok: template=%s slot=%s "
                    "scopes_refreshed=%s pods_sunset=%s",
                    tpl.template_id, _slot_label(slot),
                    result.get("scopes_refreshed"), result.get("pods_sunset"),
                )
                return  # 单拍至多一批

    def _log_busy(
        self, template_id: str, day: date, slot: tuple[int, int],
        exc: Exception,
    ) -> None:
        label = _slot_label(slot)
        message = (
            "periodic refresh busy (previous sunset still draining or "
            "a config_sync in flight), retrying next tick: template=%s "
            "slot=%s err=%s" % (template_id, label, exc)
        )
        key = (template_id, day, label)
        if key in self._busy_logged:
            logger.debug(message)
            return
        self._busy_logged.add(key)
        logger.warning(message)

    async def _log_missed_once(
        self, template_id: str, day: date, slot: tuple[int, int],
    ) -> None:
        label = _slot_label(slot)
        key = (template_id, day, label)
        if key in self._missed_logged:
            return
        self._missed_logged.add(key)
        self._missed_logged = {
            k for k in self._missed_logged if k[1] >= day}
        if not await self._ran_slot(template_id, slot, day):
            logger.warning(
                "periodic refresh window (template=%s slot %s + %ss) passed "
                "without a successful run; giving up this slot until tomorrow: "
                "date=%s",
                template_id, label, PERIODIC_REFRESH_MAX_DELAY_SEC, day,
            )

    async def _ran_slot(
        self, template_id: str, slot: tuple[int, int], today: date,
    ) -> bool:
        raw = s(await self._state.redis.hget(
            self._state.k.periodic_refresh_runs(),
            _run_field(template_id, slot),
        ))
        return raw == today.isoformat()

    async def _mark_ran(
        self, template_id: str, slot: tuple[int, int], today: date,
    ) -> None:
        key = self._state.k.periodic_refresh_runs()
        await self._state.redis.hset(
            key, _run_field(template_id, slot), today.isoformat())
        await self._state.redis.expire(key, _RUNS_TTL_SEC)
