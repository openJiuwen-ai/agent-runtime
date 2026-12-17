"""Federated ``preferred_username`` lookup and migration primitives (pre-IAM data)."""

from __future__ import annotations

import pytest
import pytest_asyncio
from openjiuwen_runtime.foundation.db.sqlite_handler import SQLiteHandler

from identity_center.core.iam.services import (
    UserService,
    backfill_federated_membership_markers,
)
from identity_center.infrastructure.utils import utc_now
from identity_center.models.identity_models import (
    FEDERATED_IDENTITY_TABLE_DEF,
    FEDERATION_CONNECTION_TABLE_DEF,
    IDENTITY_ORG_TABLE_DEF,
    IDENTITY_USER_ORG_MEMBERSHIP_TABLE_DEF,
    IDENTITY_USER_TABLE_DEF,
)
from identity_center.models.table_init import init_all_tables


@pytest_asyncio.fixture(name="handler")
async def handler_fixture(tmp_path):
    handler = SQLiteHandler(str(tmp_path / "identity.db"))
    await handler.init_database()
    await handler.connect()
    await init_all_tables(handler)
    yield handler
    await handler.disconnect()


async def _insert_connection(handler, connection_id: str, org_group_id: str) -> None:
    now = utc_now()
    await handler.create(
        FEDERATION_CONNECTION_TABLE_DEF.table_name,
        {
            "connection_id": connection_id,
            "provider_type": "oidc",
            "issuer": f"https://sso.example.test/realms/{connection_id}",
            "group_id": org_group_id,
            "name": connection_id,
            "default_role": "member",
            "status": "active",
            "created_at": now,
            "updated_at": now,
        },
    )


async def _insert_federated_user(
    handler,
    user_id: str,
    preferred_username: str,
    *,
    connection_id: str = "keycloak",
    identity_key: str | None = None,
    attributes_groups: list[str] | None = None,
) -> None:
    now = utc_now()
    await handler.create(
        IDENTITY_USER_TABLE_DEF.table_name,
        {
            "user_id": user_id,
            "display_name": preferred_username,
            "is_admin": False,
            "status": "active",
            "created_at": now,
            "updated_at": now,
        },
    )
    attributes: dict = {"preferred_username": preferred_username}
    if attributes_groups is not None:
        attributes["groups"] = attributes_groups
    await handler.create(
        FEDERATED_IDENTITY_TABLE_DEF.table_name,
        {
            "connection_id": connection_id,
            "issuer": f"https://sso.example.test/realms/{connection_id}",
            "external_subject": f"subject-{user_id}",
            "identity_key": identity_key or f"external-key-{user_id}",
            "user_id": user_id,
            "attributes": attributes,
            "first_login_at": now,
            "last_login_at": now,
            "created_at": now,
            "updated_at": now,
        },
    )


async def _insert_membership(handler, user_id: str, group_id: str, data=None) -> None:
    now = utc_now()
    await handler.create(
        IDENTITY_USER_ORG_MEMBERSHIP_TABLE_DEF.table_name,
        {
            "user_id": user_id,
            "group_id": group_id,
            "data": data,
            "created_at": now,
            "updated_at": now,
        },
    )


@pytest.mark.asyncio
async def test_federated_lookup_by_preferred_username(handler):
    await _insert_federated_user(handler, "fuser_alice", "alice.chen")
    user = await UserService(handler).get_by_federated_username("alice.chen")
    assert user is not None
    assert user["user_id"] == "fuser_alice"
    assert user["username"] == "alice.chen"
    assert user["identity_provider"] == "federated"


@pytest.mark.asyncio
async def test_federated_lookup_is_case_insensitive(handler):
    await _insert_federated_user(handler, "fuser_alice", "Alice.Chen")
    user = await UserService(handler).get_by_federated_username("alice.chen")
    assert user is not None
    assert user["user_id"] == "fuser_alice"


@pytest.mark.asyncio
async def test_federated_lookup_unknown_returns_none(handler):
    await _insert_federated_user(handler, "fuser_alice", "alice.chen")
    assert await UserService(handler).get_by_federated_username("bob") is None
    assert await UserService(handler).get_by_federated_username("") is None


@pytest.mark.asyncio
async def test_federated_lookup_disambiguates_connection(handler):
    """The same username across IdPs must resolve per connection, not the first row."""
    await _insert_federated_user(
        handler, "fuser_alpha", "shared.name", connection_id="idp-alpha"
    )
    await _insert_federated_user(
        handler, "fuser_beta", "shared.name", connection_id="idp-beta"
    )
    service = UserService(handler)
    assert (
        await service.get_by_federated_username("shared.name", connection_id="idp-alpha")
    )["user_id"] == "fuser_alpha"
    assert (
        await service.get_by_federated_username("shared.name", connection_id="idp-beta")
    )["user_id"] == "fuser_beta"


@pytest.mark.asyncio
async def test_federated_lookup_scans_beyond_first_page(handler):
    """The lookup is not capped at 1000 rows — the last identity is still reachable."""
    for index in range(201):
        await _insert_federated_user(handler, f"fuser_{index:03d}", f"user-{index:03d}")
    user = await UserService(handler).get_by_federated_username("user-200")
    assert user is not None
    assert user["user_id"] == "fuser_200"


@pytest.mark.asyncio
async def test_list_federated_users_paginates(handler):
    await _insert_federated_user(handler, "fuser_1", "one", connection_id="idp-a")
    await _insert_federated_user(handler, "fuser_2", "two", connection_id="idp-a")
    await _insert_federated_user(handler, "fuser_3", "three", connection_id="idp-b")
    service = UserService(handler)

    page1 = await service.list_federated_users(connection_id="idp-a", page=1, page_size=1)
    page2 = await service.list_federated_users(connection_id="idp-a", page=2, page_size=1)
    assert page1["total"] == 2
    assert [item["user_id"] for item in page1["items"]] == ["fuser_1"]
    assert [item["user_id"] for item in page2["items"]] == ["fuser_2"]
    assert page1["items"][0]["username"] == "one"
    assert page1["items"][0]["connection_id"] == "idp-a"

    assert (await service.list_federated_users())["total"] == 3


@pytest.mark.asyncio
async def test_backfill_marks_historical_memberships(handler):
    """Pre-upgrade IdP memberships are backfilled; manual/foreign rows are untouched."""
    await _insert_connection(handler, "keycloak", "jiuwen-org")
    await _insert_federated_user(
        handler, "fuser_alice", "alice.chen",
        attributes_groups=["jiuwen_finance", "jiuwen_user", "jiuwen_publisher"],
    )
    # Historical (marker-less) department membership present in the IdP claims → marked.
    await _insert_membership(handler, "fuser_alice", "jiuwen_finance")
    # Connection org membership → untouched.
    await _insert_membership(handler, "fuser_alice", "jiuwen-org")
    # Already marked → untouched.
    await _insert_membership(
        handler, "fuser_alice", "jiuwen-risk",
        data={"source": "federated", "connection_id": "keycloak"},
    )
    # Group NOT in the current IdP claims (removed upstream) → must NOT be marked.
    await _insert_membership(handler, "fuser_alice", "jiuwen-archived")
    # Admin-granted membership → must NOT be marked (never auto-removed).
    await _insert_membership(
        handler, "fuser_alice", "jiuwen-extra",
        data={"source": "manual"},
    )
    # Local user without a federated identity → untouched.
    await handler.create(
        IDENTITY_USER_TABLE_DEF.table_name,
        {
            "user_id": "local_bob", "display_name": "Bob", "is_admin": False,
            "status": "active", "created_at": utc_now(), "updated_at": utc_now(),
        },
    )
    await _insert_membership(handler, "local_bob", "jiuwen_finance")

    updated = await backfill_federated_membership_markers(handler)
    assert updated == 1

    rows = await handler.list_records(
        IDENTITY_USER_ORG_MEMBERSHIP_TABLE_DEF.table_name,
        {"user_id": "fuser_alice"},
        limit=10,
        offset=0,
    )
    by_group = {str(row.group_id): row.data for row in rows}
    assert by_group["jiuwen_finance"] == {"source": "federated", "connection_id": "keycloak"}
    assert by_group["jiuwen-org"] is None
    assert by_group["jiuwen-risk"] == {"source": "federated", "connection_id": "keycloak"}
    assert by_group["jiuwen-archived"] is None
    assert by_group["jiuwen-extra"] == {"source": "manual"}

    # Idempotent: a second run changes nothing.
    assert await backfill_federated_membership_markers(handler) == 0


@pytest.mark.asyncio
async def test_backfill_keeps_manual_membership_in_idp_groups(handler):
    """A manual grant whose group also appears in the current IdP claims stays manual."""
    await _insert_connection(handler, "keycloak", "jiuwen-org")
    await _insert_federated_user(
        handler, "fuser_alice", "alice.chen",
        attributes_groups=["jiuwen_finance"],
    )
    await _insert_membership(
        handler, "fuser_alice", "jiuwen_finance",
        data={"source": "manual"},
    )

    assert await backfill_federated_membership_markers(handler) == 0

    rows = await handler.list_records(
        IDENTITY_USER_ORG_MEMBERSHIP_TABLE_DEF.table_name,
        {"user_id": "fuser_alice", "group_id": "jiuwen_finance"},
        limit=1,
        offset=0,
    )
    assert rows
    assert rows[0].data == {"source": "manual"}


@pytest.mark.asyncio
async def test_admin_add_members_writes_manual_marker(handler):
    """Admin-granted memberships carry source=manual and survive the federated sync."""
    from identity_center.core.iam.services import OrgService

    await _insert_connection(handler, "keycloak", "jiuwen-org")
    await _insert_federated_user(handler, "fuser_alice", "alice.chen")
    await handler.create(
        IDENTITY_ORG_TABLE_DEF.table_name,
        {
            "group_id": "jiuwen-extra", "display_name": "Extra",
            "status": "active", "created_at": utc_now(), "updated_at": utc_now(),
        },
    )
    service = OrgService(handler)
    assert await service.add_members("jiuwen-extra", ["fuser_alice"]) == ["fuser_alice"]
    rows = await handler.list_records(
        IDENTITY_USER_ORG_MEMBERSHIP_TABLE_DEF.table_name,
        {"user_id": "fuser_alice", "group_id": "jiuwen-extra"},
        limit=1,
        offset=0,
    )
    assert rows
    assert rows[0].data == {"source": "manual"}


@pytest.mark.asyncio
async def test_backfill_paginates_beyond_first_page(handler):
    """The backfill scans all federated identities (no 1000-row cap)."""
    await _insert_connection(handler, "keycloak", "jiuwen-org")
    # 201 users; fuser_000 is the oldest id, so it lands on the second page.
    for index in range(201):
        await _insert_federated_user(handler, f"fuser_{index:03d}", f"user-{index:03d}")
    await _insert_membership(handler, "fuser_000", "jiuwen_finance")
    await handler.update(
        FEDERATED_IDENTITY_TABLE_DEF.table_name,
        {"user_id": "fuser_000"},
        {"attributes": {"preferred_username": "user-000", "groups": ["jiuwen_finance"]}},
    )

    updated = await backfill_federated_membership_markers(handler)
    assert updated == 1
    rows = await handler.list_records(
        IDENTITY_USER_ORG_MEMBERSHIP_TABLE_DEF.table_name,
        {"user_id": "fuser_000", "group_id": "jiuwen_finance"},
        limit=1,
        offset=0,
    )
    assert rows
    assert rows[0].data == {"source": "federated", "connection_id": "keycloak"}


@pytest.mark.asyncio
async def test_local_username_lookup_still_works(handler):
    service = UserService(handler)
    created = await service.create(
        user_id=None, display_name="Local User", username="local_user", password="secret-123",
    )
    assert (await service.get_by_local_username("local_user"))["user_id"] == created["user_id"]
