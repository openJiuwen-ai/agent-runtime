"""Codex app-server 适配器的配置与 JSON-RPC 请求构造。

和 Claude Code 一样，这一层是"不可压缩的核心差异"：codex app-server 的命令行、
JSON-RPC 协议、环境变量名都和 claude 不同，必须各写一份。

命令行形态（已验证 Codex 0.175.0）::

    codex app-server --stdio

app-server 是一个长驻子进程，通过 stdin/stdout 上的 JSON-RPC 2.0 消息双向通信。
和 claudecode 的 stream-json 双向流式协议对称。

协议握手::

    Client → Server: initialize          (声明 client 能力，含 requiredHumanApproval)
    Server → Client: InitializeResponse   (返回 codexHome / platformFamily)
    Client → Server: thread/start         (开始会话，返回 threadId)
    或 thread/resume                      (续跑已有会话)
    Client → Server: turn/start            (开始一轮，prompt 在 input 里)
    Server → Client: turn/started         (turn 启动确认)
    Server → Client: item/started ...     (事件流：reasoning/agentMessage/commandExecution)
    Server → Client: item/completed
    Server → Client: turn/completed       (turn 终态，带 usage)

审批（Server → Client 的 JSON-RPC request，需要 Client 响应）。答复里的 ``decision``
必须用 codex 自己的词——新旧两套协议各有一套，和宿主内部的决定（allow / deny）不同。
取值见 :func:`build_approval_response`::

    item/commandExecution/requestApproval   命令执行审批（新协议）
    item/fileChange/requestApproval         文件修改审批（新协议）
    applyPatchApproval                      应用补丁审批（旧协议）
    execCommandApproval                     执行命令审批（旧协议）

另外四种 ServerRequest 不是审批：codex 要的是一段内容或一项授权，不是"允许 / 拒绝"，
答复格式各不相同。宿主目前不支持这四类交互，统一回一个格式正确的拒绝
（见 :func:`build_refusal_response`）::

    item/permissions/requestApproval        申请额外的文件系统 / 网络权限
    item/tool/requestUserInput              向用户提问
    mcpServer/elicitation/request           MCP 服务器要用户填一张表单
    item/tool/call                          调用由客户端实现的动态工具

关键差异（与 exec 模式对照）：

- **长驻进程**：app-server 是一个长驻子进程，跨轮存活。和 claudecode 一样用
  NdjsonProcess 管理双向通信。不再需要每轮拉新进程。
- **双向 JSON-RPC**：stdin 持续接收控制帧（approval 响应、steer、interrupt），
  不再是"写一次 prompt 关 stdin"的单向模型。
- **approval 可交互**：app-server 模式下 approval_policy 可以是 on-request，
  codex 在需要审批时发 ServerRequest，harness 转发给前端（ToolApprovalRequest）。
- **thread_id 由 codex 生成**：thread/start 返回 thread.id（UUID 格式），
  harness 存检查点，续跑用 thread/resume。
- **第三方端点走 config.toml**：和 exec 模式一样，codex 不认 OPENAI_BASE_URL，
  必须在 config.toml 里定义 [model_providers.<id>]。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Mapping, Sequence

from ...contract.errors import ProtocolError
from ...contract.interactions import ApprovalDecision
from ...contract.protocol import McpServerConfig, McpTransport, ModelChoice
from ..env import inheritable_env

__all__ = [
    "CodexConfig",
    "SANDBOX_MODES",
    "APPROVAL_POLICIES",
    "REASONING_EFFORTS",
    "APPROVAL_METHODS",
    "UNSUPPORTED_INTERACTION_METHODS",
    "build_argv",
    "build_config_toml",
    "build_env",
    "mcp_overrides_for",
    "config_from_choice",
    "build_initialize_request",
    "build_thread_start_request",
    "build_thread_resume_request",
    "build_turn_start_request",
    "build_turn_steer_request",
    "build_turn_interrupt_request",
    "build_approval_response",
    "build_refusal_response",
]

#: 已验证的 sandbox 取值（官方 config-reference）。
SANDBOX_MODES = ("read-only", "workspace-write", "danger-full-access")

#: 已验证的 approval_policy 取值。app-server 模式下 ``on-request`` 让 codex
#: 在需要审批时发 ServerRequest（不阻塞、不自动批准），harness 转发给前端。
APPROVAL_POLICIES = ("untrusted", "on-request", "never")

#: 已验证的 model_reasoning_effort 取值（官方 config-reference）。
REASONING_EFFORTS = ("none", "minimal", "low", "medium", "high", "xhigh")


def _toml_escape_basic(value: str) -> str:
    """转义 TOML 基本字符串（双引号包裹）里的特殊字符。

    TOML 基本字符串里反斜杠是转义字符，双引号终止字符串。两者都要转义。
    """
    return value.replace("\\", "\\\\").replace('"', '\\"')


def _toml_escape_multiline(value: str) -> str:
    """转义 TOML 三引号字符串里的特殊字符。

    三引号基本字符串（``\"\"\"...\"\"\"``）里反斜杠**仍是转义字符**——
    含 ``C:\\work`` 或 ``\\d+`` 的文本不转义会解析失败。``\"\"\"`` 也要转义
    避免提前终止。
    """
    return value.replace("\\", "\\\\").replace('"""', '\\"\\"\\"')


@dataclass(frozen=True, slots=True)
class CodexConfig:
    """Codex app-server CLI 的私有配置。

    和 :class:`~.claudecode.options.ClaudeCodeConfig` 一样，宿主不直接填这些字段——
    宿主给的是抽象的 :class:`ModelChoice`，由
    :meth:`~.provider.CodexProvider.model_config` 翻译过来。

    Attributes:
        cli_path: 可执行文件路径或名字。
        model: 模型名。
        model_reasoning_effort: 推理强度（none/minimal/low/medium/high/xhigh）。
        api_base / api_key: 外部端点。见 :func:`build_env`。
        sandbox_mode: 沙箱级别。**默认 ``workspace-write``**：可在工作目录内读写。
        approval_policy: 审批策略。**默认 ``on-request``**：app-server 模式下
            codex 在需要审批时发 ServerRequest，harness 转发给前端（ToolApprovalRequest）。
            这与 exec 模式默认 ``never`` 不同——app-server 有交互审批通道。
        developer_instructions: 开发者指令（对应 config.toml 的同名字段，
            注入为 developer 角色消息）。这是 codex 接收系统提示的方式——
            相当于 claudecode 的 ``--append-system-prompt``。
        add_dirs: 额外可写目录。
        ignore_user_config: 是否跳过 ``~/.codex/config.toml``。默认 True：
            企业形态下配置只来自宿主。认证仍用 CODEX_HOME。
        max_line_bytes: NDJSON 单行上限。
        extra_args: 逃生舱，直接追加到命令行末尾。
        env: 追加给子进程的环境变量。
    """

    cli_path: str = "codex"
    model: str | None = None
    model_reasoning_effort: str | None = None
    api_base: str | None = None
    api_key: str | None = None
    sandbox_mode: str = "workspace-write"
    approval_policy: str = "on-request"
    developer_instructions: str | None = None
    add_dirs: tuple[str, ...] = ()
    ignore_user_config: bool = True
    max_line_bytes: int | None = None
    extra_args: tuple[str, ...] = ()
    env: Mapping[str, str] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not self.cli_path.strip():
            raise ProtocolError("codex: cli_path must be non-empty")
        if self.sandbox_mode not in SANDBOX_MODES:
            raise ProtocolError(
                f"codex: sandbox_mode must be one of {SANDBOX_MODES}, "
                f"got {self.sandbox_mode!r}"
            )
        if self.approval_policy not in APPROVAL_POLICIES:
            raise ProtocolError(
                f"codex: approval_policy must be one of {APPROVAL_POLICIES}, "
                f"got {self.approval_policy!r}"
            )
        if self.model_reasoning_effort is not None and self.model_reasoning_effort not in REASONING_EFFORTS:
            raise ProtocolError(
                f"codex: model_reasoning_effort must be one of {REASONING_EFFORTS} or None, "
                f"got {self.model_reasoning_effort!r}"
            )

    @classmethod
    def from_mapping(cls, data: Mapping[str, Any]) -> "CodexConfig":
        """从配置字典构造，未知键直接报错。

        不静默忽略未知键：拼错一个 ``sanbox_mode`` 而被默默丢掉，会表现为
        "配了沙箱但没生效"这种极难排查的问题。
        """
        known = {f for f in cls.__dataclass_fields__}  # type: ignore[attr-defined]
        unknown = sorted(set(data) - known)
        if unknown:
            raise ProtocolError(f"codex: unknown config keys: {', '.join(unknown)}")
        payload = dict(data)
        for key in ("add_dirs", "extra_args"):
            if key in payload and payload[key] is not None:
                payload[key] = tuple(payload[key])
        return cls(**payload)


def build_argv(
    config: CodexConfig,
    *,
    cwd: str | None = None,
) -> list[str]:
    """拼出 app-server 启动命令行。

    app-server 是长驻进程，命令行只有 ``codex app-server --stdio``。
    所有配置（model/sandbox/approval/端点）都走 config.toml（harness 管理
    CODEX_HOME 时已写好）。MCP servers 也走 config.toml 的 [mcp_servers]。

    Args:
        cwd: 工作目录（传给子进程的 cwd，不是 -C 参数）。
    """
    argv: list[str] = [config.cli_path, "app-server", "--stdio"]
    argv += list(config.extra_args)
    return argv


def session_config_args(config: CodexConfig, mcp_overrides: tuple[str, ...]) -> list[str]:
    """Apply host settings per process without rewriting shared user config."""
    import json
    import tomllib

    def value(item: Any) -> str:
        if isinstance(item, dict):
            return '{' + ', '.join(json.dumps(k) + ' = ' + value(v)
                                  for k, v in item.items()) + '}'
        if isinstance(item, list):
            return '[' + ', '.join(value(v) for v in item) + ']'
        return json.dumps(item, ensure_ascii=False)

    args: list[str] = []
    if config.api_key or config.api_base:
        settings = tomllib.loads(build_config_toml(config))
        for key, item in settings.items():
            if key == 'model_providers':
                for name, provider in item.items():
                    args += ['-c', f'model_providers.{json.dumps(name)}={value(provider)}']
            else:
                args += ['-c', f'{key}={value(item)}']
    for override in mcp_overrides:
        for name, server in tomllib.loads(override).get('mcp_servers', {}).items():
            args += ['-c', f'mcp_servers.{json.dumps(name)}={value(server)}']
    return args


def build_config_toml(
    config: CodexConfig,
    *,
    model_provider_id: str = "codex",
    model_provider_base_url: str | None = None,
    model_provider_env_key: str = "OPENAI_API_KEY",
    mcp_overrides: tuple[str, ...] = (),
) -> str:
    """生成临时 config.toml 内容，用于配置第三方 model provider + sandbox/approval。

    已验证（Codex 0.175.0）：codex app-server 不认 ``OPENAI_BASE_URL`` 环境变量，
    必须在 config.toml 里定义 ``[model_providers.<id>]``。app-server 和 exec
    共用 config.toml，配置项完全相同。

    Args:
        model_provider_id: provider 的 ID（不能是 ``openai``/``ollama``/``lmstudio``
            等保留名）。默认 ``codex``。
        model_provider_base_url: provider 的 base URL。None 时用 config.api_base。
        model_provider_env_key: 存 API key 的环境变量名。
        mcp_overrides: MCP 配置覆盖串列表（每个是一段 ``[mcp_servers.<name>]`` TOML）。
    """
    base_url = model_provider_base_url or config.api_base or ""
    # TOML 表一旦开始（[model_providers.<id>]），后续键都归该表，直到下一个 [table] 头。
    # 所以 top-level 键必须放在 [model_providers.<id>] 表**之前**。
    lines: list[str] = []
    if config.model:
        lines.append(f'model = "{_toml_escape_basic(config.model)}"')
    lines.append(f'model_provider = "{_toml_escape_basic(model_provider_id)}"')
    if config.sandbox_mode:
        lines.append(f'sandbox_mode = "{_toml_escape_basic(config.sandbox_mode)}"')
    if config.approval_policy:
        lines.append(f'approval_policy = "{_toml_escape_basic(config.approval_policy)}"')
    if config.model_reasoning_effort:
        lines.append(f'model_reasoning_effort = "{_toml_escape_basic(config.model_reasoning_effort)}"')
    if config.developer_instructions:
        text = _toml_escape_multiline(config.developer_instructions)
        lines.append(f'developer_instructions = """{text}"""')
    for directory in config.add_dirs:
        lines.append(f'add_dirs = ["{_toml_escape_basic(directory)}"]')

    # [model_providers.<id>] 表
    lines.append("")
    lines.append(f"[model_providers.{model_provider_id}]")
    lines.append(f'name = "{_toml_escape_basic(model_provider_id)} gateway"')
    lines.append(f'base_url = "{_toml_escape_basic(base_url)}"')
    lines.append(f'env_key = "{_toml_escape_basic(model_provider_env_key)}"')
    lines.append('wire_api = "responses"')

    # MCP servers（每段是一段完整的 [mcp_servers.<name>] TOML）
    for override in mcp_overrides:
        lines.append("")
        lines.append(override)

    return "\n".join(lines) + "\n"


def build_env(
    config: CodexConfig,
    context_env: Mapping[str, str],
    *,
    codex_home: str | None = None,
) -> dict[str, str]:
    """拼子进程环境变量。

    和 claudecode 同构：

    1. **先去掉口令类变量**。宿主环境里带着整个平台的口令，不该交给自己会跑命令的子进程。
       只留这家调模型用的 ``OPENAI_API_KEY``，规则见 :func:`..env.inheritable_env`。
    2. **剥掉继承来的自家前缀变量**（``CODEX_`` / ``OPENAI_``）。宿主本身可能
       就跑在 codex 里（开发机上很常见），继承下去会让子进程误认为自己是嵌套会话。
       **注意**：``CODEX_HOME`` 也在剥掉之列——harness 用 ``codex_home`` 参数
       显式注入自己管理的值，而不是继承宿主的。
    3. **API key 经环境变量注入**：``OPENAI_API_KEY``。config.toml 的
       ``env_key`` 引用这个名字。**已验证**：codex 不认 ``OPENAI_BASE_URL``，
       base_url 必须走 config.toml 的 ``[model_providers.<id>]``。
    4. 子进程读不到宿主进程的 ``os.environ`` 更新，所以每次都现取。

    Args:
        codex_home: harness 管理的临时 CODEX_HOME 路径。非空时注入为 ``CODEX_HOME``
            环境变量。None 时不设（codex 用默认 ``~/.codex``）。
    """

    env: dict[str, str] = {
        k: v
        for k, v in inheritable_env(keep=("OPENAI_API_KEY",)).items()
        if not k.startswith("CODEX_")
    }
    env.update(config.env)
    env.update(context_env)
    if config.api_key:
        env["OPENAI_API_KEY"] = config.api_key
    if codex_home:
        env["CODEX_HOME"] = codex_home
    return env


def mcp_overrides_for(servers: Sequence[McpServerConfig]) -> tuple[str, ...]:
    """把宿主给的 MCP servers 翻译成 config.toml 的 [mcp_servers.<name>] TOML 段。

    和 claudecode 不同：claudecode 走 ``--mcp-config <file>``，codex 走
    config.toml 的 ``[mcp_servers.<name>]`` 表。每段是一段完整的 TOML 表头 + 键。
    """
    out: list[str] = []
    for server in servers:
        lines: list[str] = []
        lines.append(f"[mcp_servers.{server.name}]")
        if server.transport is McpTransport.STDIO:
            cmd = server.command[0] if server.command else ""
            args = list(server.command[1:]) if len(server.command) > 1 else []
            lines.append(f'command = "{_toml_escape_basic(cmd)}"')
            if args:
                # TOML 数组
                args_str = ", ".join(f'"{_toml_escape_basic(a)}"' for a in args)
                lines.append(f"args = [{args_str}]")
        elif server.transport is McpTransport.HTTP:
            lines.append(f'url = "{_toml_escape_basic(server.url)}"')
            if server.headers:
                # TOML 内联表
                headers_str = ", ".join(
                    f'"{_toml_escape_basic(k)}" = "{_toml_escape_basic(v)}"'
                    for k, v in server.headers.items()
                )
                lines.append(f"headers = {{ {headers_str} }}")
        if server.env:
            env_lines: list[str] = []
            for k, v in server.env.items():
                env_lines.append(f'{k} = "{_toml_escape_basic(str(v))}"')
            if env_lines:
                lines.append(f"[mcp_servers.{server.name}.env]")
                lines.extend(env_lines)
        out.append("\n".join(lines))
    return tuple(out)


def config_from_choice(choice: ModelChoice) -> dict[str, Any]:
    """从抽象的 ModelChoice 提取 codex 的私有配置字段。

    宿主给的是抽象的 :class:`ModelChoice`，provider 翻译成 codex 的私有配置。
    """
    out: dict[str, Any] = {}
    if choice.model:
        out["model"] = choice.model
    if choice.effort:
        out["model_reasoning_effort"] = choice.effort
    if choice.api_base:
        out["api_base"] = choice.api_base
    if choice.api_key:
        out["api_key"] = choice.api_key
    return out


# ---------------------------------------------------------------------------
# JSON-RPC 请求构造（app-server 协议）
# ---------------------------------------------------------------------------

#: JSON-RPC 版本固定 2.0。
_JSONRPC = "2.0"

#: 请求 id 计数器（模块级，简单递增）。每个 harness 实例用自己的计数器，
#: 但 JSON-RPC 只要求 id 在单个连接内唯一，模块级也安全。
_request_id = 0


def _next_id() -> int:
    global _request_id
    _request_id += 1
    return _request_id


def build_initialize_request(
    *,
    client_name: str = "multi-harness",
    client_version: str = "0.1.0",
    host_approval: bool = False,
) -> dict[str, Any]:
    """构造 JSON-RPC initialize 请求。

    已验证（Codex 0.175.0）：app-server --stdio 启动后第一个请求必须是 initialize。
    ``requiredHumanApproval: true`` 声明客户端能处理 approval ServerRequest。

    Args:
        host_approval: True 时声明 requiredHumanApproval（harness 有审批通道时）。
    """
    capabilities: dict[str, Any] = {
        "experimentalApi": True,
    }
    if host_approval:
        capabilities["requiredHumanApproval"] = True
    return {
        "jsonrpc": _JSONRPC,
        "id": _next_id(),
        "method": "initialize",
        "params": {
            "clientInfo": {"name": client_name, "version": client_version},
            "capabilities": capabilities,
        },
    }


def build_thread_start_request(
    config: CodexConfig,
    *,
    cwd: str | None = None,
    base_instructions: str | None = None,
    approval_policy: str | None = None,
    extra_writable_roots: tuple[str, ...] = (),
) -> dict[str, Any]:
    """构造 JSON-RPC thread/start 请求。

    已验证（Codex 0.175.0）：thread/start 创建新会话，返回 result.thread.id。
    ``permissionProfile`` 已废弃，用 ``approvalPolicy`` + ``sandbox`` 代替。

    已验证（Codex 0.175.0）：``config`` 参数（additionalProperties: true）能按会话
    覆盖 ``sandbox_workspace_write.writable_roots``，返回的 ``runtimeWorkspaceRoots``
    会包含这些目录。子进程 cwd 设为 work/ 后，同级的 outputs/ 必须显式加入才能写。

    Args:
        cwd: 工作目录（task work dir）。
        base_instructions: 系统提示（对应 config.toml 的 baseInstructions）。
        approval_policy: 覆盖 approval 策略。None 时用 config.approval_policy。
        extra_writable_roots: 按会话追加的可写根目录（如 outputs/）。
    """
    params: dict[str, Any] = {}
    if cwd:
        params["cwd"] = cwd
    policy = approval_policy or config.approval_policy
    if policy:
        params["approvalPolicy"] = policy
    if config.sandbox_mode:
        # app-server 用 sandbox（不是 sandbox_mode），取值是 kebab-case
        params["sandbox"] = config.sandbox_mode
    if config.model:
        params["model"] = config.model
    instructions = base_instructions or config.developer_instructions
    if instructions:
        params["baseInstructions"] = instructions
    if extra_writable_roots:
        params["config"] = {
            "sandbox_workspace_write": {
                "writable_roots": list(extra_writable_roots),
            }
        }
    return {
        "jsonrpc": _JSONRPC,
        "id": _next_id(),
        "method": "thread/start",
        "params": params,
    }


def build_thread_resume_request(
    thread_id: str,
    config: CodexConfig,
    *,
    cwd: str | None = None,
    approval_policy: str | None = None,
    extra_writable_roots: tuple[str, ...] = (),
) -> dict[str, Any]:
    """构造 JSON-RPC thread/resume 请求。

    已验证（Codex 0.175.0）：thread/resume 续跑已有会话，需要 threadId。
    ``extra_writable_roots`` 同 :func:`build_thread_start_request`。
    """
    params: dict[str, Any] = {"threadId": thread_id}
    if cwd:
        params["cwd"] = cwd
    policy = approval_policy or config.approval_policy
    if policy:
        params["approvalPolicy"] = policy
    if config.sandbox_mode:
        params["sandbox"] = config.sandbox_mode
    if config.model:
        params["model"] = config.model
    if extra_writable_roots:
        params["config"] = {
            "sandbox_workspace_write": {
                "writable_roots": list(extra_writable_roots),
            }
        }
    return {
        "jsonrpc": _JSONRPC,
        "id": _next_id(),
        "method": "thread/resume",
        "params": params,
    }


def build_turn_start_request(
    thread_id: str,
    prompt: str,
    *,
    approval_policy: str | None = None,
    cwd: str | None = None,
) -> dict[str, Any]:
    """构造 JSON-RPC turn/start 请求。

    已验证（Codex 0.175.0）：turn/start 开始一轮，需要 threadId + input 数组。
    input 是 UserInput 数组，每个是 {type: "text", text: "..."}。
    """
    params: dict[str, Any] = {
        "threadId": thread_id,
        "input": [{"type": "text", "text": prompt}],
    }
    if approval_policy:
        params["approvalPolicy"] = approval_policy
    if cwd:
        params["cwd"] = cwd
    return {
        "jsonrpc": _JSONRPC,
        "id": _next_id(),
        "method": "turn/start",
        "params": params,
    }


def build_turn_steer_request(
    thread_id: str,
    turn_id: str,
    text: str,
) -> dict[str, Any]:
    """构造 JSON-RPC turn/steer 请求（执行中插话）。

    已验证（Codex 0.175.0 TS schema）：steer 往正在进行的 turn 注入新输入。
    需要 expectedTurnId 做乐观并发控制。
    """
    return {
        "jsonrpc": _JSONRPC,
        "id": _next_id(),
        "method": "turn/steer",
        "params": {
            "threadId": thread_id,
            "expectedTurnId": turn_id,
            "input": [{"type": "text", "text": text}],
        },
    }


def build_turn_interrupt_request(
    thread_id: str,
    turn_id: str,
) -> dict[str, Any]:
    """构造 JSON-RPC turn/interrupt 请求（中断当前 turn）。

    已验证（Codex 0.175.0 TS schema）：interrupt 中断正在进行的 turn，
    codex 会发 turn/completed（status: interrupted）收尾。
    """
    return {
        "jsonrpc": _JSONRPC,
        "id": _next_id(),
        "method": "turn/interrupt",
        "params": {
            "threadId": thread_id,
            "turnId": turn_id,
        },
    }


#: 新协议的审批请求。客户端在 ``initialize`` 里声明了 ``experimentalApi`` 之后，codex 发这一套。
_NEW_APPROVAL_METHODS = frozenset(
    {"item/commandExecution/requestApproval", "item/fileChange/requestApproval"}
)

#: 旧协议的审批请求。客户端没有声明 ``experimentalApi`` 时，codex 发这一套。
_LEGACY_APPROVAL_METHODS = frozenset({"execCommandApproval", "applyPatchApproval"})

#: 答复是一个"审批决定"的 ServerRequest（新旧协议都在内）。
APPROVAL_METHODS: frozenset[str] = _NEW_APPROVAL_METHODS | _LEGACY_APPROVAL_METHODS

#: 不是审批、但同样要客户端答复的 ServerRequest：codex 要的是一段内容或一项授权，
#: 不是"允许 / 拒绝"。宿主目前不支持这四类交互，按 :func:`build_refusal_response` 回绝。
UNSUPPORTED_INTERACTION_METHODS: frozenset[str] = frozenset(
    {
        "item/permissions/requestApproval",
        "item/tool/requestUserInput",
        "mcpServer/elicitation/request",
        "item/tool/call",
    }
)

#: 旧协议的拒绝必须带原因；宿主没给时用这一句。
_DEFAULT_REJECTION = "denied by host policy"

#: 动态工具调用被回绝时给模型看的说明。
_DYNAMIC_TOOL_UNSUPPORTED = "dynamic tools are not supported by this host"


def _approval_decision(
    decision: ApprovalDecision | str, *, method: str, reason: str | None
) -> Any:
    """把宿主的审批决定翻译成 ``method`` 这类请求认得的 ``decision``。"""
    if method not in APPROVAL_METHODS:
        raise ProtocolError(f"codex: {method!r} is not an approval request")
    value = decision.value if isinstance(decision, ApprovalDecision) else str(decision)
    legacy = method in _LEGACY_APPROVAL_METHODS

    if value == ApprovalDecision.ALLOW.value:
        return "approved" if legacy else "accept"
    if value == ApprovalDecision.ALLOW_FOR_SESSION.value:
        return "approved_for_session" if legacy else "acceptForSession"
    if value == ApprovalDecision.DENY.value:
        if legacy:
            # 旧协议的拒绝是一个对象，rejection 必须有
            return {"denied": {"rejection": reason or _DEFAULT_REJECTION}}
        return "decline"
    if value == ApprovalDecision.ABORT.value:
        return "abort" if legacy else "cancel"
    raise ProtocolError(f"codex: unknown approval decision {value!r}")


def build_approval_response(
    request_id: int | str,
    decision: ApprovalDecision | str,
    *,
    method: str,
    reason: str | None = None,
) -> dict[str, Any]:
    """构造审批 ServerRequest 的 JSON-RPC response。

    宿主的决定（:class:`ApprovalDecision`）要翻译成 codex 认得的取值。新旧两套协议的词
    不同，所以必须按请求的 ``method`` 查。下表来自 Codex 0.175.0 自己导出的协议定义
    （``codex app-server generate-json-schema``）::

        宿主的决定          新协议                         旧协议
        allow             accept                        approved
        allow_for_session acceptForSession              approved_for_session
        deny              decline                       {"denied": {"rejection": "<原因>"}}
        abort             cancel                        abort

    新协议的拒绝没有放原因的字段，``reason`` 只在旧协议的拒绝里发出。

    发了 codex 不认的词，它读不懂这条答复：命令不会执行，模型只会再问一遍。

    Args:
        request_id: ServerRequest 的 id（JSON-RPC id）。
        decision: 宿主的审批决定。
        method: 被答复的 ServerRequest 的 method，决定用哪套词。
        reason: 拒绝原因，只在旧协议的拒绝里发出。
    """
    return {
        "jsonrpc": _JSONRPC,
        "id": request_id,
        "result": {
            "decision": _approval_decision(decision, method=method, reason=reason)
        },
    }


def build_refusal_response(
    request_id: int | str,
    *,
    method: str,
    message: str | None = None,
) -> dict[str, Any]:
    """给宿主不支持的 ServerRequest 回一个格式正确的拒绝。

    这四类请求的答复不是一个"允许 / 拒绝"，各有各的形状。下面是 codex 协议定义里
    表示"不授予 / 没有答案 / 不接受 / 调用失败"的写法（同样取自 Codex 0.175.0 导出的
    协议定义）::

        item/permissions/requestApproval   {"permissions": {"fileSystem": null, "network": null}}
        item/tool/requestUserInput         {"answers": {}}
        mcpServer/elicitation/request      {"action": "decline"}
        item/tool/call                     {"success": false, "errorMessage": "<说明>"}

    不回，codex 就一直等着这一条；回了但格式不对，codex 读不懂。格式对了，模型拿到的
    是一次明确的失败，可以换一种做法继续。

    Args:
        request_id: ServerRequest 的 id（JSON-RPC id）。
        method: 被答复的 ServerRequest 的 method。
        message: 动态工具调用失败时给模型看的说明，省略时用一句固定的话。
    """
    if method == "item/permissions/requestApproval":
        result: dict[str, Any] = {"permissions": {"fileSystem": None, "network": None}}
    elif method == "item/tool/requestUserInput":
        result = {"answers": {}}
    elif method == "mcpServer/elicitation/request":
        result = {"action": "decline"}
    elif method == "item/tool/call":
        result = {"success": False, "errorMessage": message or _DYNAMIC_TOOL_UNSUPPORTED}
    else:
        raise ProtocolError(f"codex: no refusal defined for {method!r}")
    return {"jsonrpc": _JSONRPC, "id": request_id, "result": result}
