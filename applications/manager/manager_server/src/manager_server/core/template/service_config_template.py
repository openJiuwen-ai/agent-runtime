"""服务配置模板 service_config_template 业务逻辑。

容器规格不再内联：模板仅绑定容器模板（main_container_id / sidecar_container_ids），
Out 投影返回 ``bound_containers`` 绑定摘要；创建/更新时校验绑定存在性。
历史兼容：``data.config_sync.containers`` wire 仍抽出落表（导入旧文件过渡）。
"""

from __future__ import annotations

from typing import Any

from openjiuwen_runtime.foundation.db.handler import DBHandler
from openjiuwen_runtime.foundation.db.sqlalchemy_handler import SQLAlchemyHandler
from sqlalchemy import insert
from sqlalchemy.exc import IntegrityError

from manager_server.core.template.errors import TemplateInUseError
from manager_server.core.template.service_config_container import (
    bound_container_briefs,
    build_wire_container_row,
    extract_wire_containers,
    load_row_by_container_id,
    load_wires_for_template,
    main_image_from_table,
    row_to_wire,
    strip_containers_from_data,
    upsert_wire_containers,
    wire_to_row,
)
from manager_server.infrastructure.common import resolve_order_by
from manager_server.infrastructure.utils import iso_datetime, new_uuid4, utc_now
from manager_server.models.instance_resource_models import (
    INSTANCE_SERVICE_RESOURCE_TABLE_DEF,
)
from manager_server.models.template_models import (
    SERVICE_CONFIG_CONTAINER_TABLE_DEF,
    SERVICE_CONFIG_TEMPLATE_INIT_SIDECAR_COLUMN,
    SERVICE_CONFIG_TEMPLATE_TABLE_DEF,
)
from manager_server.schemas.template_schemas import (
    ServiceConfigTemplateCreateBody,
    ServiceConfigTemplateListQuery,
    ServiceConfigTemplateOut,
    ServiceConfigTemplateUpdateBody,
)

_TABLE = SERVICE_CONFIG_TEMPLATE_TABLE_DEF.table_name
_SERVICE_RESOURCE_TABLE = INSTANCE_SERVICE_RESOURCE_TABLE_DEF.table_name
_LIST_ALL_CAP = 10_000
_ALLOWED_SORT_FIELDS = frozenset({
    "template_name",
    "description",
    "updated_at",
})


def _g(row: Any, key: str, default: Any = None) -> Any:
    return getattr(row, key, default)


async def _count_service_resource_refs(handler: DBHandler, template_id: str) -> int:
    """统计绑定该运行时模板的集群服务资源条数。"""
    tid = str(template_id or "").strip()
    if not tid:
        return 0
    return await handler.count_records(
        _SERVICE_RESOURCE_TABLE,
        {"ref_template_id": tid},
    )


async def _count_service_resource_ref_counts(handler: DBHandler) -> dict[str, int]:
    """批量统计各运行时模板被实例服务资源引用的条数，供列表和导入回读。"""
    counts: dict[str, int] = {}
    offset = 0
    while True:
        rows = await handler.list_records(
            _SERVICE_RESOURCE_TABLE,
            {},
            limit=_LIST_ALL_CAP,
            offset=offset,
        )
        for row in rows:
            tid = str(_g(row, "ref_template_id", "") or "").strip()
            if not tid:
                continue
            counts[tid] = counts.get(tid, 0) + 1
        if len(rows) < _LIST_ALL_CAP:
            return counts
        offset += len(rows)


async def _assert_service_config_not_referenced(
    handler: DBHandler,
    template_id: str,
    *,
    action: str = "delete",
) -> None:
    """禁用/删除前校验：仍被实例服务资源引用则拒绝。"""
    grant_count = await _count_service_resource_refs(handler, template_id)
    if grant_count > 0:
        verb = "disable" if action == "disable" else "delete"
        raise TemplateInUseError(
            "runtime_referenced_by_services",
            grant_count,
            f"cannot {verb} template: {grant_count} instance service "
            "resource reference(s) exist, remove grants first",
        )


def _matches_search(row: Any, query: str, *, main_image: str | None = None) -> bool:
    needle = query.strip().lower()
    if not needle:
        return True
    fields = [
        str(_g(row, "template_id", "") or ""),
        str(_g(row, "template_name", "") or ""),
        str(_g(row, "description", "") or ""),
        str(main_image or ""),
    ]
    return any(needle in field.lower() for field in fields)


def _as_int(value: Any, default: int) -> int:
    if value is None:
        return default
    return int(value)


async def row_to_out(
    handler: DBHandler,
    row: Any,
    *,
    reference_count: int = 0,
) -> ServiceConfigTemplateOut:
    sidecar_ids = _g(row, "sidecar_container_ids")
    if sidecar_ids is not None and not isinstance(sidecar_ids, list):
        sidecar_ids = None
    init_sidecar_ids = _g(row, SERVICE_CONFIG_TEMPLATE_INIT_SIDECAR_COLUMN)
    if init_sidecar_ids is not None and not isinstance(init_sidecar_ids, list):
        init_sidecar_ids = None
    briefs = await bound_container_briefs(handler, row)
    return ServiceConfigTemplateOut(
        id=row.id,
        template_id=str(row.template_id),
        template_name=row.template_name,
        description=row.description,
        namespace=str(_g(row, "namespace", "default") or "default"),
        node_name=_g(row, "node_name"),
        fs_group=_g(row, "fs_group"),
        pod_name=str(_g(row, "pod_name", "agentserver") or "agentserver"),
        sse_path=str(_g(row, "sse_path", "/sse") or "/sse"),
        kubeconfig=_g(row, "kubeconfig"),
        ready_timeout=_as_int(_g(row, "ready_timeout"), 300),
        ready_poll_interval=_as_int(_g(row, "ready_poll_interval"), 2),
        main_container_id=_g(row, "main_container_id"),
        sidecar_container_ids=sidecar_ids,
        init_sidecar_container_ids=init_sidecar_ids,
        volumes=_g(row, "volumes") if isinstance(_g(row, "volumes"), list) else None,
        pod_labels=(
            dict(_g(row, "pod_labels") or {})
            if isinstance(_g(row, "pod_labels"), dict)
            else {}
        ),
        main_image=await main_image_from_table(handler, row),
        bound_containers=briefs,
        min_idle_pods=_as_int(_g(row, "min_idle_pods"), 0),
        pod_concurrency=_as_int(_g(row, "pod_concurrency"), 2),
        pod_ttl=_as_int(_g(row, "pod_ttl"), 300),
        message_timeout=_as_int(_g(row, "message_timeout"), 600),
        scope_concurrency=_as_int(_g(row, "scope_concurrency"), 3),
        session_ttl=_as_int(_g(row, "session_ttl"), 60),
        periodic_refresh_enabled=bool(_g(row, "periodic_refresh_enabled", False)),
        periodic_refresh_times=(
            list(_g(row, "periodic_refresh_times") or [])
            if isinstance(_g(row, "periodic_refresh_times"), list)
            else []
        ),
        periodic_refresh_timezone=str(
            _g(row, "periodic_refresh_timezone") or "Asia/Shanghai"),
        enabled=bool(_g(row, "enabled", True)),
        reference_count=reference_count,
        # data 不再回填容器列表（绑定关系由 bound_containers 表达），仅保留
        # scopes / source_template_id 等元数据，供导入导出往返
        data=_strip_wire_containers_if_any(_g(row, "data")),
        created_at=iso_datetime(row.created_at),
        updated_at=iso_datetime(row.updated_at),
    )


def _strip_wire_containers_if_any(data: Any) -> dict[str, Any] | None:
    """Out 投影不再内联容器列表；存量 data.config_sync.containers 从响应剥离。"""
    if not isinstance(data, dict):
        return data if isinstance(data, dict) else None
    sync = data.get("config_sync")
    if not isinstance(sync, dict) or "containers" not in sync:
        return data
    stripped = strip_containers_from_data(data)
    return stripped if isinstance(stripped, dict) else None


def _split_body_data(data: Any) -> tuple[list[dict[str, Any]], dict[str, Any] | None]:
    wires = extract_wire_containers(data)
    return wires, strip_containers_from_data(data)


async def _assert_bound_containers_exist(
    handler: DBHandler,
    *,
    main_container_id: Any,
    sidecar_container_ids: Any,
    init_sidecar_container_ids: Any,
    pending: set[str] | None = None,
) -> None:
    """创建/更新前校验：绑定的容器模板（主 + sidecar）须已存在于容器模板目录。

    入参为目标态的**合并值**（更新场景 = 现有行 + 本次更新），否则仅更新
    init 标记时会拿不到已绑定的 sidecar 列表而误拒。
    ``pending``：同请求内联提交、推送成功后才落库的 container_id，视同存在。
    """
    pending = pending or set()

    async def _exists(cid: str) -> bool:
        return cid in pending or await load_row_by_container_id(handler, cid) is not None

    main = main_container_id
    if isinstance(main, str) and main.strip():
        if not await _exists(main.strip()):
            raise ValueError(f"bound main container template not found: {main.strip()}")
    sidecars = sidecar_container_ids
    if isinstance(sidecars, list):
        for sid in sidecars:
            if isinstance(sid, str) and sid.strip():
                if not await _exists(sid.strip()):
                    raise ValueError(
                        f"bound sidecar container template not found: {sid.strip()}"
                    )
    # initContainer 标记是绑定 sidecar 的装配位（有序子集），越界/重复引用一律拒绝
    init_sidecars = init_sidecar_container_ids
    if isinstance(init_sidecars, list):
        bound = {
            sid.strip()
            for sid in (sidecars or [])
            if isinstance(sid, str) and sid.strip()
        }
        normalized = []
        for sid in init_sidecars:
            if not isinstance(sid, str) or not sid.strip():
                raise ValueError("init_sidecar_container_ids entries must be non-empty strings")
            normalized.append(sid.strip())
        if len(set(normalized)) != len(normalized):
            raise ValueError(
                f"init_sidecar_container_ids has duplicates: {init_sidecars!r}"
            )
        for sid in normalized:
            if sid not in bound:
                raise ValueError(
                    f"init_sidecar_container_ids entry {sid!r} must also "
                    "be listed in sidecar_container_ids"
                )


class ServiceConfigTemplateService:
    def __init__(self, handler: DBHandler) -> None:
        self._handler = handler

    @staticmethod
    def build_row_for_create(
        body: ServiceConfigTemplateCreateBody, *, template_id: str, data: dict[str, Any] | None
    ) -> dict[str, Any]:
        return {
            "template_id": template_id,
            "template_name": body.template_name,
            "description": body.description,
            "namespace": body.namespace or "default",
            "node_name": body.node_name,
            "fs_group": body.fs_group,
            "pod_name": body.pod_name or "agentserver",
            "sse_path": body.sse_path or "/sse",
            "kubeconfig": body.kubeconfig,
            "ready_timeout": body.ready_timeout,
            "ready_poll_interval": body.ready_poll_interval,
            "main_container_id": body.main_container_id,
            "sidecar_container_ids": body.sidecar_container_ids,
            SERVICE_CONFIG_TEMPLATE_INIT_SIDECAR_COLUMN: body.init_sidecar_container_ids,
            "volumes": body.volumes,
            "pod_labels": dict(body.pod_labels or {}),
            "min_idle_pods": body.min_idle_pods,
            "pod_concurrency": body.pod_concurrency,
            "pod_ttl": body.pod_ttl,
            "message_timeout": body.message_timeout,
            "scope_concurrency": body.scope_concurrency,
            "session_ttl": body.session_ttl,
            "periodic_refresh_enabled": bool(body.periodic_refresh_enabled),
            "periodic_refresh_times": list(body.periodic_refresh_times or []),
            "periodic_refresh_timezone": (
                body.periodic_refresh_timezone or "Asia/Shanghai"),
            "enabled": body.enabled,
            "data": data,
        }

    async def create(
        self,
        body: ServiceConfigTemplateCreateBody,
    ) -> ServiceConfigTemplateOut:
        wires, data = _split_body_data(body.data)
        if wires:
            await upsert_wire_containers(self._handler, wires)
        await _assert_bound_containers_exist(
            self._handler,
            main_container_id=body.main_container_id,
            sidecar_container_ids=body.sidecar_container_ids,
            init_sidecar_container_ids=body.init_sidecar_container_ids,
        )
        template_uuid = new_uuid4()
        row = self.build_row_for_create(body, template_id=template_uuid, data=data)
        # 保存前预检（issue #203）：创建同样要过 foundation 校验，避免落库后
        # Runtime 才发现 volumes/挂载不一致。
        from manager_server.core.instance_resource.runtime_config_sync import (
            preflight_template_binding,
        )

        preflight_template_binding(
            row, await load_wires_for_template(self._handler, row))
        now = utc_now()
        payload = dict(row)
        payload.setdefault("created_at", now)
        payload.setdefault("updated_at", now)
        created = await self._handler.create(_TABLE, payload)
        return await self._out(created)

    async def import_templates(
        self, bodies: list[ServiceConfigTemplateCreateBody]
    ) -> list[ServiceConfigTemplateOut]:
        from manager_server.core.instance_resource.runtime_config_sync import (
            preflight_template_binding,
        )

        handler = self._handler
        if not isinstance(handler, SQLAlchemyHandler) or handler.session_factory is None:
            raise RuntimeError("Runtime template imports require a transactional database")

        containers: dict[str, dict[str, Any]] = {}
        templates = []
        for body in bodies:
            wires, data = _split_body_data(body.data)
            for wire in wires:
                container = build_wire_container_row(wire)
                container_id = container["container_id"]
                if containers.setdefault(container_id, container) != container:
                    raise ValueError(f"conflicting container specifications: {container_id}")
            templates.append(self.build_row_for_create(body, template_id=new_uuid4(), data=data))

        pending_ids = set(containers)
        overrides = {cid: row_to_wire(row) for cid, row in containers.items()}
        for body, template in zip(bodies, templates, strict=True):
            await _assert_bound_containers_exist(
                handler,
                main_container_id=body.main_container_id,
                sidecar_container_ids=body.sidecar_container_ids,
                init_sidecar_container_ids=body.init_sidecar_container_ids,
                pending=pending_ids,
            )
            preflight_template_binding(
                template, await load_wires_for_template(handler, template, container_overrides=overrides)
            )

        now = utc_now()
        container_table = handler.get_table(SERVICE_CONFIG_CONTAINER_TABLE_DEF.table_name)
        template_table = handler.get_table(_TABLE)
        try:
            async with handler.session_factory() as session, session.begin():
                for container in containers.values():
                    await session.execute(insert(container_table).values(
                        **container, created_at=now, updated_at=now,
                    ))
                for template in templates:
                    await session.execute(insert(template_table).values(
                        **template, created_at=now, updated_at=now,
                    ))
        except IntegrityError as exc:
            raise ValueError("Runtime template import conflicts with an existing record") from exc

        result = []
        reference_counts = await _count_service_resource_ref_counts(handler)
        for template in templates:
            saved = await handler.get(_TABLE, {"template_id": template["template_id"]})
            result.append(await row_to_out(
                handler,
                saved,
                reference_count=reference_counts.get(str(saved.template_id), 0),
            ))
        return result

    async def get(self, template_id: str) -> ServiceConfigTemplateOut | None:
        row = await self._handler.get(_TABLE, {"template_id": template_id})
        if row is None:
            return None
        return await self._out(row)

    async def list_templates(
        self,
        query: ServiceConfigTemplateListQuery,
    ) -> dict[str, Any]:
        page = max(query.page, 1)
        page_size = min(max(query.page_size, 1), 200)
        filters: dict[str, Any] = {}
        if query.enabled is not None:
            filters["enabled"] = query.enabled
        if query.namespace is not None:
            filters["namespace"] = query.namespace

        order_by = resolve_order_by(
            query.sort_by, query.sort_order, allowed_sort_fields=_ALLOWED_SORT_FIELDS
        )
        search_query = (query.search or "").strip()
        reference_counts = await _count_service_resource_ref_counts(self._handler)
        if search_query:
            rows = await self._handler.list_records(
                _TABLE,
                filters,
                limit=_LIST_ALL_CAP,
                offset=0,
                order_by=order_by,
            )
            items: list[dict[str, Any]] = []
            for r in rows:
                main_image = await main_image_from_table(self._handler, r)
                if not _matches_search(r, search_query, main_image=main_image):
                    continue
                items.append((await row_to_out(
                    self._handler,
                    r,
                    reference_count=reference_counts.get(str(r.template_id), 0),
                )).model_dump(mode="json"))
            total = len(items)
            offset = (page - 1) * page_size
            page_items = items[offset:offset + page_size]
            return {
                "items": page_items,
                "total": total,
                "page": page,
                "page_size": page_size,
            }

        offset = (page - 1) * page_size
        rows = await self._handler.list_records(
            _TABLE,
            filters,
            limit=page_size,
            offset=offset,
            order_by=order_by,
        )
        total = await self._handler.count_records(_TABLE, filters)
        items = [
            (await row_to_out(
                self._handler,
                r,
                reference_count=reference_counts.get(str(r.template_id), 0),
            )).model_dump(mode="json")
            for r in rows
        ]
        return {
            "items": items,
            "total": total,
            "page": page,
            "page_size": page_size,
        }

    async def update(
        self,
        template_id: str,
        body: ServiceConfigTemplateUpdateBody,
    ) -> ServiceConfigTemplateOut | None:
        updates = body.model_dump(exclude_unset=True)

        if not updates:
            row = await self._handler.get(_TABLE, {"template_id": template_id})
            return await self._out(row) if row is not None else None

        existing = await self._handler.get(_TABLE, {"template_id": template_id})
        if existing is None:
            return None

        if updates.get("enabled") is False and bool(_g(existing, "enabled", True)):
            await _assert_service_config_not_referenced(
                self._handler, template_id, action="disable"
            )

        # 随请求内联提交的容器 wire（历史兼容形态）同属目标态：Runtime 接受前不写
        # 容器表，否则被拒时容器目录已被覆盖——#7170 只是从模板层转移到容器层。
        container_overrides: dict[str, dict[str, Any]] = {}
        pending_wires: list[dict[str, Any]] = []
        if "data" in updates:
            pending_wires, data = _split_body_data(updates.get("data"))
            updates["data"] = data
            # 与 upsert 后从库里读回的形态保持一致（补默认值、剥离内部簿记 data）
            container_overrides = {
                str(wire["container_id"]): row_to_wire(wire_to_row(wire))
                for wire in pending_wires
            }

        # 绑定变更时校验存在性（仅当本次显式更新了绑定字段）
        if (
            "main_container_id" in updates
            or "sidecar_container_ids" in updates
            or "init_sidecar_container_ids" in updates
        ):
            await _assert_bound_containers_exist(
                self._handler,
                main_container_id=updates.get(
                    "main_container_id", _g(existing, "main_container_id")),
                sidecar_container_ids=updates.get(
                    "sidecar_container_ids", _g(existing, "sidecar_container_ids")),
                init_sidecar_container_ids=updates.get(
                    "init_sidecar_container_ids",
                    _g(existing, SERVICE_CONFIG_TEMPLATE_INIT_SIDECAR_COLUMN)),
                pending=set(container_overrides),
            )

        payload = dict(updates)
        if "init_sidecar_container_ids" in payload:
            # schema 字段名 -> 预留列名（reserve5 认领语义见 template_models.py）
            payload[SERVICE_CONFIG_TEMPLATE_INIT_SIDECAR_COLUMN] = payload.pop(
                "init_sidecar_container_ids"
            )
        payload["updated_at"] = utc_now()

        # 目标模板行（现有行 + 本次更新）：保存前预检与「先推 Runtime 再落库」共用
        target_row: dict[str, Any] = {
            key: getattr(existing, key, None)
            for key in (
                "template_id", "template_name", "description", "enabled",
                "data", "namespace", "node_name", "fs_group", "pod_name",
                "sse_path", "kubeconfig", "ready_timeout",
                "ready_poll_interval", "main_container_id",
                "sidecar_container_ids", SERVICE_CONFIG_TEMPLATE_INIT_SIDECAR_COLUMN,
                "volumes", "pod_labels",
                "min_idle_pods",
                "pod_concurrency", "pod_ttl", "scope_concurrency",
                "session_ttl", "message_timeout",
                "periodic_refresh_enabled", "periodic_refresh_times",
                "periodic_refresh_timezone",
            )
        }
        target_row.update(updates)
        if "init_sidecar_container_ids" in target_row:
            # 归一到 DB 列键（reserve5），Runtime 预检/下发按列名读取
            target_row[SERVICE_CONFIG_TEMPLATE_INIT_SIDECAR_COLUMN] = target_row.pop(
                "init_sidecar_container_ids"
            )

        # 保存前预检（issue #203）：模板级/绑定/volumes 变更先用与 Runtime
        # config_sync 共用的 foundation 校验跑一遍，不通过则不落库。
        runtime_keys = {
            "main_container_id", "sidecar_container_ids",
            "init_sidecar_container_ids", "volumes",
            "pod_labels",
            "namespace", "node_name", "fs_group", "pod_name", "sse_path",
            "ready_timeout", "ready_poll_interval", "scope_concurrency",
            "pod_concurrency", "session_ttl", "pod_ttl", "min_idle_pods",
            "message_timeout", "data", "enabled",
            "periodic_refresh_enabled", "periodic_refresh_times",
            "periodic_refresh_timezone",
        }
        if any(key in updates for key in runtime_keys):
            from manager_server.core.instance_resource.runtime_config_sync import (
                preflight_template_binding,
            )

            preflight_template_binding(
                target_row,
                await load_wires_for_template(
                    self._handler, target_row, container_overrides=container_overrides
                ),
            )

        # 先把目标态推给 Runtime，引用它的在线实例全部接受后才落库（与实例服务
        # 资源同序）：Runtime 拒绝（409 CONFIG_SYNC_BUSY 等）时 Manager 库零改动，
        # 页面不会留下一份未生效的配置（issue #7170）。
        from manager_server.core.template.push_template_to_runtime import (
            update_service_template_on_referencing_runtimes,
        )

        await update_service_template_on_referencing_runtimes(
            self._handler,
            template_id,
            template_override=target_row,
            container_overrides=container_overrides or None,
        )
        # Runtime 已接受：先补落内联容器，再写模板行（顺序与引用方向一致，
        # 模板引用永不悬挂）
        if pending_wires:
            await upsert_wire_containers(self._handler, pending_wires)
        row = await self._handler.update(
            _TABLE, {"template_id": template_id}, payload
        )
        if row is None:
            return None
        return await self._out(row)

    async def _out(self, row: Any) -> ServiceConfigTemplateOut:
        return await row_to_out(
            self._handler,
            row,
            reference_count=await _count_service_resource_refs(
                self._handler, str(row.template_id)
            ),
        )

    async def delete(self, template_id: str) -> bool:
        row = await self._handler.get(_TABLE, {"template_id": template_id})
        if row is None:
            return False
        await _assert_service_config_not_referenced(
            self._handler, template_id, action="delete"
        )
        # 容器表为全局目录，删模板不级联删 container 行（可能被其它模板引用）。
        return bool(await self._handler.delete(_TABLE, {"template_id": template_id}))
