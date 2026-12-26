"""Team quota read normalization, replay and service write boundaries."""

from unittest.mock import AsyncMock, patch

import pytest

from manager_server.core.quota import team_quota_policy as policy
from manager_server.schemas.common_schemas import INT32_MAX

pytestmark = pytest.mark.unit


@pytest.mark.parametrize("raw, expected", [
    (None, INT32_MAX), ("", INT32_MAX), (0, INT32_MAX),
    (7, 7), ("9", 9), (INT32_MAX + 1, INT32_MAX),
    (-3, 1), ("-3", 1), ("junk", 1),
    (float("nan"), 1), (float("inf"), 1), (float("-inf"), 1),
])
def test_read_limit_boundaries(raw, expected):
    with patch.object(policy.logger, "warning") as warning:
        _, body = policy.gateway_upsert_request({"max_teams_per_user": raw})
    assert body["max_teams_per_user"] == expected
    assert warning.called == (expected == 1)


@pytest.mark.parametrize("raw", [0, -3, "junk", float("nan"), float("inf")])
@pytest.mark.asyncio
async def test_list_and_replay_preserve_org_compatibility_without_opening_corrupt_xy(raw):
    row = {"policy_id": "legacy", "max_teams_per_user": raw,
           "max_teammates_per_team": 7, "max_teams_per_org": raw}
    handler = AsyncMock()
    handler.list_records.return_value = [row]
    result = await policy.TeamQuotaPolicyService(handler).list_policies(cluster_id="cluster")
    path, body = policy.gateway_upsert_request(row)
    assert path == "/api/v1/team-quota/policies"
    for item in (result["items"][0], body):
        assert item["max_teams_per_user"] == (INT32_MAX if raw == 0 else 1)
        assert item["max_teammates_per_team"] == 7
        assert item["max_teams_per_org"] == INT32_MAX


@pytest.mark.asyncio
@pytest.mark.parametrize("existing", [False, True])
async def test_upsert_normalizes_org_zero_before_gateway_and_create_or_update(existing):
    handler = AsyncMock()
    handler.get.return_value = {"policy_id": "p", "cluster_id": "cluster"} if existing else None
    order = []

    async def gateway(*_args):
        order.append("gateway")

    async def save(_table, *args):
        order.append("save")
        return args[-1]

    handler.create.side_effect = save
    handler.update.side_effect = save
    with patch.object(policy, "gateway_request", new_callable=AsyncMock, side_effect=gateway) as push:
        result = await policy.TeamQuotaPolicyService(handler).upsert(
            cluster_id="cluster", policy_id="p", max_teams_per_user=3,
            max_teammates_per_team=7, max_teams_per_org=0,
        )
    assert order == ["gateway", "save"]
    saved = (handler.update if existing else handler.create).await_args.args[-1]
    body = push.await_args.args[3]
    for item in (body, saved, result):
        assert item["max_teams_per_user"] == 3
        assert item["max_teammates_per_team"] == 7
        assert item["max_teams_per_org"] == INT32_MAX


@pytest.mark.asyncio
@pytest.mark.parametrize("field, raw", [
    (field, raw)
    for field in ("max_teams_per_user", "max_teammates_per_team", "max_teams_per_org")
    for raw in (-1, INT32_MAX + 1, "junk", float("nan"), float("inf"))
] + [("max_teams_per_user", 0), ("max_teammates_per_team", 0)])
async def test_invalid_service_input_never_pushes_or_saves(field, raw):
    handler = AsyncMock()
    with patch.object(policy, "gateway_request", new_callable=AsyncMock) as push:
        with pytest.raises(ValueError, match=field):
            await policy.TeamQuotaPolicyService(handler).upsert(cluster_id="cluster", **{field: raw})
    push.assert_not_awaited()
    handler.create.assert_not_awaited()
    handler.update.assert_not_awaited()
