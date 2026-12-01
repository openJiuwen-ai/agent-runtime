"""Manager certificate identity stays independent from managed instance IDs."""

from types import SimpleNamespace

import pytest
from openjiuwen_runtime.foundation.security.link_certificate_bundle import (
    issue_bundle,
    materialize_role,
)
from openjiuwen_runtime.foundation.security.link_profile import cert_fingerprint

from manager_server.core.instance.link_binding_service import (
    InstanceLinkBindingService,
    LinkBindingConflict,
)
from manager_server.schemas.link_binding_schemas import LinkBindingCreateBody
from manager_server.security.link_mtls import ManagerLinkMTLSConfig, ManagerLinkMTLSError


class _DB:
    def __init__(self) -> None:
        self.tables = {
            "instance_info": {
                "manager-row-a": {
                    "jiuwenclaw_id": "manager-row-a",
                    "gateway_host": "http://gateway:8775",
                    "runtime_host": "http://runtime:8091",
                },
                "manager-row-b": {
                    "jiuwenclaw_id": "manager-row-b",
                    "gateway_host": "https://gateway-b.example:8775",
                    "runtime_host": "https://runtime-b.example:8091",
                },
            },
            "instance_link_binding": {},
        }

    async def get(self, table, filters):
        for row in self.tables[table].values():
            if all(row.get(key) == value for key, value in filters.items()):
                return SimpleNamespace(**row)
        return None

    async def create(self, table, data):
        row = dict(data)
        self.tables[table][row["jiuwenclaw_id"]] = row
        return SimpleNamespace(**row)

    async def update(self, table, filters, data):
        row = await self.get(table, filters)
        if row is None:
            return None
        stored = self.tables[table][row.jiuwenclaw_id]
        stored.update(data)
        return SimpleNamespace(**stored)


@pytest.fixture
def manager(monkeypatch, tmp_path):
    from openjiuwen_runtime.foundation.security import link_profile as profiles

    for name in (
        "JIUWENSWARM_LINK_MTLS_CA_FILE",
        "JIUWENSWARM_LINK_MTLS_CERT_FILE",
        "JIUWENSWARM_LINK_MTLS_KEY_FILE",
    ):
        monkeypatch.delenv(name, raising=False)
    bundle = issue_bundle(
        mtls_deployment_id="deployment-bootstrap-id",
        endpoints={"gateway": "gateway:8775", "runtime": "runtime:8091"},
    )
    materialize_role(bundle, "manager", tmp_path / "manager")
    monkeypatch.setenv("JIUWENSWARM_LINK_MTLS_MODE", "enforce")
    monkeypatch.delenv("JIUWENSWARM_LINK_MTLS_PROFILE", raising=False)
    monkeypatch.setattr(profiles, "DEFAULT_IDENTITY_ROOT", tmp_path)
    return ManagerLinkMTLSConfig.from_env()


def _binding_request(manager, binding_id, gateway_endpoint, runtime_endpoint):
    return LinkBindingCreateBody(
        mtls_binding_id=binding_id,
        mtls_binding_epoch=1,
        mtls_gateway_endpoint=gateway_endpoint,
        mtls_runtime_endpoint=runtime_endpoint,
        manager_cert_fingerprint=cert_fingerprint(manager.profile.cert_file),
        gateway_cert_fingerprint="b" * 64,
        runtime_cert_fingerprint="c" * 64,
        agentserver_cert_fingerprint="d" * 64,
        trust_bundle_ref="profile://ca",
        updated_by="admin",
    )


@pytest.mark.asyncio
async def test_manager_profile_is_adopted_without_changing_business_instance_id(manager):
    db = _DB()
    headers = await manager.binding_headers(db, "manager-row-a")
    assert headers == {
        "X-Jiuwenswarm-Mtls-Binding-Id": manager.profile.mtls_binding_id,
        "X-Jiuwenswarm-Mtls-Binding-Epoch": str(manager.profile.mtls_binding_epoch),
    }
    assert "manager-row-a" in db.tables["instance_link_binding"]
    assert manager.resolve_endpoint("http://runtime:8091", role="runtime") == "https://runtime:8091"
    with pytest.raises(ManagerLinkMTLSError, match="instance not found"):
        await manager.binding_headers(db, "somebody-else")


@pytest.mark.asyncio
async def test_manager_profile_adopts_existing_local_service_aliases(manager, monkeypatch):
    monkeypatch.setenv("POD_NAMESPACE", "tenant-a")
    db = _DB()
    instance = db.tables["instance_info"]["manager-row-a"]
    instance.update(gateway_host="http://gateway.tenant-a:8775", runtime_host="http://runtime.tenant-a.svc:8091")

    target = await manager.target(db, "manager-row-a", role="gateway", endpoint=instance["gateway_host"])
    assert target.endpoint == "https://gateway.tenant-a:8775"
    binding = db.tables["instance_link_binding"]["manager-row-a"]
    assert binding["mtls_gateway_active_key"] == "gateway:8775"
    assert binding["mtls_runtime_active_key"] == "runtime:8091"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("gateway_endpoint", "runtime_endpoint", "conflicting_role"),
    [
        ("gateway.tenant-a:8775", "runtime.tenant-b:8091", "gateway"),
        ("gateway:19000", "runtime.tenant-a.svc.cluster.local:8091", "runtime"),
    ],
)
async def test_explicit_binding_conflicts_with_automatically_bound_alias(
    manager, monkeypatch, gateway_endpoint, runtime_endpoint, conflicting_role,
):
    monkeypatch.setenv("POD_NAMESPACE", "tenant-a")
    db = _DB()
    db.tables["instance_info"]["manager-row-b"].update(
        gateway_host=gateway_endpoint,
        runtime_host=runtime_endpoint,
    )
    service = InstanceLinkBindingService(db)
    await service.adopt_deployment_profile("manager-row-a", manager.profile)

    body = _binding_request(manager, "binding-b", gateway_endpoint, runtime_endpoint)
    with pytest.raises(LinkBindingConflict, match=f"mtls_{conflicting_role}.*already actively bound"):
        await service.bind("manager-row-b", body)
    assert set(db.tables["instance_link_binding"]) == {"manager-row-a"}


@pytest.mark.asyncio
@pytest.mark.parametrize("initial_mode", ["off", "enforce"])
async def test_auto_binding_respects_explicit_keys_from_both_versions(manager, monkeypatch, initial_mode):
    monkeypatch.setenv("POD_NAMESPACE", "tenant-a")
    db = _DB()
    qualified_gateway = "gateway.tenant-a.svc.cluster.local:8775"
    qualified_runtime = "runtime.tenant-a:8091"
    db.tables["instance_info"]["manager-row-b"].update(
        gateway_host=qualified_gateway,
        runtime_host=qualified_runtime,
    )
    service = InstanceLinkBindingService(db)
    body = _binding_request(manager, "binding-b", qualified_gateway, qualified_runtime)
    with monkeypatch.context() as initial:
        initial.setenv("JIUWENSWARM_LINK_MTLS_MODE", initial_mode)
        await service.bind("manager-row-b", body)

    with pytest.raises(LinkBindingConflict, match="gateway.*already actively bound"):
        await service.adopt_deployment_profile("manager-row-a", manager.profile)
    bound = db.tables["instance_link_binding"]["manager-row-b"]
    assert bound["mtls_gateway_active_key"] == (
        qualified_gateway if initial_mode == "off" else "gateway:8775"
    )
    assert bound["mtls_gateway_endpoint"] == qualified_gateway
    assert set(db.tables["instance_link_binding"]) == {"manager-row-b"}


@pytest.mark.asyncio
async def test_binding_replay_and_request_can_use_equivalent_local_aliases(manager, monkeypatch):
    monkeypatch.setenv("POD_NAMESPACE", "tenant-a")
    db = _DB()
    instance = db.tables["instance_info"]["manager-row-a"]
    instance.update(gateway_host="gateway.tenant-a:8775", runtime_host="runtime:8091")
    service = InstanceLinkBindingService(db)
    body = _binding_request(manager, "binding-a", "gateway:8775", "runtime:8091")
    first = await service.bind("manager-row-a", body)
    alias_body = body.model_copy(update={"mtls_gateway_endpoint": "gateway.tenant-a.svc:8775"})
    replay = await service.bind("manager-row-a", alias_body)
    target = await manager.target(
        db, "manager-row-a", role="gateway", endpoint="http://gateway.tenant-a.svc:8775",
    )

    assert first.mtls_gateway_endpoint == "gateway.tenant-a:8775"
    assert replay == first
    assert target.endpoint == "https://gateway.tenant-a.svc:8775"
    with pytest.raises(ManagerLinkMTLSError, match="active mTLS link binding"):
        await manager.target(db, "manager-row-a", role="gateway", endpoint="https://gateway.tenant-b:8775")


@pytest.mark.asyncio
async def test_bindings_do_not_normalize_a_different_namespace_or_port(manager, monkeypatch):
    monkeypatch.setenv("POD_NAMESPACE", "tenant-a")
    db = _DB()
    gateway_endpoint, runtime_endpoint = "gateway.tenant-b:8775", "runtime:19000"
    db.tables["instance_info"]["manager-row-b"].update(
        gateway_host=gateway_endpoint,
        runtime_host=runtime_endpoint,
    )
    service = InstanceLinkBindingService(db)
    await service.adopt_deployment_profile("manager-row-a", manager.profile)
    await service.bind("manager-row-b", _binding_request(manager, "binding-b", gateway_endpoint, runtime_endpoint))

    binding = db.tables["instance_link_binding"]["manager-row-b"]
    assert binding["mtls_gateway_active_key"] == gateway_endpoint
    assert binding["mtls_runtime_active_key"] == runtime_endpoint


@pytest.mark.asyncio
async def test_one_manager_identity_selects_independent_instance_bindings(manager):
    db = _DB()
    await manager.binding_headers(db, "manager-row-a")
    await InstanceLinkBindingService(db).bind(
        "manager-row-b",
        LinkBindingCreateBody(
            mtls_binding_id="binding-b",
            mtls_binding_epoch=7,
            mtls_gateway_endpoint="gateway-b.example:8775",
            mtls_runtime_endpoint="runtime-b.example:8091",
            manager_cert_fingerprint=cert_fingerprint(manager.profile.cert_file),
            gateway_cert_fingerprint="b" * 64,
            runtime_cert_fingerprint="c" * 64,
            agentserver_cert_fingerprint="d" * 64,
            trust_bundle_ref="profile://ca",
            updated_by="admin",
        ),
    )

    first = await manager.target(
        db,
        "manager-row-a",
        role="gateway",
        endpoint="http://gateway:8775",
    )
    second = await manager.target(
        db,
        "manager-row-b",
        role="gateway",
        endpoint="https://gateway-b.example:8775",
    )

    assert first.headers == {
        "X-Jiuwenswarm-Mtls-Binding-Id": manager.profile.mtls_binding_id,
        "X-Jiuwenswarm-Mtls-Binding-Epoch": str(manager.profile.mtls_binding_epoch),
    }
    assert second.headers == {
        "X-Jiuwenswarm-Mtls-Binding-Id": "binding-b",
        "X-Jiuwenswarm-Mtls-Binding-Epoch": "7",
    }
    assert first.client_kwargs["transport"].expected_fingerprints == {
        manager.profile.current()["peers"]["gateway"][0]
    }
    assert second.client_kwargs["transport"].expected_fingerprints == {"b" * 64}


@pytest.mark.asyncio
async def test_database_unbind_does_not_revoke_manager_service_certificate(manager):
    db = _DB()
    await manager.binding_headers(db, "manager-row-a")
    binding, rotation_required = await InstanceLinkBindingService(db).unbind(
        "manager-row-a", updated_by="admin"
    )
    assert binding.status == "unbound"
    assert rotation_required is True
    assert manager.profile.current()["status"] == "active"
    with pytest.raises(ManagerLinkMTLSError, match="no active"):
        await manager.binding_headers(db, "manager-row-a")


@pytest.mark.asyncio
async def test_automatic_adoption_rejects_endpoint_paths(manager):
    db = _DB()
    db.tables["instance_info"]["manager-row-a"]["gateway_host"] = (
        "http://gateway:8775/unexpected"
    )
    with pytest.raises(ManagerLinkMTLSError, match="gateway_host does not match"):
        await manager.binding_headers(db, "manager-row-a")


@pytest.mark.asyncio
async def test_automatic_adoption_rejects_non_http_endpoint(manager):
    db = _DB()
    db.tables["instance_info"]["manager-row-a"]["gateway_host"] = "ftp://gateway:8775"
    with pytest.raises(ManagerLinkMTLSError, match="gateway_host does not match"):
        await manager.binding_headers(db, "manager-row-a")


@pytest.mark.asyncio
async def test_manager_target_rejects_non_management_role(manager):
    with pytest.raises(ManagerLinkMTLSError, match="gateway or runtime"):
        await manager.target(
            _DB(),
            "manager-row-a",
            role="agentserver",
            endpoint="https://agentserver:8766",
        )


@pytest.mark.asyncio
async def test_manager_target_must_match_the_bound_instance_endpoint(manager):
    db = _DB()
    await manager.binding_headers(db, "manager-row-a")
    with pytest.raises(ManagerLinkMTLSError, match="active mTLS link binding"):
        await manager.target(
            db,
            "manager-row-a",
            role="gateway",
            endpoint="https://different-gateway:8775",
        )
