"""Claude Code 适配器的配置与命令行拼装。

**这个模块是"不可压缩的核心差异"的实例。** 框架能把校验样板抽走，但"怎么把配置
交给这家 CLI"没有公因子：这家是拼命令行参数，另一家是拼 TOML 覆盖串，还有的要
现场生成一个插件文件并把数据藏进环境变量。所以这一层必然是每家各写一份。

命令行形态已对真实二进制验证（Claude Code 2.1.332）::

    claude -p --output-format stream-json --input-format stream-json \\
           --include-partial-messages --verbose --permission-mode <mode> \\
           [--permission-prompt-tool stdio] --setting-sources "" \\
           --settings <宿主定的权限设置> [--session-id <uuid>] [--resume <id>] ...

四个参数各有来历：

- ``--verbose``：不加它，``--print`` 模式不吐中间帧，只有最终结果。
- ``--permission-prompt-tool stdio``：``stdio`` 是保留取值，表示"需要审批时经标准
  输入输出上的控制协议问宿主"。官方 SDK 设了审批回调时传的也是它。只在宿主能答
  审批时才加——加了却没人答，这次工具调用会一直挂着。
- ``--setting-sources ""``：一个本地配置来源都不加载。企业形态下配置只应来自宿主，
  部署机器上偶然存在的用户配置不该改变权限或端点行为。官方 SDK 的默认值也是空。
- ``--settings``：宿主交给 CLI 的一份权限设置，和上一条是两回事——上一条是不读机器上的
  配置文件，这一条是宿主自己给的。现在只有"文件工具不读写工作目录之外的路径"一条，
  见 ``_WORKSPACE_SETTINGS``。
"""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass, field
from typing import Any, Mapping, Sequence

from ...contract.errors import ProtocolError
from ...contract.protocol import McpServerConfig, McpTransport, ModelChoice
from ..env import inheritable_env

__all__ = [
    "ClaudeCodeConfig",
    "PERMISSION_MODES",
    "SETTING_SOURCES",
    "build_argv",
    "derive_session_id",
    "mcp_config_payload",
]

#: 已验证的取值（``claude --help`` 的 choices，外加同样被接受的 ``default``）。
PERMISSION_MODES = (
    "default",
    "acceptEdits",
    "auto",
    "bypassPermissions",
    "manual",
    "dontAsk",
    "plan",
)

#: ``--setting-sources`` 接受的来源。
SETTING_SOURCES = ("user", "project", "local")

#: 系统提示注入方式。
SYSTEM_PROMPT_MODES = ("append", "replace")

#: 宿主替 CLI 定的权限设置，经 ``--settings`` 传进去，不做成配置项。工作目录就是租户目录，
#: 别的租户的目录和共用的配置目录都在它外面。已对 2.1.332 实测：``Read``、``Write`` 碰外面的
#: 路径直接被拒绝，不发审批，符号链接和绝对路径也算外面；``Edit`` 读不了外面的文件也就改不了。
#: 这一条管不到 shell 命令，那种只受权限模式约束。工作目录之外确实要读写的目录用 ``add_dirs`` 加。
_WORKSPACE_SETTINGS: Mapping[str, Any] = {
    "permissions": {
        "blockReadsOutsideWorkingDirectories": True,
        "blockWritesOutsideWorkingDirectories": True,
    }
}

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
        api_base / api_key: 外部端点。见 :func:`build_env` 里关于注入位置的说明。
        permission_mode: 权限模式。**默认 ``manual``**：需要权限的工具调用要么问宿主
            （宿主能答审批时），要么被拒绝。这是刻意的——把它设成 ``bypassPermissions``
            等于让大厨绕过宿主的全部权限治理，那应当是部署方的显式决定，不是框架的默认值。
        setting_sources: 要加载的本地配置来源。默认空：配置只来自宿主。
        system_prompt_mode: ``append`` 保留 CLI 自带人设并追加；``replace`` 整体替换。
        allowed_tools / disallowed_tools: 工具白/黑名单。
        add_dirs: 工作目录之外还能读写的目录。文件工具不认别的路径，要读共享目录从这里加。
        max_line_bytes: NDJSON 单行上限。
        extra_args: 逃生舱，直接追加到命令行末尾。
        env: 追加给子进程的环境变量，这里写的原样传下去。从宿主环境继承来的部分会先去掉
            口令类变量，见 :func:`build_env`。
    """

    cli_path: str = "claude"
    model: str | None = None
    effort: str | None = None
    api_base: str | None = None
    api_key: str | None = None
    permission_mode: str = "manual"
    setting_sources: tuple[str, ...] = ()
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
        unknown = sorted(set(self.setting_sources) - set(SETTING_SOURCES))
        if unknown:
            raise ProtocolError(
                f"claudecode: setting_sources must be a subset of {SETTING_SOURCES}, "
                f"got {', '.join(unknown)}"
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
        for key in ("allowed_tools", "disallowed_tools", "add_dirs", "extra_args", "setting_sources"):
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
    host_approval: bool = False,
    extra_add_dirs: tuple[str, ...] = (),
) -> list[str]:
    """拼出完整命令行。

    ``session_id`` 与 ``resume_session_id`` 互斥：前者是"用这个新 id 开"，后者是
    "续这个已有的"。同时给会被 CLI 拒绝，所以这里直接拦住。

    Args:
        host_approval: 宿主能回答工具审批。为真时把审批交给宿主；为假时 CLI 对需要
            审批的调用一律自动拒绝（权限模式自己就能放行的调用不受影响）。
        extra_add_dirs: 按会话追加的可写目录（如 task outputs/），追加在
            ``config.add_dirs`` 之后。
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

    if host_approval:
        argv += ["--permission-prompt-tool", "stdio"]

    # 空串也要传：CLI 把"没给这个参数"和"给了空串"区别对待，前者等于加载全部来源。
    argv += ["--setting-sources", ",".join(config.setting_sources)]
    # 和权限模式无关：审批放不开它，bypassPermissions 下同样拒绝（2.1.332 上两种模式都实测过）。
    argv += ["--settings", json.dumps(_WORKSPACE_SETTINGS)]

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
    for directory in extra_add_dirs:
        argv += ["--add-dir", directory]
    if mcp_config_file:
        argv += ["--mcp-config", mcp_config_file]

    argv += list(config.extra_args)
    return argv


def build_env(
    config: ClaudeCodeConfig,
    context_env: Mapping[str, str],
    *,
    config_dir: str | None = None,
) -> dict[str, str]:
    """拼子进程环境变量。

    四件事：

    1. **先去掉口令类变量**。宿主环境里带着整个平台的口令，而 CLI 跑的命令读得到自己进程的
       环境变量。只留这家调模型用的 ``ANTHROPIC_AUTH_TOKEN`` 和 ``ANTHROPIC_API_KEY``，
       规则见 :func:`..env.inheritable_env`。
    2. **剥掉继承来的自家前缀变量**。宿主本身可能就跑在这家 CLI 里（开发机上很常见），
       继承下去会让子进程误认为自己是嵌套会话。
    3. **外部端点经环境变量注入**。这家 CLI 会在进程环境变量**之后**再应用用户自己的
       配置文件，用户配置里的同名字段会盖掉环境变量。所以它与 :func:`build_argv` 里
       "不加载本地配置来源"的默认值是一对：那个默认值保证了这里注入的值就是最终值。
       把 ``setting_sources`` 调成非空的部署方，要自己承担被盖掉的风险。
    4. 子进程读不到宿主进程的 ``os.environ`` 更新，所以每次都现取。

    Args:
        config_dir: harness 管理的 ``CLAUDE_CONFIG_DIR`` 路径。非空时注入为
            ``CLAUDE_CONFIG_DIR`` 环境变量，让对话记录、技能、MCP 配置都按会话分开。
    """

    env: dict[str, str] = {
        k: v
        for k, v in inheritable_env(keep=("ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_API_KEY")).items()
        if not (k.startswith("CLAUDE_CODE_") or k.startswith("CLAUDECODE"))
    }
    env.update(config.env)
    env.update(context_env)
    if config.api_base:
        env["ANTHROPIC_BASE_URL"] = config.api_base
    if config.api_key:
        env["ANTHROPIC_AUTH_TOKEN"] = config.api_key
    if config_dir:
        env["CLAUDE_CONFIG_DIR"] = config_dir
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
