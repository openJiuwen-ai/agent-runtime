# Copyright (c) Huawei Technologies Co., Ltd. 2026-2026. All rights reserved
"""DeployRunner 子进程执行器测试：伪造 deploy.sh（JSON 进度/失败/取消/超时/管道隔离）。"""

from __future__ import annotations

import asyncio
import json
import tempfile
from datetime import timedelta
from pathlib import Path

import pytest
import pytest_asyncio

from manager_server.core.deployment import runner as runner_mod
from manager_server.core.deployment.runner import DeployRunner
from manager_server.infrastructure.utils import utc_now
from manager_server.models.deployment_models import (
    DEPLOYMENT_LOG_TABLE_DEF,
    DEPLOYMENT_TASK_TABLE_DEF,
)
from openjiuwen_runtime.foundation.db.sqlite_handler import SQLiteHandler

pytestmark = pytest.mark.asyncio


@pytest_asyncio.fixture(name="handler")
async def sqlite_handler_fixture(tmp_path: Path) -> SQLiteHandler:
    h = SQLiteHandler(str(tmp_path / "runner.db"))
    await h.init_database()
    await h.connect()
    await h.init_table(DEPLOYMENT_TASK_TABLE_DEF)
    await h.init_table(DEPLOYMENT_LOG_TABLE_DEF)
    yield h
    await h.disconnect()


@pytest.fixture
def fast_ticks(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(runner_mod, "_PUMP_TICK", 0.05)
    monkeypatch.setattr(runner_mod, "_CANCEL_CHECK_INTERVAL", 0.2)
    monkeypatch.setattr(runner_mod, "_HEARTBEAT_INTERVAL", 0.5)
    monkeypatch.setattr(runner_mod, "_PROGRESS_PERSIST_INTERVAL", 0.1)
    monkeypatch.setattr(runner_mod, "_MIN_TASK_BUDGET_SECONDS", 1)


@pytest.fixture
def fake_tool(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """伪造工具树：deploy.sh 为可控输出的 bash 脚本。"""
    tool_dir = tmp_path / "tool"
    tool_dir.mkdir()
    monkeypatch.setattr(runner_mod, "resolve_tool_dir", lambda: tool_dir)
    return tool_dir


async def _make_task(handler: SQLiteHandler, deployment_id: str = "dp-run-1") -> dict:
    now = utc_now()
    await handler.create(
        DEPLOYMENT_TASK_TABLE_DEF.table_name,
        {
            "deployment_id": deployment_id,
            "namespace": "ns-run",
            "cluster_name": "run-instance",
            "deploy_mode": "full",
            "status": "running",
            "phase": "validate",
            "created_by": "tester",
            "created_at": now,
            "updated_at": now,
            "started_at": now,
            "heartbeat_at": now,
        },
    )
    return {
        "deployment_id": deployment_id,
        "namespace": "ns-run",
        "cluster_name": "run-instance",
        "deploy_mode": "full",
        "params": {},
        "defaults_snapshot": {},
        "created_by": "tester",
    }


def _write_script(tool_dir: Path, body: str) -> None:
    (tool_dir / "deploy.sh").write_text("#!/usr/bin/env bash\n" + body, encoding="utf-8")


async def _run(handler: SQLiteHandler, task: dict, env_content: str = 'NAMESPACE="ns-run"\n') -> dict:
    runner = DeployRunner(handler, task, env_content)
    return await runner.run()


def _capture_work_dirs(monkeypatch: pytest.MonkeyPatch) -> list[Path]:
    """记录 DeployRunner 创建的临时工作目录，避免测试读取受保护成员。"""
    created: list[Path] = []
    real_mkdtemp = tempfile.mkdtemp

    def _mkdtemp(*args, **kwargs):
        path = real_mkdtemp(*args, **kwargs)
        created.append(Path(path))
        return path

    monkeypatch.setattr(runner_mod.tempfile, "mkdtemp", _mkdtemp)
    return created


async def test_success_flow(handler, fake_tool, fast_ticks):
    _write_script(
        fake_tool,
        "\n".join(
            [
                'echo "@@DEPLOY_JSON@@{\\"event\\":\\"phase\\",\\"phase\\":\\"validate\\",\\"state\\":\\"ok\\"}"',
                'printf "plain \\033[36mansi\\033[0m line\\n"',
                'echo "@@DEPLOY_JSON@@{\\"event\\":\\"component\\",\\"component\\":\\"secret\\",\\"index\\":\\"1\\",\\"total\\":\\"5\\",\\"state\\":\\"start\\"}"',
                'echo "@@DEPLOY_JSON@@{\\"event\\":\\"component\\",\\"component\\":\\"secret\\",\\"index\\":\\"1\\",\\"total\\":\\"5\\",\\"state\\":\\"ok\\"}"',
                'echo "ENVFILE=$DEPLOY_ENV_FILE"',
                'test -d "$DEPLOY_CONF_DIR" && echo "CONFDIR_OK"',
                'test "$DEPLOY_JSON_PROGRESS" = 1 && echo "JSONPROG_OK"',
                'grep -q \'^NAMESPACE="ns-run"$\' "$DEPLOY_ENV_FILE" && echo "ENVCUSTOM_OK"',
                'echo "@@DEPLOY_JSON@@{\\"event\\":\\"summary\\",\\"status\\":\\"success\\",\\"elapsed\\":\\"1\\"}"',
                "exit 0",
            ]
        ),
    )
    task = await _make_task(handler)
    result = await _run(handler, task)

    assert result["status"] == "success"
    assert result["error_summary"] is None
    row = await handler.get(
        DEPLOYMENT_TASK_TABLE_DEF.table_name, {"deployment_id": task["deployment_id"]}
    )
    assert row.status == "success"
    assert row.phase == "finished"
    progress = dict(row.progress or {})
    assert progress["phases"]["validate"] == "ok"
    assert progress["components"]["secret"]["state"] == "ok"
    assert progress["log_truncated"] is False

    logs = list(
        await handler.list_records(
            DEPLOYMENT_LOG_TABLE_DEF.table_name,
            {"deployment_id": task["deployment_id"]},
            limit=100,
            offset=0,
            order_by=[("seq", False)],
        )
    )
    contents = [r.content for r in logs]
    assert any("ansi" in c and "\x1b" not in c for c in contents)   # ANSI 已剥离
    assert "CONFDIR_OK" in contents and "JSONPROG_OK" in contents and "ENVCUSTOM_OK" in contents
    seqs = [r.seq for r in logs]
    assert seqs == sorted(seqs)


async def test_failure_flow_captures_fail_message(handler, fake_tool, fast_ticks):
    _write_script(
        fake_tool,
        "\n".join(
            [
                'echo "@@DEPLOY_JSON@@{\\"event\\":\\"component\\",\\"component\\":\\"gateway\\",\\"index\\":\\"4\\",\\"total\\":\\"5\\",\\"state\\":\\"fail\\",\\"message\\":\\"gateway 就绪等待超时\\"}"',
                'echo "@@DEPLOY_JSON@@{\\"event\\":\\"summary\\",\\"status\\":\\"failed\\",\\"elapsed\\":\\"9\\"}"',
                "exit 1",
            ]
        ),
    )
    task = await _make_task(handler, "dp-run-fail")
    result = await _run(handler, task)
    assert result["status"] == "failed"
    assert "gateway 就绪等待超时" in (result["error_summary"] or "")
    row = await handler.get(
        DEPLOYMENT_TASK_TABLE_DEF.table_name, {"deployment_id": "dp-run-fail"}
    )
    assert row.status == "failed"
    assert row.exit_code == 1


async def test_cancel_kills_process_group(handler, fake_tool, fast_ticks):
    _write_script(fake_tool, "sleep 300\n")
    task = await _make_task(handler, "dp-run-cancel")
    runner = DeployRunner(handler, task, 'NAMESPACE="ns-run"\n')
    run_task = asyncio.create_task(runner.run())
    await asyncio.sleep(0.6)
    await handler.update(
        DEPLOYMENT_TASK_TABLE_DEF.table_name,
        {"deployment_id": "dp-run-cancel"},
        {"cancel_requested": True},
    )
    result = await asyncio.wait_for(run_task, timeout=15)
    assert result["status"] == "cancelled"


async def test_timeout_terminates(handler, fake_tool, fast_ticks, monkeypatch):
    from manager_server.infrastructure.config import settings

    monkeypatch.setattr(settings, "deploy_task_timeout_seconds", 1)
    _write_script(fake_tool, "sleep 300\n")
    task = await _make_task(handler, "dp-run-timeout")
    runner = DeployRunner(handler, task, 'NAMESPACE="ns-run"\n')
    result = await asyncio.wait_for(runner.run(), timeout=20)
    assert result["status"] == "failed"
    assert "超时" in (result["error_summary"] or "")


async def test_log_truncation_marks_and_stops(handler, fake_tool, fast_ticks, monkeypatch):
    from manager_server.infrastructure.config import settings

    monkeypatch.setattr(settings, "deploy_log_max_lines", 5)
    _write_script(fake_tool, "for i in $(seq 1 50); do echo line-$i; done\n")
    task = await _make_task(handler, "dp-run-trunc")
    result = await _run(handler, task)
    assert result["status"] == "success"
    logs = list(
        await handler.list_records(
            DEPLOYMENT_LOG_TABLE_DEF.table_name,
            {"deployment_id": "dp-run-trunc"},
            limit=100,
            offset=0,
        )
    )
    assert len(logs) <= 7   # 上限 + 截断标记行
    assert any("已截断" in r.content for r in logs)
    row = await handler.get(
        DEPLOYMENT_TASK_TABLE_DEF.table_name, {"deployment_id": "dp-run-trunc"}
    )
    assert (row.progress or {}).get("log_truncated") is True


async def test_missing_tool_marks_failed(handler, fake_tool, fast_ticks):
    # deploy.sh 不存在 → FileNotFoundError → failed
    task = await _make_task(handler, "dp-run-missing")
    result = await _run(handler, task)
    assert result["status"] == "failed"
    assert "部署工具不可用" in (result["error_summary"] or "")


async def test_stale_heartbeat_reconcile(handler, monkeypatch):
    from manager_server.core.deployment import service as service_mod

    now = utc_now()
    stale_id, fresh_id = "dp-stale", "dp-fresh"
    for deployment_id, heartbeat in (
        (stale_id, now - timedelta(seconds=600)),
        (fresh_id, now),
    ):
        await handler.create(
            DEPLOYMENT_TASK_TABLE_DEF.table_name,
            {
                "deployment_id": deployment_id,
                "namespace": f"ns-{deployment_id}",
                "cluster_name": "x",
                "deploy_mode": "full",
                "status": "running",
                "phase": "apply",
                "created_by": "t",
                "created_at": now,
                "updated_at": now,
                "started_at": now,
                "heartbeat_at": heartbeat,
            },
        )
    interrupted = await service_mod.reconcile_stale(handler)
    assert interrupted == 1
    stale = await handler.get(
        DEPLOYMENT_TASK_TABLE_DEF.table_name, {"deployment_id": stale_id}
    )
    fresh = await handler.get(
        DEPLOYMENT_TASK_TABLE_DEF.table_name, {"deployment_id": fresh_id}
    )
    assert stale.status == "interrupted"
    assert "重新发起" in (stale.error_summary or "")
    assert fresh.status == "running"


def _parse_json_lines_ok(text: str) -> bool:
    for line in text.splitlines():
        if line.startswith("@@DEPLOY_JSON@@"):
            json.loads(line[len("@@DEPLOY_JSON@@") :])
    return True


async def test_json_events_are_valid_json(handler, fake_tool, fast_ticks, tmp_path):
    # 防御性契约：runner 产出的进度结构可序列化，fake 事件行可解析
    _write_script(
        fake_tool,
        'echo "@@DEPLOY_JSON@@{\\"event\\":\\"phase\\",\\"phase\\":\\"render\\",\\"state\\":\\"ok\\"}" && exit 0',
    )
    task = await _make_task(handler, "dp-run-json")
    result = await _run(handler, task)
    assert result["status"] == "success"
    assert _parse_json_lines_ok('@@DEPLOY_JSON@@{"event":"phase","phase":"render","state":"ok"}')


async def test_execute_task_success_preserves_progress(handler, monkeypatch):
    """成功后置更新不得清空 runner 落库的进度，且正确写 instance_jid（E2E 回归）。"""
    from manager_server.core.deployment import service as service_mod
    from manager_server.infrastructure.utils import utc_now

    _TASK = DEPLOYMENT_TASK_TABLE_DEF.table_name
    task = await _make_task(handler, "dp-exec-1")
    task["params"] = {
        "namespace": "ns-run",
        "cluster_name": "run-instance",
        "deploy_mode": "full",
        "env": {"AGENT_RUNTIME_DEPLOY_MODE": "full"},
    }

    final_progress = {
        "components": {"redis": {"state": "ok", "index": 2, "total": 5}},
        "log_truncated": False,
    }

    class _FakeRunner:
        def __init__(self, h, t, env_content, *, wait_timeout_secs=None, action="up"):
            assert action == "up"
            self._handler = h
            self._id = t["deployment_id"]

        async def run(self):
            await self._handler.update(
                _TASK,
                {"deployment_id": self._id},
                {
                    "status": "success",
                    "phase": "finished",
                    "exit_code": 0,
                    "error_summary": None,
                    "progress": final_progress,
                    "finished_at": utc_now(),
                },
            )
            return {"status": "success", "exit_code": 0, "error_summary": None}

    monkeypatch.setattr(service_mod, "DeployRunner", _FakeRunner)
    monkeypatch.setattr(service_mod, "ensure_product_databases", _fake_noop)
    monkeypatch.setattr(
        service_mod, "register_instance_for_namespace", _fake_register_ok
    )
    await service_mod._execute_task(handler, task)
    row = await handler.get(_TASK, {"deployment_id": "dp-exec-1"})
    assert row.status == "success"
    assert row.instance_jid == "jid-abc"
    progress = dict(row.progress or {})
    assert progress.get("components", {}).get("redis", {}).get("state") == "ok"
    assert progress.get("log_truncated") is False
    assert "auto_register" not in progress   # 注册成功无备注

    # 注册失败路径：记录 auto_register 备注，instance_jid 置空
    task2 = await _make_task(handler, "dp-exec-2")
    task2["params"] = dict(task["params"])
    monkeypatch.setattr(
        service_mod, "register_instance_for_namespace", _fake_register_fail
    )
    await service_mod._execute_task(handler, task2)
    row2 = await handler.get(_TASK, {"deployment_id": "dp-exec-2"})
    assert row2.status == "success"
    assert not row2.instance_jid
    progress2 = dict(row2.progress or {})
    assert "注册失败" in progress2.get("auto_register", "")


async def _fake_noop(env, *, namespace):
    return None


async def _fake_register_ok(handler, task):
    return "jid-abc", None


async def _fake_register_fail(handler, task):
    return None, "部署成功但实例自动注册失败: 注册失败（可手工登记）"


async def test_down_action_two_step(handler, fake_tool, fast_ticks):
    """卸载动作两步执行：先 down --render-only 补渲染，再 down 消费清单。"""
    _write_script(
        fake_tool,
        "\n".join(
            [
                'echo "ARGS: $*"',
                'echo "@@DEPLOY_JSON@@{\\"event\\":\\"summary\\",\\"status\\":\\"success\\",\\"elapsed\\":\\"1\\"}"',
                "exit 0",
            ]
        ),
    )
    task = await _make_task(handler, "dp-run-down")
    runner = DeployRunner(handler, task, 'NAMESPACE="ns-run"\n', action="down")
    result = await runner.run()
    assert result["status"] == "success"
    logs = list(
        await handler.list_records(
            DEPLOYMENT_LOG_TABLE_DEF.table_name,
            {"deployment_id": "dp-run-down"},
            limit=100,
            offset=0,
        )
    )
    contents = [r.content for r in logs]
    assert any(c == "ARGS: -n ns-run up --render-only" for c in contents)
    assert any(c == "ARGS: -n ns-run down" for c in contents)
    assert not any(c == "ARGS: -n ns-run up" for c in contents)   # 不应执行真实 up


async def test_execute_down_skips_db_and_register(handler, monkeypatch):
    from manager_server.core.deployment import service as service_mod
    from manager_server.infrastructure.utils import utc_now as _now

    _TASK = DEPLOYMENT_TASK_TABLE_DEF.table_name
    task = await _make_task(handler, "dp-exec-down")
    task["params"] = {
        "namespace": "ns-run",
        "cluster_name": "run-instance",
        "deploy_mode": "full",
        "action": "down",
        "env": {"AGENT_RUNTIME_DEPLOY_MODE": "full"},
    }

    class _FakeRunner:
        def __init__(self, h, t, env_content, *, wait_timeout_secs=None, action="up"):
            assert action == "down"

        async def run(self):
            await self._h.update(
                _TASK,
                {"deployment_id": self._id},
                {"status": "success", "phase": "finished", "exit_code": 0,
                 "error_summary": None, "progress": {"phases": {"delete": "ok"}},
                 "finished_at": _now()},
            )
            return {"status": "success", "exit_code": 0, "error_summary": None}

    # 构造带 handler 引用的实例（避免 __init__ 签名耦合）
    def _make(h, t, env_content, *, wait_timeout_secs=None, action="up"):
        r = object.__new__(_FakeRunner)
        r._h, r._id = h, t["deployment_id"]
        return r

    async def _fail_ensure(env, *, namespace):
        raise AssertionError("down 不应预建库")

    async def _fail_register(handler, task):
        raise AssertionError("down 不应注册实例")

    monkeypatch.setattr(service_mod, "DeployRunner", _make)
    monkeypatch.setattr(service_mod, "ensure_product_databases", _fail_ensure)
    monkeypatch.setattr(service_mod, "register_instance_for_namespace", _fail_register)
    await service_mod._execute_task(handler, task)
    row = await handler.get(_TASK, {"deployment_id": "dp-exec-down"})
    assert row.status == "success"
    progress = dict(row.progress or {})
    assert "卸载完成" in progress.get("undeploy", "")
    assert not row.instance_jid


async def test_openshift_token_injected_to_subprocess_only(handler, fake_tool, fast_ticks, monkeypatch):
    """openshift 形态：TOKEN 进子进程 env，不落入任务 .env.custom。"""
    from manager_server.infrastructure.config import settings

    monkeypatch.setattr(settings, "deploy_cluster_type", "openshift")
    token_file = fake_tool / "token"
    token_file.write_text("sha256~secret-token")
    monkeypatch.setattr(settings, "deploy_token", str(token_file))
    _write_script(
        fake_tool,
        "\n".join(
            [
                'echo "TOKEN_IN_ENV=$([ -n "$TOKEN" ] && echo yes || echo no)"',
                'grep -q "^TOKEN=" "$DEPLOY_ENV_FILE" && echo ENVFILE_HAS_TOKEN || echo ENVFILE_CLEAN',
                'echo "@@DEPLOY_JSON@@{\\"event\\":\\"summary\\",\\"status\\":\\"success\\",\\"elapsed\\":\\"1\\"}"',
                "exit 0",
            ]
        ),
    )
    task = await _make_task(handler, "dp-ocp-token")
    result = await _run(handler, task)
    assert result["status"] == "success"
    logs = list(
        await handler.list_records(
            DEPLOYMENT_LOG_TABLE_DEF.table_name,
            {"deployment_id": "dp-ocp-token"},
            limit=100,
            offset=0,
        )
    )
    contents = [r.content for r in logs]
    assert "TOKEN_IN_ENV=yes" in contents
    assert "ENVFILE_CLEAN" in contents


async def test_openshift_token_missing_fails_fast(handler, fake_tool, fast_ticks, monkeypatch):
    from manager_server.infrastructure.config import settings

    monkeypatch.setattr(settings, "deploy_cluster_type", "openshift")
    monkeypatch.setattr(settings, "deploy_token", "")
    task = await _make_task(handler, "dp-ocp-notoken")
    result = await _run(handler, task)
    assert result["status"] == "failed"
    assert "token 文件缺失" in (result["error_summary"] or "")


async def _log_contents(db_handler: SQLiteHandler, deployment_id: str) -> list[str]:
    logs = list(
        await db_handler.list_records(
            DEPLOYMENT_LOG_TABLE_DEF.table_name,
            {"deployment_id": deployment_id},
            limit=100,
            offset=0,
        )
    )
    return [r.content for r in logs]


async def test_task_cluster_api_server_not_overridden_by_manager_url(
    handler, fake_tool, fast_ticks, monkeypatch
):
    """任务 CLUSTER_API_SERVER 与管理面地址不同且无需改写时，不得注入 KCTL_SERVER。"""
    monkeypatch.setenv("MANAGER_DEPLOY_API_SERVER", "https://api.manager.example:6443")
    monkeypatch.delenv("KCTL_SERVER", raising=False)

    async def _keep(url: str) -> str:
        return str(url or "").rstrip("/")

    monkeypatch.setattr(runner_mod, "rewrite_apiserver_url", _keep)
    _write_script(
        fake_tool,
        'echo "KCTL_SERVER=${KCTL_SERVER-<unset>}"\n'
        'grep -q \'^CLUSTER_API_SERVER="https://api.task.example:6443"$\' "$DEPLOY_ENV_FILE" && echo TASK_API_OK\n'
        "exit 0\n",
    )
    task = await _make_task(handler, "dp-api-keep")
    result = await _run(
        handler,
        task,
        'NAMESPACE="ns-run"\nCLUSTER_API_SERVER="https://api.task.example:6443"\n',
    )
    assert result["status"] == "success"
    contents = await _log_contents(handler, "dp-api-keep")
    assert "KCTL_SERVER=<unset>" in contents
    assert "TASK_API_OK" in contents


async def test_rewritten_task_cluster_api_server_injected_as_kctl_server(
    handler, fake_tool, fast_ticks, monkeypatch
):
    """任务 API 地址不可达时，按任务原值改写后再注入 KCTL_SERVER。"""
    monkeypatch.setenv("MANAGER_DEPLOY_API_SERVER", "https://api.manager.example:6443")
    monkeypatch.delenv("KCTL_SERVER", raising=False)
    seen: list[str] = []

    async def _rewrite(url: str) -> str:
        seen.append(url)
        if "task.example" in url:
            return "https://kubernetes.default.svc:443"
        return str(url or "").rstrip("/")

    monkeypatch.setattr(runner_mod, "rewrite_apiserver_url", _rewrite)
    _write_script(
        fake_tool,
        'echo "KCTL_SERVER=${KCTL_SERVER-<unset>}"\nexit 0\n',
    )
    task = await _make_task(handler, "dp-api-rewrite")
    result = await _run(
        handler,
        task,
        'NAMESPACE="ns-run"\nCLUSTER_API_SERVER="https://api.task.example:6443"\n',
    )
    assert result["status"] == "success"
    assert seen == ["https://api.task.example:6443"]
    contents = await _log_contents(handler, "dp-api-rewrite")
    assert "KCTL_SERVER=https://kubernetes.default.svc:443" in contents


async def test_missing_task_api_server_falls_back_to_manager_url(
    handler, fake_tool, fast_ticks, monkeypatch
):
    """任务未声明 CLUSTER_API_SERVER 时，才回退改写管理面 MANAGER_DEPLOY_API_SERVER。"""
    monkeypatch.setenv("MANAGER_DEPLOY_API_SERVER", "https://jiuwenswarm-enterprise-001-0001:6443")
    monkeypatch.delenv("KCTL_SERVER", raising=False)

    async def _rewrite(url: str) -> str:
        if "jiuwenswarm-enterprise-001-0001" in url:
            return "https://kubernetes.default.svc:443"
        return str(url or "").rstrip("/")

    monkeypatch.setattr(runner_mod, "rewrite_apiserver_url", _rewrite)
    _write_script(
        fake_tool,
        'echo "KCTL_SERVER=${KCTL_SERVER-<unset>}"\nexit 0\n',
    )
    task = await _make_task(handler, "dp-api-fallback")
    result = await _run(handler, task)
    assert result["status"] == "success"
    contents = await _log_contents(handler, "dp-api-fallback")
    assert "KCTL_SERVER=https://kubernetes.default.svc:443" in contents


async def test_kubeconfig_rewrite_error_fails_task_and_cleans_workdir(
    handler, fake_tool, fast_ticks, monkeypatch, tmp_path
):
    """kubeconfig 改写抛错须落终态并清掉含凭证副本的工作目录。"""
    from manager_server.infrastructure.config import settings

    kubeconfig = tmp_path / "kubeconfig"
    kubeconfig.write_text("apiVersion: v1\nkind: Config\n", encoding="utf-8")
    monkeypatch.setattr(settings, "deploy_kubeconfig", str(kubeconfig))

    async def _boom(src: str, dest_dir) -> str:
        dest = Path(dest_dir) / "runtime-kubeconfig"
        dest.write_text("token: leaked\n", encoding="utf-8")
        raise OSError("chmod failed")

    monkeypatch.setattr(runner_mod, "materialize_runtime_kubeconfig", _boom)
    _write_script(fake_tool, "exit 0\n")
    work_dirs = _capture_work_dirs(monkeypatch)
    task = await _make_task(handler, "dp-kc-boom")
    runner = DeployRunner(handler, task, 'NAMESPACE="ns-run"\n')
    result = await runner.run()

    assert result["status"] == "failed"
    assert "chmod failed" in (result["error_summary"] or "")
    assert work_dirs
    assert not work_dirs[0].exists()
    row = await handler.get(
        DEPLOYMENT_TASK_TABLE_DEF.table_name, {"deployment_id": "dp-kc-boom"}
    )
    assert row.status == "failed"


async def test_apiserver_rewrite_error_fails_task_and_cleans_workdir(
    handler, fake_tool, fast_ticks, monkeypatch
):
    """API 地址改写抛错同样不得让任务停在 running。"""
    monkeypatch.setenv("MANAGER_DEPLOY_API_SERVER", "https://[::1")

    async def _boom(url: str) -> str:
        raise ValueError("Invalid IPv6 URL")

    monkeypatch.setattr(runner_mod, "rewrite_apiserver_url", _boom)
    _write_script(fake_tool, "exit 0\n")
    work_dirs = _capture_work_dirs(monkeypatch)
    task = await _make_task(handler, "dp-api-boom")
    runner = DeployRunner(handler, task, 'NAMESPACE="ns-run"\n')
    result = await runner.run()

    assert result["status"] == "failed"
    assert "Invalid IPv6 URL" in (result["error_summary"] or "")
    assert work_dirs
    assert not work_dirs[0].exists()
    row = await handler.get(
        DEPLOYMENT_TASK_TABLE_DEF.table_name, {"deployment_id": "dp-api-boom"}
    )
    assert row.status == "failed"
