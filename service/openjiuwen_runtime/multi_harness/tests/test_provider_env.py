"""三家适配器拼子进程环境时的共同规则：口令类变量不传下去，只留自己调模型用的凭据。

宿主进程的环境里带着整个平台的口令（部署时各组件共用一份 Secret），厂商 CLI 跑的命令
读得到自己进程的环境变量，原样继承就等于交给了每一个租户。

Claude Code 适配器自己的用例在 ``test_claudecode.py``，这里只放三家对齐的部分。
"""

from __future__ import annotations

from typing import Any, Callable

import pytest

from ..providers.claudecode import ClaudeCodeConfig
from ..providers.claudecode.options import build_env as claudecode_env
from ..providers.codex import CodexConfig
from ..providers.codex.options import build_env as codex_env
from ..providers.dsh import DshConfig
from ..providers.dsh.options import build_env as dsh_env
from ..providers.env import inheritable_env

#: 仓库的部署模板（``deploy/``、``docker/``）里出现过的口令类变量名，2026-12-22 抄录。
#: 各家调模型用的那几个不在这里，它们本来就要传下去。
PLATFORM_CREDENTIALS = (
    "ADMIN_PASSWORD",
    "AGENT_RUNTIME_LINK_MTLS_AGENTSERVER_SECRET",
    "AGENTSERVER_DB_PASSWORD",
    "DB_PASSWORD",
    "DB_ROOT_PASSWORD",
    "GATEWAY_DB_PASSWORD",
    "GATEWAY_MANAGER_DB_PASSWORD",
    "IDENTITY_ADMIN_PASSWORD",
    "IDENTITY_DB_PASSWORD",
    "IDENTITY_USER1_PASSWORD",
    "KCTL_TOKEN",
    "MANAGER_DB_PASSWORD",
    "MANAGER_DEPLOY_TOKEN",
    "MANAGER_DEPLOY_TOKEN_SECRET",
    "MARIADB_ROOT_PASSWORD",
    "MINIO_ROOT_PASSWORD",
    "MYSQL_ROOT_PASSWORD",
    "OBS_ACCESS_KEY",
    "OBS_SECRET_KEY",
    "OPENJIUWEN_SERVICE_DB_PASSWORD",
    "PGPASSWORD",
    "POSTGRES_PASSWORD",
    "POSTGRES_ROOT_PASSWORD",
    "REDIS_PASSWORD",
    "ROOT_PASSWORD",
    "RUNTIME_DB_PASSWORD",
    "SEED_MODEL_API_KEY",
    "SEED_TOKEN",
    "USER1_PASSWORD",
    "WEB_DB_PASSWORD",
    "WEB_SERVER_DB_PASSWORD",
    "WEB_SERVER_DEFAULT_DB_PASSWORD",
    "WEB_TLS_CLUSTER_TOKEN",
)

BuildEnv = Callable[[Any], dict[str, str]]

CONFIGS: dict[str, Any] = {
    "claudecode": ClaudeCodeConfig,
    "codex": CodexConfig,
    "dsh": DshConfig,
}

ADAPTERS: dict[str, BuildEnv] = {
    "claudecode": lambda config: claudecode_env(config, {}),
    "codex": lambda config: codex_env(config, {}),
    "dsh": lambda config: dsh_env(config, {}),
}


def test_inheritable_env_drops_credential_names_unless_told_to_keep_them(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("SOME_PASSWORD", "secret")
    monkeypatch.setenv("SOME_SECRET", "secret")
    monkeypatch.setenv("SOME_TOKEN", "secret")
    monkeypatch.setenv("SOME_CREDENTIAL", "secret")
    monkeypatch.setenv("SOME_API_KEY", "secret")
    monkeypatch.setenv("SOME_ACCESS_KEY", "secret")
    monkeypatch.setenv("SOME_HOST", "db.internal")

    env = inheritable_env()

    assert {"SOME_HOST"} <= env.keys()
    assert not {name for name in env if name.startswith("SOME_") and name != "SOME_HOST"}
    assert inheritable_env(keep=("SOME_TOKEN",))["SOME_TOKEN"] == "secret"


@pytest.mark.parametrize("adapter", sorted(ADAPTERS))
@pytest.mark.parametrize("name", PLATFORM_CREDENTIALS)
def test_platform_credentials_never_reach_a_vendor_process(
    adapter: str, name: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """每换一个适配器、每多一个口令变量名，各算一条。"""
    monkeypatch.setenv(name, "secret")
    monkeypatch.setenv("GATEWAY_DB_HOST", "db.internal")

    env = ADAPTERS[adapter](CONFIGS[adapter]())

    assert name not in env
    assert env["GATEWAY_DB_HOST"] == "db.internal"


def test_each_adapter_keeps_its_own_model_credentials(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "openai-key")
    monkeypatch.setenv("ANTHROPIC_AUTH_TOKEN", "anthropic-token")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "anthropic-key")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "deepseek-key")

    claudecode = claudecode_env(ClaudeCodeConfig(), {})
    assert claudecode["ANTHROPIC_AUTH_TOKEN"] == "anthropic-token"
    assert claudecode["ANTHROPIC_API_KEY"] == "anthropic-key"
    assert "OPENAI_API_KEY" not in claudecode

    codex = codex_env(CodexConfig(), {})
    assert codex["OPENAI_API_KEY"] == "openai-key"
    assert "ANTHROPIC_AUTH_TOKEN" not in codex and "DEEPSEEK_API_KEY" not in codex

    # dsh：有 ``OPENAI_API_KEY`` 时它盖过直接注入的 ``DEEPSEEK_API_KEY``，这是原有逻辑。
    dsh = dsh_env(DshConfig(), {})
    assert dsh["OPENAI_API_KEY"] == "openai-key" and dsh["DEEPSEEK_API_KEY"] == "openai-key"
    assert "ANTHROPIC_AUTH_TOKEN" not in dsh
    monkeypatch.delenv("OPENAI_API_KEY")
    assert dsh_env(DshConfig(), {})["DEEPSEEK_API_KEY"] == "deepseek-key"


def test_dsh_still_maps_the_injected_key(monkeypatch: pytest.MonkeyPatch) -> None:
    """Secret 注入的是 ``OPENAI_API_KEY``，dsh 用的是 ``DEEPSEEK_API_KEY``，映射不能被过滤吃掉。"""
    monkeypatch.setenv("OPENAI_API_KEY", "injected")
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)

    assert dsh_env(DshConfig(), {})["DEEPSEEK_API_KEY"] == "injected"
    assert dsh_env(DshConfig(api_key="configured"), {})["DEEPSEEK_API_KEY"] == "configured"
