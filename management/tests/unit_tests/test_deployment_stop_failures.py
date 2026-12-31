# coding: utf-8
# Copyright (c) Huawei Technologies Co., Ltd. 2026-2026. All rights reserved

"""Stop/delete must not report success when the workload is still running."""

import asyncio
import subprocess
import tempfile
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

from openjiuwen_runtime.management.deployments.base.models import DeployResult
from openjiuwen_runtime.management.deployments.docker.deployer import DockerDeployer
from openjiuwen_runtime.management.deployments.subprocess.deployer import (
    LocalSubprocessDeployer,
)
from openjiuwen_runtime.management.manager import DeploymentManager
from openjiuwen_runtime.management.models.enums import DeployMode


class _DockerStub(DockerDeployer):
    """Replace the docker CLI with canned per-subcommand results."""

    def __init__(self, stop_result, rm_result):
        super().__init__()
        self._stop_result = stop_result
        self._rm_result = rm_result
        self.commands = []

    async def _run_docker_command(self, *args):
        self.commands.append(args[0])
        return self._stop_result if args[0] == "stop" else self._rm_result


class TestDockerStopResult(TestCase):

    def test_rm_failure_is_reported(self):
        deployer = _DockerStub(stop_result=(True, ""), rm_result=(False, "permission denied"))

        result = asyncio.run(deployer.stop("dep-docker"))

        self.assertFalse(result.success)
        self.assertIn("permission denied", result.message)

    def test_missing_container_counts_as_stopped(self):
        deployer = _DockerStub(
            stop_result=(False, "Error: No such container: deploy_dep-docker"),
            rm_result=(False, "Error: No such container: deploy_dep-docker"),
        )

        result = asyncio.run(deployer.stop("dep-docker"))

        self.assertTrue(result.success)

    def test_rm_success_clears_container_bookkeeping(self):
        deployer = _DockerStub(stop_result=(False, "timeout"), rm_result=(True, "dep-docker"))
        getattr(deployer, "_containers")["dep-docker"] = "container-id"

        result = asyncio.run(deployer.stop("dep-docker"))

        self.assertTrue(result.success)
        self.assertNotIn("dep-docker", getattr(deployer, "_containers"))


def _kill_fails(pid: int) -> bool:
    return False


def _kill_succeeds(pid: int) -> bool:
    return True


def _process_alive(pid: int) -> bool:
    return True


def _process_gone(pid: int) -> bool:
    return False


class TestSubprocessStopResult(TestCase):

    def test_kill_failure_is_reported(self):
        deployer = LocalSubprocessDeployer()
        with patch.object(deployer, "_kill_by_pid", _kill_fails), patch.object(
            deployer, "_check_process_by_pid", _process_alive
        ):
            result = asyncio.run(deployer.stop("dep-sub", pid=4321))

        self.assertFalse(result.success)
        self.assertIn("4321", result.message)

    def test_gone_pid_counts_as_stopped(self):
        deployer = LocalSubprocessDeployer()
        with tempfile.TemporaryDirectory() as tmp, patch.object(
            deployer, "_kill_by_pid", _kill_fails
        ), patch.object(deployer, "_check_process_by_pid", _process_gone):
            venv_path = Path(tmp) / "venv"
            venv_path.mkdir()

            result = asyncio.run(deployer.stop("dep-sub", pid=4321, venv_path=str(venv_path)))

            self.assertTrue(result.success)
            self.assertFalse(venv_path.exists())

    def test_process_kept_registered_when_kill_times_out(self):
        deployer = LocalSubprocessDeployer()
        process = _StuckProcess()
        getattr(deployer, "_processes")["dep-stuck"] = process
        with tempfile.TemporaryDirectory() as tmp, patch(
            "asyncio.wait_for", new=_timed_out_wait_for
        ):
            venv_path = Path(tmp) / "venv"
            venv_path.mkdir()

            result = asyncio.run(deployer.stop("dep-stuck", venv_path=str(venv_path)))

            self.assertFalse(result.success)
            self.assertIn("dep-stuck", getattr(deployer, "_processes"))
            self.assertTrue(venv_path.exists())


async def _timed_out_wait_for(coro, timeout=None):
    """Drain the wrapped coroutine, then report the timeout the code expects."""
    await coro
    raise asyncio.TimeoutError


class _StuckProcess:
    """Terminate times out, kill leaves the process alive."""

    def __init__(self):
        self.pid = 6789
        self._wait_calls = 0

    def terminate(self):
        pass

    def kill(self):
        pass

    def wait(self, timeout=None):
        self._wait_calls += 1
        if self._wait_calls == 1:
            raise subprocess.TimeoutExpired(cmd="agent", timeout=timeout)
        return 0


class _FakeDbHandler:

    def __init__(self):
        self.deleted = []

    async def delete(self, table_name, filters):
        self.deleted.append((table_name, filters))
        return True


class _FakeStrategy:

    def __init__(self, stop_result: bool):
        self._stop_result = stop_result
        self.records_deleted = []

    async def stop(self, deployment_id, db_handler):
        return DeployResult(success=self._stop_result, deployment_id=deployment_id)

    async def delete_record(self, db_handler, deployment_id):
        self.records_deleted.append(deployment_id)


class TestDeleteDeploymentKeepsRecordOnStopFailure(TestCase):

    def _manager(self, stop_result: bool):
        strategy = _FakeStrategy(stop_result)
        db_handler = _FakeDbHandler()
        manager = DeploymentManager(db_handler, {DeployMode.SUBPROCESS: strategy})

        async def fake_get(*args, **kwargs):
            return {"deployment_id": "dep-del", "user_id": "u1", "space_id": "s1"}

        manager.get_deployment = fake_get
        return manager, strategy, db_handler

    def test_record_kept_when_stop_fails(self):
        manager, strategy, db_handler = self._manager(stop_result=False)

        result = asyncio.run(
            manager.delete_deployment("dep-del", DeployMode.SUBPROCESS, user_id="u1", space_id="s1")
        )

        self.assertFalse(result)
        self.assertEqual(strategy.records_deleted, [])
        self.assertEqual(db_handler.deleted, [])

    def test_record_deleted_when_stop_succeeds(self):
        manager, strategy, db_handler = self._manager(stop_result=True)

        result = asyncio.run(
            manager.delete_deployment("dep-del", DeployMode.SUBPROCESS, user_id="u1", space_id="s1")
        )

        self.assertTrue(result)
        self.assertEqual(strategy.records_deleted, ["dep-del"])
        self.assertEqual(len(db_handler.deleted), 1)
