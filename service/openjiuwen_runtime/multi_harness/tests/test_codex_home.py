"""codex 适配器的 ``CODEX_HOME`` 放在哪里、什么时候删，以及写锁的行为。

- 会话有工作目录（宿主按租户给的那个）时，``CODEX_HOME`` 是工作目录下的
  ``.codex-home/``，同租户的所有会话共享这一份。codex 的会话记录（rollout）、
  threads 索引库（``state_5.sqlite``）跟着它走，所以记录按租户分开存、同租户跨会话能续上。
- 会话没有工作目录时，退回 Pod 本地的临时目录 ``/tmp/codex-harness-<随机>/``。
- 关会话只删临时目录。工作目录下的那份要留着：会话被回收、Pod 重建之后还要靠它续跑。

按租户（而不是按会话）分目录：codex 的写锁是 per-thread 的
（``thread-writer-locks/<thread_id>.lock``），不同会话写不同 thread，锁不冲突；
同租户共享一份 CODEX_HOME 才能保留跨会话历史。跨租户隔离由 cwd 不同保证。
"""

from __future__ import annotations
import tempfile

import os
from pathlib import Path

import pytest

from ..providers.codex import CodexConfig, CodexHarness
from ..providers.codex.harness import (
    _CODEX_HOME_DIRNAME,
    _CODEX_HOME_PREFIX,
)
from ..providers.codex.options import build_env
from .test_codex_approval import make_context

ENDPOINT = {"api_base": "https://model-gateway.example.com/v1", "api_key": "sk-test-key"}


def endpoint_harness() -> CodexHarness:
    return CodexHarness(CodexConfig(**ENDPOINT))


def codex_home(tenant_dir: Path) -> Path:
    """某个租户的 ``CODEX_HOME`` 应该在的位置。"""
    return tenant_dir / _CODEX_HOME_DIRNAME


def test_codex_home_is_a_per_tenant_subdirectory_of_the_tenant_working_directory(
    tmp_path: Path,
) -> None:
    tenant_dir = tmp_path / ("a" * 32)
    tenant_dir.mkdir()
    harness = endpoint_harness()

    home = harness._create_codex_home(make_context(cwd=str(tenant_dir)))

    assert home == str(codex_home(tenant_dir))
    assert (codex_home(tenant_dir) / "config.toml").is_file()
    # 配置里写的是第三方端点，API key 不落盘，只经环境变量给子进程。
    toml = (codex_home(tenant_dir) / "config.toml").read_text(encoding="utf-8")
    assert ENDPOINT["api_base"] in toml
    assert ENDPOINT["api_key"] not in toml


def test_two_sessions_of_the_same_tenant_share_the_same_codex_home(tmp_path: Path) -> None:
    """同一租户的两个会话共享一个目录，跨会话的历史记录（rollout、thread 索引）能续上。"""
    tenant_dir = tmp_path / ("0" * 32)
    tenant_dir.mkdir()

    homes = {
        endpoint_harness()._create_codex_home(
            make_context(cwd=str(tenant_dir), host_session_id=session_id)
        )
        for session_id in ("s-1", "s-2")
    }
    assert homes == {str(codex_home(tenant_dir))}


def test_two_tenants_get_separate_codex_homes(tmp_path: Path) -> None:
    """同一进程里两个租户的会话，各自的记录不能落到同一份 CODEX_HOME。"""
    alice = tmp_path / ("1" * 32)
    bob = tmp_path / ("2" * 32)
    alice.mkdir()
    bob.mkdir()

    homes = {
        endpoint_harness()._create_codex_home(make_context(cwd=str(directory)))
        for directory in (alice, bob)
    }
    assert homes == {
        str(codex_home(alice)),
        str(codex_home(bob)),
    }


def test_an_existing_codex_home_is_reused_and_its_config_refreshed(tmp_path: Path) -> None:
    """续跑时目录已经在：复用它（里面的 rollout 记录还在），只重写 config.toml。"""
    tenant_dir = tmp_path / ("4" * 32)
    home = codex_home(tenant_dir)
    home.mkdir(parents=True)
    rollout = home / "sessions" / "rollout-1.jsonl"
    rollout.parent.mkdir()
    rollout.write_text("{}\n", encoding="utf-8")

    created = endpoint_harness()._create_codex_home(make_context(cwd=str(tenant_dir)))

    assert created == str(home)
    assert rollout.is_file()
    assert (home / "config.toml").is_file()


def test_without_a_working_directory_codex_home_stays_a_local_temp_directory() -> None:
    home = endpoint_harness()._create_codex_home(make_context(cwd=None))

    assert os.path.basename(home).startswith(_CODEX_HOME_PREFIX)
    assert os.path.basename(os.path.dirname(home)) == os.path.basename(tempfile.gettempdir())
    assert (Path(home) / "config.toml").is_file()


def test_the_subprocess_is_told_where_codex_home_is(tmp_path: Path) -> None:
    tenant_dir = tmp_path / ("5" * 32)
    tenant_dir.mkdir()
    harness = endpoint_harness()
    harness._codex_home = harness._create_codex_home(make_context(cwd=str(tenant_dir)))

    env = build_env(harness._config, {}, codex_home=harness._codex_home)

    assert env["CODEX_HOME"] == str(codex_home(tenant_dir))


@pytest.mark.asyncio
async def test_closing_the_session_keeps_the_codex_home_in_the_working_directory(
    tmp_path: Path,
) -> None:
    """会话结束时不能删工作目录下的那份：里面的 rollout 记录还要用来续跑。"""
    tenant_dir = tmp_path / ("6" * 32)
    tenant_dir.mkdir()
    harness = endpoint_harness()
    harness._codex_home = harness._create_codex_home(make_context(cwd=str(tenant_dir)))

    await harness._cleanup_codex_home()

    assert harness._codex_home is None
    assert (codex_home(tenant_dir) / "config.toml").is_file()


@pytest.mark.asyncio
async def test_closing_the_session_removes_the_local_temp_directory() -> None:
    """没有工作目录时用的临时目录仍然要删，否则 /tmp 只增不减。"""
    harness = endpoint_harness()
    harness._codex_home = harness._create_codex_home(make_context(cwd=None))
    created = harness._codex_home
    assert created is not None and os.path.isdir(created)

    await harness._cleanup_codex_home()

    assert harness._codex_home is None
    assert not os.path.exists(created)


@pytest.mark.asyncio
async def test_closing_a_session_that_never_created_a_codex_home_is_a_no_op() -> None:
    await endpoint_harness()._cleanup_codex_home()
