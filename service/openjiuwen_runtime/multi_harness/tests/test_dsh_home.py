"""dsh 适配器的 ``DSH_HOME`` 放在哪里、什么时候删，以及行为。

- 会话有工作目录（宿主按租户给的那个）时，``DSH_HOME`` 是工作目录下的
  ``.dsh-home/``，同租户的所有会话共享这一份。DSH 的会话记录跟着它走，
  同租户跨会话能续上。
- 会话没有工作目录时，退回 Pod 本地的临时目录 ``/tmp/dsh-harness-<随机>/``。
- 关会话只删临时目录。工作目录下的那份要留着：会话被回收、Pod 重建之后还要靠它续跑。

按租户（而不是按会话）分目录：同租户共享一份 DSH_HOME 才能保留跨会话历史。
跨租户隔离由 cwd 不同保证。
"""

from __future__ import annotations
from typing import Any
import tempfile

import os
from pathlib import Path

import pytest

from ..contract.protocol import HarnessContext, HostCapability
from ..providers.dsh import DshConfig, DshHarness
from ..providers.dsh.harness import (
    _DSH_HOME_DIRNAME,
    _DSH_HOME_PREFIX,
)
from ..providers.dsh.options import build_env


def make_context(**kwargs: Any) -> HarnessContext:
    defaults: dict[str, any] = {
        "agent_id": "coder",
        "host_session_id": "s-7",
        "system_prompt": "你是一个编码助手。",
        "host_capabilities": frozenset({HostCapability.TOOL_APPROVAL}),
    }
    defaults.update(kwargs)
    return HarnessContext(**defaults)


def endpoint_harness() -> DshHarness:
    return DshHarness(DshConfig(api_base="https://model-gateway.example.com/v1", api_key="sk-test-key"))


def dsh_home(tenant_dir: Path) -> Path:
    """某个租户的 ``DSH_HOME`` 应该在的位置。"""
    return tenant_dir / _DSH_HOME_DIRNAME


def test_dsh_home_is_a_per_tenant_subdirectory_of_the_tenant_working_directory(
    tmp_path: Path,
) -> None:
    tenant_dir = tmp_path / ("a" * 32)
    tenant_dir.mkdir()
    harness = endpoint_harness()

    home = harness._create_dsh_home(make_context(cwd=str(tenant_dir)))

    assert home == str(dsh_home(tenant_dir))
    assert (dsh_home(tenant_dir) / "profiles" / "headless" / "cordis.patch.yml").is_file()


def test_two_sessions_of_the_same_tenant_share_the_same_dsh_home(tmp_path: Path) -> None:
    """同一租户的两个会话共享一个目录，跨会话的会话记录能续上。"""
    tenant_dir = tmp_path / ("0" * 32)
    tenant_dir.mkdir()

    homes = {
        endpoint_harness()._create_dsh_home(
            make_context(cwd=str(tenant_dir), host_session_id=session_id)
        )
        for session_id in ("s-1", "s-2")
    }
    assert homes == {str(dsh_home(tenant_dir))}


def test_two_tenants_get_separate_dsh_homes(tmp_path: Path) -> None:
    alice = tmp_path / ("1" * 32)
    bob = tmp_path / ("2" * 32)
    alice.mkdir()
    bob.mkdir()

    homes = {
        endpoint_harness()._create_dsh_home(make_context(cwd=str(directory)))
        for directory in (alice, bob)
    }
    assert homes == {
        str(dsh_home(alice)),
        str(dsh_home(bob)),
    }


def test_an_existing_dsh_home_is_reused_and_its_patch_refreshed(tmp_path: Path) -> None:
    tenant_dir = tmp_path / ("4" * 32)
    home = dsh_home(tenant_dir)
    home.mkdir(parents=True)
    sentinel = home / "sentinel"
    sentinel.write_text("x", encoding="utf-8")

    created = endpoint_harness()._create_dsh_home(make_context(cwd=str(tenant_dir)))

    assert created == str(home)
    assert sentinel.is_file()
    assert (home / "profiles" / "headless" / "cordis.patch.yml").is_file()


def test_without_a_working_directory_dsh_home_stays_a_local_temp_directory() -> None:
    home = endpoint_harness()._create_dsh_home(make_context(cwd=None))

    assert os.path.basename(home).startswith(_DSH_HOME_PREFIX)
    assert os.path.basename(os.path.dirname(home)) == os.path.basename(tempfile.gettempdir())
    assert (Path(home) / "profiles" / "headless" / "cordis.patch.yml").is_file()


def test_the_subprocess_is_told_where_dsh_home_is(tmp_path: Path) -> None:
    tenant_dir = tmp_path / ("5" * 32)
    tenant_dir.mkdir()
    harness = endpoint_harness()
    harness._dsh_home = harness._create_dsh_home(make_context(cwd=str(tenant_dir)))

    env = build_env(harness._config, {}, dsh_home=harness._dsh_home)

    assert env["DSH_HOME"] == str(dsh_home(tenant_dir))


@pytest.mark.asyncio
async def test_closing_the_session_keeps_the_dsh_home_in_the_working_directory(
    tmp_path: Path,
) -> None:
    tenant_dir = tmp_path / ("6" * 32)
    tenant_dir.mkdir()
    harness = endpoint_harness()
    harness._dsh_home = harness._create_dsh_home(make_context(cwd=str(tenant_dir)))

    await harness._cleanup_dsh_home()

    assert harness._dsh_home is None
    assert (dsh_home(tenant_dir) / "profiles" / "headless" / "cordis.patch.yml").is_file()


@pytest.mark.asyncio
async def test_closing_the_session_removes_the_local_temp_directory() -> None:
    harness = endpoint_harness()
    harness._dsh_home = harness._create_dsh_home(make_context(cwd=None))
    created = harness._dsh_home
    assert created is not None and os.path.isdir(created)

    await harness._cleanup_dsh_home()

    assert harness._dsh_home is None
    assert not os.path.exists(created)


@pytest.mark.asyncio
async def test_closing_a_session_that_never_created_a_dsh_home_is_a_no_op() -> None:
    await endpoint_harness()._cleanup_dsh_home()
