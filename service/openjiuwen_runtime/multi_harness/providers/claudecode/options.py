"""Claude Code 适配器的配置与命令行拼装。

**这个模块是"不可压缩的核心差异"的实例。** 框架能把校验样板抽走，但"怎么把配置
交给这家 CLI"没有公因子：这家是拼命令行参数，另一家是拼 TOML 覆盖串，还有的要
现场生成一个插件文件并把数据藏进环境变量。所以这一层必然是每家各写一份。

命令行形态已对真实二进制验证（Claude Code 2.1.x）：

    claude -p --output-format stream-json --input-format stream-json \
           --include-partial-messages --verbose [--session-id <uuid>] [--resume <id>] ...

其中 ``--verbose`` 是必须的：不加它，``--print`` 模式不会吐出中间帧。
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from typing import Any, Mapping, Sequence

from ...contract.errors import ProtocolError
from ...contract.protocol import McpServerConfig, McpTransport, ModelChoice

__all__ = ["ClaudeCodeConfig", "PERMISSION_MODES", "build_argv", "derive_session_id", "mcp_config_payload"]

#: 已验证的取值（``claude --help`` 的 choices）。
PERMISSION_MODES = ("acceptEdits", "auto", "bypassPermissions", "manual", "dontAsk", "plan")

#: 系统提示注入方式。
SYSTEM_PROMPT_MODES = ("append", "replace")

#: 用于派生确定性会话标识的命名空间。同一个 (宿主会话, agent) 永远得到同一个 uuid，
#: 这样进程重启后还能 ``--resume`` 回去。
_SESSION_NAMESPACE = uuid.UUID("6ba7b811-9dad-11d1-80b4-00c04fd430c8")


@dataclass(frozen=True, slots=True)
class ClaudeCodeConfig:
    """这家 CLI 的私有配置。

    宿主**不直接填这些字段**——宿主给的是抽象的 :class:`ModelChoice`，由
    :meth:`~.provider.ClaudeCodeProvider.model_config` 翻译过来。这层间接是为了让
    宿主不需要知道任何一家的私有字段名。

    Attributes:
        cli_path: 可执行文件路径或名字。
        model: 模型名。
        effort: 推理强度。
        api_base / api_key: 外部端点。见 :func:`build_argv` 里关于注入位置的说明。
        permission_mode: 权限模式。**默认 ``manual``**：工具调用要经宿主审批。
            这是刻意的——把它设成 ``bypassPermissions`` 等于让大厨绕过宿主的全部
            权限治理，那应当是部署方的显式决定，不是框架的默认值。
        system_prompt_mode: ``append`` 保留 CLI 自带人设并追加；``replace`` 整体替换。
        allowed_tools / disallowed_tools: 工具白/黑名单。
        add_dirs: 额外可访问目录。
        max_line_bytes: NDJSON 单行上限。
        extra_args: 逃生舱，直接追加到命令行末尾。
    """

    cli_path: str = "claude"
    model: str | None = None
    effort: str | None = None
    api_base: str | None = None
    api_key: str | None = None
    permission_mode: str = "manual"
    system_prompt_mode: str = "append"
    allowed_tools: tuple[str, ...] = ()
    disallowed_tools: tuple[str, ...] = ()
    add_dirs: tuple[str, ...] = ()
    session_persistence: bool = True
    max_line_bytes: int | None = None
    extra_args: tuple[str, ...] = ()
    env: Mapping[str, str] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not self.cli_path.strip():
            raise ProtocolError("claudecode: cli_path must be non-empty")
        if self.permission_mode not in PERMISSION_MODES:
            raise ProtocolError(
                f"claudecode: permission_mode must be one of {PERMISSION_MODES}, "
                f"got {self.permission_mode!r}"
            )
        if self.system_prompt_mode not in SYSTEM_PROMPT_MODES:
            raise ProtocolError(
                f"claudecode: system_prompt_mode must be one of {SYSTEM_PROMPT_MODES}, "
                f"got {self.system_prompt_mode!r}"
            )

    @classmethod
    def from_mapping(cls, data: Mapping[str, Any]) -> "ClaudeCodeConfig":
        """从配置字典构造，未知键直接报错。

        不静默忽略未知键：拼错一个 ``permision_mode`` 而被默默丢掉，会表现为"配了
        审批但没生效"这种极难排查的问题。
        """
        known = {f for f in cls.__dataclass_fields__}  # type: ignore[attr-defined]
        unknown = sorted(set(data) - known)
        if unknown:
            raise ProtocolError(f"claudecode: unknown config keys: {', '.join(unknown)}")
        payload = dict(data)
        for key in ("allowed_tools", "disallowed_tools", "add_dirs", "extra_args"):
            if key in payload and payload[key] is not None:
                payload[key] = tuple(payload[key])
        return cls(**payload)


def derive_session_id(*, host_session_id: str, agent_id: str) -> str:
    """派生确定性的 CLI 会话标识。

    用确定性派生而不是随机：进程重启、Pod 重建之后，同一个宿主会话仍然算出同一个
    标识，于是可以 ``--resume`` 回到原来的对话。随机 id 必须依赖检查点才能续，多了
    一个失败点。
    """
    return str(uuid.uuid5(_SESSION_NAMESPACE, f"{host_session_id}\x00{agent_id}"))


def mcp_config_payload(servers: Sequence[McpServerConfig]) -> dict[str, Any]:
    """把 MCP 配置翻成这家 CLI 认的 JSON 形状。"""
    out: dict[str, Any] = {}
    for server in servers:
        if server.transport is McpTransport.STDIO:
            entry: dict[str, Any] = {
                "type": "stdio",
                "command": server.command[0],
                "args": list(server.command[1:]),
            }
            if server.env:
                entry["env"] = dict(server.env)
        else:
            entry = {"type": "http", "url": server.url}
            if server.headers:
                entry["headers"] = dict(server.headers)
        out[server.name] = entry
    return {"mcpServers": out}


def build_argv(
    config: ClaudeCodeConfig,
    *,
    session_id: str | None = None,
    resume_session_id: str | None = None,
    system_prompt: str = "",
    mcp_config_file: str | None = None,
) -> list[str]:
    """拼出完整命令行。

    ``session_id`` 与 ``resume_session_id`` 互斥：前者是"用这个新 id 开"，后者是
    "续这个已有的"。同时给会被 CLI 拒绝，所以这里直接拦住。
    """
    if session_id and resume_session_id:
        raise ProtocolError("claudecode: session_id and resume_session_id are mutually exclusive")

    argv = [
        config.cli_path,
        "-p",
        "--output-format",
        "stream-json",
        "--input-format",
        "stream-json",
        # 不加 --verbose，--print 模式不会吐中间帧，只有最终结果。
        "--verbose",
        # 没有这个就拿不到文字增量，只有整段消息。
        "--include-partial-messages",
        "--permission-mode",
        config.permission_mode,
    ]

    # 审批由宿主回答。manual 之外的模式下 CLI 自己就决定了，不需要宿主介入。
    if config.permission_mode == "manual":
        argv += ["--permission-prompts", "host"]

    if resume_session_id:
        argv += ["--resume", resume_session_id]
    elif session_id:
        argv += ["--session-id", session_id]

    if not config.session_persistence:
        argv.append("--no-session-persistence")

    if config.model:
        argv += ["--model", config.model]
    if config.effort:
        argv += ["--effort", config.effort]

    if system_prompt:
        flag = "--append-system-prompt" if config.system_prompt_mode == "append" else "--system-prompt"
        argv += [flag, system_prompt]

    if config.allowed_tools:
        argv += ["--allowed-tools", *config.allowed_tools]
    if config.disallowed_tools:
        argv += ["--disallowed-tools", *config.disallowed_tools]
    for directory in config.add_dirs:
        argv += ["--add-dir", directory]
    if mcp_config_file:
        argv += ["--mcp-config", mcp_config_file]

    argv += list(config.extra_args)
    return argv


def build_env(config: ClaudeCodeConfig, context_env: Mapping[str, str]) -> dict[str, str]:
    """拼子进程环境变量。

    两件必须做的事：

    1. **剥掉继承来的自家前缀变量**。宿主本身可能就跑在这家 CLI 里（开发机上很常见），
       继承下去会让子进程误认为自己是嵌套会话。
    2. **外部端点经环境变量注入**。注意这家 CLI 会在进程环境变量**之后**再应用用户
       自己的配置文件，所以仅靠环境变量可能被用户配置盖掉；要强制生效需要走 CLI 的
       settings 层。当前实现先用环境变量，这一点记为**未验证假设**，待 P3 用真实
       企业网关验证。
    """
    import os

    env: dict[str, str] = {
        k: v
        for k, v in os.environ.items()
        if not (k.startswith("CLAUDE_CODE_") or k.startswith("CLAUDECODE"))
    }
    env.update(config.env)
    env.update(context_env)
    if config.api_base:
        env["ANTHROPIC_BASE_URL"] = config.api_base
    if config.api_key:
        env["ANTHROPIC_AUTH_TOKEN"] = config.api_key
    return env


def config_from_choice(choice: ModelChoice) -> dict[str, Any]:
    """把宿主的抽象模型选择翻成本家私有字段。"""
    out: dict[str, Any] = {}
    if choice.model:
        out["model"] = choice.model
    if choice.effort:
        out["effort"] = choice.effort
    if choice.api_base:
        out["api_base"] = choice.api_base
    if choice.api_key:
        out["api_key"] = choice.api_key
    return out
