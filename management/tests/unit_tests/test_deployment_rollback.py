# coding: utf-8
# Copyright (c) Huawei Technologies Co., Ltd. 2026-2026. All rights reserved

"""A failed deployment must reclaim the container, process and strategy record."""

import asyncio
from datetime import datetime
from unittest import TestCase
from unittest.mock import patch

from openjiuwen_runtime.management.deployments.base.models import DeployResult
from openjiuwen_runtime.management.manager import DeploymentManager
from openjiuwen_runtime.management.models.deployment_params import DeployAgentParams
from openjiuwen_runtime.management.models.enums import (
    DeploymentStatus,
    DeploymentType,
    DeployMode,
)


class _Strategy:
    """Records lifecycle calls; deploy can be made to fail."""

    def __init__(self, deploy_error=None, stop_error=None):
        self._deploy_error = deploy_error
        self._stop_error = stop_error
        self.created = False
        self.stopped = False
        self.records_deleted = False
        self.ready = False

    async def create_record(self, db_handler, deployment_id, version, **kwargs):
        self.created = True

    async def deploy(self, deployment_id, db_handler):
        if self._deploy_error:
            raise self._deploy_error
        return DeployResult(success=True, deployment_id=deployment_id, url=None)

    async def stop(self, deployment_id, db_handler):
        self.stopped = True
        if self._stop_error:
            raise self._stop_error
        return DeployResult(success=True, deployment_id=deployment_id)

    async def delete_record(self, db_handler, deployment_id):
        self.records_deleted = True

    async def get_status(self, deployment_id, db_handler):
        return DeploymentStatus.RUNNING if self.ready else DeploymentStatus.PENDING


class _Db:
    def __init__(self):
        self.updates = []
        self.rows = {}

    async def create(self, table_name, data):
        self.rows[data["deployment_id"]] = dict(data)
        return True

    async def update(self, table_name, filters, data):
        self.updates.append((filters, data))
        row = self.rows.get(filters.get("deployment_id"))
        if row:
            row.update(data)
        return row

    async def get(self, table_name, filters):
        return self.rows.get(filters.get("deployment_id"))


def _params():
    return DeployAgentParams(
        name="demo",
        version="1.0",
        mode=DeployMode.SUBPROCESS,
        user_id="u1",
        space_id="s1",
    )


def _ready_row(deployment_id: str) -> dict:
    now = datetime.utcnow()
    return {
        "id": 1,
        "deployment_id": deployment_id,
        "version": "1.0",
        "deployment_type": DeploymentType.AGENT,
        "deployment_status": DeploymentStatus.RUNNING,
        "name": "demo",
        "url": None,
        "user_id": "u1",
        "space_id": "s1",
        "created_at": now,
        "updated_at": now,
        "data": None,
    }


class TestDeployRollback(TestCase):

    def test_failed_deploy_reclaims_instance_and_record(self):
        strategy = _Strategy(deploy_error=RuntimeError("image pull failed"))
        db = _Db()
        manager = DeploymentManager(db, {DeployMode.SUBPROCESS: strategy})

        with self.assertRaises(RuntimeError):
            asyncio.run(manager.deploy_agent(_params()))

        self.assertTrue(strategy.stopped)
        self.assertTrue(strategy.records_deleted)
        self.assertEqual(db.updates[-1][1]["deployment_status"], DeploymentStatus.FAILED.value)

    def test_rollback_error_does_not_replace_deploy_error(self):
        strategy = _Strategy(
            deploy_error=RuntimeError("image pull failed"),
            stop_error=OSError("docker daemon unreachable"),
        )
        db = _Db()
        manager = DeploymentManager(db, {DeployMode.SUBPROCESS: strategy})

        with self.assertRaises(RuntimeError):
            asyncio.run(manager.deploy_agent(_params()))

        self.assertTrue(strategy.records_deleted)
        self.assertEqual(db.updates[-1][1]["deployment_status"], DeploymentStatus.FAILED.value)

    def test_successful_deploy_does_not_rollback(self):
        strategy = _Strategy()
        db = _Db()
        manager = DeploymentManager(db, {DeployMode.SUBPROCESS: strategy})

        async def fake_wait(deployment_id, *args, **kwargs):
            db.rows[deployment_id] = _ready_row(deployment_id)

        with patch.object(manager, "_wait_until_deployment_ready", fake_wait):
            info = asyncio.run(manager.deploy_agent(_params()))

        self.assertEqual(info.deployment_status, DeploymentStatus.RUNNING)
        self.assertFalse(strategy.stopped)
        self.assertFalse(strategy.records_deleted)
