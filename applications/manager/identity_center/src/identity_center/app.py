"""身份/认证服务 FastAPI 应用工厂。"""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from identity_center import __version__
from identity_center.core.authorization import DirectoryAuthorizationClient
from identity_center.infrastructure.config import settings
from identity_center.infrastructure.db import create_db_handler, database_config_summary
from identity_center.infrastructure.logger import configure_logging, get_logger
from identity_center.models.table_init import init_all_tables
from identity_center.routers.register import router_register

_log = get_logger(__name__)


@asynccontextmanager
async def lifespan(application: FastAPI):
    configure_logging()
    db_handler = create_db_handler()
    application.state.db_handler = db_handler
    await db_handler.init_database()
    await db_handler.connect()
    await init_all_tables(db_handler)

    from openjiuwen_runtime.foundation.db.sqlalchemy_handler import SQLAlchemyHandler

    from identity_center.core.federation import IdentityFederationService

    if not isinstance(db_handler, SQLAlchemyHandler):
        raise TypeError("identity federation requires a SQLAlchemy database handler")
    federation_service = await IdentityFederationService.create(db_handler, settings)
    application.state.federation_service = federation_service

    from identity_center.core.auth import seed_defaults

    await seed_defaults(db_handler)

    # One-time upgrade for tenants enabled with department groups: backfill the
    # federated marker on historical memberships written before sync-removal.
    if settings.federation_tenant_groups_enabled:
        from identity_center.core.iam.services import (
            backfill_federated_membership_markers,
        )

        await backfill_federated_membership_markers(db_handler)

    # JWT 签名密钥:落库自举(缺失则生成 RSA-2048 落身份库)+ 填充进程缓存。
    # 多副本天然读同一行 → k8s 一致,无需 Secret 同步。
    from identity_center.security.jwt_keys import load_signing_key, refresh_signing_keys

    await load_signing_key(db_handler)

    key_refresh_task = None
    if settings.jwt_rotation_seconds > 0:
        # Multi-replica key rotation: every replica periodically re-reads the shared
        # key store, so when one replica rotates the active key the others follow and
        # stop signing with a key that is about to leave the retention window.
        async def _refresh_signing_keys_loop() -> None:
            while True:
                await asyncio.sleep(settings.jwt_key_refresh_seconds)
                try:
                    await refresh_signing_keys(db_handler)
                except Exception:  # noqa: BLE001 — transient DB issues must not kill the task
                    _log.warning("jwt signing key refresh failed", exc_info=True)

        key_refresh_task = asyncio.create_task(_refresh_signing_keys_loop())

    _log.info(
        "startup",
        version=__version__,
        db=database_config_summary(),
        issuer=settings.jwt_issuer,
        audience=settings.jwt_audience,
        access_ttl=settings.access_ttl_seconds,
    )
    # Constructing the client performs no authorization-service request.
    directory_authorizer = DirectoryAuthorizationClient(settings.manager_base_url)
    application.state.directory_authorizer = directory_authorizer
    try:
        yield
    finally:
        if key_refresh_task is not None:
            key_refresh_task.cancel()
            try:
                await key_refresh_task
            except asyncio.CancelledError:
                pass
        await directory_authorizer.close()
        await federation_service.close()
        await db_handler.disconnect()
        _log.info("shutdown")


def create_app() -> FastAPI:
    application = FastAPI(
        title="identity-center",
        description="JiuwenClaw 身份/认证服务（OAuth2 + JWT，独立身份库）",
        version=__version__,
        lifespan=lifespan,
    )
    application.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    router_register(application)
    return application


app = create_app()
