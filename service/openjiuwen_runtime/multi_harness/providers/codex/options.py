"""Codex CLI 适配器的配置与命令行拼装。

和 Claude Code 一样，这一层是"不可压缩的核心差异"：codex CLI 的参数、配置来源、
环境变量名都和 claude 不同，必须各写一份。

命令行形态（已验证 Codex 0.175.0）::

    # prompt 走 stdin（非 TTY 下 codex exec 忽略命令行位置参数）
    echo "<prompt>" | codex exec --json --sandbox <mode> --ask-for-approval <policy> \\
                   [-c key=value]... [--model <m>] [-C <dir>] [--add-dir <dir>]...

    # 续跑
    echo "<prompt>" | codex exec resume <thread_id> --json ...

    # 第三方端点：必须用 config.toml 的 [model_providers.<id>]，codex 不认
    # OPENAI_BASE_URL 环境变量。harness 建临时 CODEX_HOME 写好 config.toml。

关键差异（与 claudecode 对照）：

- **一次性进程**：codex exec 每轮跑完退出，不像 claude 的长驻子进程跨轮存活。
  续跑靠 ``codex exec resume <thread_id>``，不是 ``--resume`` 参数。
- **prompt 走 stdin**：非 TTY 下 codex exec 忽略命令行位置参数，改从 stdin 读。
- **无 stdin 控制通道**：codex exec 不接收 stdin 上的控制帧（审批/中断）。
  审批由 ``approval_policy`` 配置控制；中断只能 terminate 进程。
- **配置覆盖用 -c**：codex 的配置在 config.toml 里，用 ``-c key=value`` 单次覆盖。
  harness 管理临时 CODEX_HOME 时，主要配置走 config.toml，-c 只用于 MCP servers。
- **thread_id 由 codex 生成**：不像 claude 可以 ``--session-id`` 指定新会话 id，
  codex 的 thread_id 内部生成，从首个 ``thread.started`` 事件取。
- **第三方端点走 config.toml**：codex 不认 ``OPENAI_BASE_URL``，必须在
  config.toml 里定义 ``[model_providers.<id>]``。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Mapping, Sequence

from ...contract.errors import ProtocolError
from ...contract.protocol import McpServerConfig, McpTransport, ModelChoice

__all__ = [
    "CodexConfig",
    "SANDBOX_MODES",
    "APPROVAL_POLICIES",
    "REASONING_EFFORTS",
    "build_argv",
    "build_config_toml",
    "build_env",
    "mcp_overrides_for",
    "config_from_choice",
]

#: 已验证的 sandbox 取值（官方 config-reference）。
SANDBOX_MODES = ("read-only", "workspace-write", "danger-full-access")

#: 已验证的 approval_policy 取值。exec 模式下 ``never`` 是唯一不阻塞的取值——
#: 其他值会让 codex 在需要审批时拒绝执行（exec 模式无交互审批通道）。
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
    """Codex CLI 的私有配置。

    和 :class:`~.claudecode.options.ClaudeCodeConfig` 一样，宿主不直接填这些字段——
    宿主给的是抽象的 :class:`ModelChoice`，由
    :meth:`~.provider.CodexProvider.model_config` 翻译过来。

    Attributes:
        cli_path: 可执行文件路径或名字。
        model: 模型名。
        model_reasoning_effort: 推理强度（none/minimal/low/medium/high/xhigh）。
        api_base / api_key: 外部端点。见 :func:`build_env`。
        sandbox_mode: 沙箱级别。**默认 ``workspace-write``**：可在工作目录内读写。
        approval_policy: 审批策略。**默认 ``never``**：exec 模式下不审批。
            这与 claudecode 默认 ``manual`` 不同——codex exec 无交互审批通道，
            ``never`` 是唯一不阻塞的策略。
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
    approval_policy: str = "never"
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
    resume_thread_id: str | None = None,
    cwd: str | None = None,
    mcp_overrides: tuple[str, ...] = (),
    codex_home_managed: bool = False,
) -> list[str]:
    """拼出完整命令行（**不含 prompt**——prompt 走 stdin）。

    已验证（Codex 0.175.0）的两个关键行为：

    1. **prompt 走 stdin**：非 TTY 下 codex exec 忽略命令行位置参数，改从 stdin
       读 prompt（打印 "Reading additional input from stdin..."）。
    2. **resume 子命令标志集不同**：``codex exec resume`` 只接受 ``--json``、
       ``-c``、``--last`` 等少数标志，**不接受** ``--sandbox``/``--model``/``-C``/
       ``--add-dir``。这些设置必须走 config.toml（harness 管理 CODEX_HOME 时
       已经写好了）。

    另一个已验证的坑：``--ask-for-approval`` 在 0.175.0 **不存在**。approval_policy
    只能走 config.toml 或 ``-c approval_policy="never"``。

    Args:
        resume_thread_id: 续跑目标。非空时用 ``resume`` 子命令。
        cwd: 工作目录。非空时用 ``-C``（仅 regular exec）。
        mcp_overrides: MCP 配置覆盖串列表（每个是一段 ``-c`` 参数的值）。
        codex_home_managed: harness 是否自己管 CODEX_HOME。True 时 sandbox/
            approval/model 等已在 config.toml 里，不重复加命令行标志。
    """
    argv: list[str] = [config.cli_path, "exec"]

    if resume_thread_id:
        # resume 子命令：只接受 --json + thread_id + 少数标志。
        # --sandbox/--model/-C/--add-dir 不被 resume 接受，必须走 config.toml
        # 或 -c 覆盖。codex_home_managed 时配置已在 config.toml 里；否则用 -c 传递，
        # 避免 resume 丢掉 model/sandbox/approval 等配置导致第 2 轮起配置回落。
        argv += ["resume", "--json", "--skip-git-repo-check", resume_thread_id]
        overrides = list(mcp_overrides)
        if not codex_home_managed:
            if config.model:
                overrides.append(f'model="{_toml_escape_basic(config.model)}"')
            if config.model_reasoning_effort:
                overrides.append(
                    f'model_reasoning_effort="{_toml_escape_basic(config.model_reasoning_effort)}"'
                )
            if config.developer_instructions:
                text = _toml_escape_multiline(config.developer_instructions)
                overrides.append(f'developer_instructions="""{text}"""')
            overrides.append(f'approval_policy="{_toml_escape_basic(config.approval_policy)}"')
        for override in overrides:
            argv += ["-c", override]
        argv += list(config.extra_args)
        return argv

    # regular exec
    # --disable plugins: 禁用 codex 官方插件市场同步（git ls-remote
    #   github.com/openai/plugins.git），避免 pod 网络不通 github.com 导致
    #   启动卡 TCP 超时。MCP 不受影响（走 -c mcp_servers.* 注入）。
    argv += ["--json", "--skip-git-repo-check", "--disable", "plugins"]

    if not codex_home_managed and config.ignore_user_config:
        argv.append("--ignore-user-config")

    # --sandbox 对 regular exec 有效（对 resume 无效）。
    # codex_home_managed 时已在 config.toml 里，不重复（命令行会覆盖 config.toml，
    # 但值相同所以无害；省略是为了让 config.toml 成为唯一真相源）。
    if not codex_home_managed:
        argv += ["--sandbox", config.sandbox_mode]

    if config.model:
        argv += ["--model", config.model]

    if cwd:
        argv += ["-C", cwd]

    for directory in config.add_dirs:
        argv += ["--add-dir", directory]

    # -c 覆盖：MCP servers 始终走 -c（config.toml 的 [mcp_servers] 表未验证）。
    # developer_instructions / model_reasoning_effort / approval_policy：
    #   codex_home_managed 时在 config.toml 里；否则走 -c。
    overrides = list(mcp_overrides)
    if not codex_home_managed:
        if config.model_reasoning_effort:
            overrides.append(f'model_reasoning_effort="{config.model_reasoning_effort}"')
        if config.developer_instructions:
            text = _toml_escape_multiline(config.developer_instructions)
            overrides.append(f'developer_instructions="""{text}"""')
        # approval_policy 不能用 --ask-for-approval（0.175.0 无此标志），走 -c。
        overrides.append(f'approval_policy="{config.approval_policy}"')
    for override in overrides:
        argv += ["-c", override]

    argv += list(config.extra_args)

    return argv


def build_config_toml(
    config: CodexConfig,
    *,
    model_provider_id: str = "codex",
    model_provider_base_url: str | None = None,
    model_provider_env_key: str = "OPENAI_API_KEY",
) -> str:
    """生成临时 config.toml 内容，用于配置第三方 model provider。

    已验证（Codex 0.175.0）：codex exec 不认 ``OPENAI_BASE_URL`` 环境变量，
    必须在 config.toml 里定义 ``[model_providers.<id>]``。宿主调用时：

    1. 用本函数生成 config.toml 内容
    2. 写到临时目录的 ``config.toml``，设 ``CODEX_HOME`` 指向该目录
    3. 把 API key 放到 ``model_provider_env_key`` 指定的环境变量里
    4. **不要**加 ``--ignore-user-config``——那会跳过我们刚写的 config.toml。
       ``build_argv`` 的 ``codex_home_managed=True`` 参数就是干这个的。

    Args:
        model_provider_id: provider 的 ID（不能是 ``openai``/``ollama``/``lmstudio``
            等保留名）。默认 ``codex``。
        model_provider_base_url: provider 的 base URL。None 时用 config.api_base。
        model_provider_env_key: 存 API key 的环境变量名。
    """
    base_url = model_provider_base_url or config.api_base or ""
    # TOML 表一旦开始（[model_providers.<id>]），后续键都归该表，直到下一个 [table] 头。
    # 所以 top-level 键（sandbox_mode / approval_policy / developer_instructions 等）
    # 必须在 [model_providers.<id>] 表**之前**。写反了会被 codex 当作
    # model_providers.<id>.sandbox_mode 等忽略掉（已验证 0.175.0 的报错行为）。
    lines: list[str] = []
    if config.model:
        lines.append(f'model = "{config.model}"')
    lines.append(f'model_provider = "{model_provider_id}"')
    if config.sandbox_mode:
        lines.append(f'sandbox_mode = "{config.sandbox_mode}"')
    if config.approval_policy:
        lines.append(f'approval_policy = "{config.approval_policy}"')
    if config.model_reasoning_effort:
        lines.append(f'model_reasoning_effort = "{config.model_reasoning_effort}"')
    if config.developer_instructions:
        # TOML 三引号字符串，安全嵌入多行文本（转义反斜杠和三引号）。
        text = _toml_escape_multiline(config.developer_instructions)
        lines.append(f'developer_instructions = """{text}"""')
    # [model_providers.<id>] 表放最后。
    lines.append("")
    lines.append(f"[model_providers.{model_provider_id}]")
    lines.append(f'name = "{model_provider_id} gateway"')
    lines.append(f'base_url = "{base_url}"')
    lines.append(f'env_key = "{model_provider_env_key}"')
    lines.append('wire_api = "responses"')
    return "\n".join(lines) + "\n"


def build_env(
    config: CodexConfig,
    context_env: Mapping[str, str],
    *,
    codex_home: str | None = None,
) -> dict[str, str]:
    """拼子进程环境变量。

    和 claudecode 同构：

    1. **剥掉继承来的自家前缀变量**（``CODEX_`` / ``OPENAI_``）。宿主本身可能
       就跑在 codex 里（开发机上很常见），继承下去会让子进程误认为自己是嵌套会话。
       **注意**：``CODEX_HOME`` 也在剥掉之列——harness 用 ``codex_home`` 参数
       显式注入自己管理的值，而不是继承宿主的。
    2. **API key 经环境变量注入**：``OPENAI_API_KEY``。config.toml 的
       ``env_key`` 引用这个名字。**已验证**：codex 不认 ``OPENAI_BASE_URL``，
       base_url 必须走 config.toml 的 ``[model_providers.<id>]``。
    3. 子进程读不到宿主进程的 ``os.environ`` 更新，所以每次都现取。

    Args:
        codex_home: harness 管理的临时 CODEX_HOME 路径。非空时注入为 ``CODEX_HOME``
            环境变量。None 时不设（codex 用默认 ``~/.codex``）。
    """
    import os

    env: dict[str, str] = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith("CODEX_")
    }
    env.update(config.env)
    env.update(context_env)
    if config.api_key:
        env["OPENAI_API_KEY"] = config.api_key
    if codex_home:
        env["CODEX_HOME"] = codex_home
    return env


def mcp_overrides_for(
    servers: Sequence[McpServerConfig],
) -> tuple[str, ...]:
    """把 MCP 配置翻成 ``-c`` 覆盖串列表。

    codex 的 MCP 配置在 config.toml 里是 ``[mcp_servers.<name>]`` 表。
    用 ``-c`` 内联表语法覆盖::

        -c 'mcp_servers.foo={command="npx",args=["-y","@upstash/context7-mcp"],env={KEY="val"}}'

    **未验证**：``-c`` 对嵌套内联表的支持需真机确认。如不支持，改为写临时
    config.toml 并设置 ``CODEX_HOME`` 指向临时目录（注意认证文件也要复制）。
    """
    overrides: list[str] = []
    for server in servers:
        if server.transport is McpTransport.STDIO:
            parts: list[str] = [f'command="{_toml_escape_basic(str(server.command[0]))}"']
            if len(server.command) > 1:
                args_str = ",".join(
                    f'"{_toml_escape_basic(str(a))}"' for a in server.command[1:]
                )
                parts.append(f"args=[{args_str}]")
            if server.env:
                env_str = ",".join(
                    f'{k}="{_toml_escape_basic(str(v))}"' for k, v in server.env.items()
                )
                parts.append(f"env={{{env_str}}}")
            overrides.append(f"mcp_servers.{server.name}={{{','.join(parts)}}}")
        else:
            # HTTP transport
            parts = [f'url="{_toml_escape_basic(str(server.url))}"']
            if server.headers:
                headers_str = ",".join(
                    f'{k}="{_toml_escape_basic(str(v))}"' for k, v in server.headers.items()
                )
                parts.append(f"http_headers={{{headers_str}}}")
            overrides.append(f"mcp_servers.{server.name}={{{','.join(parts)}}}")
    return tuple(overrides)


def config_from_choice(choice: ModelChoice) -> dict[str, Any]:
    """把宿主的抽象模型选择翻成本家私有字段。

    宿主永远不知道 ``api_base`` 在这家要变成哪个环境变量、``effort`` 要变成哪个
    配置项——这层间接是整套设计里最值钱的解耦。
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
