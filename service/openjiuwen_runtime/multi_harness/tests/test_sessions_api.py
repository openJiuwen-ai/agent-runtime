"""``session.create`` / ``session.delete`` 的 gateway 契约。

这组用例锁的是**对方怎么调我**，不是我的设计选择。依据已对照 gateway 的组装器与
既有服务端实现核实，改动前必须先回去核对，否则是单方面毁约。
"""

from __future__ import annotations

import pytest

from ..app.sessions_api import SessionCreateError, create_session_payload


def test_both_spellings_of_session_id_are_returned() -> None:
    """返回体必须同时有 ``sessionId`` 和 ``session_id``。

    两侧消费者各认一种拼写，少一个就有一边读不到——而且是静默读不到。
    """
    payload = create_session_payload({}, headers={"X-Session-Id": "s-1"})
    assert payload["sessionId"] == "s-1"
    assert payload["session_id"] == "s-1"


def test_session_id_comes_from_the_header() -> None:
    """gateway 把 session_id 从 body 里剥掉，只经 ``X-Session-Id`` 头传。"""
    payload = create_session_payload({}, headers={"X-Session-Id": "from-header"})
    assert payload["session_id"] == "from-header"


def test_header_wins_over_body() -> None:
    """两边都给时以头为准——头是正式通道。"""
    payload = create_session_payload(
        {"session_id": "from-body"}, headers={"X-Session-Id": "from-header"}
    )
    assert payload["session_id"] == "from-header"


def test_body_fallback_keeps_curl_debuggable() -> None:
    """没有头时回落到 body，仅为调试保留；gateway 不会这么发。"""
    payload = create_session_payload({"session_id": "s-curl"})
    assert payload["session_id"] == "s-curl"


def test_missing_id_gets_a_generated_one() -> None:
    first = create_session_payload({})
    second = create_session_payload({})
    assert first["session_id"] and first["session_id"] != second["session_id"]


def test_persist_session_type_is_validated() -> None:
    """类型不对要当场拒绝。

    放过去的话，后面只会表现为"配了持久化但没生效"——一个很难反推的现象。
    """
    assert create_session_payload({"persist_session": True})["persist_session"] is True
    with pytest.raises(SessionCreateError):
        create_session_payload({"persist_session": "yes"})


def test_unsupported_product_fields_are_not_faked() -> None:
    """既有实现返回配额 / MoA / 预热等产品特性字段，本框架不假装支持。

    返回一个假值会让上游以为功能可用，比不返回危险。
    """
    payload = create_session_payload({})
    for absent in ("moa_enabled", "prewarm_hit", "prewarm_status", "session_equipment"):
        assert absent not in payload


def test_cron_id_is_echoed_back() -> None:
    """cron 会话的 ``cron_id`` 必须原样回显。

    网关 ``/sessions/{id}/live`` 靠 ``data.cron_id`` 判定是否走 cron_live_bus；
    前端靠 ``session.cron_id`` 决定是否订阅实时流。不回显 → 404 → 看不到输出。
    """
    payload = create_session_payload({"cron_id": "job-abc-123"})
    assert payload["cron_id"] == "job-abc-123"


def test_no_cron_id_means_no_field() -> None:
    """普通会话不带 ``cron_id``：不返回假值（如 ``cron_id: null``）。"""
    payload = create_session_payload({})
    assert "cron_id" not in payload
