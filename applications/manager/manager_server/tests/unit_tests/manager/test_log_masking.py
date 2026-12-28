# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Claw Manager：日志脱敏内置种子、Gateway sync push 与 REST CRUD。"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from conftest import ManagerApiHarness
from manager_server.core.application_config.log_masking_rule import (
    _builtin_seed_rows,
    seed_builtin_log_masking_rules,
)
from manager_server.models.application_config_models import LOG_MASKING_RULE_TABLE_DEF

_BUILTIN_IDS = {row["rule_id"] for row in _builtin_seed_rows("placeholder")}


async def _bootstrap_builtin_rules(h: ManagerApiHarness) -> None:
    await h.create_instance(name="log-masking-rest-ut")
    await seed_builtin_log_masking_rules(h.handler, h.cluster_id)


def _log_masking_url(h: ManagerApiHarness, suffix: str = "") -> str:
    return h.scoped_url(f"/log-masking-rules{suffix}")


async def _mdb_rule_ids(h: ManagerApiHarness) -> set[str]:
    rows = await h.handler.list_records(
        LOG_MASKING_RULE_TABLE_DEF.table_name,
        {"cluster_id": h.cluster_id},
    )
    return {str(getattr(row, "rule_id", "") or "") for row in rows}


@pytest.mark.asyncio
async def test_seed_builtin_log_masking_rules_writes_missing_rows():
    cluster_id = "sp-test-seed"
    seeds = _builtin_seed_rows(cluster_id)
    handler = MagicMock()
    handler.list_records = AsyncMock(return_value=[])
    handler.create = AsyncMock(
        side_effect=lambda _table, payload: SimpleNamespace(**payload, id=1)
    )

    created = await seed_builtin_log_masking_rules(handler, cluster_id)

    assert created == len(seeds)
    assert handler.create.await_count == len(seeds)
    by_id = {row["rule_id"]: row for row in seeds}
    assert by_id["builtin_email"]["with_fingerprint"] is False
    assert by_id["builtin_kv_sensitive"]["with_fingerprint"] is True
    assert handler.create.await_count == len(seeds)
    created_rule_ids = {call.args[1]["rule_id"] for call in handler.create.await_args_list}
    assert "builtin_kv_sensitive" in created_rule_ids
    assert all(call.args[1]["source"] == "builtin" for call in handler.create.await_args_list)
    assert all(call.args[1]["cluster_id"] == cluster_id for call in handler.create.await_args_list)


@pytest.mark.asyncio
async def test_seed_builtin_log_masking_rules_is_idempotent():
    cluster_id = "sp-test-seed"
    existing = SimpleNamespace(rule_id="builtin_kv_sensitive")
    handler = MagicMock()
    handler.list_records = AsyncMock(return_value=[existing])
    handler.create = AsyncMock()

    created = await seed_builtin_log_masking_rules(handler, cluster_id)

    assert created == len(_builtin_seed_rows(cluster_id)) - 1
    created_rule_ids = {
        call.args[1]["rule_id"] for call in handler.create.await_args_list
    }
    assert "builtin_kv_sensitive" not in created_rule_ids


def test_assert_unique_enabled_log_masking_priorities():
    from manager_server.core.application_config.log_masking_rule import (
        assert_unique_enabled_log_masking_priorities,
    )

    assert_unique_enabled_log_masking_priorities(
        [
            {"rule_id": "a", "priority": 10, "enabled": True},
            {"rule_id": "b", "priority": 10, "enabled": False},
        ]
    )
    with pytest.raises(ValueError, match="priority already used"):
        assert_unique_enabled_log_masking_priorities(
            [
                {"rule_id": "a", "priority": 10, "enabled": True},
                {"rule_id": "b", "priority": 10, "enabled": True},
            ]
        )


@pytest.mark.asyncio
async def test_push_log_masking_rules_sync_to_gateway():
    from manager_server.core.application_config.log_masking_rule import (
        push_log_masking_rules_sync_to_gateway,
    )

    row = SimpleNamespace(
        id=1,
        cluster_id="sp-sync",
        rule_id="builtin_email",
        rule_name="Email",
        description=None,
        pattern=r"\b[a-z]+@example\.com\b",
        replacement="******",
        priority=30,
        source="builtin",
        enabled=True,
        data=None,
        created_at=None,
        updated_at=None,
    )
    handler = MagicMock()
    handler.list_records = AsyncMock(return_value=[row])

    with patch(
        "manager_server.core.application_config.log_masking_rule.gateway_request",
        new_callable=AsyncMock,
        return_value={"success_flag": True},
    ) as push_mock:
        ack = await push_log_masking_rules_sync_to_gateway(handler, "sp-sync")

    assert ack["success_flag"] is True
    push_mock.assert_awaited_once()
    args, kwargs = push_mock.await_args
    assert args[0] == "sp-sync"
    assert args[1] == "PUT"
    assert args[2] == "/api/v1/log-masking-rules"
    payload = args[3] if len(args) > 3 else kwargs.get("business")
    rules = payload["rules"]
    assert len(rules) == 1
    rule = rules[0]
    assert rule["rule_id"] == "builtin_email"
    assert "id" not in rule
    assert "cluster_id" not in rule


@pytest.mark.asyncio
async def test_rest_create_always_sets_source_custom():
    from manager_server.core.application_config.log_masking_rule import (
        LogMaskingRuleService,
    )
    from manager_server.schemas.application_config_schemas import (
        LogMaskingRuleCreateBody,
    )

    handler = MagicMock()
    handler.list_records = AsyncMock(return_value=[])
    handler.create = AsyncMock(
        return_value=SimpleNamespace(
            id=1,
            cluster_id="sp-rest",
            rule_id="custom-rule-1",
            rule_name="test",
            description=None,
            pattern=r"secret=\d+",
            replacement="******",
            priority=5,
            source="custom",
            enabled=True,
            data=None,
            created_at=None,
            updated_at=None,
        )
    )
    svc = LogMaskingRuleService(handler)
    body = LogMaskingRuleCreateBody(
        rule_name="test",
        pattern=r"secret=\d+",
        priority=5,
    )

    with patch(
        "manager_server.core.application_config.log_masking_rule.gateway_request",
        new_callable=AsyncMock,
        return_value={"success_flag": True},
    ):
        out = await svc.create("sp-rest", body)

    assert out.source == "custom"
    assert out.with_fingerprint is False
    create_payload = handler.create.await_args.args[1]
    assert create_payload["source"] == "custom"
    assert create_payload["with_fingerprint"] is False


@pytest.mark.asyncio
async def test_create_rejects_duplicate_enabled_priority():
    from manager_server.core.application_config.log_masking_rule import (
        LogMaskingRuleService,
    )
    from manager_server.schemas.application_config_schemas import (
        LogMaskingRuleCreateBody,
    )

    handler = MagicMock()
    handler.list_records = AsyncMock(
        return_value=[
            SimpleNamespace(rule_id="existing", priority=5, enabled=True),
        ]
    )
    handler.create = AsyncMock()
    svc = LogMaskingRuleService(handler)

    with patch(
        "manager_server.core.application_config.log_masking_rule.gateway_request",
        new_callable=AsyncMock,
    ) as gw_mock:
        with pytest.raises(ValueError, match="priority"):
            await svc.create(
                "sp-rest",
                LogMaskingRuleCreateBody(
                    rule_name="dup",
                    pattern=r"secret=\d+",
                    priority=5,
                    enabled=True,
                ),
            )
    gw_mock.assert_not_awaited()
    handler.create.assert_not_awaited()


@pytest.mark.asyncio
async def test_create_allows_same_priority_when_other_disabled():
    from manager_server.core.application_config.log_masking_rule import (
        LogMaskingRuleService,
    )
    from manager_server.schemas.application_config_schemas import (
        LogMaskingRuleCreateBody,
    )

    created_row = SimpleNamespace(
        id=2,
        cluster_id="sp-rest",
        rule_id="new-rule",
        rule_name="dup-ok",
        description=None,
        pattern=r"secret=\d+",
        replacement="******",
        priority=5,
        with_fingerprint=False,
        source="custom",
        enabled=True,
        data=None,
        created_at=None,
        updated_at=None,
    )
    handler = MagicMock()
    # DB 按 enabled=True 过滤；停用规则不会出现在结果里。
    handler.list_records = AsyncMock(return_value=[])
    handler.create = AsyncMock(return_value=created_row)
    svc = LogMaskingRuleService(handler)

    with patch(
        "manager_server.core.application_config.log_masking_rule.gateway_request",
        new_callable=AsyncMock,
        return_value={"success_flag": True},
    ):
        out = await svc.create(
            "sp-rest",
            LogMaskingRuleCreateBody(
                rule_name="dup-ok",
                pattern=r"secret=\d+",
                priority=5,
                enabled=True,
            ),
        )
    assert out.priority == 5
    handler.list_records.assert_awaited()
    handler.create.assert_awaited()


@pytest.mark.asyncio
async def test_create_allows_disabled_even_if_enabled_priority_exists():
    from manager_server.core.application_config.log_masking_rule import (
        LogMaskingRuleService,
    )
    from manager_server.schemas.application_config_schemas import (
        LogMaskingRuleCreateBody,
    )

    created_row = SimpleNamespace(
        id=3,
        cluster_id="sp-rest",
        rule_id="disabled-rule",
        rule_name="dup-disabled",
        description=None,
        pattern=r"secret=\d+",
        replacement="******",
        priority=5,
        with_fingerprint=False,
        source="custom",
        enabled=False,
        data=None,
        created_at=None,
        updated_at=None,
    )
    handler = MagicMock()
    # list_records 在 disabled 路径上不会被调用（early return），但保留空实现。
    handler.list_records = AsyncMock(
        return_value=[
            SimpleNamespace(rule_id="existing", priority=5, enabled=True),
        ]
    )
    handler.create = AsyncMock(return_value=created_row)
    svc = LogMaskingRuleService(handler)

    with patch(
        "manager_server.core.application_config.log_masking_rule.gateway_request",
        new_callable=AsyncMock,
        return_value={"success_flag": True},
    ):
        out = await svc.create(
            "sp-rest",
            LogMaskingRuleCreateBody(
                rule_name="dup-disabled",
                pattern=r"secret=\d+",
                priority=5,
                enabled=False,
            ),
        )
    assert out.enabled is False
    assert out.priority == 5
    handler.list_records.assert_not_awaited()
    handler.create.assert_awaited()


@pytest.mark.asyncio
async def test_update_rejects_enabled_priority_collision():
    from manager_server.core.application_config.log_masking_rule import (
        LogMaskingRuleService,
    )
    from manager_server.schemas.application_config_schemas import (
        LogMaskingRuleUpdateBody,
    )

    existing = SimpleNamespace(
        id=2,
        cluster_id="sp-rest",
        rule_id="custom-rule-2",
        rule_name="custom",
        description=None,
        pattern=r"x=\d+",
        replacement="******",
        priority=8,
        with_fingerprint=False,
        source="custom",
        enabled=True,
        data=None,
        created_at=None,
        updated_at=None,
    )
    handler = MagicMock()
    handler.get = AsyncMock(return_value=existing)
    handler.list_records = AsyncMock(
        return_value=[
            SimpleNamespace(rule_id="other", priority=5, enabled=True),
        ]
    )
    handler.update = AsyncMock()
    svc = LogMaskingRuleService(handler)

    with patch(
        "manager_server.core.application_config.log_masking_rule.gateway_request",
        new_callable=AsyncMock,
    ) as gw_mock:
        with pytest.raises(ValueError, match="priority"):
            await svc.update(
                "sp-rest",
                "custom-rule-2",
                LogMaskingRuleUpdateBody(priority=5),
            )
    gw_mock.assert_not_awaited()
    handler.update.assert_not_awaited()


@pytest.mark.asyncio
async def test_rest_create_and_patch_with_fingerprint():
    from manager_server.core.application_config.log_masking_rule import (
        LogMaskingRuleService,
    )
    from manager_server.schemas.application_config_schemas import (
        LogMaskingRuleCreateBody,
        LogMaskingRuleUpdateBody,
    )

    created_row = SimpleNamespace(
        id=1,
        cluster_id="sp-rest",
        rule_id="custom-rule-fp",
        rule_name="fp-rule",
        description=None,
        pattern=r"token=\S+",
        replacement="******",
        priority=5,
        with_fingerprint=True,
        source="custom",
        enabled=True,
        data=None,
        created_at=None,
        updated_at=None,
    )
    handler = MagicMock()
    handler.list_records = AsyncMock(return_value=[])
    handler.create = AsyncMock(return_value=created_row)
    handler.get = AsyncMock(return_value=created_row)
    handler.update = AsyncMock(
        return_value=SimpleNamespace(**{**created_row.__dict__, "with_fingerprint": False})
    )

    svc = LogMaskingRuleService(handler)
    with patch(
        "manager_server.core.application_config.log_masking_rule.gateway_request",
        new_callable=AsyncMock,
        return_value={"success_flag": True},
    ):
        out = await svc.create(
            "sp-rest",
            LogMaskingRuleCreateBody(
                rule_name="fp-rule",
                pattern=r"token=\S+",
                priority=5,
                with_fingerprint=True,
            ),
        )
        assert out.with_fingerprint is True
        assert handler.create.await_args.args[1]["with_fingerprint"] is True

        patched = await svc.update(
            "sp-rest",
            "custom-rule-fp",
            LogMaskingRuleUpdateBody(with_fingerprint=False),
        )
    assert patched is not None
    assert patched.with_fingerprint is False
    assert handler.update.await_args.args[2]["with_fingerprint"] is False


@pytest.mark.asyncio
async def test_rest_update_ignores_source_field():
    from manager_server.core.application_config.log_masking_rule import (
        LogMaskingRuleService,
    )
    existing = SimpleNamespace(
        id=1,
        cluster_id="sp-rest",
        rule_id="custom-rule-1",
        rule_name="test",
        description=None,
        pattern=r"secret=\d+",
        replacement="******",
        priority=5,
        source="custom",
        enabled=True,
        data=None,
        created_at=None,
        updated_at=None,
    )
    handler = MagicMock()
    handler.get = AsyncMock(return_value=existing)
    handler.update = AsyncMock(return_value=existing)

    svc = LogMaskingRuleService(handler)
    body = MagicMock()
    body.model_dump.return_value = {"enabled": False, "source": "builtin"}

    with patch(
        "manager_server.core.application_config.log_masking_rule.gateway_request",
        new_callable=AsyncMock,
        return_value={"success_flag": True},
    ) as push_mock:
        await svc.update("sp-rest", "custom-rule-1", body)

    push_mock.assert_not_awaited()
    db_updates = handler.update.await_args.args[2]
    assert "source" not in db_updates


# ---------------------------------------------------------------------------
# 《日志脱敏规则下发.md》§10.3 REST CRUD
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_rest_list_and_get_after_bootstrap(manager_api: ManagerApiHarness):
    """§10.3.1：bootstrap 后列表含 builtin 种子，单条 builtin_email 可查询。"""
    h = manager_api
    await _bootstrap_builtin_rules(h)

    list_resp = await h.http.get(_log_masking_url(h))
    assert list_resp.status_code == 200
    list_body = list_resp.json()
    assert list_body["code"] == 200
    items = list_body["data"]["items"]
    assert items
    rule_ids = {item["rule_id"] for item in items}
    assert "builtin_email" in rule_ids
    assert _BUILTIN_IDS.issubset(rule_ids)

    enabled_resp = await h.http.get(_log_masking_url(h), params={"enabled": "true"})
    assert enabled_resp.status_code == 200
    enabled_ids = {
        item["rule_id"] for item in enabled_resp.json()["data"]["items"]
    }
    assert "builtin_email" in enabled_ids

    get_resp = await h.http.get(_log_masking_url(h, "/builtin_email"))
    assert get_resp.status_code == 200
    assert get_resp.json()["data"]["rule_id"] == "builtin_email"


@pytest.mark.asyncio
async def test_rest_create_custom_rule(manager_api: ManagerApiHarness):
    """§10.3.2：POST 生成 UUID，source 为 custom。"""
    h = manager_api
    await _bootstrap_builtin_rules(h)

    create_resp = await h.http.post(
        _log_masking_url(h),
        json={
            "rule_name": "订单号脱敏",
            "description": "REST 验证用",
            "pattern": r"ORD-[0-9]{10,}",
            "replacement": "******",
            "priority": 60,
            "enabled": True,
        },
    )
    assert create_resp.status_code == 200
    created = create_resp.json()["data"]
    assert created["source"] == "custom"
    rule_id = created["rule_id"]
    assert rule_id
    assert len(rule_id) >= 8


@pytest.mark.asyncio
async def test_rest_create_invalid_pattern_returns_400(
    manager_api: ManagerApiHarness,
):
    """§10.3.2：非法 pattern 返回 400，MDB 无新增行。"""
    h = manager_api
    await _bootstrap_builtin_rules(h)
    before = await _mdb_rule_ids(h)

    bad_resp = await h.http.post(
        _log_masking_url(h),
        json={"rule_name": "bad", "pattern": "(", "enabled": True},
    )
    assert bad_resp.status_code == 400
    assert await _mdb_rule_ids(h) == before


@pytest.mark.asyncio
async def test_rest_patch_custom_rule_and_disable_builtin_email(
    manager_api: ManagerApiHarness,
):
    """§10.3.3：PATCH 自定义规则 replacement/priority；关闭 builtin_email。"""
    h = manager_api
    await _bootstrap_builtin_rules(h)

    create_resp = await h.http.post(
        _log_masking_url(h),
        json={
            "rule_name": "订单号脱敏",
            "pattern": r"ORD-[0-9]{10,}",
            "replacement": "******",
            "priority": 60,
            "enabled": True,
        },
    )
    assert create_resp.status_code == 200
    rule_id = create_resp.json()["data"]["rule_id"]

    patch_resp = await h.http.patch(
        _log_masking_url(h, f"/{rule_id}"),
        json={"enabled": True, "replacement": "REDACT", "priority": 120},
    )
    assert patch_resp.status_code == 200
    patched = patch_resp.json()["data"]
    assert patched["replacement"] == "REDACT"
    assert patched["priority"] == 120

    disable_resp = await h.http.patch(
        _log_masking_url(h, "/builtin_email"),
        json={"enabled": False},
    )
    assert disable_resp.status_code == 200
    assert disable_resp.json()["data"]["enabled"] is False


@pytest.mark.asyncio
async def test_rest_delete_then_get_404(manager_api: ManagerApiHarness):
    """§10.3.4：DELETE 后再次 GET 返回 404。"""
    h = manager_api
    await _bootstrap_builtin_rules(h)

    create_resp = await h.http.post(
        _log_masking_url(h),
        json={
            "rule_name": "订单号脱敏",
            "pattern": r"ORD-[0-9]{10,}",
            "priority": 60,
            "enabled": True,
        },
    )
    assert create_resp.status_code == 200
    rule_id = create_resp.json()["data"]["rule_id"]

    delete_resp = await h.http.delete(_log_masking_url(h, f"/{rule_id}"))
    assert delete_resp.status_code == 200

    missing_resp = await h.http.get(_log_masking_url(h, f"/{rule_id}"))
    assert missing_resp.status_code == 404


@pytest.mark.asyncio
async def test_rest_list_search_source_and_sort(manager_api: ManagerApiHarness):
    """列表：search / source / sort_by 由后端处理。"""
    h = manager_api
    await _bootstrap_builtin_rules(h)

    create_resp = await h.http.post(
        _log_masking_url(h),
        json={
            "rule_name": "订单号脱敏",
            "description": "REST 列表筛选验证",
            "pattern": r"ORD-[0-9]{10,}",
            "replacement": "******",
            "priority": 60,
            "enabled": True,
        },
    )
    assert create_resp.status_code == 200

    builtin_resp = await h.http.get(_log_masking_url(h), params={"source": "builtin"})
    assert builtin_resp.status_code == 200
    builtin_items = builtin_resp.json()["data"]["items"]
    assert builtin_items
    assert all(item["source"] == "builtin" for item in builtin_items)
    assert "builtin_email" in {item["rule_id"] for item in builtin_items}

    custom_resp = await h.http.get(_log_masking_url(h), params={"source": "custom"})
    assert custom_resp.status_code == 200
    custom_items = custom_resp.json()["data"]["items"]
    assert custom_items
    assert all(item["source"] == "custom" for item in custom_items)
    assert any(item["rule_name"] == "订单号脱敏" for item in custom_items)

    search_resp = await h.http.get(_log_masking_url(h), params={"search": "订单号"})
    assert search_resp.status_code == 200
    search_items = search_resp.json()["data"]["items"]
    assert len(search_items) == 1
    assert search_items[0]["rule_name"] == "订单号脱敏"

    priority_resp = await h.http.get(_log_masking_url(h), params={"search": "60"})
    assert priority_resp.status_code == 200
    priority_items = priority_resp.json()["data"]["items"]
    assert any(item["rule_name"] == "订单号脱敏" for item in priority_items)

    sort_resp = await h.http.get(
        _log_masking_url(h),
        params={"sort_by": "rule_name", "sort_order": "asc"},
    )
    assert sort_resp.status_code == 200
    sort_names = [item["rule_name"] for item in sort_resp.json()["data"]["items"]]
    assert sort_names == sorted(sort_names, key=str.lower)
